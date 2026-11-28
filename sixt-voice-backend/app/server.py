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


@asynccontextmanager
async def lifespan(app: FastAPI):
    llm = make_llm(cfg)
    store = Store(cfg.store_path)
    app.state.store = store
    app.state.sessions = SessionManager(cfg, llm, store)
    ticker = asyncio.create_task(app.state.sessions.run_ticker())
    yield
    ticker.cancel()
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


@app.get("/")
async def index():
    return FileResponse(WEB_DIR / "index.html")


app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    mgr: SessionManager = ws.app.state.sessions

    async def send(ev: dict) -> None:
        await ws.send_json(ev)

    session = None
    try:
        first = await ws.receive_json()
        sid = first.get("session_id") if first.get("type") == "hello" else None
        session = await mgr.get_or_create(sid, first.get("profile"))
        replay_from = first.get("replay_from_eid")
        if replay_from is not None:
            for ev in session.replay(int(replay_from)):
                await send(ev)
        session.subscribe(send)
        await session.handle_message(first)
        while True:
            await session.handle_message(await ws.receive_json())
    except WebSocketDisconnect:
        pass
    finally:
        if session is not None:
            session.unsubscribe(send)  # the journey lives on; resume with hello{session_id}
