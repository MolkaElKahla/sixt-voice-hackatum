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
from typing import Any

import httpx

log = logging.getLogger("real_mcp")


class RealSixtMCP:
    def __init__(self, url: str, token: str = ""):
        self.url = (url or "").strip()
        self.token = token or ""
        self.known_places: list[str] = []
        self._session: Any = None
        self._runner: asyncio.Task[None] | None = None
        self._stop: asyncio.Event | None = None
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ connection
    async def connect(self) -> None:
        if not self.url:
            raise ValueError("RealSixtMCP requires a non-empty url")
        loop = asyncio.get_running_loop()
        ready: asyncio.Future[bool] = loop.create_future()
        stop = asyncio.Event()
        self._stop = stop
        self._runner = asyncio.create_task(self._run(ready, stop), name="mcp-connection")
        await ready  # raises if the connection failed

    async def _run(self, ready: asyncio.Future[bool], stop: asyncio.Event) -> None:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        token = self.token.strip()
        headers = (
            {"Authorization": token if token.lower().startswith("bearer ") else f"Bearer {token}"}
            if token
            else {}
        )
        try:
            async with AsyncExitStack() as stack:
                http_client = httpx.AsyncClient(headers=headers, timeout=60.0)
                await stack.enter_async_context(http_client)
                transport = await stack.enter_async_context(
                    streamable_http_client(self.url, http_client=http_client)
                )
                read, write = transport[0], transport[1]
                session = await stack.enter_async_context(ClientSession(read, write))
                await session.initialize()
                self._session = session
                if not ready.done():
                    ready.set_result(True)
                await stop.wait()
        except asyncio.CancelledError:
            if not ready.done():
                ready.cancel()
            raise
        except Exception as e:
            if not ready.done():
                ready.set_exception(e)
            else:
                log.warning("MCP connection ended: %s", e)
        finally:
            self._session = None

    async def _ensure(self) -> None:
        if self._session is None or self._runner is None or self._runner.done():
            await self.close()
            await self.connect()

    async def close(self) -> None:
        stop = self._stop
        runner = self._runner
        self._stop = None
        self._runner = None
        self._session = None

        if stop is not None:
            stop.set()
        if runner is not None:
            try:
                await asyncio.wait_for(asyncio.shield(runner), timeout=5.0)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                if not runner.done():
                    runner.cancel()
                    try:
                        await runner
                    except asyncio.CancelledError:
                        pass
                    except Exception:  # noqa: BLE001
                        pass

    # ------------------------------------------------------------------ listing
    async def _list_all(self, method_name: str, collection_name: str) -> list[Any]:
        from mcp.types import PaginatedRequestParams

        async with self._lock:
            await self._ensure()
            session = self._session

        entries: list[Any] = []
        cursor: str | None = None
        while True:
            params = PaginatedRequestParams(cursor=cursor) if cursor else None
            result = await getattr(session, method_name)(params=params)
            entries.extend(getattr(result, collection_name) or [])
            cursor = getattr(result, "next_cursor", None) or getattr(result, "nextCursor", None)
            if not cursor:
                return entries

    async def list_tools(self) -> list[dict[str, Any]]:
        tools = await self._list_all("list_tools", "tools")
        return [
            {
                "name": t.name,
                "description": t.description,
                "schema": getattr(t, "input_schema", None) or getattr(t, "inputSchema", None),
            }
            for t in tools
        ]

    async def list_resources(self) -> list[dict[str, Any]]:
        resources = await self._list_all("list_resources", "resources")
        return [r.model_dump(mode="json", exclude_none=True) for r in resources]

    async def list_resource_templates(self) -> list[dict[str, Any]]:
        templates = await self._list_all("list_resource_templates", "resource_templates")
        return [r.model_dump(mode="json", exclude_none=True) for r in templates]

    async def list_prompts(self) -> list[dict[str, Any]]:
        prompts = await self._list_all("list_prompts", "prompts")
        return [p.model_dump(mode="json", exclude_none=True) for p in prompts]

    async def read_resource(self, uri: str) -> dict[str, Any]:
        async with self._lock:
            await self._ensure()
            session = self._session
        result = await session.read_resource(uri)
        return result.model_dump(mode="json", exclude_none=True)

    # ------------------------------------------------------------------ tools
    @staticmethod
    def _decode(res: Any) -> dict[str, Any]:
        is_error = getattr(res, "is_error", None)
        if is_error is None:
            is_error = getattr(res, "isError", False)
        content = getattr(res, "content", None) or []
        text = "".join(getattr(c, "text", "") or "" for c in content)
        if is_error:
            return {"error": (text[:600] if text else "tool error")}
        structured = getattr(res, "structured_content", None)
        if structured is None:
            structured = getattr(res, "structuredContent", None)
        if isinstance(structured, dict) and structured:
            return structured
        if text:
            try:
                out = json.loads(text)
                return out if isinstance(out, dict) else {"result": out}
            except json.JSONDecodeError:
                return {"text": text}
        return {}

    async def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        safe_args = args if isinstance(args, dict) else {}
        for attempt in (1, 2):
            try:
                async with self._lock:
                    await self._ensure()
                    session = self._session
                res = await session.call_tool(name, safe_args)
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