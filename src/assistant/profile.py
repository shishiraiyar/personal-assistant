import sqlite3
from collections.abc import Callable
from datetime import datetime

from assistant.timeutil import to_iso, utcnow

SECTIONS = ("assistant", "user")
MAX_LENGTH = 1000


class Profile:
    """Two short text blocks, about the assistant and about the user, sent with every prompt."""

    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], datetime] = utcnow):
        self.conn = conn
        self.clock = clock

    def get(self) -> dict[str, str | None]:
        rows = self.conn.execute("SELECT section, content FROM profile").fetchall()
        stored = {row["section"]: row["content"] for row in rows}
        return {section: stored.get(section) for section in SECTIONS}

    def update(self, section: str, content: str) -> None:
        """Replace a whole block; empty content clears it."""
        if section not in SECTIONS:
            raise ValueError(f"section must be one of {', '.join(SECTIONS)}")
        content = content.strip()
        if len(content) > MAX_LENGTH:
            raise ValueError(
                f"The {section} block is {len(content)} characters; the limit is {MAX_LENGTH}."
                " Shorten it and try again."
            )
        with self.conn:
            if content:
                self.conn.execute(
                    "INSERT INTO profile (section, content, updated_at) VALUES (?, ?, ?)"
                    " ON CONFLICT (section) DO UPDATE"
                    " SET content = excluded.content, updated_at = excluded.updated_at",
                    (section, content, to_iso(self.clock())),
                )
            else:
                self.conn.execute("DELETE FROM profile WHERE section = ?", (section,))
