"""The permanent conversation log. "Today's conversation" is everything logged since the last
successful dream; it's what the chat assistant sees, and it survives restarts."""

import json
import sqlite3
from collections.abc import Callable
from datetime import datetime

from assistant.db import transaction
from assistant.timeutil import to_iso, utcnow

_LAST_CUTOFF = (
    "COALESCE((SELECT cutoff_log_id FROM dreams WHERE status = 'ok' ORDER BY id DESC LIMIT 1), 0)"
)


class Conversation:
    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], datetime] = utcnow):
        self.conn = conn
        self.clock = clock

    def append(self, messages: list[dict]) -> None:
        """Log chat messages (user, assistant with or without tool calls, tool results)."""
        now = to_iso(self.clock())
        with transaction(self.conn):
            self.conn.executemany(
                "INSERT INTO conversation_log (at, role, content, tool_calls, tool_call_id)"
                " VALUES (?, ?, ?, ?, ?)",
                [
                    (
                        now,
                        message["role"],
                        message.get("content"),
                        json.dumps(message["tool_calls"]) if "tool_calls" in message else None,
                        message.get("tool_call_id"),
                    )
                    for message in messages
                ],
            )

    def today(self) -> list[dict]:
        """Today's conversation as chat messages, built exactly as they were logged so the
        provider can serve the unchanged start of every request from its cache."""
        return [_message(row) for row in self.rows()]

    def rows(self, up_to: int | None = None) -> list[sqlite3.Row]:
        """Today's log rows, oldest first, optionally only up to a log id."""
        limit, params = ("", ()) if up_to is None else (" AND id <= ?", (up_to,))
        return self.conn.execute(
            "SELECT id, at, role, content, tool_calls, tool_call_id FROM conversation_log"
            f" WHERE id > {_LAST_CUTOFF}{limit} ORDER BY id",
            params,
        ).fetchall()

    def last_id(self) -> int:
        return self.conn.execute("SELECT COALESCE(MAX(id), 0) FROM conversation_log").fetchone()[0]

    def user_messages_before(self, moment: datetime) -> bool:
        """Whether today's conversation has a user message from before this moment."""
        row = self.conn.execute(
            "SELECT 1 FROM conversation_log"
            f" WHERE id > {_LAST_CUTOFF} AND role = 'user' AND at < ? LIMIT 1",
            (to_iso(moment),),
        ).fetchone()
        return row is not None

    def last_dream_started(self) -> datetime | None:
        row = self.conn.execute(
            "SELECT started_at FROM dreams WHERE status = 'ok' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return datetime.fromisoformat(row[0]) if row else None

    def record_dream(
        self,
        started: datetime,
        cutoff: int,
        ok: bool,
        summary: str | None = None,
        error: str | None = None,
    ) -> None:
        """Record a dream. A successful one ends today's conversation at the cutoff."""
        with self.conn:
            self.conn.execute(
                "INSERT INTO dreams"
                " (started_at, finished_at, status, cutoff_log_id, summary, error)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    to_iso(started),
                    to_iso(self.clock()),
                    "ok" if ok else "failed",
                    cutoff,
                    summary,
                    error,
                ),
            )


def _message(row: sqlite3.Row) -> dict:
    # Key order matches how the agent builds messages, so a rebuilt history is identical.
    if row["role"] == "tool":
        return {"role": "tool", "tool_call_id": row["tool_call_id"], "content": row["content"]}
    if row["tool_calls"] is not None:
        return {
            "role": row["role"],
            "content": row["content"],
            "tool_calls": json.loads(row["tool_calls"]),
        }
    return {"role": row["role"], "content": row["content"]}
