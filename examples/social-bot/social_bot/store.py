"""SQLite state: drafts, processed events, reply rate limiting."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id TEXT NOT NULL,
    topic TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    image_url TEXT NOT NULL DEFAULT '',
    platforms TEXT NOT NULL,
    publish_at REAL NOT NULL,
    texts TEXT NOT NULL,
    status TEXT NOT NULL,
    control_message_id INTEGER,
    results TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS drafts_plan ON drafts(plan_id);
CREATE TABLE IF NOT EXISTS seen (
    platform TEXT NOT NULL,
    item_id TEXT NOT NULL,
    PRIMARY KEY (platform, item_id)
);
CREATE TABLE IF NOT EXISTS auto_replies (at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

# pending -> approved -> publishing -> published | failed ; pending -> rejected
STATUSES = {"pending", "approved", "publishing", "published", "failed", "rejected"}


@dataclass
class Draft:
    id: int
    plan_id: str
    topic: str
    notes: str
    image_url: str
    platforms: list[str]
    publish_at: float
    texts: dict[str, str]
    status: str
    control_message_id: int | None
    results: dict[str, str]


class Store:
    def __init__(self, path: Path | str):
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)

    def _row(self, row: sqlite3.Row) -> Draft:
        return Draft(
            id=row["id"],
            plan_id=row["plan_id"],
            topic=row["topic"],
            notes=row["notes"],
            image_url=row["image_url"],
            platforms=json.loads(row["platforms"]),
            publish_at=row["publish_at"],
            texts=json.loads(row["texts"]),
            status=row["status"],
            control_message_id=row["control_message_id"],
            results=json.loads(row["results"]),
        )

    def add_draft(self, plan_id: str, topic: str, notes: str, image_url: str,
                  platforms: list[str], publish_at: float, texts: dict[str, str]) -> Draft:
        with self._lock, self._db:
            cur = self._db.execute(
                "INSERT INTO drafts (plan_id, topic, notes, image_url, platforms, publish_at, texts, status, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                (plan_id, topic, notes, image_url, json.dumps(platforms), publish_at,
                 json.dumps(texts, ensure_ascii=False), time.time()),
            )
            draft_id = cur.lastrowid
        return self.get_draft(draft_id)

    def get_draft(self, draft_id: int) -> Draft | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
        return self._row(row) if row else None

    def draft_by_control_message(self, message_id: int) -> Draft | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM drafts WHERE control_message_id = ?", (message_id,)
            ).fetchone()
        return self._row(row) if row else None

    def has_plan_item(self, plan_id: str) -> bool:
        with self._lock:
            row = self._db.execute(
                "SELECT 1 FROM drafts WHERE plan_id = ? AND status != 'rejected'", (plan_id,)
            ).fetchone()
        return row is not None

    def due_approved(self, now: float) -> list[Draft]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM drafts WHERE status = 'approved' AND publish_at <= ? ORDER BY publish_at",
                (now,),
            ).fetchall()
        return [self._row(r) for r in rows]

    def set_status(self, draft_id: int, status: str, *, expected: str | None = None) -> bool:
        """Change status; with ``expected`` it is a compare-and-set (False if it lost the race)."""
        if status not in STATUSES:
            raise ValueError(status)
        with self._lock, self._db:
            if expected is None:
                cur = self._db.execute("UPDATE drafts SET status = ? WHERE id = ?", (status, draft_id))
            else:
                cur = self._db.execute(
                    "UPDATE drafts SET status = ? WHERE id = ? AND status = ?", (status, draft_id, expected)
                )
            return cur.rowcount == 1

    def set_control_message(self, draft_id: int, message_id: int) -> None:
        with self._lock, self._db:
            self._db.execute("UPDATE drafts SET control_message_id = ? WHERE id = ?", (message_id, draft_id))

    def set_results(self, draft_id: int, results: dict[str, str]) -> None:
        with self._lock, self._db:
            self._db.execute(
                "UPDATE drafts SET results = ? WHERE id = ?", (json.dumps(results, ensure_ascii=False), draft_id)
            )

    def mark_seen(self, platform: str, item_id: str) -> bool:
        """Return True the first time an item is seen, False on repeats."""
        with self._lock, self._db:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO seen (platform, item_id) VALUES (?, ?)", (platform, str(item_id))
            )
            return cur.rowcount == 1

    def take_reply_slot(self, limit_per_hour: int, now: float | None = None) -> bool:
        """Rate-limit automatic replies so a spam wave cannot make the bot flood."""
        now = time.time() if now is None else now
        with self._lock, self._db:
            self._db.execute("DELETE FROM auto_replies WHERE at < ?", (now - 3600,))
            (count,) = self._db.execute("SELECT COUNT(*) FROM auto_replies").fetchone()
            if count >= limit_per_hour:
                return False
            self._db.execute("INSERT INTO auto_replies (at) VALUES (?)", (now,))
            return True

    def get_kv(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_kv(self, key: str, value: str) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)", (key, value))
