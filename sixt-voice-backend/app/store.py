"""Persistence: sessions (trip + conversation) and an audit trail of consequential actions.

SQLite via the standard library; STORE_PATH=":memory:" for tests.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY, created REAL, updated REAL, state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, ts REAL, action TEXT, args TEXT, result TEXT
);
CREATE INDEX IF NOT EXISTS audit_session ON audit(session_id);
"""


class Store:
    def __init__(self, path: str = "data/journey.db"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()

    def save_session(self, state: dict) -> None:
        now = time.time()
        blob = json.dumps(state, ensure_ascii=False, default=str)
        with self._lock:
            self._db.execute(
                "INSERT INTO sessions(id, created, updated, state) VALUES(?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET updated=excluded.updated, state=excluded.state",
                (state["session_id"], now, now, blob))
            self._db.commit()

    def load_session(self, session_id: str) -> Optional[dict]:
        with self._lock:
            row = self._db.execute("SELECT state FROM sessions WHERE id=?", (session_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def list_sessions(self, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT id, updated FROM sessions ORDER BY updated DESC LIMIT ?",
                                    (limit,)).fetchall()
        return [{"session_id": r[0], "updated": r[1]} for r in rows]

    def audit(self, session_id: str, action: str, args: dict, result: dict) -> None:
        with self._lock:
            self._db.execute("INSERT INTO audit(session_id, ts, action, args, result) VALUES(?,?,?,?,?)",
                             (session_id, time.time(), action, json.dumps(args, default=str),
                              json.dumps(result, default=str)))
            self._db.commit()

    def audit_log(self, session_id: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT ts, action, args, result FROM audit WHERE session_id=? ORDER BY id",
                                    (session_id,)).fetchall()
        return [{"ts": r[0], "action": r[1], "args": json.loads(r[2]), "result": json.loads(r[3])} for r in rows]
