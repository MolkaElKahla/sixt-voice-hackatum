"""VoiceSession: one per connected client.

Events emitted to the client (all carry turn_id and t_ms since turn start):
  state            {state: thinking|listening}
  assistant_delta  {text}                      raw LLM tokens (for captions)
  speech           {text, kind, seq}           feed this to TTS, in order
  tool_call        {name, args}
  tool_result      {name, result}
  draft            {draft}                     re-render the live booking card
  turn_done        {metrics}
  interrupted      {}
  confirmed        {confirmation_number}
  error            {message}

Messages from the client:
  hello       {client_context}   device context (location, weather from WeatherKit, locale...)
  partial     {text}             partial STT transcript -> speculative prefetch
  user_text   {text}             final transcript -> starts a turn (interrupts a running one)
  interrupt   {}                 barge-in
  confirm     {}                 user tapped Confirm (NOT an LLM action)
  reset       {}
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from typing import Awaitable, Callable

from .config import Config
from .context import ContextService
from .llm import LLMError
from .models import BookingDraft
from .prompt import DEFAULT_PROFILE, build_mcp_system_prompt, build_system_prompt
from .speech import SpeechChunker
from .tools import PARALLEL_SAFE, SLOW_TOOLS, TOOL_SCHEMAS, ToolRuntime

log = logging.getLogger("session")
Send = Callable[[dict], Awaitable[None]]

FILLERS = {
    "search_vehicles": ["Let me check what's available.", "One sec, checking the fleet."],
    "get_trip_context": ["Let me check the conditions."],
    "get_quote": ["Pulling up the price."],
    "create_draft_booking": ["Setting that up."],
}
FALLBACK_SPEECH = "Sorry, I lost the connection for a second. Could you say that again?"


class VoiceSession:
    def __init__(self, llm, mcp, send: Send, cfg: Config, profile: dict | None = None):
        self.llm, self.mcp, self._send, self.cfg = llm, mcp, send, cfg
        self.profile = profile or DEFAULT_PROFILE
        self.client_context: dict = {}
        self.history: list[dict] = []
        self.draft = BookingDraft()
        self.context = ContextService(mcp)
        self.tools = ToolRuntime(self.draft, mcp, self.context, self.profile, remote_mcp=cfg.mcp_mode == "real")
        self._task: asyncio.Task | None = None
        self._turn_id = 0

    # ------------------------------------------------------------------ inbound
    async def handle_message(self, msg: dict) -> None:
        t = msg.get("type")
        if t == "hello":
            self.client_context = msg.get("client_context") or {}
            await self._send({"type": "ready", "draft": self.draft.prompt_view()})
        elif t == "partial":
            self.on_partial(msg.get("text", ""))
        elif t == "user_text":
            await self.start_turn(msg.get("text", ""))
        elif t == "interrupt":
            await self.interrupt()
        elif t == "confirm":
            await self.confirm()
        elif t == "reset":
            await self.reset()
        else:
            await self._send({"type": "error", "message": f"unknown message type: {t}"})

    def on_partial(self, text: str) -> list[str]:
        """Speculative work while the user is still talking."""
        return self.context.on_partial(text)

    async def start_turn(self, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        await self.interrupt(silent=True)  # barge-in: new utterance kills the old turn
        self._turn_id += 1
        self._task = asyncio.create_task(self._run_turn(self._turn_id, text))

    async def interrupt(self, silent: bool = False) -> None:
        task = self._task
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if not silent:
                await self._send({"type": "interrupted", "turn_id": self._turn_id})
                await self._send({"type": "state", "state": "listening", "turn_id": self._turn_id})

    async def wait_idle(self) -> None:
        if self._task:
            await asyncio.gather(self._task, return_exceptions=True)

    async def reset(self) -> None:
        await self.interrupt(silent=True)
        self.history.clear()
        fresh = BookingDraft()
        self.draft.__dict__.update(fresh.__dict__)  # keep the same object the tools hold
        self.tools._offer_ids.clear()
        await self._send({"type": "draft", "draft": self.draft.prompt_view()})

    async def close(self) -> None:
        await self.interrupt(silent=True)
        await self.mcp.close()

    # ------------------------------------------------------------------ confirm (UI action, not an LLM tool)
    async def confirm(self) -> None:
        await self.interrupt(silent=True)
        if self.draft.status != "awaiting_confirmation" or not self.draft.draft_booking_id:
            await self._send({"type": "error", "message": "nothing to confirm yet"})
            return
        res = await self.mcp.call_tool("confirm_booking", {"draft_booking_id": self.draft.draft_booking_id})
        if "error" in res:
            await self._send({"type": "error", "message": res["error"]})
            return
        self.draft.status = "confirmed"
        self.draft.confirmation_number = res.get("confirmation_number")
        line = f"Done! Your booking is confirmed. Your confirmation number is {self.draft.confirmation_number}."
        self.history.append({"role": "assistant", "content": f"[user tapped Confirm] {line}"})
        await self._send({"type": "confirmed", "confirmation_number": self.draft.confirmation_number})
        await self._send({"type": "draft", "draft": self.draft.prompt_view()})
        await self._send({"type": "speech", "text": line, "kind": "sentence", "seq": 0, "turn_id": self._turn_id})

    # ------------------------------------------------------------------ the turn
    async def _run_turn(self, turn_id: int, user_text: str) -> None:
        t0 = time.perf_counter()
        metrics: dict = {"first_token_ms": None, "first_speech_ms": None, "llm_steps": 0, "tools": [],
                         "prefetch_hits": self.context.prefetch_hits}
        seq = 0
        step_spoken: list[str] = []

        def ms() -> int:
            return int((time.perf_counter() - t0) * 1000)

        async def emit(ev: dict) -> None:
            ev["turn_id"], ev["t_ms"] = turn_id, ms()
            await self._send(ev)

        async def speak(text: str, kind: str = "sentence") -> None:
            nonlocal seq
            if metrics["first_speech_ms"] is None:
                metrics["first_speech_ms"] = ms()
            await emit({"type": "speech", "text": text, "kind": kind, "seq": seq})
            seq += 1
            if kind != "filler":
                step_spoken.append(text)

        self.history.append({"role": "user", "content": user_text})
        await emit({"type": "state", "state": "thinking"})

        try:
            tool_schemas = await self.tools.llm_schemas()
            for _step in range(self.cfg.max_tool_steps):
                metrics["llm_steps"] += 1
                step_spoken.clear()
                system_prompt = (
                    build_mcp_system_prompt(self.client_context, self.cfg.timezone)
                    if self.tools.uses_remote_mcp else
                    build_system_prompt(self.draft, self.profile, self.client_context, self.cfg.timezone)
                )
                messages = [{"role": "system", "content": system_prompt}] + self.history
                chunker = SpeechChunker()
                step_text, tool_calls = "", []

                async for ev in self.llm.stream(messages, tool_schemas):
                    if ev.kind == "text":
                        if metrics["first_token_ms"] is None:
                            metrics["first_token_ms"] = ms()
                        step_text += ev.text
                        await emit({"type": "assistant_delta", "text": ev.text})
                        for chunk in chunker.feed(ev.text):
                            await speak(chunk)
                    elif ev.kind == "tool_calls":
                        tool_calls = ev.tool_calls
                tail = chunker.flush()
                if tail:
                    await speak(tail)

                if not tool_calls:
                    if step_text.strip():
                        self.history.append({"role": "assistant", "content": step_text})
                    break

                # natural filler so there is never dead air during a slow tool
                if not step_text.strip():
                    slow = [c["name"] for c in tool_calls if c["name"] in SLOW_TOOLS and c["name"] in FILLERS]
                    if slow:
                        await speak(random.choice(FILLERS[slow[0]]), kind="filler")

                assistant_msg = {
                    "role": "assistant", "content": step_text or None,
                    "tool_calls": [{"id": c["id"], "type": "function",
                                    "function": {"name": c["name"], "arguments": c["arguments"]}}
                                   for c in tool_calls],
                }
                tool_msgs = await self._run_tools(tool_calls, emit, metrics)
                # commit atomically so a barge-in mid-tool never leaves a dangling tool_call in history
                self.history.append(assistant_msg)
                self.history.extend(tool_msgs)
            else:
                log.warning("hit MAX_TOOL_STEPS")

            metrics["total_ms"] = ms()
            metrics["prefetch_hits"] = self.context.prefetch_hits - metrics["prefetch_hits"]
            await emit({"type": "turn_done", "metrics": metrics})
            await emit({"type": "state", "state": "listening"})

        except asyncio.CancelledError:
            # user barged in: remember only what was actually (about to be) spoken
            if step_spoken:
                self.history.append({"role": "assistant", "content": " ".join(step_spoken) + " [interrupted by user]"})
            raise
        except LLMError as e:
            log.error("LLM error: %s", e)
            await emit({"type": "error", "message": str(e)})
            await speak(FALLBACK_SPEECH)
            await emit({"type": "turn_done", "metrics": {**metrics, "total_ms": ms(), "failed": True}})
            await emit({"type": "state", "state": "listening"})
        except Exception as e:  # noqa: BLE001
            log.exception("turn failed")
            await emit({"type": "error", "message": f"{type(e).__name__}: {e}"})
            await speak(FALLBACK_SPEECH)
            await emit({"type": "turn_done", "metrics": {**metrics, "total_ms": ms(), "failed": True}})
            await emit({"type": "state", "state": "listening"})

    async def _run_tools(self, calls: list[dict], emit, metrics: dict) -> list[dict]:
        async def one(c: dict) -> dict:
            try:
                args = json.loads(c["arguments"] or "{}")
            except json.JSONDecodeError:
                args = None
            await emit({"type": "tool_call", "name": c["name"], "args": args})
            t = time.perf_counter()
            result = await self.tools.call(c["name"], args) if args is not None else {"error": "arguments were not valid JSON"}
            dt = int((time.perf_counter() - t) * 1000)
            metrics["tools"].append({"name": c["name"], "ms": dt})
            await emit({"type": "tool_result", "name": c["name"], "result": result})
            await emit({"type": "draft", "draft": self.draft.prompt_view()})
            return {"role": "tool", "tool_call_id": c["id"], "name": c["name"],
                    "content": json.dumps(result, ensure_ascii=False, default=str)}

        if all(c["name"] in PARALLEL_SAFE for c in calls):
            return list(await asyncio.gather(*(one(c) for c in calls)))
        return [await one(c) for c in calls]  # order matters (e.g. update_draft before search)
