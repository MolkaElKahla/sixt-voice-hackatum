"""SIXT Journey OS server. Run:  uvicorn app.server:app --reload --port 8000

  /ws            WebSocket, JSON events (see orchestrator.py). Backward compatible
                 with the original iOS/web clients; hello{session_id} resumes.
  /v1/...        REST + SSE (see api_v1.py, docs/API.md)
  /health        modes and which integrations are real vs simulated
  /              browser demo

Voice (see live_voice.py): VOICE_ENGINE=browser (default; the browser's own speech recognition + synthesis, the
client sends text) or VOICE_ENGINE=live (OpenAI GPT-Live: /live/session exchanges the WebRTC offer, the SIXT
orchestrator is the delegated backend). /voice/config tells the client which one is active.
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
from .live_voice import LiveBridge, voice_engine

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
cfg = load_config()


@asynccontextmanager
async def lifespan(app: FastAPI):
    llm = make_llm(cfg)
    store = Store(cfg.store_path)
    app.state.store = store
    app.state.sessions = SessionManager(cfg, llm, store)
    ticker = asyncio.create_task(app.state.sessions.run_ticker())
    app.state.live = LiveBridge()
    yield
    ticker.cancel()
    await app.state.live.close()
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
        "voice": ("OpenAI GPT-Live" if voice_engine()[0] == "live" else "browser speech (SpeechRecognition + speechSynthesis)"),
    }


@app.get("/health")
async def health():
    return {"ok": True, "llm_mode": cfg.llm_mode, "mcp_mode": cfg.mcp_mode, "context_mode": cfg.context_mode,
            "agent_toolset": cfg.agent_toolset, "integrations": integrations(),
            "live_sessions": len(app.state.sessions.live) if hasattr(app.state, "sessions") else 0}


class LiveSessionRequest(BaseModel):
    sdp: str = Field(min_length=1, max_length=100_000)
    session_id: str = Field(default="", max_length=64)
    language: str = Field(default="en", max_length=8)


@app.get("/voice/config")
async def voice_config():
    engine, reason = voice_engine()
    return {"engine": engine, "reason": reason}


@app.post("/live/session")
async def live_session(request: LiveSessionRequest):
    """Browser posts its WebRTC SDP offer; we create the GPT-Live session with the server-side API key."""
    from fastapi import HTTPException
    if voice_engine()[0] != "live":
        raise HTTPException(503, "GPT-Live is not enabled (set VOICE_ENGINE=live and OPENAI_API_KEY)")
    mgr: SessionManager = app.state.sessions
    session = await mgr.get_or_create(request.session_id or None)
    language = request.language.lower().split("-", 1)[0]
    try:
        return await app.state.live.create(session, request.sdp, language if language in ("en", "de", "fr") else "en")
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("live").exception("could not start a GPT-Live session")
        raise HTTPException(502, str(exc)[:300]) from exc


_IMG_CACHE: "dict[str, tuple[bytes, str]]" = {}
_IMG_HOST, _IMG_PREFIX = "www.sixt.com", "/fileadmin2/"


@app.get("/img")
async def car_image(u: str):
    """Same-origin proxy for SIXT vehicle photos. Browsers block these cross-origin loads
    (net::ERR_BLOCKED_BY_ORB), so the page would silently show a grey silhouette instead of the car."""
    from urllib.parse import urlparse

    import httpx
    from fastapi import HTTPException
    parsed = urlparse(u)
    if parsed.scheme != "https" or parsed.hostname != _IMG_HOST or not parsed.path.startswith(_IMG_PREFIX):
        raise HTTPException(400, "only SIXT vehicle images can be proxied")
    hit = _IMG_CACHE.get(u)
    if hit is None:
        try:
            async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
                r = await client.get(u)
        except httpx.HTTPError as exc:
            raise HTTPException(502, "image unavailable") from exc
        ctype = r.headers.get("content-type", "")
        if r.status_code != 200 or not ctype.startswith("image/") or len(r.content) > 5_000_000:
            raise HTTPException(502, "image unavailable")
        if len(_IMG_CACHE) >= 200:
            _IMG_CACHE.pop(next(iter(_IMG_CACHE)))
        hit = _IMG_CACHE[u] = (r.content, ctype)
    return Response(hit[0], media_type=hit[1], headers={"Cache-Control": "public, max-age=86400"})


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
