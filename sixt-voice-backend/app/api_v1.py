"""REST + Server-Sent-Events API (v1) for the iOS app, Siri/App Intents and tools.

Same events as the WebSocket (see orchestrator.py). Docs: docs/API.md.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .journey import TRIGGERS

router = APIRouter(prefix="/v1", tags=["v1"])
TERMINAL = {"turn_done", "interrupted"}


class CreateSession(BaseModel):
    initial_text: Optional[str] = Field(None, description="Transcribed request, e.g. from the Siri App Intent")
    client_context: dict[str, Any] = Field(default_factory=dict)
    profile: Optional[dict[str, Any]] = None
    session_id: Optional[str] = Field(None, description="Resume this session if it exists")
    model: Optional[str] = Field(None, description="LLM model for this session, e.g. claude-haiku-5.5 or gpt-5-mini@minimal")
    conversation_language: Optional[str] = Field(None, description="Explicit assistant language: en, de or fr")
    stt_locale: Optional[str] = None
    tts_locale: Optional[str] = None


class Message(BaseModel):
    text: str


class Partial(BaseModel):
    text: str


class Confirm(BaseModel):
    agreed_total: Optional[str] = Field(None, description="Exact total shown to the user, e.g. '131.69 EUR'")
    consent_ids: Optional[list[str]] = None
    sms_opt_in: Optional[bool] = None


class ClientContext(BaseModel):
    client_context: dict[str, Any]
    conversation_language: Optional[str] = None
    stt_locale: Optional[str] = None
    tts_locale: Optional[str] = None


def _mgr(request: Request):
    return request.app.state.sessions


async def _session(request: Request, sid: str):
    s = await _mgr(request).get(sid)
    if s is None:
        raise HTTPException(404, f"unknown session {sid}")
    return s


def _view(s) -> dict:
    return {"session_id": s.session_id, "stage": s.trip.stage, "status": s.trip.status,
            "trip": s.trip_event()["trip"], "draft": s.trip.draft_view(), "summary": s.trip.summary,
            "notifications": s.notifications[-10:], "last_eid": s.last_eid,
            "model": s.model or s.cfg.llm_model,
            "conversation_language": s.conversation_language,
            "stt_locale": s.stt_locale, "tts_locale": s.tts_locale}


def _sse(ev: dict) -> str:
    return f"id: {ev.get('eid', '')}\nevent: {ev.get('type', 'message')}\ndata: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n"


async def _stream_turn(s, start):
    """Subscribe, start the turn, stream its events until it finishes."""
    q: asyncio.Queue = asyncio.Queue()

    async def sink(ev: dict) -> None:
        await q.put(ev)

    s.subscribe(sink)
    try:
        turn_id = await start()
        while True:
            try:
                ev = await asyncio.wait_for(q.get(), timeout=120)
            except asyncio.TimeoutError:
                yield _sse({"type": "error", "message": "timeout"})
                break
            yield _sse(ev)
            if ev.get("type") in TERMINAL and ev.get("turn_id") == turn_id:
                break
    finally:
        s.unsubscribe(sink)


@router.post("/sessions")
async def create_session(body: CreateSession, request: Request):
    """Start (or resume) a journey. With initial_text the first turn starts immediately;
    attach over WebSocket with hello{session_id, replay_from_eid: 0} to receive its events,
    or use POST /sessions/{id}/messages for SSE instead of initial_text."""
    s = await _mgr(request).get_or_create(body.session_id, body.profile)
    s.client_context.update(body.client_context or {})
    s.update_language(body.conversation_language, body.stt_locale, body.tts_locale)
    if body.model:
        s.model = body.model
    turn_id = None
    if body.initial_text:
        turn_id = await s.start_turn(body.initial_text)
    return {**_view(s), "turn_id": turn_id, "websocket": "/ws", "stream": f"/v1/sessions/{s.session_id}/messages"}


@router.get("/sessions/{sid}")
async def get_session(sid: str, request: Request):
    return _view(await _session(request, sid))


@router.get("/sessions/{sid}/events")
async def replay_events(sid: str, request: Request, after: int = 0):
    s = await _session(request, sid)
    return {"events": s.replay(after), "last_eid": s.last_eid}


@router.post("/sessions/{sid}/messages")
async def post_message(sid: str, body: Message, request: Request):
    """Send a final transcript; the response is an SSE stream of this turn's events."""
    s = await _session(request, sid)
    return StreamingResponse(_stream_turn(s, lambda: s.start_turn(body.text)), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/sessions/{sid}/partial")
async def post_partial(sid: str, body: Partial, request: Request):
    s = await _session(request, sid)
    return {"prefetching": s.on_partial(body.text)}


@router.post("/sessions/{sid}/interrupt")
async def interrupt(sid: str, request: Request):
    s = await _session(request, sid)
    await s.interrupt()
    return {"ok": True}


@router.post("/sessions/{sid}/context")
async def update_context(sid: str, body: ClientContext, request: Request):
    """Device context: locale, city, location, calendar_events (EventKit), flight_number..."""
    s = await _session(request, sid)
    s.client_context.update(body.client_context)
    s.update_language(body.conversation_language, body.stt_locale, body.tts_locale)
    s._persist()
    return {"ok": True}


@router.post("/sessions/{sid}/actions/confirm")
async def confirm(sid: str, body: Confirm, request: Request):
    """The ONLY way a booking gets confirmed: an explicit user action carrying the exact total."""
    s = await _session(request, sid)
    res = await s.confirm(body.agreed_total, body.consent_ids, body.sms_opt_in)
    if "error" in res:
        raise HTTPException(409, res["error"])
    return {**res, "trip": s.trip_event()["trip"]}


@router.post("/sessions/{sid}/recommendations/{rid}/{decision}")
async def decide_recommendation(sid: str, rid: str, decision: str, request: Request):
    if decision not in ("accept", "decline"):
        raise HTTPException(400, "decision must be accept or decline")
    s = await _session(request, sid)
    await s.set_recommendation(rid, decision == "accept")
    return {"accepted": s.trip.accepted_recommendations, "declined": s.trip.rejected_recommendations}


@router.get("/sessions/{sid}/journey")
async def journey(sid: str, request: Request):
    s = await _session(request, sid)
    ctx = s.tools.last_context
    if ctx is None:
        try:
            ctx = await s.tools._context_now()
        except Exception:  # noqa: BLE001
            ctx = None
    return s.tools.journey.info(s.trip, ctx, s.tools.station.model_dump() if s.tools.station else None)


@router.get("/sessions/{sid}/notifications")
async def notifications(sid: str, request: Request):
    return {"notifications": (await _session(request, sid)).notifications}


@router.get("/sessions/{sid}/audit")
async def audit(sid: str, request: Request):
    await _session(request, sid)
    return {"audit": request.app.state.store.audit_log(sid)}


@router.post("/sessions/{sid}/reset")
async def reset(sid: str, request: Request):
    s = await _session(request, sid)
    await s.reset()
    return _view(s)


@router.post("/demo/{sid}/advance")
async def advance(sid: str, request: Request, to: str):
    """Demo: jump the journey clock (day_before | flight_delayed | arrived | on_trip | return_eve | returned)."""
    if to not in TRIGGERS:
        raise HTTPException(400, f"to must be one of {list(TRIGGERS)}")
    s = await _session(request, sid)
    n = await s.notify(to)
    return {"notification": n, "stage": s.trip.stage}
