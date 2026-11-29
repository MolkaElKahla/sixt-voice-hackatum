"""Server-side neural text-to-speech for the browser voice path (VOICE_ENGINE=browser).

Why this exists: ``speechSynthesis`` in a browser reads with whatever voice the OS happens to ship, which is why the
assistant sounded like a screen reader. This module lets the *server* synthesise each sentence with a neural voice
and stream the audio to the page (POST /tts). Keys, if any, never leave the server.

Providers (TTS_PROVIDER):
  edge        free Microsoft neural voices through the ``edge-tts`` package. No API key and no quota. Default when the
              package is installed. NOTE: this is the public endpoint used by the Edge browser, not an official,
              contractual API; good for a demo/hackathon, review before production use.
  elevenlabs  ElevenLabs, only when TTS_PROVIDER=elevenlabs AND ELEVENLABS_API_KEY / ELEVENLABS_VOICE_ID are set.
              Fails loudly (HTTP 502 from /tts) when the quota is exhausted; it never silently pretends to be used.
  browser     no server TTS; the page uses the browser's own voice.

With VOICE_ENGINE=live the OpenAI Live model produces the audio itself and none of this is used.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
from typing import AsyncIterator

import httpx
from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field

log = logging.getLogger("tts")

LANGS = ("en", "de", "fr")
LOCALES = {"en": "en-US", "de": "de-DE", "fr": "fr-FR"}
# English: AvaNeural (Microsoft tags it Expressive, Caring, Pleasant, Friendly) answers in about 1 s. The multilingual
# Ava sounds like the same person in German and French but takes 2-7 s to the first byte, so it is only used there.
DEFAULT_EDGE_VOICE = "en-US-AvaNeural"
DEFAULT_EDGE_VOICE_MULTILINGUAL = "en-US-AvaMultilingualNeural"


class TTSError(RuntimeError):
    pass


def _language(value: str | None) -> str:
    code = (value or "en").lower().replace("_", "-").split("-", 1)[0]
    return code if code in LANGS else "en"


class EdgeProvider:
    name = "edge"
    content_type = "audio/mpeg"

    def __init__(self) -> None:
        self.default_voice = (os.getenv("TTS_EDGE_VOICE") or "").strip()  # one explicit voice for every language
        # a relaxed, slightly slower pace reads as warmer than the engine default
        self.rate = (os.getenv("TTS_EDGE_RATE") or "-4%").strip()
        self.pitch = (os.getenv("TTS_EDGE_PITCH") or "+0Hz").strip()

    @property
    def configured(self) -> bool:
        try:
            import edge_tts  # noqa: F401
        except ImportError:
            return False
        return True

    def voice_for(self, language: str) -> str:
        per_language = (os.getenv(f"TTS_EDGE_VOICE_{language.upper()}") or "").strip()
        if per_language:
            return per_language
        if self.default_voice:
            return self.default_voice
        return DEFAULT_EDGE_VOICE if language == "en" else DEFAULT_EDGE_VOICE_MULTILINGUAL

    @property
    def description(self) -> str:
        return f"Microsoft neural voice via edge-tts ({self.default_voice or DEFAULT_EDGE_VOICE})"

    async def stream(self, text: str, language: str) -> AsyncIterator[bytes]:
        import edge_tts

        language = _language(language)
        try:
            comm = edge_tts.Communicate(text, self.voice_for(language), rate=self.rate, pitch=self.pitch)
            async for chunk in comm.stream():
                if chunk.get("type") == "audio" and chunk.get("data"):
                    yield chunk["data"]
        except Exception as exc:  # noqa: BLE001  (network, service changes, ...)
            raise TTSError(f"edge-tts failed: {exc}") from exc


class ElevenLabsProvider:
    name = "elevenlabs"
    content_type = "audio/mpeg"

    def __init__(self) -> None:
        self.api_key = os.getenv("ELEVENLABS_API_KEY", "").strip()
        self.voice_id = os.getenv("ELEVENLABS_VOICE_ID", "").strip()
        self.model = (os.getenv("ELEVENLABS_TTS_MODEL") or "eleven_flash_v2_5").strip()

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.voice_id)

    @property
    def description(self) -> str:
        return f"ElevenLabs ({self.model})"

    async def stream(self, text: str, language: str) -> AsyncIterator[bytes]:
        body = {"text": text, "model_id": self.model, "language_code": _language(language),
                "voice_settings": {"stability": 0.45, "similarity_boost": 0.75, "style": 0.25, "use_speaker_boost": True}}
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{self.voice_id}/stream?output_format=mp3_44100_64"
        async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=8)) as client:
            async with client.stream("POST", url, json=body, headers={"xi-api-key": self.api_key, "Accept": "audio/mpeg"}) as r:
                if r.status_code >= 400:
                    detail = (await r.aread()).decode("utf-8", "replace")[:200]
                    raise TTSError(f"ElevenLabs HTTP {r.status_code}: {detail}")
                async for chunk in r.aiter_bytes():
                    if chunk:
                        yield chunk


def make_provider(name: str | None = None):
    """The configured provider, or None when the page should use the browser's own voice."""
    choice = (name if name is not None else os.getenv("TTS_PROVIDER", "")).strip().lower()
    if choice in ("browser", "none", "off"):
        return None
    if choice == "elevenlabs":
        p = ElevenLabsProvider()
        return p if p.configured else None
    p = EdgeProvider()
    return p if p.configured else None


