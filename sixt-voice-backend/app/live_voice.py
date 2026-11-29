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
import time
import uuid
from typing import Any

import httpx

log = logging.getLogger("live")

API_BASE = "https://api.openai.com/v1"
TOOL_NAME = "ask_sixt"
LANG_NAMES = {"en": "English", "de": "German", "fr": "French"}


# Warm, human delivery. Spoken by the Live model; the WORDS always come from the SIXT orchestrator.
DEFAULT_VOICE_DIRECTION = (
    "Speak like a warm, confident, naturally expressive personal concierge. Relaxed conversational pacing, subtle "
    "emotional variation, natural pauses, clear pronunciation, gentle enthusiasm when appropriate and reassurance when "
    "needed. Avoid exaggerated acting, robotic cadence and repetitive customer-service delivery."
)

SUPPORTED_VOICES = ("marin", "cedar")  # documented OpenAI Realtime voices recommended for quality; others are passed through


def live_settings() -> dict:
    return {
        "api_key": os.getenv("OPENAI_API_KEY", "").strip(),
        "model": os.getenv("OPENAI_LIVE_MODEL", "gpt-live-1.1").strip(),
        # Chosen when the session is created; a Live voice cannot change halfway through a session.
        "voice": (os.getenv("OPENAI_LIVE_VOICE", "marin") or "marin").strip(),
        "voice_direction": (os.getenv("OPENAI_LIVE_VOICE_DIRECTION") or DEFAULT_VOICE_DIRECTION).strip(),
        # the Responses model GPT-Live uses to decide *when/how* to call ask_sixt (our own logic runs in SIXT)
        "delegate_model": os.getenv("OPENAI_LIVE_DELEGATE_MODEL", "gpt-5.6-luna").strip(),
        "base": os.getenv("OPENAI_BASE_URL", API_BASE).strip().rstrip("/"),
    }


# Live is a paid service. When it is rejected (no credits, bad key) every attempt would fail and the page would fall
# back to the browser voice after a delay. Remember the failure for a while so /v1/voice/config tells the page to
# use the fallback voice straight away, and retry later (credits get topped up).
_UNAVAILABLE: dict = {"until": 0.0, "reason": ""}
_NO_CREDIT = ("credit", "quota", "billing", "insufficient")


def mark_live_unavailable(reason: str) -> None:
    low = (reason or "").lower()
    ttl = 600 if any(k in low for k in _NO_CREDIT) else 60
    _UNAVAILABLE.update(until=time.time() + ttl, reason=("OpenAI account has no credits" if ttl == 600 else (reason or "")[:120]))


def voice_engine() -> tuple[str, str]:
    """(engine, reason). Falls back to the browser engine whenever Live cannot work."""
    wanted = (os.getenv("VOICE_ENGINE", "browser") or "browser").strip().lower()
    if wanted != "live":
        return "browser", "VOICE_ENGINE is not 'live'"
    if not live_settings()["api_key"]:
        return "browser", "OPENAI_API_KEY is not set"
    if _UNAVAILABLE["until"] > time.time():
        return "browser", f"OpenAI Live is unavailable: {_UNAVAILABLE['reason']}"
    return "live", ""


NOTHING_TO_ADD = "(nothing to add)"
LOCALIZED_MISSED = {
    "en": "Sorry, I missed that. Could you say it again?",
    "de": "Entschuldigung, das habe ich nicht verstanden. Könnten Sie es bitte wiederholen?",
    "fr": "Désolé, je n'ai pas compris. Pourriez-vous répéter ?",
}
LOCALIZED_SNAG = {
    "en": "Sorry, I hit a snag on my side. Could you say that once more?",
    "de": "Entschuldigung, bei mir ist etwas schiefgelaufen. Könnten Sie das bitte noch einmal sagen?",
    "fr": "Désolé, j'ai eu un souci de mon côté. Pourriez-vous répéter ?",
}


def live_instructions(language: str) -> str:
    """The voice's whole job. ONE personality exists (the SIXT orchestrator); the voice only listens, hands every
    customer turn to it, and speaks what comes back. Nothing here may compete with the orchestrator's answer."""
    lang = LANG_NAMES.get(language, "English")
    s = live_settings()
    return (
        f"You are the VOICE of Hey SIXT, a personal mobility concierge. You do not think about trips, cars, prices, "
        f"weather, availability or bookings yourself: the SIXT assistant behind you does, and it is the only author of "
        f"what is said. Speak {lang} unless the customer clearly switches language; then follow them and keep it.\n"
        f"LISTEN, THEN DELEGATE. For EVERY customer turn call {TOOL_NAME} with their words: greetings, thanks, feelings and "
        "small talk included, because the personality and the memory live there. Never answer from your own knowledge. "
        f"Say nothing at all before calling {TOOL_NAME}: no 'let me check', no 'one moment', no acknowledgment, no filler.\n"
        f"SPEAK THE RESULT. What {TOOL_NAME} returns is the complete answer. Say it in a natural voice, in the language it is "
        "written in, exactly once. Do not preface it, paraphrase it into a second answer, add a question or a remark of your own, "
        "or repeat its last sentence. Keep every fact, number, name and price exactly as written. "
        f"If it says {NOTHING_TO_ADD}, stay silent.\n"
        "BARGE-IN. If the customer starts talking, stop at once and listen; do not resume the old answer.\n"
        "NEVER confirm, pay or cancel a booking yourself; the customer confirms in the app.\n"
        f"DELIVERY. {s['voice_direction']}"
    )


