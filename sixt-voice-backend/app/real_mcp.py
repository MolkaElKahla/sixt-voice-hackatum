"""Real Sixt MCP client: SKELETON, UNTESTED until we have the server spec.

Same interface as MockSixtMCP: `call_tool(name, args) -> dict`.
Things to confirm once you have the MCP docs:
  1. transport (streamable HTTP vs SSE) and auth (bearer? mTLS? per-user token?)
  2. real tool names + argument schemas -> map them inside `call_tool`
     (the LLM-facing tool names in tools.py stay the same, only this adapter changes)
  3. whether results come back as JSON text or structured content
Requires:  pip install mcp
"""
from __future__ import annotations

import json
from contextlib import AsyncExitStack


class RealSixtMCP:
    known_places: list[str] = []  # fill from a list_branches tool at connect time

    def __init__(self, url: str, token: str = ""):
        self.url, self.token = url, token
        self._stack: AsyncExitStack | None = None
        self._session = None

    async def connect(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client

        self._stack = AsyncExitStack()
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else None
        read, write, _ = await self._stack.enter_async_context(streamablehttp_client(self.url, headers=headers))
        self._session = await self._stack.enter_async_context(ClientSession(read, write))
        await self._session.initialize()

    async def list_tools(self) -> list[dict]:
        res = await self._session.list_tools()
        return [{"name": t.name, "description": t.description, "schema": t.inputSchema} for t in res.tools]

    async def call_tool(self, name: str, args: dict) -> dict:
        # TODO: translate our internal names/args to the real MCP tool names/args here.
        res = await self._session.call_tool(name, args)
        if res.isError:
            return {"error": "".join(getattr(c, "text", "") for c in res.content)[:300]}
        if getattr(res, "structuredContent", None):
            return res.structuredContent
        text = "".join(getattr(c, "text", "") for c in res.content)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return {"text": text}

    async def close(self):
        if self._stack:
            await self._stack.aclose()
