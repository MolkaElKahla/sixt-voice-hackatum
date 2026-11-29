import json

from app import stt_proxy


def test_translate_events():
    t = stt_proxy.translate_event
    assert t(json.dumps({"message_type": "partial_transcript", "text": " hello "})) == {"type": "partial", "text": "hello"}
    assert t(json.dumps({"message_type": "committed_transcript", "text": "Hi there"})) == {"type": "final", "text": "Hi there"}
    assert t(json.dumps({"message_type": "partial_transcript", "text": ""})) is None  # keepalive
    assert t(json.dumps({"message_type": "session_started", "session_id": "s", "config": {}})) == {"type": "ready"}
    err = t(json.dumps({"message_type": "quota_exceeded", "error": "out of credits"}))
    assert err["type"] == "error" and err["code"] == "quota_exceeded"
    assert t("not json") is None


def test_url_and_chunk():
    url = stt_proxy.stt_url("de")
    assert "language_code=de" in url and "commit_strategy=vad" in url and "audio_format=pcm_16000" in url
    assert stt_proxy.stt_url("xx").count("language_code=en") == 1
    c = json.loads(stt_proxy.audio_chunk(b"\x00\x01"))
    assert c["message_type"] == "input_audio_chunk" and c["sample_rate"] == 16000 and c["commit"] is False


def test_stt_requires_key(monkeypatch):
    from starlette.testclient import TestClient
    from app import server

    async def no_warmup():
        return

    monkeypatch.setattr(server, "_tts_prewarm", no_warmup)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    with TestClient(server.app) as client:
        with client.websocket_connect("/stt?lang=en") as ws:
            assert ws.receive_json()["code"] == "no_key"