def delegate_instructions() -> str:
    return (
        f"Call {TOOL_NAME} exactly once for each customer turn. Pass the customer's words verbatim, in the language they "
        "spoke: never summarise, translate, shorten or answer them yourself, and make no other tool call. Do not write "
        "any text of your own; the result of the tool is the entire answer."
    )


def _delegation(s: dict, *, optional: bool = True) -> dict:
    responses = {
        "model": s["delegate_model"],
        "instructions": delegate_instructions(),
        "tools": [{
            "type": "function",
            "name": TOOL_NAME,
            "description": "Ask the SIXT assistant. Pass what the customer said, verbatim, keeping all details.",
            "parameters": {
                "type": "object",
                "properties": {"utterance": {"type": "string", "description": "The customer's exact words."}},
                "required": ["utterance"],
                "additionalProperties": False,
            },
            "strict": True,
        }],
        # Every customer turn is delegated, so a tool call is always the right move here. The orchestrator, not this
        # model, decides whether a booking tool is actually needed (see app/prompt.py section 6).
        "tool_choice": "required",
    }
    if optional:
        responses["parallel_tool_calls"] = False  # documented: one ask_sixt call per customer turn
    return {"type": "responses", "responses": responses}


def session_body(sdp: str, language: str, *, optional: bool = True) -> dict:
    s = live_settings()
    return {
        "session": {
            "model": s["model"],
            "instructions": live_instructions(language),
            "audio": {"output": {"voice": s["voice"]}},
            "delegation": _delegation(s, optional=optional),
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
        self._busy: dict[str, bool] = {}  # session_id -> a delegated turn is running

    async def create(self, session, sdp: str, language: str) -> dict:
        s = live_settings()
        headers = {"Authorization": f"Bearer {s['api_key']}", "Content-Type": "application/json",
                   "OpenAI-Safety-Identifier": session.session_id[:64]}
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post(f"{s['base']}/live/sessions", headers=headers, json=session_body(sdp, language))
            if r.status_code == 400 and "parallel_tool_calls" in r.text:
                # an optional hardening field this API version does not know: retry once without it
                log.warning("live session rejected parallel_tool_calls; retrying without it")
                r = await client.post(f"{s['base']}/live/sessions", headers=headers,
                                      json=session_body(sdp, language, optional=False))
        if r.status_code >= 400:
            log.warning("live session rejected: %s %s", r.status_code, r.text[:400])
            mark_live_unavailable(r.text[:300])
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
        lang = getattr(session, "conversation_language", "en") or "en"
        if self._busy.get(session.session_id):
            # A second ask_sixt call for the same customer turn would produce a second, competing answer.
            log.info("live: ignoring a concurrent ask_sixt call (%s)", call["call_id"])
            text = NOTHING_TO_ADD
        else:
            self._busy[session.session_id] = True
            try:
                text = (await run_sixt_turn(session, call["utterance"]) if call["utterance"]
                        else LOCALIZED_MISSED.get(lang, LOCALIZED_MISSED["en"]))
            except Exception:  # noqa: BLE001
                log.exception("delegated SIXT turn failed")
                text = LOCALIZED_SNAG.get(lang, LOCALIZED_SNAG["en"])
            finally:
                self._busy.pop(session.session_id, None)
        out = json.dumps({"text": text}, ensure_ascii=False)
        await ws.send(json.dumps({"type": "response.item.create", "event_id": uuid.uuid4().hex,
                                  "item": {"type": "function_call_output", "call_id": call["call_id"], "output": out}}))
        await ws.send(json.dumps({"type": "response.create", "event_id": uuid.uuid4().hex}))

    async def close(self) -> None:
        for t in list(self._tasks):
            t.cancel()


__all__: list[Any] = ["LiveBridge", "voice_engine", "mark_live_unavailable", "session_body", "extract_tool_call",
                      "run_sixt_turn", "live_instructions", "delegate_instructions"]
