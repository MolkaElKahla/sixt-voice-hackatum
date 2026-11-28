"""Low-level client for the real Sixt MCP server (Streamable HTTP, MCP 2.x).

`call_tool(name, args) -> dict` with the server's own tool names. The domain
translation (SuggestLocations -> SelectLocation -> GetOffers -> ...) lives in
`app/sixt/real.py`; this module only moves JSON.

The connection's async contexts (anyio task groups) must be entered and exited
in the same task, but our sessions are used from many tasks (WebSocket turns,
REST requests). So a dedicated runner task owns the connection for its whole
life and `close()` just signals it.
"""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import AsyncExitStack

log = logging.getLogger("real_mcp")


class RealSixtMCP:
    known_places: list[str] = []

    def __init__(self, url: str, token: str = ""):
        self.url, self.token = url, token
        self._session = None
        self._runner: asyncio.Task | None = None
        self._stop: asyncio.Event | None = None
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ connection
    async def connect(self) -> None:
        loop = asyncio.get_running_loop()
        ready: asyncio.Future = loop.create_future()
        self._stop = asyncio.Event()
        self._runner = asyncio.create_task(self._run(ready, self._stop), name="mcp-connection")
        await ready  # raises if the connection failed

    async def _run(self, ready: asyncio.Future, stop: asyncio.Event) -> None:
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        try:
            async with AsyncExitStack() as stack:
                http_client = httpx2.AsyncClient(headers=headers, timeout=60)
                await stack.enter_async_context(http_client)
                read, write = await stack.enter_async_context(
                    streamable_http_client(self.url, http_client=http_client))
                session = await stack.enter_async_context(ClientSession(read, write))
                await session.initialize()
                self._session = session
                ready.set_result(True)
                await stop.wait()
        except BaseException as e:  # noqa: BLE001
            if not ready.done():
                ready.set_exception(e if isinstance(e, Exception) else RuntimeError(str(e)))
            elif not isinstance(e, asyncio.CancelledError):
                log.warning("MCP connection ended: %s", e)
        finally:
            self._session = None

    async def _ensure(self) -> None:
        if self._session is None or self._runner is None or self._runner.done():
            await self.close()
            await self.connect()

    async def close(self) -> None:
        if self._stop is not None:
            self._stop.set()
        if self._runner is not None:
            try:
                await asyncio.wait_for(asyncio.shield(self._runner), timeout=5)
            except BaseException:  # noqa: BLE001
                self._runner.cancel()
        self._runner, self._stop, self._session = None, None, None

    # ------------------------------------------------------------------ listing
    async def _list_all(self, method_name: str, collection_name: str) -> list:
        from mcp.types import PaginatedRequestParams

        await self._ensure()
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
        await self._ensure()
        result = await self._session.read_resource(uri)
        return result.model_dump(mode="json", exclude_none=True)

    # ------------------------------------------------------------------ tools
    @staticmethod
    def _decode(res) -> dict:
        is_error = getattr(res, "is_error", None)
        if is_error is None:
            is_error = getattr(res, "isError", False)
        text = "".join(getattr(c, "text", "") or "" for c in (res.content or []))
        if is_error:
            return {"error": text[:600] or "tool error"}
        structured = getattr(res, "structured_content", None)
        if structured is None:
            structured = getattr(res, "structuredContent", None)
        if structured:
            return structured
        try:
            out = json.loads(text)
            return out if isinstance(out, dict) else {"result": out}
        except json.JSONDecodeError:
            return {"text": text}

    async def call_tool(self, name: str, args: dict) -> dict:
        for attempt in (1, 2):
            try:
                async with self._lock:  # only (re)connecting is serialized; calls may run concurrently
                    await self._ensure()
                    session = self._session
                res = await session.call_tool(name, args)
                return self._decode(res)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                if attempt == 2:
                    log.warning("MCP %s failed: %s", name, e)
                    return {"error": f"Sixt service unavailable: {type(e).__name__}: {e}"[:400]}
                log.info("MCP %s failed (%s); reconnecting once", name, e)
                async with self._lock:
                    await self.close()
        return {"error": "unreachable"}
