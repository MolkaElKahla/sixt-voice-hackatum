from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Mapping

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # dotenv is optional
    pass

_ALLOWED_LLM_MODES = {"mock", "live", "openai", "anthropic", "gateway"}
_ALLOWED_REASONING_EFFORT = {"", "minimal", "low", "medium", "high"}
_ALLOWED_MCP_MODES = {"mock", "real", "live", "http", "sse"}
_ALLOWED_TOOLSETS = {"journey", "raw_mcp"}
_ALLOWED_CONFIRM_MODES = {"real_with_fallback", "real", "simulated"}
_ALLOWED_CONTEXT_MODES = {"live", "offline"}
_ALLOWED_WEATHER_OVERRIDES = {"", "sunny", "snow", "rain"}
_ALLOWED_PICKUP_ASSIGNMENTS = {"simulated", "none"}


def _parse_int(raw: str | None, default: int, name: str, *, min_val: int | None = None) -> int:
    if raw is None or raw.strip() == "":
        val = default
    else:
        try:
            val = int(raw.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid integer for {name}: {raw!r}") from exc
    if min_val is not None and val < min_val:
        raise ValueError(f"{name} must be >= {min_val}, got {val}")
    return val


def _parse_float(
    raw: str | None,
    default: float,
    name: str,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
) -> float:
    if raw is None or raw.strip() == "":
        val = default
    else:
        try:
            val = float(raw.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid float for {name}: {raw!r}") from exc
    if min_val is not None and val < min_val:
        raise ValueError(f"{name} must be >= {min_val}, got {val}")
    if max_val is not None and val > max_val:
        raise ValueError(f"{name} must be <= {max_val}, got {val}")
    return val


def _parse_json_headers(raw: str | None) -> dict[str, str]:
    if raw is None or raw.strip() == "":
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in LLM_EXTRA_HEADERS: {exc}") from exc
    if not isinstance(parsed, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in parsed.items()):
        raise ValueError("LLM_EXTRA_HEADERS must be a JSON object mapping string keys to string values")
    return dict(parsed)


def _check_choice(value: str, allowed: set[str], name: str) -> None:
    if value not in allowed:
        raise ValueError(f"Invalid value for {name}: {value!r} (expected one of {sorted(allowed)})")


@dataclass(frozen=True)
class Config:
    # LLM
    llm_mode: str = "mock"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_auth_header: str = "Authorization"
    llm_auth_scheme: str = "Bearer"
    llm_extra_headers: dict[str, str] = field(default_factory=dict)
    llm_temperature: float = 0.4
    llm_fallback_models: list[str] = field(default_factory=list)  # tried in order if the model errors
    listener_model: str = ""  # fast model that extracts trip facts from partial speech ("" = opener_model)
    # Off by default: writing facts from PARTIAL transcripts into the trip made the agent "know" things the
    # customer never finished saying (or never said). Only finalized transcripts may change the booking.
    listener_enabled: bool = False
    # Off by default: a second model speaking its own reaction before the main answer produced double
    # acknowledgements ("Munich, excellent choice. Munich then.") and invented details. One voice only.
    opener_enabled: bool = False
    opener_model: str = ""  # fast model for the instant spoken acknowledgment, e.g. gpt-4.1-mini ("" = off)
    llm_rpm: int = 55  # client-side pacing under the gateway key limit (0 = off)
    llm_reasoning_effort: str = ""  # "" | minimal | low | medium | high (sent as reasoning_effort)
    # Sixt
    mcp_mode: str = "mock"
    mcp_url: str = ""
    mcp_auth_token: str = ""
    agent_toolset: str = "journey"          # journey | raw_mcp (debug: hand raw MCP tools to the LLM)
    confirm_mode: str = "real_with_fallback"  # real_with_fallback | real | simulated
    demo_driver: dict[str, str] = field(default_factory=dict)
    # Context
    context_mode: str = "live"              # live (Open-Meteo/OSRM) | offline (deterministic, no network)
    weather_override: str = ""              # "" | sunny | snow | rain  (labelled demo override)
    pickup_assignment: str = "simulated"    # simulated | none
    # Mocks / misc
    mock_latency: float = 1.0
    mock_weather: str = "auto"
    timezone: str = "Europe/Berlin"
    max_tool_steps: int = 8
    # Context budget (tokens): prompt is compacted to fit before every LLM call; output is reserved separately
    context_token_budget: int = 24000
    context_reserve_output: int = 1500
    context_keep_exchanges: int = 7
    ack_after_ms: int = 0  # deprecated compatibility setting; generic spoken acknowledgements are disabled
    store_path: str = "data/journey.db"
    language: str = "en"

    def __post_init__(self) -> None:
        _check_choice(self.llm_mode, _ALLOWED_LLM_MODES, "LLM_MODE")
        _check_choice(self.llm_reasoning_effort, _ALLOWED_REASONING_EFFORT, "LLM_REASONING_EFFORT")
        _check_choice(self.mcp_mode, _ALLOWED_MCP_MODES, "MCP_MODE")
        _check_choice(self.agent_toolset, _ALLOWED_TOOLSETS, "AGENT_TOOLSET")
        _check_choice(self.confirm_mode, _ALLOWED_CONFIRM_MODES, "CONFIRM_MODE")
        _check_choice(self.context_mode, _ALLOWED_CONTEXT_MODES, "CONTEXT_MODE")
        _check_choice(self.weather_override, _ALLOWED_WEATHER_OVERRIDES, "WEATHER_OVERRIDE")
        _check_choice(self.pickup_assignment, _ALLOWED_PICKUP_ASSIGNMENTS, "PICKUP_ASSIGNMENT")

        if not (0.0 <= self.llm_temperature <= 2.0):
            raise ValueError(f"LLM_TEMPERATURE must be between 0.0 and 2.0, got {self.llm_temperature}")
        if self.llm_rpm < 0:
            raise ValueError(f"LLM_RPM must be >= 0, got {self.llm_rpm}")
        if self.mock_latency < 0.0:
            raise ValueError(f"MOCK_LATENCY must be >= 0.0, got {self.mock_latency}")
        if self.max_tool_steps < 1:
            raise ValueError(f"MAX_TOOL_STEPS must be >= 1, got {self.max_tool_steps}")
        if self.ack_after_ms < 0:
            raise ValueError(f"ACK_AFTER_MS must be >= 0, got {self.ack_after_ms}")
        if not self.timezone.strip():
            raise ValueError("TIMEZONE must not be empty")
        if not self.store_path.strip():
            raise ValueError("STORE_PATH must not be empty")
        if not self.language.strip():
            raise ValueError("AGENT_LANGUAGE must not be empty")

        if self.llm_mode != "mock" and not self.llm_base_url:
            raise ValueError("LLM_BASE_URL is required when LLM_MODE is not 'mock'")
        if self.mcp_mode != "mock" and not self.mcp_url:
            raise ValueError("MCP_URL is required when MCP_MODE is not 'mock'")


def _demo_driver(e) -> dict[str, str]:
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
    return {k: v.strip() for k, env_key in keys.items() if (v := e(env_key)) and v.strip()}


def load_config(env: Mapping[str, str] | None = None) -> Config:
    source = env if env is not None else os.environ
    e = source.get

    return Config(
        llm_mode=(e("LLM_MODE", "mock") or "mock").strip().lower(),
        llm_base_url=(e("LLM_BASE_URL", "") or "").strip().rstrip("/"),
        llm_api_key=(e("LLM_API_KEY", "") or "").strip(),
        llm_model=(e("LLM_MODEL", "") or "").strip(),
        llm_auth_header=(e("LLM_AUTH_HEADER", "Authorization") or "Authorization").strip(),
        llm_auth_scheme=(e("LLM_AUTH_SCHEME", "Bearer") or "Bearer").strip(),
        llm_extra_headers=_parse_json_headers(e("LLM_EXTRA_HEADERS", "{}")),
        llm_temperature=_parse_float(e("LLM_TEMPERATURE"), 0.4, "LLM_TEMPERATURE", min_val=0.0, max_val=2.0),
        llm_reasoning_effort=(e("LLM_REASONING_EFFORT", "") or "").strip().lower(),
        llm_fallback_models=[m.strip() for m in (e("LLM_FALLBACK_MODELS", "") or "").split(",") if m.strip()],
        llm_rpm=_parse_int(e("LLM_RPM"), 55, "LLM_RPM", min_val=0),
        opener_model=(e("OPENER_MODEL", "") or "").strip(),
        listener_model=(e("LISTENER_MODEL", "") or "").strip(),
        listener_enabled=(e("LISTENER_ENABLED", "") or "").strip().lower() in ("1", "true", "yes", "on"),
        opener_enabled=(e("OPENER_ENABLED", "") or "").strip().lower() in ("1", "true", "yes", "on"),
        mcp_mode=(e("MCP_MODE", "mock") or "mock").strip().lower(),
        mcp_url=(e("MCP_URL", "") or "").strip(),
        mcp_auth_token=(e("MCP_AUTH_TOKEN", "") or "").strip(),
        agent_toolset=(e("AGENT_TOOLSET", "journey") or "journey").strip().lower(),
        confirm_mode=(e("CONFIRM_MODE", "real_with_fallback") or "real_with_fallback").strip().lower(),
        demo_driver=_demo_driver(e),
        context_mode=(e("CONTEXT_MODE", "live") or "live").strip().lower(),
        weather_override=(e("WEATHER_OVERRIDE", "") or "").strip().lower(),
        pickup_assignment=(e("PICKUP_ASSIGNMENT", "simulated") or "simulated").strip().lower(),
        mock_latency=_parse_float(e("MOCK_LATENCY"), 1.0, "MOCK_LATENCY", min_val=0.0),
        mock_weather=(e("MOCK_WEATHER", "auto") or "auto").strip().lower(),
        timezone=(e("TIMEZONE", "Europe/Berlin") or "Europe/Berlin").strip(),
        max_tool_steps=_parse_int(e("MAX_TOOL_STEPS"), 8, "MAX_TOOL_STEPS", min_val=1),
        context_token_budget=_parse_int(e("CONTEXT_TOKEN_BUDGET"), 24000, "CONTEXT_TOKEN_BUDGET", min_val=2000),
        context_reserve_output=_parse_int(e("CONTEXT_RESERVE_OUTPUT"), 1500, "CONTEXT_RESERVE_OUTPUT", min_val=100),
        context_keep_exchanges=_parse_int(e("CONTEXT_KEEP_EXCHANGES"), 7, "CONTEXT_KEEP_EXCHANGES", min_val=2),
        ack_after_ms=_parse_int(e("ACK_AFTER_MS"), 0, "ACK_AFTER_MS", min_val=0),
        store_path=(e("STORE_PATH", "data/journey.db") or "data/journey.db").strip(),
        language=(e("AGENT_LANGUAGE", "en") or "en").strip().lower(),
    )