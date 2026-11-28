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
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        self._stack = AsyncExitStack()
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else None
        http_client = httpx2.AsyncClient(headers=headers or {})
        try:
            await self._stack.enter_async_context(http_client)
            read, write = await self._stack.enter_async_context(
                streamable_http_client(self.url, http_client=http_client)
            )
            self._session = await self._stack.enter_async_context(ClientSession(read, write))
            await self._session.initialize()
        except BaseException:
            await self._stack.aclose()
            self._stack = None
            self._session = None
            raise

    async def _list_all(self, method_name: str, collection_name: str) -> list:
        from mcp.types import PaginatedRequestParams

        entries = []
        cursor = None
        while True:
            params = PaginatedRequestParams(cursor=cursor) if cursor else None
            result = await getattr(self._session, method_name)(params=params)
            entries.extend(getattr(result, collection_name))
            cursor = getattr(result, "next_cursor", None) or getattr(result, "nextCursor", None)
            if not cursor:
                return entries

    async def list_tools(self) -> list[dict]:
        tools = await self._list_all("list_tools", "tools")
        return [
            {
                "name": t.name,
                "description": t.description,
                "schema": getattr(t, "input_schema", None) or getattr(t, "inputSchema", None),
            }
            for t in tools
        ]

    async def list_resources(self) -> list[dict]:
        resources = await self._list_all("list_resources", "resources")
        return [r.model_dump(mode="json", exclude_none=True) for r in resources]

    async def list_resource_templates(self) -> list[dict]:
        templates = await self._list_all("list_resource_templates", "resource_templates")
        return [r.model_dump(mode="json", exclude_none=True) for r in templates]

    async def list_prompts(self) -> list[dict]:
        prompts = await self._list_all("list_prompts", "prompts")
        return [p.model_dump(mode="json", exclude_none=True) for p in prompts]

    async def read_resource(self, uri: str) -> dict:
        result = await self._session.read_resource(uri)
        return result.model_dump(mode="json", exclude_none=True)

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
