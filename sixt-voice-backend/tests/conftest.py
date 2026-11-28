"""Tests are hermetic: offline, mock LLM, mock SIXT, in-memory store,
regardless of what the developer's .env says (dotenv never overrides these)."""
import os

HERMETIC = {
    "LLM_MODE": "mock",
    "MCP_MODE": "mock",
    "CONTEXT_MODE": "offline",
    "MOCK_LATENCY": "0",
    "MOCK_WEATHER": "auto",
    "WEATHER_OVERRIDE": "",
    "STORE_PATH": ":memory:",
    "AGENT_TOOLSET": "journey",
    "CONFIRM_MODE": "real_with_fallback",
    "PICKUP_ASSIGNMENT": "simulated",
}
for k, v in HERMETIC.items():
    os.environ[k] = v
for k in list(os.environ):
    if k.startswith("DEMO_DRIVER_"):
        del os.environ[k]


def pytest_configure(config):
    config.addinivalue_line("markers", "live: hits the real SIXT stage MCP / public APIs (set RUN_LIVE=1)")
