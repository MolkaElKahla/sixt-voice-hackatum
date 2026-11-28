"""WebSocket server. Run:  uvicorn app.server:app --reload --port 8000

The browser demo is served at /. iOS connects to ws://<host>:8000/ws and
exchanges the JSON messages documented in orchestrator.py. Audio stays on the
device: the client does STT/TTS and sends text.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import load_config
from .factory import make_mcp
from .llm import make_llm
from .orchestrator import VoiceSession

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
cfg = load_config()
_llm = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global _llm
    _llm = make_llm(cfg)
    yield
    if hasattr(_llm, "close"):
        await _llm.close()


app = FastAPI(title="Sixt Voice Orchestrator", lifespan=lifespan)


@app.get("/health")
async def health():
    return {"ok": True, "llm_mode": cfg.llm_mode, "mcp_mode": cfg.mcp_mode}


@app.get("/")
async def index():
    return FileResponse(WEB_DIR / "index.html")


app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()

    async def send(ev: dict) -> None:
        try:
            await ws.send_json(ev)
        except Exception:  # client gone
            pass

    session = VoiceSession(_llm, await make_mcp(cfg), send, cfg)
    try:
        while True:
            await session.handle_message(await ws.receive_json())
    except WebSocketDisconnect:
        pass
    finally:
        await session.close()
