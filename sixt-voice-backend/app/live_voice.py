"""GPT-Live voice layer (OpenAI Live sessions) in front of the SIXT orchestrator.

GPT-Live handles the *conversation* (listening, speaking, interruption, turn-taking). All business logic stays in
the SIXT orchestrator, exposed to GPT-Live as one delegated function tool, ``ask_sixt``:

    browser mic --WebRTC--> OpenAI GPT-Live --(delegation: ask_sixt(utterance))--> this server (sideband WS)
                                                  |--> VoiceSession.start_turn(utterance)  (SIXT MCP, trip state, ...)
                                                  '<-- function_call_output = what the assistant should say

The browser never sees an OpenAI credential: it posts its SDP offer to /live/session, we create the session with
the project API key and return the SDP answer (the documented GPT-Live WebRTC pattern).

Enable with VOICE_ENGINE=live and OPENAI_API_KEY. Without them the app uses browser-native speech.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from typing import Any

import httpx

log = logging.getLogger("live")

API_BASE = "https://api.openai.com/v1"
TOOL_NAME = "ask_sixt"
LANG_NAMES = {"en": "English", "de": "German", "fr": "French"}


def live_settings() -> dict:
    return {
        "api_key": os.getenv("OPENAI_API_KEY", "").strip(),
        "model": os.getenv("OPENAI_LIVE_MODEL", "gpt-live-1.1").strip(),
        "voice": os.getenv("OPENAI_LIVE_VOICE", "marin").strip(),
        # the Responses model GPT-Live uses to decide *when/how* to call ask_sixt (our own logic runs in SIXT)
        "delegate_model": os.getenv("OPENAI_LIVE_DELEGATE_MODEL", "gpt-5.6-luna").strip(),
        "base": os.getenv("OPENAI_BASE_URL", API_BASE).strip().rstrip("/"),
    }


def voice_engine() -> tuple[str, str]:
    """(engine, reason). Falls back to the browser engine whenever Live cannot work."""
    wanted = (os.getenv("VOICE_ENGINE", "browser") or "browser").strip().lower()
    if wanted != "live":
        return "browser", "VOICE_ENGINE is not 'live'"
    if not live_settings()["api_key"]:
        return "browser", "OPENAI_API_KEY is not set"
    return "live", ""


NOTHING_TO_ADD = "(nothing to add)"


def live_instructions(language: str) -> str:
    lang = LANG_NAMES.get(language, "English")
    return (
        "You are the voice of a personal SIXT mobility concierge: someone warm, quick and very good at their job, "
        "like a friend who happens to know everything about cars, roads and travel. You sound like a real person on the "
        f"phone: relaxed, natural pace, contractions, a smile in your voice, never scripted. Speak {lang} unless the "
        "customer clearly switches language; then follow them and keep it.\n"
        "You do NOT know trips, cars, prices, availability, weather or bookings yourself, and you never guess. "
        f"For anything the customer says about their trip, a car, extras, insurance, a price, a booking, a change, "
        f"a flight, the route, documents or the pickup, call {TOOL_NAME} with the customer's words (keep every detail: "
        "places, dates, numbers, names). Never invent facts.\n"
        f"Say nothing at all before calling {TOOL_NAME}: no 'let me check', no 'one moment', no acknowledgment. "
        f"When {TOOL_NAME} returns text, treat it as your complete answer and deliver its meaning faithfully in a natural voice, "
        "in the language it is written in. Preserve any useful conversational reaction and follow-up question already present. "
        "Do not preface it, paraphrase it into a second answer, expand it with another question, or repeat its final sentence. "
        "Keep every fact, number and price exactly as written. Add no facts, no introduction ('the system says'), no "
        f"stock phrases such as 'Absolutely', 'Perfect', 'Great' or 'Of course'. If it "
        f"says {NOTHING_TO_ADD}, stay silent.\n"
        "Only for a plain greeting or thanks you may answer yourself, in one short, fresh sentence (never a scripted "
        "'How can I help you today?'). If the customer interrupts, stop at once and listen. Never confirm, pay or "
        "cancel a booking yourself; the customer confirms in the app."
    )


def session_body(sdp: str, language: str) -> dict:
    s = live_settings()
    return {
        "session": {
            "model": s["model"],
            "instructions": live_instructions(language),
            "audio": {"output": {"voice": s["voice"]}},
            "delegation": {
                "type": "responses",
                "responses": {
                    "model": s["delegate_model"],
                    "instructions": (
                        f"Always call {TOOL_NAME} with the customer's request, preserving all details and the language used. "
                        "Do not answer from your own knowledge. Return the delegated response without adding a second answer."
                    ),
                    "tools": [{
                        "type": "function",
                        "name": TOOL_NAME,
                        "description": "Ask the SIXT booking assistant. Pass what the customer said, keeping all details.",
                        "parameters": {
                            "type": "object",
                            "properties": {"utterance": {"type": "string", "description": "The customer's words."}},
                            "required": ["utterance"],
                            "additionalProperties": False,
                        },
                        "strict": True,
                    }],
                    "tool_choice": "required",
                },
            },
        },
        "transport": {"type": "webrtc", "sdp": sdp},
    }


def extract_tool_call(msg: dict) -> dict | None:
    """Find an ask_sixt function call inside a sideband event (the docs wrap Responses events in a
    ``response.event`` envelope whose ``event`` is a normal Responses event). Tolerant by design."""
    ev = msg.get("event") if msg.get("type") == "response.event" else msg
    if not isinstance(ev, dict) or ev.get("type") != "response.output_item.done":
        return None
    item = ev.get("item") or {}
    if item.get("type") != "function_call" or item.get("name") != TOOL_NAME or not item.get("call_id"):
        return None
    try:
        args = json.loads(item.get("arguments") or "{}")
    except (TypeError, ValueError):
        args = {}
    return {"call_id": item["call_id"], "utterance": str(args.get("utterance") or "").strip()}


async def run_sixt_turn(session, utterance: str) -> str:
    """Run one orchestrator turn for a delegated utterance; return what should be spoken."""
    said: list[str] = []

    async def collect(ev: dict) -> None:
        if ev.get("type") == "speech" and ev.get("kind") != "filler" and ev.get("text"):
            said.append(ev["text"])

    session.subscribe(collect)
    try:
        await session.start_turn(utterance)
        await session.wait_idle()
    finally:
        session.unsubscribe(collect)
    return " ".join(said).strip() or NOTHING_TO_ADD


class LiveBridge:
    def __init__(self) -> None:
        self._tasks: set[asyncio.Task] = set()

    async def create(self, session, sdp: str, language: str) -> dict:
        s = live_settings()
        headers = {"Authorization": f"Bearer {s['api_key']}", "Content-Type": "application/json",
                   "OpenAI-Safety-Identifier": session.session_id[:64]}
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post(f"{s['base']}/live/sessions", headers=headers, json=session_body(sdp, language))
        if r.status_code >= 400:
            log.warning("live session rejected: %s %s", r.status_code, r.text[:400])
            raise RuntimeError(f"OpenAI rejected the Live session ({r.status_code}): {r.text[:300]}")
        data = r.json()
        live_id = (data.get("session") or {}).get("id")
        answer = (data.get("transport") or {}).get("sdp")
        if not live_id or not answer:
            raise RuntimeError("OpenAI returned no session id / SDP answer")
        task = asyncio.create_task(self._sideband(session, live_id, s))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return {"sdp": answer, "live_session_id": live_id}

    async def _sideband(self, session, live_id: str, s: dict) -> None:
        """Server-side control connection: runs delegated ask_sixt calls and returns their results."""
        import websockets

        url = s["base"].replace("https://", "wss://").replace("http://", "ws://") + f"/live/sessions/{live_id}/attach"
        seen_events: set[str] = set()
        handled_calls: set[str] = set()
        try:
            async with websockets.connect(url, additional_headers={"Authorization": f"Bearer {s['api_key']}"},
                                          max_size=None, open_timeout=10) as ws:
                async for raw in ws:
                    try:
                        msg = json.loads(raw)
                    except (TypeError, ValueError):
                        continue
                    eid = msg.get("event_id")
                    if eid:  # attach replays the previous 3 seconds: deduplicate
                        if eid in seen_events:
                            continue
                        seen_events.add(eid)
                    if msg.get("type") == "error":
                        log.warning("live error: %s", json.dumps(msg.get("error") or msg)[:400])
                    elif msg.get("type") == "session.closed":
                        return
                    call = extract_tool_call(msg)
                    if call and call["call_id"] not in handled_calls:
                        handled_calls.add(call["call_id"])
                        asyncio.create_task(self._answer(ws, session, call))
        except Exception as exc:  # noqa: BLE001  a dropped sideband must never take the server down
            log.warning("live sideband ended: %s", exc)

    async def _answer(self, ws, session, call: dict) -> None:
        try:
            text = await run_sixt_turn(session, call["utterance"]) if call["utterance"] else "Sorry, I missed that. Could you say it again?"
        except Exception as exc:  # noqa: BLE001
            log.exception("delegated SIXT turn failed")
            text = "Sorry, I hit a snag on my side. Could you say that once more?"
            del exc
        out = json.dumps({"text": text}, ensure_ascii=False)
        await ws.send(json.dumps({"type": "response.item.create", "event_id": uuid.uuid4().hex,
                                  "item": {"type": "function_call_output", "call_id": call["call_id"], "output": out}}))
        await ws.send(json.dumps({"type": "response.create", "event_id": uuid.uuid4().hex}))

    async def close(self) -> None:
        for t in list(self._tasks):
            t.cancel()


__all__: list[Any] = ["LiveBridge", "voice_engine", "session_body", "extract_tool_call", "run_sixt_turn", "live_instructions"]
