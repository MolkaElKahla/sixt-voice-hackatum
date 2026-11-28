"""LLM-facing tools.

Design rules:
  * The draft is the source of truth. Tools read their parameters from it, so
    the model can't "forget" or mis-copy slots into a search call.
  * There is NO confirm tool. The LLM can go as far as create_draft_booking;
    confirming is a UI action handled by VoiceSession.confirm().
"""
from __future__ import annotations

import logging

from .context import ContextService
from .models import BookingDraft

log = logging.getLogger("tools")

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "update_booking_draft",
            "description": (
                "Write what the user just told you into the booking draft. Call this FIRST whenever the user gives "
                "any booking information, in the same turn, before replying. Only include fields that are new or "
                "changed. Dates are ISO 8601 local time, e.g. 2026-12-04T10:00."),
            "parameters": {
                "type": "object",
                "properties": {
                    "pickup_location": {"type": "string", "description": "Branch or city, e.g. 'Munich Airport'"},
                    "dropoff_location": {"type": "string", "description": "Only if different from pickup"},
                    "pickup_at": {"type": "string"},
                    "dropoff_at": {"type": "string"},
                    "vehicle_class": {"type": "string", "description": "Compact, SUV, Premium, Convertible, Electric, Van"},
                    "transmission": {"type": "string", "enum": ["automatic", "manual"]},
                    "driver_age": {"type": "integer"},
                    "passengers": {"type": "integer"},
                    "add_extras": {"type": "array", "items": {"type": "string"},
                                   "description": "snow_chains, roof_box, extra_driver, child_seat, navigation, full_coverage"},
                    "remove_extras": {"type": "array", "items": {"type": "string"}},
                    "trip": {
                        "type": "object",
                        "description": "Trip vibe inferred from the conversation",
                        "properties": {
                            "purpose": {"type": "string"}, "vibe": {"type": "string"},
                            "party": {"type": "string"}, "luggage": {"type": "string"},
                            "notes": {"type": "array", "items": {"type": "string"}},
                        },
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_trip_context",
            "description": ("Weather and road conditions for the trip. Defaults to the draft's destination and pickup "
                            "date, so usually call with no arguments. Use it before recommending a car."),
            "parameters": {"type": "object", "properties": {
                "destination": {"type": "string"}, "date": {"type": "string", "description": "YYYY-MM-DD"},
                "origin": {"type": "string"}}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_vehicles",
            "description": ("Search available cars. Takes NO parameters: it uses the booking draft. Requires pickup "
                            "location, pickup time and return time in the draft."),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_quote",
            "description": "Price one offer from the last search, with the extras you decided on.",
            "parameters": {"type": "object", "properties": {
                "offer_id": {"type": "string"},
                "extras": {"type": "array", "items": {"type": "string"}}}, "required": ["offer_id"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_draft_booking",
            "description": ("Create the draft booking from the current quote. After this, tell the user to review it "
                            "and tap Confirm. You cannot confirm or pay."),
            "parameters": {"type": "object", "properties": {}},
        },
    },
]

LLM_TOOL_NAMES = {t["function"]["name"] for t in TOOL_SCHEMAS}
PARALLEL_SAFE = {"search_vehicles", "get_trip_context"}
SLOW_TOOLS = {"search_vehicles", "get_quote", "create_draft_booking", "get_trip_context"}


class ToolRuntime:
    def __init__(self, draft: BookingDraft, mcp, context: ContextService, profile: dict,
                 remote_mcp: bool | None = None):
        self.draft, self.mcp, self.context, self.profile = draft, mcp, context, profile
        self._offer_ids: set[str] = set()
        self._remote_tools: dict[str, dict] | None = None
        self._uses_remote_mcp = remote_mcp if remote_mcp is not None else callable(getattr(mcp, "list_tools", None))

    @property
    def uses_remote_mcp(self) -> bool:
        return self._uses_remote_mcp

    async def llm_schemas(self) -> list[dict]:
        if not self.uses_remote_mcp:
            return TOOL_SCHEMAS
        if self._remote_tools is None:
            self._remote_tools = {tool["name"]: tool for tool in await self.mcp.list_tools()}
        return [
            {"type": "function", "function": {
                "name": name,
                "description": tool.get("description") or "",
                "parameters": tool.get("schema") or {"type": "object", "properties": {}},
            }}
            for name, tool in self._remote_tools.items()
        ]

    async def call(self, name: str, args: dict) -> dict:
        if self.uses_remote_mcp:
            if self._remote_tools is None:
                await self.llm_schemas()
            if name not in self._remote_tools:
                return {"error": f"unknown MCP tool '{name}'"}
            try:
                return await self.mcp.call_tool(name, args or {})
            except Exception as e:  # noqa: BLE001
                log.exception("MCP tool %s failed", name)
                return {"error": f"{type(e).__name__}: {e}"}
        if name not in LLM_TOOL_NAMES:
            return {"error": f"unknown tool '{name}'"}
        handler = getattr(self, f"_t_{name}")
        try:
            return await handler(**(args or {}))
        except TypeError as e:
            return {"error": f"bad arguments: {e}"}
        except Exception as e:  # noqa: BLE001
            log.exception("tool %s failed", name)
            return {"error": f"{type(e).__name__}: {e}"}

    # ------------------------------------------------------------------
    async def _t_update_booking_draft(self, **fields):
        res = self.draft.apply(fields)
        return {**res, "missing": self.draft.missing(), "draft": self.draft.prompt_view()}

    async def _t_get_trip_context(self, destination=None, date=None, origin=None, **_):
        d = self.draft
        destination = destination or d.dropoff_location or d.pickup_location
        date = date or (d.pickup_at or "")[:10]
        if not destination or not date:
            return {"error": "need a destination and a date; update the draft first"}
        origin = origin or (d.pickup_location if destination != d.pickup_location else None)
        return await self.context.trip_context(destination, date, origin=origin, depart_at=d.pickup_at)

    async def _t_search_vehicles(self, **_):
        d = self.draft
        if d.missing():
            return {"error": f"cannot search yet, missing: {d.missing()}"}
        res = await self.mcp.call_tool("search_vehicles", {
            "pickup_location": d.pickup_location,
            "dropoff_location": d.dropoff_location,
            "pickup_at": d.pickup_at,
            "dropoff_at": d.dropoff_at,
            "vehicle_class": d.vehicle_class,
            "preferred_class": self.profile.get("preferred_class"),
            "transmission": d.transmission or self.profile.get("transmission"),
            "driver_age": d.driver_age or self.profile.get("driver_age"),
        })
        for o in res.get("offers", []):
            self._offer_ids.add(o["offer_id"])
        return res

    async def _t_get_quote(self, offer_id, extras=None, **_):
        if offer_id not in self._offer_ids:
            return {"error": "offer_id not from the latest search; call search_vehicles first"}
        extras = extras if extras is not None else list(self.draft.extras)
        q = await self.mcp.call_tool("get_quote", {"offer_id": offer_id, "extras": extras})
        if "error" in q:
            return q
        self.draft.selected_offer_id = offer_id
        self.draft.quote = q
        self.draft.extras = list(extras)
        self.draft.status = "quoted"
        return {k: q[k] for k in ("quote_id", "total", "currency", "lines", "free_cancellation", "offer_summary")}

    async def _t_create_draft_booking(self, **_):
        d = self.draft
        if d.status not in ("quoted", "awaiting_confirmation") or not d.quote:
            return {"error": "no quote yet; call get_quote first"}
        res = await self.mcp.call_tool("create_draft_booking", {
            "quote_id": d.quote["quote_id"], "driver_age": d.driver_age or self.profile.get("driver_age")})
        if "error" in res:
            return res
        d.draft_booking_id = res["draft_booking_id"]
        d.status = "awaiting_confirmation"
        return {**res, "next": "Tell the user to review the booking and tap Confirm. You cannot confirm it."}
