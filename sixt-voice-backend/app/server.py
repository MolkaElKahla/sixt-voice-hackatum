"""SIXT Journey OS server. Run:  uvicorn app.server:app --reload --port 8000

  /ws            WebSocket, JSON events (see orchestrator.py). Backward compatible
                 with the original iOS/web clients; hello{session_id} resumes.
  /v1/...        REST + SSE (see api_v1.py, docs/API.md)
  /health        modes and which integrations are real vs simulated
  /              browser demo

Voice is ElevenLabs end to end: /stt proxies mic audio to Scribe, /tts speaks with ElevenLabs; the client sends text.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .api_v1 import router as v1_router
from .config import load_config
from .llm import make_llm
from .sessions import SessionManager
from .store import Store
from .tts_providers import ElevenLabsTTSProvider

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
ELEVENLABS_TTS = ElevenLabsTTSProvider()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
cfg = load_config()


async def _tts_prewarm():
    """Synthesise the fixed fillers/acks once so they play instantly (a few hundred characters of ElevenLabs)."""
    if not ELEVENLABS_TTS.configured:
        logging.getLogger("tts").error("ELEVENLABS_API_KEY is not set: the assistant will have NO voice")
        return
    from .orchestrator import FILLERS, LOCALIZED_ACKS, LOCALIZED_PROGRESS
    phrases = [("en", p) for v in FILLERS.values() for p in v]
    for lang in ("en", "de", "fr"):
        phrases += [(lang, p) for p in LOCALIZED_ACKS[lang] + LOCALIZED_PROGRESS[lang]]
    sem = asyncio.Semaphore(2)

    async def one(lang: str, text: str) -> None:
        async with sem:
            try:
                await _cached_synth(text, lang)
            except Exception as exc:  # noqa: BLE001
                logging.getLogger("tts").warning("prewarm failed for %r: %s", text, exc)

    await asyncio.gather(*(one(l, t) for l, t in dict.fromkeys(phrases)))


@asynccontextmanager
async def lifespan(app: FastAPI):
    llm = make_llm(cfg)
    store = Store(cfg.store_path)
    app.state.store = store
    app.state.sessions = SessionManager(cfg, llm, store)
    ticker = asyncio.create_task(app.state.sessions.run_ticker())
    warm = asyncio.create_task(_tts_prewarm())
    yield
    ticker.cancel()
    warm.cancel()
    await app.state.sessions.close_all()
    if hasattr(llm, "close"):
        await llm.close()


app = FastAPI(title="SIXT Journey OS", version="1.0", lifespan=lifespan)
app.include_router(v1_router)


def integrations() -> dict:
    real_sixt = cfg.mcp_mode == "real"
    live_ctx = cfg.context_mode == "live"
    return {
        "llm": f"{'SIXT gateway ' + cfg.llm_model if cfg.llm_mode == 'openai' else 'scripted mock'}",
        "sixt_inventory_pricing_booking": "real (SIXT stage MCP)" if real_sixt else "mock",
        "confirm_booking": ({"real_with_fallback": "real, simulated fallback", "real": "real",
                             "simulated": "simulated"}[cfg.confirm_mode] if real_sixt else "mock"),
        "weather": ("real (Open-Meteo)" if live_ctx else "offline estimate")
                   + (f" + demo override '{cfg.weather_override}'" if cfg.weather_override else ""),
        "routing_elevation": "real (OSRM + Open-Meteo)" if live_ctx else "offline estimate",
        "road_rules": "curated, cited",
        "traffic_congestion": "simulated",
        "flight_status": "simulated",
        "calendar": "client-provided (iOS EventKit)",
        "pickup_assignment": cfg.pickup_assignment,
        "online_checkin": "simulated",
        "push_notifications": "in-app events only (APNs not implemented)",
        "browser_tts": "ElevenLabs" if ELEVENLABS_TTS.configured else "NOT CONFIGURED (set ELEVENLABS_API_KEY)",
    }


@app.get("/health")
async def health():
    return {"ok": True, "llm_mode": cfg.llm_mode, "mcp_mode": cfg.mcp_mode, "context_mode": cfg.context_mode,
            "agent_toolset": cfg.agent_toolset, "integrations": integrations(),
            "live_sessions": len(app.state.sessions.live) if hasattr(app.state, "sessions") else 0}


TTS_LANGS = ("en", "de", "fr")

_TTS_CACHE: "dict[tuple, bytes]" = {}
_TTS_INFLIGHT: dict[tuple, asyncio.Task] = {}


async def _synth(text: str, language: str) -> bytes:
    """ElevenLabs only (no other voice, ever). One retry on a transient failure."""
    if not ELEVENLABS_TTS.configured:
        raise RuntimeError("ELEVENLABS_API_KEY is not configured")
    ELEVENLABS_TTS.timeout_s = 15.0
    last: Exception | None = None
    for _ in range(2):
        try:
            audio = bytearray()
            async for chunk in ELEVENLABS_TTS.stream(text, language):
                audio.extend(chunk)
            if audio:
                return bytes(audio)
            last = RuntimeError("ElevenLabs returned no audio")
        except Exception as exc:  # noqa: BLE001
            last = exc
            logging.getLogger("tts").warning("ElevenLabs synthesis failed: %s", exc)
    raise RuntimeError(f"ElevenLabs synthesis failed: {last}")


async def _cached_synth(text: str, language: str) -> bytes:
    key = ("elevenlabs", language, text)
    if key in _TTS_CACHE:
        return _TTS_CACHE[key]
    task = _TTS_INFLIGHT.get(key)
    if task is None:
        task = asyncio.create_task(_synth(text, language))
        _TTS_INFLIGHT[key] = task
    try:
        audio = await asyncio.shield(task)
    finally:
        if task.done() and _TTS_INFLIGHT.get(key) is task:
            _TTS_INFLIGHT.pop(key, None)
    if len(_TTS_CACHE) >= 500:
        _TTS_CACHE.pop(next(iter(_TTS_CACHE)))
    _TTS_CACHE[key] = audio
    return audio


class TTSRequest(BaseModel):
    text: str = Field(max_length=600)
    lang: str = Field(default="en", max_length=8)


async def _tts_response(text: str, lang: str):
    from fastapi import HTTPException
    text = text.strip()[:600]
    if not text:
        raise HTTPException(400, "empty text")
    language = lang.lower().split("-", 1)[0]
    if language not in TTS_LANGS:
        language = "en"
    key = ("elevenlabs", language, text)
    hdr = {"Cache-Control": "max-age=3600"}
    if key in _TTS_CACHE:
        return Response(_TTS_CACHE[key], media_type="audio/mpeg", headers=hdr)
    try:
        audio = await _cached_synth(text, language)
    except Exception as exc:
        logging.getLogger("tts").exception("Speech synthesis failed")
        raise HTTPException(502, "tts failed") from exc
    return Response(audio, media_type="audio/mpeg", headers=hdr)


@app.post("/tts")
async def tts_post(request: TTSRequest):
    return await _tts_response(request.text, request.lang)


@app.get("/tts")
async def tts_get(text: str, lang: str = "en"):
    """Compatibility endpoint; clients should POST text to keep it out of request URLs."""
    return await _tts_response(text, lang)


@app.websocket("/stt")
async def stt_ws(ws: WebSocket, lang: str = "en"):
    """Mic audio in (PCM16 16 kHz), ElevenLabs Scribe transcripts out."""
    from .stt_proxy import proxy
    await proxy(ws, lang.lower().split("-", 1)[0])


@app.get("/trip")
async def trip_page():
    return FileResponse(WEB_DIR / "trip.html")


@app.get("/")
async def index():
    return FileResponse(WEB_DIR / "index.html")


app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    mgr: SessionManager = ws.app.state.sessions
    send_lock = asyncio.Lock()
    last_sent_eid = 0

    async def send(ev: dict) -> None:
        nonlocal last_sent_eid
        async with send_lock:
            eid = ev.get("eid")
            if isinstance(eid, int) and eid <= last_sent_eid:
                return
            await ws.send_json(ev)
            if isinstance(eid, int):
                last_sent_eid = eid

    session = None
    try:
        first = await ws.receive_json()
        sid = first.get("session_id") if first.get("type") == "hello" else None
        session = await mgr.get_or_create(sid, first.get("profile"))
        replay_from = first.get("replay_from_eid")
        async with send_lock:
            session.subscribe(send)
            if replay_from is not None:
                # replay only within the same server epoch (eids restart after a restart), and mark replayed
                # events so the client can update its UI without speaking old sentences again
                same_epoch = first.get("epoch") in (None, session.epoch)
                for ev in (session.replay(int(replay_from)) if same_epoch else []):
                    eid = ev.get("eid")
                    if isinstance(eid, int) and eid <= last_sent_eid:
                        continue
                    await ws.send_json({**ev, "replayed": True})
                    if isinstance(eid, int):
                        last_sent_eid = eid
        await session.handle_message(first)
        while True:
            await session.handle_message(await ws.receive_json())
    except WebSocketDisconnect:
        pass
    finally:
        if session is not None:
            session.unsubscribe(send)  # the journey lives on; resume with hello{session_id}
