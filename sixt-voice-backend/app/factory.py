"""Backwards-compatible factory names. Prefer app.sixt.make_backend."""
from __future__ import annotations

from .config import Config
from .sixt import make_backend


async def make_mcp(cfg: Config):
    """Legacy name: returns the SIXT domain backend (real stage MCP or offline mock)."""
    return make_backend(cfg)
