"""REST + Server-Sent-Events API (v1) for the iOS app, Siri/App Intents and tools.

Same events as the WebSocket (see orchestrator.py). Docs: docs/API.md.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .journey import TRIGGERS
from .tts import build_router as tts_router

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1", tags=["v1"])
router.include_router(tts_router())  # POST /v1/tts, GET /v1/voice/config
TERMINAL = {"turn_done", "interrupted"}
STREAM_EVENT_TIMEOUT_S = 120.0
QUEUE_MAX_SIZE = 256
MAX_MESSAGE_CHARS = 4000
MAX_PARTIAL_CHARS = 1000


class CreateSession(BaseModel):
    initial_text: Optional[str] = Field(
        None,
        min_length=1,
        max_length=MAX_MESSAGE_CHARS,
        description="Transcribed request, e.g. from the Siri App Intent",
    )
    client_context: dict[str, Any] = Field(default_factory=dict)
    profile: Optional[dict[str, Any]] = None
    session_id: Optional[str] = Field(None, min_length=1, max_length=128, description="Resume this session if it exists")
    model: Optional[str] = Field(
        None,
        min_length=1,
        max_length=128,
        description="LLM model for this session, e.g. claude-haiku-5.5 or gpt-5-mini@minimal",
    )
    conversation_language: Optional[str] = Field(
        None,
        pattern="^(en|de|fr)$",
        description="Explicit assistant language: en, de or fr",
    )
    stt_locale: Optional[str] = Field(None, max_length=32)
    tts_locale: Optional[str] = Field(None, max_length=32)


class Message(BaseModel):
    text: str = Field(..., min_length=1, max_length=MAX_MESSAGE_CHARS)


class Partial(BaseModel):
    text: str = Field(..., min_length=1, max_length=MAX_PARTIAL_CHARS)


class Confirm(BaseModel):
    agreed_total: Optional[str] = Field(None, max_length=64, description="Exact total shown to the user, e.g. '131.69 EUR'")
    consent_ids: Optional[list[str]] = None
    sms_opt_in: Optional[bool] = None


class ClientContext(BaseModel):
    client_context: dict[str, Any] = Field(default_factory=dict)
    conversation_language: Optional[str] = Field(None, pattern="^(en|de|fr)$")
    stt_locale: Optional[str] = Field(None, max_length=32)
    tts_locale: Optional[str] = Field(None, max_length=32)


def _mgr(request: Request) -> Any:
    return request.app.state.sessions


async def _session(request: Request, sid: str) -> Any:
    s = await _mgr(request).get(sid)
    if s is None:
        raise HTTPException(status_code=404, detail=f"unknown session {sid}")
    return s


def _view(s: Any) -> dict[str, Any]:
    return {
        "session_id": s.session_id,
        "stage": s.trip.stage,
        "status": s.trip.status,
        "trip": s.trip_event()["trip"],
        "draft": s.trip.draft_view(),
        "summary": s.trip.summary,
        "notifications": s.notifications[-10:],
        "last_eid": s.last_eid,
        "model": s.model or s.cfg.llm_model,
        "conversation_language": s.conversation_language,
        "stt_locale": s.stt_locale,
        "tts_locale": s.tts_locale,
    }


def _sse(ev: dict[str, Any]) -> str:
    lines: list[str] = []
    if ev.get("eid") is not None:
        lines.append(f"id: {ev['eid']}")
    lines.append(f"event: {ev.get('type', 'message')}")
    lines.append(f"data: {json.dumps(ev, ensure_ascii=False, default=str)}")
    return "\n".join(lines) + "\n\n"


async def _stream_turn(
    request: Request,
    s: Any,
    start: Callable[[], Awaitable[str]],
):
    """Subscribe, start the turn, and stream its events until completion or disconnect."""
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=QUEUE_MAX_SIZE)

    async def sink(ev: dict[str, Any]) -> None:
        if q.full():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        await q.put(ev)

    s.subscribe(sink)
    turn_id: Optional[str] = None
    try:
        try:
            turn_id = await start()
        except Exception as exc:  # noqa: BLE001
            logger.exception("Failed to start turn for session %s", s.session_id)
            yield _sse({"type": "error", "message": str(exc) or "failed to start turn"})
            return

        while True:
            if await request.is_disconnected():
                logger.info("Client disconnected during stream for session %s", s.session_id)
                break
            try:
                ev = await asyncio.wait_for(q.get(), timeout=STREAM_EVENT_TIMEOUT_S)
            except TimeoutError:
                yield _sse({"type": "error", "message": "timeout"})
                break

            yield _sse(ev)
            if ev.get("type") in TERMINAL and ev.get("turn_id") == turn_id:
                break
    finally:
        s.unsubscribe(sink)


@router.post("/sessions")
async def create_session(body: CreateSession, request: Request) -> dict[str, Any]:
    """Start (or resume) a journey. With initial_text the first turn starts immediately;
    attach over WebSocket with hello{session_id, replay_from_eid: 0} to receive its events,
    or use POST /sessions/{id}/messages for SSE instead of initial_text."""
    s = await _mgr(request).get_or_create(body.session_id, body.profile)

    if body.client_context:
        s.client_context.update(body.client_context)
    if any(v is not None for v in (body.conversation_language, body.stt_locale, body.tts_locale)):
        s.update_language(body.conversation_language, body.stt_locale, body.tts_locale)
    if body.model is not None:
        s.model = body.model

    turn_id: Optional[str] = None
    if body.initial_text is not None:
        turn_id = await s.start_turn(body.initial_text)

    return {
        **_view(s),
        "turn_id": turn_id,
        "websocket": "/ws",
        "stream": f"/v1/sessions/{s.session_id}/messages",
    }


@router.get("/sessions/{sid}")
async def get_session(sid: str, request: Request) -> dict[str, Any]:
    s = await _session(request, sid)
    return _view(s)


@router.get("/sessions/{sid}/events")
async def replay_events(sid: str, request: Request, after: int = 0) -> dict[str, Any]:
    s = await _session(request, sid)
    return {"events": s.replay(after), "last_eid": s.last_eid}


@router.post("/sessions/{sid}/messages")
async def post_message(sid: str, body: Message, request: Request) -> StreamingResponse:
    """Send a final transcript; the response is an SSE stream of this turn's events."""
    s = await _session(request, sid)
    return StreamingResponse(
        _stream_turn(request, s, lambda: s.start_turn(body.text)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/sessions/{sid}/partial")
async def post_partial(sid: str, body: Partial, request: Request) -> dict[str, Any]:
    s = await _session(request, sid)
    return {"prefetching": s.on_partial(body.text)}


@router.post("/sessions/{sid}/interrupt")
async def interrupt(sid: str, request: Request) -> dict[str, Any]:
    s = await _session(request, sid)
    await s.interrupt()
    return {"ok": True}


@router.post("/sessions/{sid}/context")
async def update_context(sid: str, body: ClientContext, request: Request) -> dict[str, Any]:
    """Device context: locale, city, location, calendar_events (EventKit), flight_number..."""
    s = await _session(request, sid)
    if body.client_context:
        s.client_context.update(body.client_context)
    s.update_language(body.conversation_language, body.stt_locale, body.tts_locale)
    persist = getattr(s, "persist", None) or getattr(s, "_persist", None)
    if callable(persist):
        persist()
    return {"ok": True}


@router.post("/sessions/{sid}/actions/confirm")
async def confirm(sid: str, body: Confirm, request: Request) -> dict[str, Any]:
    """The ONLY way a booking gets confirmed: an explicit user action carrying the exact total."""
    s = await _session(request, sid)
    res = await s.confirm(body.agreed_total, body.consent_ids, body.sms_opt_in)
    if "error" in res:
        raise HTTPException(status_code=409, detail=res["error"])
    return {**res, "trip": s.trip_event()["trip"]}


@router.post("/sessions/{sid}/recommendations/{rid}/{decision}")
async def decide_recommendation(sid: str, rid: str, decision: str, request: Request) -> dict[str, Any]:
    if decision not in ("accept", "decline"):
        raise HTTPException(status_code=400, detail="decision must be accept or decline")
    s = await _session(request, sid)
    await s.set_recommendation(rid, decision == "accept")
    return {
        "accepted": s.trip.accepted_recommendations,
        "declined": s.trip.rejected_recommendations,
    }


@router.get("/sessions/{sid}/journey")
async def journey(sid: str, request: Request) -> dict[str, Any]:
    s = await _session(request, sid)
    ctx = s.tools.last_context
    if ctx is None:
        get_ctx = getattr(s.tools, "get_context", None) or getattr(s.tools, "_context_now", None)
        if callable(get_ctx):
            try:
                ctx = await get_ctx()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Failed to resolve current context for session %s: %s", sid, exc)
                ctx = None
    return s.tools.journey.info(s.trip, ctx, s.tools.station.model_dump() if s.tools.station else None)


@router.get("/sessions/{sid}/notifications")
async def notifications(sid: str, request: Request) -> dict[str, Any]:
    s = await _session(request, sid)
    return {"notifications": s.notifications}


@router.get("/sessions/{sid}/audit")
async def audit(sid: str, request: Request) -> dict[str, Any]:
    await _session(request, sid)
    return {"audit": request.app.state.store.audit_log(sid)}


@router.post("/sessions/{sid}/reset")
async def reset(sid: str, request: Request) -> dict[str, Any]:
    s = await _session(request, sid)
    await s.reset()
    return _view(s)


@router.post("/demo/{sid}/advance")
async def advance(sid: str, request: Request, to: str) -> dict[str, Any]:
    """Demo: jump the journey clock (day_before | flight_delayed | arrived | on_trip | return_eve | returned)."""
    if to not in TRIGGERS:
        raise HTTPException(status_code=400, detail=f"to must be one of {list(TRIGGERS)}")
    s = await _session(request, sid)
    n = await s.notify(to)
    return {"notification": n, "stage": s.trip.stage}