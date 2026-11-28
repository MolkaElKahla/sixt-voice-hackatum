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
    llm_mode: str = "mock"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_auth_header: str = "Authorization"
    llm_auth_scheme: str = "Bearer"
    llm_extra_headers: dict = field(default_factory=dict)
    llm_temperature: float = 0.4
    mcp_mode: str = "mock"
    mcp_url: str = ""
    mcp_auth_token: str = ""
    mock_latency: float = 1.0
    timezone: str = "Europe/Berlin"
    max_tool_steps: int = 6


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
        mcp_mode=e("MCP_MODE", "mock"),
        mcp_url=e("MCP_URL", ""),
        mcp_auth_token=e("MCP_AUTH_TOKEN", ""),
        mock_latency=float(e("MOCK_LATENCY", "1.0")),
        timezone=e("TIMEZONE", "Europe/Berlin"),
        max_tool_steps=int(e("MAX_TOOL_STEPS", "6")),
    )
