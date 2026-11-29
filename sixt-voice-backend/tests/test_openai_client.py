import asyncio
import json

import httpx
import pytest

from app.config import Config
from app.llm import LLMError, OpenAICompatLLM


def sse(*chunks) -> bytes:
    return b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks) + b"data: [DONE]\n\n"


def make(handler):
    cfg = Config(llm_mode="openai", llm_base_url="https://gw.test/v1", llm_api_key="k", llm_model="m")
    llm = OpenAICompatLLM(cfg)
    llm.client = httpx.AsyncClient(base_url=cfg.llm_base_url, transport=httpx.MockTransport(handler),
                                   headers={"Authorization": "Bearer k"})
    return llm


async def collect(llm):
    return [e async for e in llm.stream([{"role": "user", "content": "hi"}], [])]


def test_text_and_split_tool_call_stream():
    seen = {}

    def handler(req: httpx.Request):
        seen["body"] = json.loads(req.content)
        seen["auth"] = req.headers["authorization"]
        body = sse(
            {"choices": [{"delta": {"role": "assistant", "content": "Let me "}}]},
            {"choices": [{"delta": {"content": "check."}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "search_", "arguments": ""}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "vehicles", "arguments": "{}"}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 1, "id": "c2", "function": {"name": "get_trip_context", "arguments": "{\"da"}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 1, "function": {"arguments": "te\":\"2026-12-04\"}"}}]}}]},
            {"choices": []},  # some gateways send empty usage chunks
        )
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    evs = asyncio.run(collect(make(handler)))
    assert "".join(e.text for e in evs if e.kind == "text") == "Let me check."
    calls = evs[-1].tool_calls
    assert [c["name"] for c in calls] == ["search_vehicles", "get_trip_context"]
    assert json.loads(calls[1]["arguments"]) == {"date": "2026-12-04"}
    assert seen["body"]["stream"] is True and seen["auth"] == "Bearer k"


def test_http_error_becomes_llm_error():
    llm = make(lambda r: httpx.Response(401, json={"error": "bad key"}))
    with pytest.raises(LLMError, match="401"):
        asyncio.run(collect(llm))


def test_openai_mode_requires_gateway_settings():
    from app.llm import make_llm

    with pytest.raises(ValueError, match="LLM_BASE_URL"):  # Config validates the gateway URL before make_llm runs
        Config(llm_mode="openai")
    with pytest.raises(SystemExit, match="LLM_API_KEY"):
        make_llm(Config(llm_mode="openai", llm_base_url="https://gw.test/v1", llm_model="m"))


def test_fallback_model_used_when_primary_fails():
    seen = []

    def handler(req: httpx.Request):
        body = json.loads(req.content)
        seen.append(body["model"])
        if body["model"] == "primary":
            return httpx.Response(503, json={"error": "down"})
        return httpx.Response(200, content=sse({"choices": [{"delta": {"content": "Hi."}}]}),
                              headers={"content-type": "text/event-stream"})

    cfg = Config(llm_mode="openai", llm_base_url="https://gw.test/v1", llm_api_key="k", llm_model="primary",
                 llm_fallback_models=["backup"], llm_rpm=0)
    llm = OpenAICompatLLM(cfg)
    llm.client = httpx.AsyncClient(base_url=cfg.llm_base_url, transport=httpx.MockTransport(handler))
    evs = asyncio.run(collect(llm))
    assert seen == ["primary", "backup"] and evs[0].text == "Hi."


def test_reasoning_effort_suffix_and_temperature_retry():
    bodies = []

    def handler(req: httpx.Request):
        body = json.loads(req.content)
        bodies.append(body)
        if "temperature" in body:
            return httpx.Response(400, json={"error": "temperature not supported for this model"})
        return httpx.Response(200, content=sse({"choices": [{"delta": {"content": "ok"}}]}),
                              headers={"content-type": "text/event-stream"})

    cfg = Config(llm_mode="openai", llm_base_url="https://gw.test/v1", llm_api_key="k", llm_model="m", llm_rpm=0)
    llm = OpenAICompatLLM(cfg)
    llm.client = httpx.AsyncClient(base_url=cfg.llm_base_url, transport=httpx.MockTransport(handler))

    async def go():
        return [e async for e in llm.stream([{"role": "user", "content": "x"}], [], model="gpt-x@minimal")]
    assert asyncio.run(go())[0].text == "ok"
    assert bodies[-1]["model"] == "gpt-x" and bodies[-1]["reasoning_effort"] == "minimal"
    assert "temperature" not in bodies[-1]
