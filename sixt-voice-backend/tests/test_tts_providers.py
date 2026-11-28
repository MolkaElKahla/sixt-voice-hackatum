import asyncio

from app.tts_providers import OpenAITTSProvider, TTSProvider, measure_all


class BytesProvider(TTSProvider):
    name = "bytes"

    @property
    def configured(self):
        return True

    async def stream(self, text, language):
        yield b"first"
        yield b"second"


def test_provider_probe_measures_streamed_audio_without_vendor_credentials():
    async def go():
        result = await BytesProvider().measure("hello", "en")
        assert result.provider == "bytes"
        assert result.bytes_received == len(b"firstsecond")
        assert result.ttfb_ms is not None and result.total_ms >= result.ttfb_ms

        rows = await measure_all({"en": "hello"}, providers=[BytesProvider(), OpenAITTSProvider(api_key="")])
        assert rows[0].provider == "bytes"
        assert rows[1] == {"provider": "openai", "language": "en", "status": "not_configured"}
    asyncio.run(go())


def test_openai_provider_uses_configured_api_key(monkeypatch):
    provider = OpenAITTSProvider(api_key="test-key")
    captured = {}

    async def fake_stream_response(method, url, **kwargs):
        captured.update(kwargs)
        yield b"audio"

    provider._stream_response = fake_stream_response

    async def go():
        chunks = [chunk async for chunk in provider.stream("Hello", "en")]
        assert chunks == [b"audio"]
        assert captured["headers"]["Authorization"] == "Bearer test-key"

    asyncio.run(go())
