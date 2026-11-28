"""Optional, provider-neutral cloud TTS evaluation adapters.

The production mobile path remains on-device AVSpeechSynthesizer. These
adapters make a credentialed A/B test reproducible before any migration to
server-generated audio. They stream bytes and report time-to-first-byte (TTFB)
and total synthesis time without storing customer utterances or API keys.
"""
from __future__ import annotations

import abc
import asyncio
import html
import os
import time
from dataclasses import dataclass
from typing import AsyncIterator

import httpx


LOCALES = {"en": "en-US", "de": "de-DE", "fr": "fr-FR"}


class TTSProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class TTSSample:
    provider: str
    language: str
    bytes_received: int
    ttfb_ms: int | None
    total_ms: int
    content_type: str


class TTSProvider(abc.ABC):
    name: str

    @property
    @abc.abstractmethod
    def configured(self) -> bool:
        """Whether the required environment-only credentials are available."""

    @abc.abstractmethod
    async def stream(self, text: str, language: str) -> AsyncIterator[bytes]:
        """Yield audio bytes as the provider makes them available."""

    async def measure(self, text: str, language: str) -> TTSSample:
        if not self.configured:
            raise TTSProviderError(f"{self.name} is not configured")
        start = time.perf_counter()
        first: float | None = None
        size = 0
        async for chunk in self.stream(text, language):
            if chunk:
                if first is None:
                    first = time.perf_counter()
                size += len(chunk)
        if not size:
            raise TTSProviderError(f"{self.name} returned no audio")
        end = time.perf_counter()
        return TTSSample(
            provider=self.name,
            language=language,
            bytes_received=size,
            ttfb_ms=round((first - start) * 1000) if first else None,
            total_ms=round((end - start) * 1000),
            content_type="audio",
        )


