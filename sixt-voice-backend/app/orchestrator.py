"""VoiceSession: one per customer journey (survives reconnects; see store.py).

Events emitted to clients (turn events carry turn_id and t_ms since turn start):
  ready            {session_id, draft, trip}
  state            {state: thinking|listening}
  assistant_delta  {text}                      raw LLM tokens (for captions)
  speech           {text, kind: sentence|filler|notification, seq}   feed to TTS in order
  tool_call        {name, args}
  tool_result      {name, result}
  draft            {draft}                     legacy booking card (iOS TripDraft.parse)
  trip             {trip}                      full structured trip state
  offers           {offers[], station, rental_days, notes}
  context          {context}                   weather / route / rules / traffic evidence
  recommendations  {recommendations[]}
  booking_options  {options}
  booking_summary  {summary, requires_approval, default_consent_ids, price_check}
  journey          {journey}
  notification     {kind, title, body, speak, actions[]}
  turn_done        {metrics}
  interrupted      {}
  confirmed        {confirmation_number, simulated, total}
  error            {message}

Messages from clients:
  hello                  {client_context?, initial_text?}   (session_id is handled by the server)
  partial                {text}        partial STT transcript -> speculative prefetch
  user_text              {text}        final transcript -> starts a turn (interrupts a running one)
  interrupt              {}            barge-in
  confirm                {agreed_total?, consent_ids?, sms_opt_in?}   user tapped Confirm (never an LLM action)
  accept_recommendation  {id}
  decline_recommendation {id}
  advance                {to: day_before|flight_delayed|arrived|on_trip|return_eve|returned}  demo trigger
  reset                  {}
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time
import uuid
from collections import deque
from typing import Awaitable, Callable, Optional

from .config import Config
from .context import ContextService
from .journey import TRIGGERS
from .llm import LLMError
from .models import TripState
from .prompt import DEFAULT_PROFILE, build_mcp_system_prompt, build_system_prompt
from .speech import (QUESTION_OPENERS, STT_LOCALES, TTS_LOCALES, SpeechChunker, detect_language,
                     is_question, normalize_language, opener_messages, safe_opener)
from .tools import PARALLEL_SAFE, SLOW_TOOLS, TOOL_PHASE, ToolRuntime

log = logging.getLogger("session")
Send = Callable[[dict], Awaitable[None]]

FILLERS = {
    "search_vehicles": ["Let me check what's available.", "One moment, checking the fleet."],
    "get_trip_context": ["Let me look at the route and the weather."],
    "get_recommendations": ["Let me see what would make this trip easier."],
    "select_vehicle": ["I'll hold that car for you."],
    "configure_booking": ["Putting the final details together."],
}
PROGRESS = ["Just comparing the options.", "Nearly there.", "One more second."]
ACKS = ["One moment.", "Okay, one second.", "Sure, one moment."]
FALLBACK_SPEECH = "Sorry, I lost the connection for a second. Could you say that again?"
LOCALIZED_FALLBACK = {
    "en": FALLBACK_SPEECH,
    "de": "Entschuldigung, die Verbindung wurde kurz unterbrochen. Könnten Sie das bitte wiederholen?",
    "fr": "Désolé, la connexion a été interrompue brièvement. Pourriez-vous répéter?",
}
LOCALIZED_PROGRESS = {
    "en": ["Just comparing the options.", "Nearly there.", "One more second."],
    "de": ["Ich vergleiche noch die Optionen.", "Fast geschafft.", "Noch einen Moment."],
    "fr": ["Je compare encore les options.", "Presque terminé.", "Encore un instant."],
}
LOCALIZED_ACKS = {
    "en": ["One moment.", "Okay, one second.", "Sure, one moment."],
    "de": ["Einen Moment.", "Okay, einen Moment.", "Natürlich, einen Moment."],
    "fr": ["Un instant.", "D'accord, un instant.", "Bien sûr, un instant."],
}
MAX_HISTORY = 48
TRIP_EVENT_EXCLUDE = {"booking_options"}


class VoiceSession:
    def __init__(self, llm, backend, send: Optional[Send], cfg: Config, profile: dict | None = None,
                 session_id: str | None = None, context: ContextService | None = None,
                 audit: Callable[[str, str, dict, dict], None] | None = None, model: str | None = None):
        self.llm, self.backend, self.cfg = llm, backend, cfg
        self.model = model  # per-session LLM override (A/B voice tests); None = LLM_MODEL
        # fast "voice front-end" model; None = off (only meaningful with the real gateway)
        self.opener_model = (cfg.opener_model or None) if cfg.llm_mode == "openai" else None
        self.mcp = backend  # legacy alias
        self.session_id = session_id or uuid.uuid4().hex[:12]
        self.profile = profile or dict(DEFAULT_PROFILE)
        self.client_context: dict = {}
        self.conversation_language = "en"
        self.stt_locale = STT_LOCALES["en"]
        self.tts_locale = TTS_LOCALES["en"]
        self.history: list[dict] = []
        self.trip = TripState()
        self.context = context or ContextService(cfg)
        self._audit_sink = audit
        self.tools = ToolRuntime(self.trip, backend, self.context, self.profile, cfg,
                                 client_context=lambda: self.client_context, audit=self._audit)
        self.notifications: list[dict] = []
        self.sent_triggers: set[str] = set()
        self.on_persist: Optional[Callable[["VoiceSession"], None]] = None
        self._subs: list[Send] = [send] if send else []
        self._eid = 0
        self.backlog: deque[dict] = deque(maxlen=400)  # replay buffer for late/reconnecting clients
        self._task: asyncio.Task | None = None
        self._turn_id = 0
        self.last_active = time.time()

    @property
    def draft(self) -> TripState:  # legacy name
        return self.trip

    def update_language(self, conversation_language: str | None = None,
                        stt_locale: str | None = None, tts_locale: str | None = None) -> str:
        if conversation_language:
            self.conversation_language = normalize_language(conversation_language)
        else:
            if "conversation_language" not in self.client_context:
                self.conversation_language = "en"
        stt_code = normalize_language((stt_locale or "").replace("_", "-"))
        tts_code = normalize_language((tts_locale or "").replace("_", "-"))
        self.stt_locale = (stt_locale if stt_code == self.conversation_language else None) or \
                          STT_LOCALES[self.conversation_language]
        self.tts_locale = (tts_locale if tts_code == self.conversation_language else None) or \
                          TTS_LOCALES[self.conversation_language]
        self.client_context["conversation_language"] = self.conversation_language
        self.client_context["stt_locale"] = self.stt_locale
        self.client_context["tts_locale"] = self.tts_locale
        self.profile["language"] = self.conversation_language
        self._persist()
        return self.conversation_language

    # ------------------------------------------------------------------ fan-out
    def subscribe(self, send: Send) -> None:
        if send not in self._subs:
            self._subs.append(send)

    def unsubscribe(self, send: Send) -> None:
        if send in self._subs:
            self._subs.remove(send)

    def replay(self, after_eid: int) -> list[dict]:
        return [e for e in self.backlog if e["eid"] > after_eid]

    @property
    def last_eid(self) -> int:
        return self._eid

    async def _send(self, ev: dict) -> None:
        turn_id = ev.get("turn_id")
        if isinstance(turn_id, int) and turn_id != self._turn_id:
            return
        self._eid += 1
        ev["eid"] = self._eid
        ev.setdefault("session_id", self.session_id)
        if ev.get("type") != "assistant_delta":
            self.backlog.append(ev)
        for s in list(self._subs):
            try:
                await s(ev)
            except Exception:  # noqa: BLE001  client gone
                self.unsubscribe(s)

    async def _audit(self, action: str, args: dict, result: dict) -> None:
        if self._audit_sink:
            self._audit_sink(self.session_id, action, args, result)

    def _persist(self) -> None:
        self.last_active = time.time()
        if self.on_persist:
            try:
                self.on_persist(self)
            except Exception:  # noqa: BLE001
                log.exception("persist failed")

    def trip_event(self) -> dict:
        return {"type": "trip", "trip": self.trip.model_dump(exclude=TRIP_EVENT_EXCLUDE)}

    # ------------------------------------------------------------------ inbound
    async def handle_message(self, msg: dict) -> None:
        t = msg.get("type")
        if t == "hello":
            self.client_context.update(msg.get("client_context") or {})
            self.update_language(
                msg.get("conversation_language"),
                msg.get("stt_locale"),
                msg.get("tts_locale"),
            )
            if msg.get("model"):
                self.model = str(msg["model"])
            if "opener_model" in msg:
                self.opener_model = msg["opener_model"] or None
            await self._send({"type": "ready", "session_id": self.session_id, "model": self.model or self.cfg.llm_model,
                              "draft": self.trip.draft_view(),
                              "trip": self.trip.model_dump(exclude=TRIP_EVENT_EXCLUDE),
                              "conversation_language": self.conversation_language,
                              "stt_locale": self.stt_locale,
                              "tts_locale": self.tts_locale,
                              "notifications": self.notifications[-5:]})
            if msg.get("initial_text"):
                await self.start_turn(msg["initial_text"])
        elif t == "partial":
            self.on_partial(msg.get("text", ""))
        elif t == "user_text":
            await self.start_turn(msg.get("text", ""))
        elif t == "interrupt":
            await self.interrupt()
        elif t == "confirm":
            await self.confirm(msg.get("agreed_total"), msg.get("consent_ids"), msg.get("sms_opt_in"))
        elif t in ("accept_recommendation", "decline_recommendation"):
            await self.set_recommendation(msg.get("id", ""), t == "accept_recommendation")
        elif t == "advance":
            await self.notify(msg.get("to", ""))
        elif t == "reset":
            await self.reset()
        else:
            await self._send({"type": "error", "message": f"unknown message type: {t}"})

    def on_partial(self, text: str) -> list[str]:
        """Speculative work while the user is still talking."""
        return self.context.on_partial(text)

    async def start_turn(self, text: str) -> int:
        text = (text or "").strip()
        if not text:
            return self._turn_id
        self.update_language(detect_language(text, self.conversation_language))
        await self.interrupt(silent=True)  # barge-in: new utterance kills the old turn
        self._turn_id += 1
        self._task = asyncio.create_task(self._run_turn(self._turn_id, text))
        return self._turn_id

    async def interrupt(self, silent: bool = False) -> None:
        interrupted_at = time.perf_counter()
        task = self._task
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if not silent:
                interruption_ms = int((time.perf_counter() - interrupted_at) * 1000)
                await self._send({"type": "interrupted", "turn_id": self._turn_id,
                                  "interruption_ms": interruption_ms})
                await self._send({"type": "state", "state": "listening", "turn_id": self._turn_id})

    async def wait_idle(self) -> None:
        if self._task:
            await asyncio.gather(self._task, return_exceptions=True)

    async def reset(self) -> None:
        await self.interrupt(silent=True)
        self.history.clear()
        self.notifications.clear()
        self.sent_triggers.clear()
        fresh = TripState()
        for k in TripState.model_fields:  # keep the same object the tools hold
            setattr(self.trip, k, getattr(fresh, k))
        self.tools.reset()
        await self._send({"type": "draft", "draft": self.trip.draft_view()})
        await self._send(self.trip_event())
        self._persist()

    async def close(self) -> None:
        await self.interrupt(silent=True)
        await self.context.close()
        await self.backend.close()

    # ------------------------------------------------------------------ client actions (never LLM tools)
    async def confirm(self, agreed_total: str | None = None, consent_ids: list | None = None,
                      sms_opt_in: bool | None = None) -> dict:
        await self.interrupt(silent=True)
        res = await self.tools.confirm(agreed_total, consent_ids, sms_opt_in)
        if "error" in res:
            await self._send({"type": "error", "message": res["error"]})
            return res
        num = res["confirmation_number"]
        spoken_num = " ".join(num) if num.isdigit() else num
        line = (f"Done. You're booked, reservation {spoken_num}. Nothing is charged now; you pay at pickup. "
                f"I'll remind you about online check-in before the trip.")
        self.history.append({"role": "assistant", "content": f"[customer tapped Confirm] {line}"})
        await self._send({"type": "confirmed", "confirmation_number": num, "simulated": res["simulated"],
                          "total": res["total"], "note": res.get("note")})
        await self._send({"type": "draft", "draft": self.trip.draft_view()})
        await self._send(self.trip_event())
        await self._send({"type": "speech", "text": line, "kind": "sentence", "seq": 0, "turn_id": self._turn_id})
        info = self.tools.journey.info(self.trip, self.tools.last_context,
                                       self.tools.station.model_dump() if self.tools.station else None)
        await self._send({"type": "journey", "journey": info})
        self._persist()
        return res

    async def set_recommendation(self, rid: str, accepted: bool) -> None:
        key = "accept_recommendations" if accepted else "reject_recommendations"
        self.trip.apply({key: [rid]})
        note = f"[customer {'accepted' if accepted else 'declined'} recommendation '{rid}' in the app]"
        self.history.append({"role": "user", "content": note})
        await self._send(self.trip_event())
        self._persist()

    async def notify(self, trigger: str) -> Optional[dict]:
        """Proactive journey moment (demo trigger or background ticker)."""
        if trigger not in TRIGGERS:
            await self._send({"type": "error", "message": f"unknown trigger; use one of {list(TRIGGERS)}"})
            return None
        flight = None
        if trigger == "flight_delayed":
            if not self.trip.flight_number:
                self.trip.flight_number = "LH 1839"  # demo default, labelled simulated
            self.context.flights.set_delay(self.trip.flight_number, 45)
        ctx = None
        try:
            ctx = await self.tools._context_now()
        except Exception as e:  # noqa: BLE001
            log.warning("context for notification failed: %s", e)
        if trigger == "flight_delayed":
            flight = (ctx or {}).get("flight")
        station = self.tools.station.model_dump() if self.tools.station else None
        n = self.tools.journey.notification(trigger, self.trip, ctx, station, flight)
        if not n:
            return None
        n = {"type": "notification", "trigger": trigger, "id": uuid.uuid4().hex[:8],
             "at": time.strftime("%Y-%m-%dT%H:%M:%S"), **n}
        self.notifications.append(n)
        self.sent_triggers.add(trigger)
        self.history.append({"role": "assistant", "content": f"[proactive {trigger}] {n['speak']}"})
        await self._send(n)
        await self._send({"type": "speech", "text": n["speak"], "kind": "notification", "seq": 0,
                          "turn_id": self._turn_id})
        await self._send(self.trip_event())
        self._persist()
        return n

    # ------------------------------------------------------------------ the turn
    def _messages(self, system_prompt: str) -> list[dict]:
        hist = self.history[-MAX_HISTORY:]
        while hist and hist[0]["role"] == "tool":  # never start with an orphan tool result
            hist = hist[1:]
        return [{"role": "system", "content": system_prompt}] + hist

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

        last_spoken = [0.0]
        real_spoken = [False]
        progress_said = [False]
        opener_said = {"text": None, "recorded": False}

        async def speak(text: str, kind: str = "sentence", **extra) -> None:
            nonlocal seq
            last_spoken[0] = time.perf_counter()
            if metrics["first_speech_ms"] is None:
                metrics["first_speech_ms"] = ms()
            if kind == "sentence" and metrics.get("first_sentence_ms") is None:
                metrics["first_sentence_ms"] = ms()
            await emit({"type": "speech", "text": text, "kind": kind, "seq": seq,
                        "conversation_language": self.conversation_language,
                        "tts_locale": self.tts_locale, **extra})
            seq += 1
            if kind != "filler":
                real_spoken[0] = True
                step_spoken.append(text)

        def with_opener(content: str | None) -> str | None:
            """Record the front-end opener in history as part of what the agent said."""
            if opener_said["text"] and not opener_said["recorded"]:
                opener_said["recorded"] = True
                return f"{opener_said['text']} {content or ''}".strip()
            return content

        prev_assistant = next((m.get("content") for m in reversed(self.history)
                               if m["role"] == "assistant" and m.get("content")), "")
        self.history.append({"role": "user", "content": user_text})
        await emit({"type": "state", "state": "thinking"})

        opener_model = self.opener_model
        use_opener = bool(opener_model) and not self.tools.uses_remote_mcp

        async def opener() -> None:
            # Two-model voice: a fast model speaks one contextual acknowledgment (~0.5 s) while the
            # main model plans and calls tools. Never facts: anything with digits/prices/claims is dropped.
            try:
                if is_question(user_text):
                    lang = str(self.client_context.get("locale") or "en")[:2].lower()
                    text = QUESTION_OPENERS.get(lang, QUESTION_OPENERS["en"])
                    await asyncio.sleep(0.25)  # let the main model win if it's instant
                else:
                    text = ""
                    async for ev in self.llm.stream(opener_messages(prev_assistant or "", user_text), [],
                                                    model=opener_model):
                        if ev.kind == "text":
                            text += ev.text
                    text = safe_opener(text)
                if text and not real_spoken[0] and ms() < 4000:
                    opener_said["text"] = text
                    metrics["opener_ms"] = ms()
                    await speak(text, opener=True)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001  the opener is best-effort
                log.info("opener failed: %s", e)

        async def acknowledge() -> None:
            # Immediate conversational acknowledgment: never leave the customer in silence while
            # the model plans. Neutral wording, so it fits any answer that follows.
            delay = self.cfg.ack_after_ms / 1000 + (0.8 if use_opener else 0)
            await asyncio.sleep(delay)
            if metrics["first_speech_ms"] is None:
                await speak(random.choice(LOCALIZED_ACKS[self.conversation_language]), kind="filler")

        opener_task = asyncio.create_task(opener()) if use_opener else None
        ack_task = asyncio.create_task(acknowledge()) if self.cfg.ack_after_ms > 0 else None
        try:
            tool_schemas = await self.tools.llm_schemas()
            for _step in range(self.cfg.max_tool_steps):
                metrics["llm_steps"] += 1
                step_spoken.clear()
                system_prompt = (
                    build_mcp_system_prompt(self.client_context, self.cfg.timezone, self.conversation_language)
                    if self.tools.uses_remote_mcp else
                    build_system_prompt(self.trip, self.profile, self.client_context, self.cfg.timezone,
                                        opener=use_opener, conversation_language=self.conversation_language)
                )
                chunker = SpeechChunker(language=self.conversation_language)
                step_text, tool_calls = "", []

                kw = {"model": self.model} if self.model else {}
                gap_task = None
                if _step > 0 and not progress_said[0]:
                    async def bridge_gap() -> None:
                        # the model is composing from tool results; never leave >3.5 s of silence
                        await asyncio.sleep(max(0.0, 3.5 - (time.perf_counter() - last_spoken[0])))
                        while time.perf_counter() - last_spoken[0] < 3.5:
                            await asyncio.sleep(0.2)
                        if not progress_said[0]:
                            progress_said[0] = True
                            await speak(random.choice(LOCALIZED_PROGRESS[self.conversation_language]), kind="filler")
                    gap_task = asyncio.create_task(bridge_gap())
                try:
                    async for ev in self.llm.stream(self._messages(system_prompt), tool_schemas, **kw):
                        if ev.kind == "text":
                            if gap_task:
                                gap_task.cancel()
                                gap_task = None
                            if metrics["first_token_ms"] is None:
                                metrics["first_token_ms"] = ms()
                            step_text += ev.text
                            await emit({"type": "assistant_delta", "text": ev.text})
                            for chunk in chunker.feed(ev.text):
                                await speak(chunk)
                        elif ev.kind == "tool_calls":
                            tool_calls = ev.tool_calls
                finally:
                    if gap_task:
                        gap_task.cancel()
                tail = chunker.flush()
                if tail:
                    await speak(tail)

                if not tool_calls:
                    content = with_opener(step_text.strip() or None)
                    if content:
                        self.history.append({"role": "assistant", "content": content})
                    break

                # natural filler so there is never dead air during a slow tool
                quiet_for = time.perf_counter() - last_spoken[0]
                if not step_text.strip() and (metrics["first_speech_ms"] is None or quiet_for > 2.5):
                    slow = [c["name"] for c in tool_calls if c["name"] in SLOW_TOOLS and c["name"] in FILLERS]
                    if slow:
                        filler_by_language = {
                            "en": FILLERS,
                            "de": {
                                "search_vehicles": ["Ich prüfe, was verfügbar ist.", "Einen Moment, ich sehe in den Fuhrpark."],
                                "get_trip_context": ["Ich prüfe Strecke und Wetter."],
                                "get_recommendations": ["Ich sehe, was die Fahrt einfacher macht."],
                                "select_vehicle": ["Ich halte Ihnen dieses Fahrzeug vor."],
                                "configure_booking": ["Ich stelle die letzten Details zusammen."],
                            },
                            "fr": {
                                "search_vehicles": ["Je vérifie les véhicules disponibles.", "Un instant, je consulte la flotte."],
                                "get_trip_context": ["Je vérifie l'itinéraire et la météo."],
                                "get_recommendations": ["Je cherche ce qui facilitera votre trajet."],
                                "select_vehicle": ["Je prépare ce véhicule pour vous."],
                                "configure_booking": ["Je rassemble les derniers détails."],
                            },
                        }
                        await speak(random.choice(filler_by_language[self.conversation_language][slow[0]]), kind="filler")

                assistant_msg = {
                    "role": "assistant", "content": with_opener(step_text or None),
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
                if opener_said["text"] in step_spoken:
                    opener_said["recorded"] = True
                self.history.append({"role": "assistant", "content": with_opener(" ".join(step_spoken))
                                     + " [interrupted by user]"})
            raise
        except LLMError as e:
            log.error("LLM error: %s", e)
            await emit({"type": "error", "message": str(e)})
            await speak(LOCALIZED_FALLBACK[self.conversation_language])
            await emit({"type": "turn_done", "metrics": {**metrics, "total_ms": ms(), "failed": True}})
            await emit({"type": "state", "state": "listening"})
        except Exception as e:  # noqa: BLE001
            log.exception("turn failed")
            await emit({"type": "error", "message": f"{type(e).__name__}: {e}"})
            await speak(LOCALIZED_FALLBACK[self.conversation_language])
            await emit({"type": "turn_done", "metrics": {**metrics, "total_ms": ms(), "failed": True}})
            await emit({"type": "state", "state": "listening"})
        finally:
            for t in (ack_task, opener_task):
                if t:
                    t.cancel()
            self._persist()

    async def _run_tools(self, calls: list[dict], emit, metrics: dict) -> list[dict]:
        results: dict[str, dict] = {}

        async def one(c: dict) -> None:
            try:
                args = json.loads(c["arguments"] or "{}")
            except json.JSONDecodeError:
                args = None
            await emit({"type": "tool_call", "name": c["name"], "args": args})
            t = time.perf_counter()
            result = await self.tools.call(c["name"], args) if isinstance(args, dict) else \
                {"error": "arguments were not valid JSON"}
            metrics["tools"].append({"name": c["name"], "ms": int((time.perf_counter() - t) * 1000)})
            await emit({"type": "tool_result", "name": c["name"], "result": result})
            for ui in self.tools.drain_ui():
                await emit(ui)
            await emit({"type": "draft", "draft": self.trip.draft_view()})
            if c["name"] in ("update_trip", "select_vehicle", "configure_booking"):
                await emit(self.trip_event())
            results[c["id"]] = {"role": "tool", "tool_call_id": c["id"], "name": c["name"],
                                "content": json.dumps(result, ensure_ascii=False, default=str)}

        if self.tools.uses_remote_mcp:
            for c in calls:
                await one(c)
        else:
            # writes first, then independent reads in parallel, then booking steps in order
            phases: dict[int, list[dict]] = {}
            for c in calls:
                phases.setdefault(TOOL_PHASE.get(c["name"], 9), []).append(c)
            for phase in sorted(phases):
                group = phases[phase]
                if len(group) > 1 and all(c["name"] in PARALLEL_SAFE for c in group):
                    await asyncio.gather(*(one(c) for c in group))
                else:
                    for c in group:
                        await one(c)
        return [results[c["id"]] for c in calls]  # tool messages in the order the model asked

    # ------------------------------------------------------------------ persistence
    def to_state(self) -> dict:
        return {"session_id": self.session_id, "trip": self.trip.model_dump(), "history": self.history,
                "client_context": self.client_context, "profile": self.profile,
                "notifications": self.notifications, "sent_triggers": sorted(self.sent_triggers),
                "turn_id": self._turn_id, "rec_actions": self.tools.rec_actions, "model": self.model,
                "conversation_language": self.conversation_language, "stt_locale": self.stt_locale,
                "tts_locale": self.tts_locale}

    def load_state(self, state: dict) -> None:
        loaded = TripState.model_validate(state.get("trip") or {})
        for k in TripState.model_fields:
            setattr(self.trip, k, getattr(loaded, k))
        self.history = state.get("history") or []
        self.client_context = state.get("client_context") or {}
        self.profile.update(state.get("profile") or {})
        self.conversation_language = normalize_language(
            state.get("conversation_language") or self.profile.get("language") or "en")
        self.stt_locale = state.get("stt_locale") or STT_LOCALES[self.conversation_language]
        self.tts_locale = state.get("tts_locale") or TTS_LOCALES[self.conversation_language]
        self.notifications = state.get("notifications") or []
        self.sent_triggers = set(state.get("sent_triggers") or [])
        self._turn_id = int(state.get("turn_id") or 0)
        self.tools.rec_actions = state.get("rec_actions") or {}
        self.model = state.get("model") or self.model
        # rehydrate deterministic caches the tools rely on
        if self.trip.booking_options:
            from .sixt.base import BookingOptions
            self.tools.options = BookingOptions.model_validate(self.trip.booking_options)
        if self.trip.summary:
            from .sixt.base import Summary
            self.tools.summary = Summary.model_validate(self.trip.summary)
