import asyncio

from starlette.testclient import TestClient

from app import server


def test_synth_retries_then_fails_without_any_other_voice(monkeypatch):
    calls = []

    async def broken_stream(text, language):
        calls.append(1)
        raise RuntimeError("provider unavailable")
        yield b""

    monkeypatch.setattr(server.ELEVENLABS_TTS, "api_key", "test-key")
    monkeypatch.setattr(server.ELEVENLABS_TTS, "stream", broken_stream)
    try:
        asyncio.run(server._synth("hello", "en"))
        raise AssertionError("should have raised")
    except RuntimeError as exc:
        assert "ElevenLabs" in str(exc)
    assert len(calls) == 2


def test_synth_requires_key(monkeypatch):
    monkeypatch.setattr(server.ELEVENLABS_TTS, "api_key", "")
    try:
        asyncio.run(server._synth("hello", "en"))
        raise AssertionError("should have raised")
    except RuntimeError as exc:
        assert "not configured" in str(exc)


def test_tts_post_returns_audio_without_putting_text_in_url(monkeypatch):
    async def no_warmup():
        return

    async def fake_synth(text, language):
        assert text == "demo phrase"
        assert language == "de"
        return b"demo-audio"

    monkeypatch.setattr(server, "_tts_prewarm", no_warmup)
    monkeypatch.setattr(server, "_cached_synth", fake_synth)

    with TestClient(server.app) as client:
        response = client.post("/tts", json={"text": "demo phrase", "lang": "de-DE"})

    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/mpeg"
    assert response.content == b"demo-audio"
