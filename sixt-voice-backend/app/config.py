from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # dotenv is optional
    pass


@dataclass(frozen=True)
class Config:
    # LLM
    llm_mode: str = "mock"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_auth_header: str = "Authorization"
    llm_auth_scheme: str = "Bearer"
    llm_extra_headers: dict = field(default_factory=dict)
    llm_temperature: float = 0.4
    llm_fallback_models: list = field(default_factory=list)  # tried in order if the model errors
    listener_model: str = ""  # fast model that extracts trip facts from partial speech ("" = opener_model)
    opener_model: str = ""  # fast model for the instant spoken acknowledgment, e.g. gpt-4.1-mini ("" = off)
    llm_rpm: int = 55  # client-side pacing under the gateway key limit (0 = off)
    llm_reasoning_effort: str = ""  # "" | minimal | low | medium | high (sent as reasoning_effort)
    # Sixt
    mcp_mode: str = "mock"
    mcp_url: str = ""
    mcp_auth_token: str = ""
    agent_toolset: str = "journey"          # journey | raw_mcp (debug: hand raw MCP tools to the LLM)
    confirm_mode: str = "real_with_fallback"  # real_with_fallback | real | simulated
    demo_driver: dict = field(default_factory=dict)
    # Context
    context_mode: str = "live"              # live (Open-Meteo/OSRM) | offline (deterministic, no network)
    weather_override: str = ""              # "" | sunny | snow | rain  (labelled demo override)
    pickup_assignment: str = "simulated"    # simulated | none
    # Mocks / misc
    mock_latency: float = 1.0
    mock_weather: str = "auto"
    timezone: str = "Europe/Berlin"
    max_tool_steps: int = 8
    ack_after_ms: int = 1200  # speak a neutral acknowledgment if nothing was said yet (0 = off)
    store_path: str = "data/journey.db"
    language: str = "en"


def _demo_driver(e) -> dict:
    keys = {
        "first_name": "DEMO_DRIVER_FIRST_NAME",
        "last_name": "DEMO_DRIVER_LAST_NAME",
        "email": "DEMO_DRIVER_EMAIL",
        "phone_number": "DEMO_DRIVER_PHONE",
        "date_of_birth": "DEMO_DRIVER_BIRTHDATE",
        "street": "DEMO_DRIVER_STREET",
        "city": "DEMO_DRIVER_CITY",
        "zip_code": "DEMO_DRIVER_ZIP",
        "country_code": "DEMO_DRIVER_COUNTRY",
    }
    return {k: e(v) for k, v in keys.items() if e(v)}


def load_config() -> Config:
    e = os.environ.get
    return Config(
        llm_mode=e("LLM_MODE", "mock"),
        llm_base_url=e("LLM_BASE_URL", "").rstrip("/"),
        llm_api_key=e("LLM_API_KEY", ""),
        llm_model=e("LLM_MODEL", ""),
        llm_auth_header=e("LLM_AUTH_HEADER", "Authorization"),
        llm_auth_scheme=e("LLM_AUTH_SCHEME", "Bearer"),
        llm_extra_headers=json.loads(e("LLM_EXTRA_HEADERS", "{}") or "{}"),
        llm_temperature=float(e("LLM_TEMPERATURE", "0.4")),
        llm_reasoning_effort=e("LLM_REASONING_EFFORT", ""),
        llm_fallback_models=[m.strip() for m in e("LLM_FALLBACK_MODELS", "").split(",") if m.strip()],
        llm_rpm=int(e("LLM_RPM", "55")),
        opener_model=e("OPENER_MODEL", ""),
        listener_model=e("LISTENER_MODEL", ""),
        mcp_mode=e("MCP_MODE", "mock"),
        mcp_url=e("MCP_URL", ""),
        mcp_auth_token=e("MCP_AUTH_TOKEN", ""),
        agent_toolset=e("AGENT_TOOLSET", "journey"),
        confirm_mode=e("CONFIRM_MODE", "real_with_fallback"),
        demo_driver=_demo_driver(e),
        context_mode=e("CONTEXT_MODE", "live"),
        weather_override=(e("WEATHER_OVERRIDE", "") or "").strip().lower(),
        pickup_assignment=e("PICKUP_ASSIGNMENT", "simulated"),
        mock_latency=float(e("MOCK_LATENCY", "1.0")),
        mock_weather=e("MOCK_WEATHER", "auto"),
        timezone=e("TIMEZONE", "Europe/Berlin"),
        max_tool_steps=int(e("MAX_TOOL_STEPS", "8")),
        ack_after_ms=int(e("ACK_AFTER_MS", "1200")),
        store_path=e("STORE_PATH", "data/journey.db"),
        language=e("AGENT_LANGUAGE", "en"),
    )
