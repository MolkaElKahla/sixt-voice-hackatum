"""Live session registry shared by the WebSocket and REST/SSE APIs.

A journey is one VoiceSession that outlives any single connection: Siri can
create it over REST, the app attaches over WebSocket, the customer comes back
tomorrow and resumes it by id (rehydrated from SQLite).
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import Optional

from .config import Config
from .context import ContextService
from .orchestrator import VoiceSession
from .prompt import DEFAULT_PROFILE
from .sixt import make_backend
from .store import Store

log = logging.getLogger("sessions")


class SessionManager:
    def __init__(self, cfg: Config, llm, store: Store):
        self.cfg, self.llm, self.store = cfg, llm, store
        self.live: dict[str, VoiceSession] = {}
        self._lock = asyncio.Lock()

    def _new(self, session_id: Optional[str], profile: Optional[dict]) -> VoiceSession:
        prof = {**DEFAULT_PROFILE, **(profile or {})}
        if self.cfg.demo_driver:
            prof.setdefault("driver", dict(self.cfg.demo_driver))
        s = VoiceSession(self.llm, make_backend(self.cfg), None, self.cfg, profile=prof, session_id=session_id,
                         context=ContextService(self.cfg), audit=self.store.audit)
        s.on_persist = lambda sess: self.store.save_session(sess.to_state())
        return s

    async def get(self, session_id: str) -> Optional[VoiceSession]:
        async with self._lock:
            if session_id in self.live:
                return self.live[session_id]
            state = self.store.load_session(session_id)
            if state is None:
                return None
            s = self._new(session_id, state.get("profile"))
            s.load_state(state)
            self.live[session_id] = s
            log.info("resumed session %s (stage=%s)", session_id, s.trip.stage)
            return s

    async def create(self, profile: Optional[dict] = None, session_id: Optional[str] = None) -> VoiceSession:
        async with self._lock:
            if session_id:
                existing = self.live.get(session_id)
                if existing:
                    return existing
                state = self.store.load_session(session_id)
                if state is not None:
                    s = self._new(session_id, state.get("profile"))
                    s.load_state(state)
                    self.live[session_id] = s
                    return s
            s = self._new(session_id, profile)
            self.live[s.session_id] = s
        s._persist()
        return s

    async def get_or_create(self, session_id: Optional[str], profile: Optional[dict] = None) -> VoiceSession:
        if session_id:
            s = await self.get(session_id)
            if s:
                return s
        return await self.create(profile, session_id)

    async def tick(self, now: Optional[datetime] = None) -> int:
        """Fire due time-based journey notifications (check-in reminder, return reminder)."""
        now = now or datetime.now()
        fired = 0
        for s in list(self.live.values()):
            for trig in s.tools.journey.due(s.trip, now, s.sent_triggers):
                try:
                    await s.notify(trig)
                    fired += 1
                except Exception:  # noqa: BLE001
                    log.exception("notify %s failed", trig)
        return fired

    async def evict_idle(self, max_idle_s: float = 3600) -> None:
        cutoff = time.time() - max_idle_s
        for sid, s in list(self.live.items()):
            if s.last_active < cutoff and not s._subs:
                self.live.pop(sid, None)
                await s.close()

    async def run_ticker(self, every_s: float = 60) -> None:
        while True:
            await asyncio.sleep(every_s)
            try:
                await self.tick()
                await self.evict_idle()
            except Exception:  # noqa: BLE001
                log.exception("ticker failed")

    async def close_all(self) -> None:
        for s in list(self.live.values()):
            try:
                await s.close()
            except Exception:  # noqa: BLE001
                pass
        self.live.clear()
