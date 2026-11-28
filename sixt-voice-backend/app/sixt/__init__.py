"""SIXT domain layer: one API, two implementations (real stage MCP, offline mock)."""
from __future__ import annotations

from .base import (GROUP_BUCKETS, BookingOptions, Location, Offer, Option, Reservation, SixtBackend, SixtError,
                   Summary, Term, brand_matches, brand_of, bucket_of)
from .mock import MockSixtBackend

__all__ = ["GROUP_BUCKETS", "BookingOptions", "Location", "Offer", "Option", "Reservation", "SixtBackend",
           "SixtError", "Summary", "Term", "brand_matches", "brand_of", "bucket_of", "MockSixtBackend",
           "make_backend"]


def make_backend(cfg):
    """The real MCP client connects lazily on first call, so creating a session never blocks."""
    if cfg.mcp_mode == "real":
        from ..real_mcp import RealSixtMCP
        from .real import RealSixtBackend

        return RealSixtBackend(RealSixtMCP(cfg.mcp_url, cfg.mcp_auth_token))
    return MockSixtBackend(latency=cfg.mock_latency)