_CACHE: dict[str, bytes] = {}
_INFLIGHT: dict[str, asyncio.Task] = {}
_MAX_CACHE = 400
MAX_CHARS = 700


async def synthesize(provider, text: str, language: str) -> bytes:
    """Whole-sentence synthesis with a small cache (identical sentences, e.g. greetings, cost nothing twice)."""
    language = _language(language)
    key = hashlib.sha1(f"{provider.name}|{language}|{text}".encode("utf-8")).hexdigest()
    if key in _CACHE:
        return _CACHE[key]
    task = _INFLIGHT.get(key)
    if task is None:
        async def run() -> bytes:
            buf = bytearray()
            async for chunk in provider.stream(text, language):
                buf += chunk
            if not buf:
                raise TTSError(f"{provider.name} returned no audio")
            return bytes(buf)

        task = _INFLIGHT[key] = asyncio.create_task(run())
    try:
        audio = await asyncio.wait_for(asyncio.shield(task), timeout=20)
    finally:
        if task.done():
            _INFLIGHT.pop(key, None)
    if len(_CACHE) >= _MAX_CACHE:
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[key] = audio
    return audio


class TTSRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_CHARS)
    language: str = Field(default="en", max_length=8)


def build_router(provider_factory=make_provider):
    router = APIRouter()

    @router.post("/tts")
    async def tts(req: TTSRequest):
        provider = provider_factory()
        if provider is None:
            raise HTTPException(503, "server TTS is not enabled; the page uses the browser voice")
        text = " ".join(req.text.split())
        started = time.perf_counter()
        try:
            audio = await synthesize(provider, text, req.language)
        except (TTSError, asyncio.TimeoutError) as exc:
            log.warning("TTS (%s) failed: %s", provider.name, exc)
            raise HTTPException(502, "speech synthesis failed") from exc
        return Response(audio, media_type=provider.content_type,
                        headers={"Cache-Control": "no-store", "X-TTS-Provider": provider.name,
                                 "X-TTS-Ms": str(int((time.perf_counter() - started) * 1000))})

    @router.get("/voice/config")
    async def voice_config():
        """Which voice path the page should use: Live (OpenAI), or the browser path with server neural TTS / browser TTS."""
        from .live_voice import voice_engine

        engine, reason = voice_engine()
        provider = provider_factory()
        return {"engine": engine, "reason": reason,
                "tts": {"provider": provider.name if provider else "browser",
                        "description": provider.description if provider else "the browser's own speech synthesis"}}

    return router
