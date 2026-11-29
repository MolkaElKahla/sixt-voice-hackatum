"""ElevenLabs realtime speech-to-text (Scribe), proxied so the API key never reaches the browser.

Browser  --binary PCM16 mono 16 kHz frames-->  /stt  --base64 input_audio_chunk-->  ElevenLabs
Browser  <--{"type": "partial"|"final"|"error", "text"|"message"}--  /stt  <--events--  ElevenLabs
Endpointing is ElevenLabs' own VAD (commit_strategy=vad), so a "final" arrives when the speaker pauses.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from urllib.parse import urlencode

from fastapi import WebSocket, WebSocketDisconnect

log = logging.getLogger("stt")
SAMPLE_RATE = 16000
LANGS = ("en", "de", "fr")
ERROR_TYPES = {"error", "auth_error", "quota_exceeded", "transcriber_error", "input_error", "invalid_request",
               "rate_limited", "queue_overflow", "resource_exhausted", "session_time_limit_exceeded",
               "chunk_size_exceeded", "unaccepted_terms", "commit_throttled"}


def stt_url(language: str) -> str:
    base = os.getenv("ELEVENLABS_STT_BASE_URL", "wss://api.elevenlabs.io/v1/speech-to-text/realtime")
    q = {
        "model_id": os.getenv("ELEVENLABS_STT_MODEL", "scribe_v2_realtime"),
        "audio_format": f"pcm_{SAMPLE_RATE}",
        "language_code": language if language in LANGS else "en",
        "commit_strategy": "vad",
        "vad_silence_threshold_secs": os.getenv("ELEVENLABS_STT_SILENCE_S", "0.7"),
        "include_timestamps": "false",
    }
    return f"{base}?{urlencode(q)}"


def translate_event(raw: str | bytes) -> dict | None:
    """ElevenLabs event -> the small message the browser understands (None = ignore)."""
    try:
        ev = json.loads(raw)
    except (TypeError, ValueError):
        return None
    mt = ev.get("message_type")
    if mt == "partial_transcript":
        text = (ev.get("text") or "").strip()
        return {"type": "partial", "text": text} if text else None
    if mt == "committed_transcript":
        text = (ev.get("text") or "").strip()
        return {"type": "final", "text": text} if text else None
    if mt in ERROR_TYPES:
        return {"type": "error", "code": mt, "message": ev.get("error") or mt}
    if mt == "session_started":
        return {"type": "ready"}
    return None


def audio_chunk(pcm: bytes) -> str:
    return json.dumps({"message_type": "input_audio_chunk", "audio_base_64": base64.b64encode(pcm).decode(),
                       "commit": False, "sample_rate": SAMPLE_RATE})


async def proxy(ws: WebSocket, language: str) -> None:
    import websockets

    await ws.accept()
    key = os.getenv("ELEVENLABS_API_KEY", "")
    if not key:
        await ws.send_json({"type": "error", "code": "no_key", "message": "ELEVENLABS_API_KEY is not configured"})
        await ws.close()
        return
    try:
        async with websockets.connect(stt_url(language), additional_headers={"xi-api-key": key},
                                      max_size=None, open_timeout=10) as up:
            async def to_upstream() -> None:
                while True:
                    msg = await ws.receive()
                    if msg["type"] == "websocket.disconnect":
                        return
                    if msg.get("bytes"):
                        await up.send(audio_chunk(msg["bytes"]))

            async def to_browser() -> None:
                async for raw in up:
                    out = translate_event(raw)
                    if out:
                        await ws.send_json(out)
                        if out["type"] == "error":
                            log.warning("ElevenLabs STT: %s", out)

            tasks = [asyncio.create_task(to_upstream()), asyncio.create_task(to_browser())]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                if t.exception() and not isinstance(t.exception(), WebSocketDisconnect):
                    raise t.exception()
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # noqa: BLE001
        log.warning("STT proxy failed: %s", exc)
        try:
            await ws.send_json({"type": "error", "code": "upstream", "message": str(exc)[:200]})
        except Exception:  # noqa: BLE001
            pass
    finally:
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass
