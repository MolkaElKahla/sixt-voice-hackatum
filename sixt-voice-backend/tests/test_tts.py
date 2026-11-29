"""Server-side neural TTS (POST /v1/tts) and the voice configuration the page reads."""
import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import tts


class FakeProvider:
    name = "fake"
    content_type = "audio/mpeg"
    description = "fake voice"

    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    async def stream(self, text, language):
        self.calls.append((text, language))
        if self.fail:
            raise tts.TTSError("quota_exceeded")
        yield b"ID3"
        yield text.encode()


def client(provider):
    app = FastAPI()
    app.include_router(tts.build_router(lambda: provider))
    return TestClient(app)


@pytest.fixture(autouse=True)
def clean_cache():
    tts._CACHE.clear()
    tts._INFLIGHT.clear()


def test_tts_returns_audio_and_caches_identical_sentences():
    p = FakeProvider()
    c = client(p)
    r = c.post("/tts", json={"text": "Sicily! Lovely.", "language": "en"})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg" and r.content.startswith(b"ID3")
    assert r.headers["x-tts-provider"] == "fake"
    c.post("/tts", json={"text": "Sicily! Lovely.", "language": "en"})
    assert len(p.calls) == 1  # the second identical sentence never reaches the provider


def test_tts_failure_is_a_clean_502_so_the_page_falls_back_to_the_browser_voice():
    r = client(FakeProvider(fail=True)).post("/tts", json={"text": "Hello there.", "language": "en"})
    assert r.status_code == 502 and "quota" not in r.text  # no provider internals leak to the page


def test_tts_disabled_is_503_and_input_is_bounded():
    assert client(None).post("/tts", json={"text": "Hello"}).status_code == 503
    c = client(FakeProvider())
    assert c.post("/tts", json={"text": ""}).status_code == 422
    assert c.post("/tts", json={"text": "x" * 5000}).status_code == 422


def test_unknown_language_falls_back_to_english():
    p = FakeProvider()
    client(p).post("/tts", json={"text": "Bonjour tout le monde.", "language": "xx"})
    assert p.calls[0][1] == "en"


def test_voice_config_reports_the_active_provider(monkeypatch):
    monkeypatch.setenv("VOICE_ENGINE", "browser")
    body = client(FakeProvider()).get("/voice/config").json()
    assert body["engine"] == "browser" and body["tts"]["provider"] == "fake"
    assert client(None).get("/voice/config").json()["tts"]["provider"] == "browser"


def test_provider_selection_never_pretends_elevenlabs_is_used(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
    monkeypatch.setenv("ELEVENLABS_VOICE_ID", "v")
    monkeypatch.delenv("TTS_PROVIDER", raising=False)
    assert tts.make_provider().name == "edge"                      # default: free neural voice, NOT ElevenLabs
    assert tts.make_provider("elevenlabs").name == "elevenlabs"   # only on explicit request
    monkeypatch.delenv("ELEVENLABS_API_KEY")
    assert tts.make_provider("elevenlabs") is None                 # not configured => no provider, never a silent swap
    assert tts.make_provider("browser") is None


def test_edge_default_is_the_fast_expressive_voice_for_english(monkeypatch):
    for k in ("TTS_EDGE_VOICE", "TTS_EDGE_VOICE_DE", "TTS_EDGE_VOICE_FR"):
        monkeypatch.delenv(k, raising=False)
    e = tts.EdgeProvider()
    assert e.voice_for("en") == "en-US-AvaNeural"
    assert e.voice_for("de") == e.voice_for("fr") == "en-US-AvaMultilingualNeural"  # same character, other languages


def test_edge_voice_is_configurable(monkeypatch):
    monkeypatch.setenv("TTS_EDGE_VOICE", "en-US-EmmaMultilingualNeural")
    e = tts.EdgeProvider()
    assert e.voice_for("en") == e.voice_for("de") == e.voice_for("fr") == "en-US-EmmaMultilingualNeural"
    monkeypatch.setenv("TTS_EDGE_VOICE_DE", "de-DE-KatjaNeural")
    assert tts.EdgeProvider().voice_for("de") == "de-DE-KatjaNeural"


def test_the_running_app_exposes_tts_and_voice_config():
    from app.server import app

    paths = set(app.openapi()["paths"])
    assert "/v1/tts" in paths and "/v1/voice/config" in paths
