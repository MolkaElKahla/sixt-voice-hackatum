"""SIXT Journey OS server. Run:  uvicorn app.server:app --reload --port 8000

  /ws            WebSocket, JSON events (see orchestrator.py). Backward compatible
                 with the original iOS/web clients; hello{session_id} resumes.
  /v1/...        REST + SSE (see api_v1.py, docs/API.md)
  /health        modes and which integrations are real vs simulated
  /              browser demo

Audio stays on the device: the client does STT/TTS and sends text.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .api_v1 import router as v1_router
from .config import load_config
from .llm import make_llm
from .sessions import SessionManager
from .store import Store

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
cfg = load_config()


async def _tts_keepwarm():
    """Keeps the neural-voice connection path warm so the first sentence of a turn isn't a cold start."""
    from .orchestrator import FILLERS, LOCALIZED_ACKS, LOCALIZED_PROGRESS
    phrases = [("en", p) for v in FILLERS.values() for p in v]
    for lang in ("en", "de", "fr"):
        phrases += [(lang, p) for p in LOCALIZED_ACKS[lang] + LOCALIZED_PROGRESS[lang]]
    for lang, text in phrases:  # fixed phrases are cached so they play instantly
        key = (NEURAL_VOICES[lang], text)
        for _ in range(2):
            try:
                _TTS_CACHE[key] = await asyncio.wait_for(_synth(text, NEURAL_VOICES[lang]), 10)
                break
            except Exception:  # noqa: BLE001
                pass
    while True:
        try:
            await asyncio.wait_for(_synth("Okay.", NEURAL_VOICES["en"]), 8)
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(20)


@asynccontextmanager
async def lifespan(app: FastAPI):
    llm = make_llm(cfg)
    store = Store(cfg.store_path)
    app.state.store = store
    app.state.sessions = SessionManager(cfg, llm, store)
    ticker = asyncio.create_task(app.state.sessions.run_ticker())
    warm = asyncio.create_task(_tts_keepwarm())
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
    }


@app.get("/health")
async def health():
    return {"ok": True, "llm_mode": cfg.llm_mode, "mcp_mode": cfg.mcp_mode, "context_mode": cfg.context_mode,
            "agent_toolset": cfg.agent_toolset, "integrations": integrations(),
            "live_sessions": len(app.state.sessions.live) if hasattr(app.state, "sessions") else 0}


NEURAL_VOICES = {"en": "en-US-AvaMultilingualNeural", "de": "de-DE-SeraphinaMultilingualNeural",
                 "fr": "fr-FR-VivienneMultilingualNeural"}


_TTS_CACHE: "dict[tuple, bytes]" = {}


async def _synth(text: str, voice: str) -> bytes:
    import edge_tts
    audio = bytearray()
    async for ch in edge_tts.Communicate(text, voice, rate="+4%").stream():
        if ch["type"] == "audio":
            audio += ch["data"]
    if not audio:
        raise RuntimeError("no audio")
    return bytes(audio)


@app.get("/tts")
async def tts(text: str, lang: str = "en"):
    """Neural TTS (Microsoft Edge voices, no API key). Hedged: the service has random multi-second connection
    stalls, so extra requests are raced after 0.8 s and the first to finish wins. Cached per sentence."""
    from fastapi import HTTPException
    from fastapi.responses import Response
    text = text.strip()[:600]
    if not text:
        raise HTTPException(400, "empty text")
    voice = NEURAL_VOICES.get(lang, NEURAL_VOICES["en"])
    key = (voice, text)
    hdr = {"Cache-Control": "max-age=3600"}
    if key in _TTS_CACHE:
        return Response(_TTS_CACHE[key], media_type="audio/mpeg", headers=hdr)
    tasks = [asyncio.create_task(_synth(text, voice))]
    try:
        for delay in (0.8, 0.8):
            done, _ = await asyncio.wait(tasks, timeout=delay, return_when=asyncio.FIRST_COMPLETED)
            ok = [t for t in done if not t.cancelled() and t.exception() is None]
            if ok:
                break
            tasks.append(asyncio.create_task(_synth(text, voice)))
        else:
            done, _ = await asyncio.wait(tasks, timeout=5, return_when=asyncio.FIRST_COMPLETED)
            ok = [t for t in done if not t.cancelled() and t.exception() is None]
        if not ok:
            raise HTTPException(502, "tts failed")
        audio = ok[0].result()
    finally:
        for t in tasks:
            t.cancel()
    if len(_TTS_CACHE) > 300:
        _TTS_CACHE.pop(next(iter(_TTS_CACHE)))
    _TTS_CACHE[key] = audio
    return Response(audio, media_type="audio/mpeg", headers=hdr)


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
                for ev in session.replay(int(replay_from)):
                    eid = ev.get("eid")
                    if isinstance(eid, int) and eid <= last_sent_eid:
                        continue
                    await ws.send_json(ev)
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
