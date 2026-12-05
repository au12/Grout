"""The library and download queue, kept in SQLite under the data folder."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL DEFAULT '',
  owner TEXT NOT NULL DEFAULT '',
  width INTEGER NOT NULL DEFAULT 0,
  height INTEGER NOT NULL DEFAULT 0,
  state TEXT NOT NULL DEFAULT 'queued',
  options TEXT NOT NULL DEFAULT '{}',
  info TEXT NOT NULL DEFAULT '{}',
  progress TEXT NOT NULL DEFAULT '{}',
  outputs TEXT NOT NULL DEFAULT '[]',
  dir TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  auth TEXT,
  created REAL NOT NULL,
  updated REAL NOT NULL,
  finished REAL,
  position REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS items_state ON items(state, position);
"""
JSON_FIELDS = {"options": {}, "info": {}, "progress": {}, "outputs": []}
STATES = ("queued", "running", "paused", "done", "error")


class Store:
    def __init__(self, path: Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self.lock = threading.RLock()

    def _row(self, r: sqlite3.Row | None) -> dict | None:
        if r is None:
            return None
        d = dict(r)
        for k, default in JSON_FIELDS.items():
            try:
                d[k] = json.loads(d[k]) if d[k] else default
            except (TypeError, json.JSONDecodeError):
                d[k] = default
        return d

    def get(self, gid: int) -> dict | None:
        with self.lock:
            return self._row(self.db.execute("SELECT * FROM items WHERE id=?", (gid,)).fetchone())

    def list(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM items ORDER BY position, created").fetchall()
        return [self._row(r) for r in rows]

    def add(self, gid: int, *, name: str = "", owner: str = "", width: int = 0, height: int = 0,
            options: dict | None = None, info: dict | None = None, auth: str | None = None) -> dict:
        now = time.time()
        with self.lock:
            existing = self.get(gid)
            if existing:
                self.update(gid, state="queued", options=options or existing["options"], error="",
                            position=now, **({"info": info} if info else {}),
                            **({"name": name, "owner": owner, "width": width, "height": height} if name else {}))
            else:
                self.db.execute(
                    "INSERT INTO items (id, name, owner, width, height, state, options, info, auth, created, updated,"
                    " position) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (gid, name, owner, width, height, "queued", json.dumps(options or {}), json.dumps(info or {}),
                     auth, now, now, now))
            return self.get(gid)

    def update(self, gid: int, **fields) -> None:
        if not fields:
            return
        cols, vals = [], []
        for k, v in fields.items():
            cols.append(f"{k}=?")
            vals.append(json.dumps(v) if k in JSON_FIELDS else v)
        cols.append("updated=?")
        vals.append(time.time())
        with self.lock:
            self.db.execute(f"UPDATE items SET {', '.join(cols)} WHERE id=?", (*vals, gid))

    def delete(self, gid: int) -> None:
        with self.lock:
            self.db.execute("DELETE FROM items WHERE id=?", (gid,))

    def next_queued(self, exclude=()) -> dict | None:
        with self.lock:
            rows = self.db.execute("SELECT * FROM items WHERE state='queued' ORDER BY position, created").fetchall()
        for r in rows:
            if r["id"] not in exclude:
                return self._row(r)
        return None

    def reset_running(self) -> None:
        with self.lock:
            self.db.execute("UPDATE items SET state='queued' WHERE state='running'")
