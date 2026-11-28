"""Backwards-compatible factory names. Prefer app.sixt.make_backend."""
from __future__ import annotations

import inspect
import warnings
from typing import Any

from .config import Config
from .sixt import make_backend


async def make_mcp(cfg: Config) -> Any:
    """Legacy name: returns the SIXT domain backend (real stage MCP or offline mock)."""
    warnings.warn(
        "make_mcp is deprecated; use app.sixt.make_backend instead.",
        DeprecationWarning,
        stacklevel=2,
    )
    backend = make_backend(cfg)
    if inspect.isawaitable(backend):
        return await backend
    return backend