class _HTTPProvider(TTSProvider):
    timeout_s = 45.0

    async def _stream_response(self, method: str, url: str, **kwargs) -> AsyncIterator[bytes]:
        timeout = httpx.Timeout(self.timeout_s, connect=10.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream(method, url, **kwargs) as response:
                if response.status_code >= 400:
                    detail = (await response.aread()).decode("utf-8", errors="replace")[:500]
                    raise TTSProviderError(f"{self.name} returned HTTP {response.status_code}: {detail}")
                async for chunk in response.aiter_bytes():
                    yield chunk


class OpenAITTSProvider(_HTTPProvider):
    name = "openai"

    def __init__(self, api_key: str | None = None, base_url: str | None = None,
                 model: str | None = None, voice: str | None = None):
        self.api_key = api_key if api_key is not None else os.getenv("OPENAI_TTS_API_KEY", "")
        self.base_url = (base_url if base_url is not None else os.getenv("OPENAI_TTS_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.model = model if model is not None else os.getenv("OPENAI_TTS_MODEL", "gpt-4o-mini-tts")
        self.voice = voice if voice is not None else os.getenv("OPENAI_TTS_VOICE", "marin")

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    async def stream(self, text: str, language: str) -> AsyncIterator[bytes]:
        language = _language(language)
        body = {
            "model": self.model,
            "voice": self.voice,
            "input": text,
            "response_format": "opus",
            "stream_format": "audio",
            "instructions": _style_instruction(language),
        }
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        headers["Authorization"] = "Bearer " + self.api_key
        async for chunk in self._stream_response("POST", f"{self.base_url}/audio/speech", headers=headers, json=body):
            yield chunk


class ElevenLabsTTSProvider(_HTTPProvider):
    name = "elevenlabs"

    def __init__(self, api_key: str | None = None, voice_id: str | None = None, model: str | None = None,
                 base_url: str | None = None):
        self.api_key = api_key if api_key is not None else os.getenv("ELEVENLABS_API_KEY", "")
        self.voice_id = voice_id if voice_id is not None else os.getenv("ELEVENLABS_VOICE_ID", "")
        self.model = model if model is not None else os.getenv("ELEVENLABS_TTS_MODEL", "eleven_v3_conversational")
        self.base_url = (base_url if base_url is not None else os.getenv("ELEVENLABS_TTS_BASE_URL", "https://api.elevenlabs.io/v1")).rstrip("/")

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.voice_id)

    async def stream(self, text: str, language: str) -> AsyncIterator[bytes]:
        body = {
            "text": text,
            "model_id": self.model,
            "language_code": _language(language),
            "voice_settings": {"stability": 0.5, "similarity_boost": 0.75, "use_speaker_boost": True},
        }
        headers = {"xi-api-key": self.api_key, "Accept": "audio/mpeg", "Content-Type": "application/json"}
        url = f"{self.base_url}/text-to-speech/{self.voice_id}/stream?output_format=mp3_44100_128"
        async for chunk in self._stream_response("POST", url, headers=headers, json=body):
            yield chunk


class AzureSpeechTTSProvider(_HTTPProvider):
    name = "azure"
    voices = {"en": "en-US-Ava:DragonHDLatestNeural", "de": "de-DE-Seraphina:DragonHDLatestNeural",
              "fr": "fr-FR-Vivienne:DragonHDLatestNeural"}

    def __init__(self, key: str | None = None, region: str | None = None, voice_overrides: dict[str, str] | None = None):
        self.key = key if key is not None else os.getenv("AZURE_SPEECH_KEY", "")
        self.region = region if region is not None else os.getenv("AZURE_SPEECH_REGION", "")
        self.voice_overrides = voice_overrides or {
            code: os.getenv(f"AZURE_TTS_VOICE_{code.upper()}", default)
            for code, default in self.voices.items()
        }

    @property
    def configured(self) -> bool:
        return bool(self.key and self.region)

    async def stream(self, text: str, language: str) -> AsyncIterator[bytes]:
        language = _language(language)
        locale = LOCALES[language]
        voice = self.voice_overrides.get(language, self.voices[language])
        ssml = (
            f"<speak version='1.0' xml:lang='{locale}'>"
            f"<voice xml:lang='{locale}' name='{html.escape(voice, quote=True)}'>"
            f"<prosody rate='0%'>{html.escape(text)}</prosody></voice></speak>"
        )
        headers = {
            "Ocp-Apim-Subscription-Key": self.key,
            "Content-Type": "application/ssml+xml",
            "X-Microsoft-OutputFormat": "audio-24khz-48kbitrate-mono-mp3",
            "User-Agent": "sixt-voice-tts-evaluation",
        }
        url = f"https://{self.region}.tts.speech.microsoft.com/cognitiveservices/v1"
        async for chunk in self._stream_response("POST", url, headers=headers, content=ssml.encode("utf-8")):
            yield chunk


def _language(value: str) -> str:
    code = (value or "en").lower().replace("_", "-").split("-", 1)[0]
    return code if code in LOCALES else "en"


def _style_instruction(language: str) -> str:
    return {
        "en": "Warm, concise premium rental concierge. Natural pauses, clear prices and place names.",
        "de": "Freundlicher, präziser Premium-Mietwagenservice. Natürliche Pausen und klare Aussprache von Preisen und Ortsnamen.",
        "fr": "Concierge de location premium, chaleureux et concis. Pauses naturelles, prix et lieux clairement prononcés.",
    }[_language(language)]


def providers_from_env() -> list[TTSProvider]:
    """All supported adapters; callers can report unconfigured providers honestly."""
    return [OpenAITTSProvider(), ElevenLabsTTSProvider(), AzureSpeechTTSProvider()]


async def measure_all(samples: dict[str, str], providers: list[TTSProvider] | None = None,
                      concurrency: int = 3) -> list[TTSSample | dict]:
    """Measure one sample per language/provider, preserving failures as data."""
    selected = providers or providers_from_env()
    semaphore = asyncio.Semaphore(concurrency)

    async def one(provider: TTSProvider, language: str, text: str) -> TTSSample | dict:
        if not provider.configured:
            return {"provider": provider.name, "language": language, "status": "not_configured"}
        async with semaphore:
            try:
                return await provider.measure(text, language)
            except TTSProviderError as exc:
                return {"provider": provider.name, "language": language, "status": "error", "error": str(exc)}

    return await asyncio.gather(*(one(provider, language, text)
                                  for provider in selected for language, text in samples.items()))
