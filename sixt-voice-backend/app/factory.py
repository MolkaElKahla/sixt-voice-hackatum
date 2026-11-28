from __future__ import annotations

from .config import Config
from .mock_mcp import MockSixtMCP


async def make_mcp(cfg: Config):
    if cfg.mcp_mode == "real":
        from .real_mcp import RealSixtMCP

        mcp = RealSixtMCP(cfg.mcp_url, cfg.mcp_auth_token)
        await mcp.connect()
        return mcp
    return MockSixtMCP(latency=cfg.mock_latency)
