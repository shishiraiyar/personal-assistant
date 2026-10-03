"""What the assistant carries from day to day: three blocks that are always in its prompt, and
named notes that it reads when they're relevant. Every change keeps the previous version."""

import sqlite3
from collections.abc import Callable
from datetime import datetime

from assistant.tags import normalize
from assistant.timeutil import to_iso, utcnow

# Block name -> (heading, character limit).
BLOCKS = {
    "about_me": ("About me", 4000),
    "about_user": ("About the user", 4000),
    "working_memory": ("Working memory", 6000),
}
NOTE_MAX_LENGTH = 6000
NOTE_NAME_MAX_LENGTH = 40
DESCRIPTION_MAX_LENGTH = 100


class Memory:
    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], datetime] = utcnow):
        self.conn = conn
        self.clock = clock

    def blocks(self) -> dict[str, str]:
        stored = {
            row["name"]: row["content"]
            for row in self.conn.execute("SELECT name, content FROM blocks")
        }
        return {name: stored.get(name, "") for name in BLOCKS}

    def rewrite(self, block: str, content: str) -> bool:
        """Replace a whole block. Returns whether it changed."""
        if block not in BLOCKS:
            raise ValueError(f"block must be one of {', '.join(BLOCKS)}")
        heading, limit = BLOCKS[block]
        content = content.strip()
        if len(content) > limit:
            raise ValueError(
                f"{heading} would be {len(content):,} characters; the limit is {limit:,}."
                " Condense it and try again."
            )
        old = self.blocks()[block]
        if content == old:
            return False
        now = to_iso(self.clock())
        with self.conn:
            self.conn.execute(
                "INSERT INTO block_versions (name, content, replaced_at) VALUES (?, ?, ?)",
                (block, old, now),
            )
            self.conn.execute(
                "INSERT INTO blocks (name, content, updated_at) VALUES (?, ?, ?)"
                " ON CONFLICT (name) DO UPDATE"
                " SET content = excluded.content, updated_at = excluded.updated_at",
                (block, content, now),
            )
        return True

    def edit(self, block: str, old_text: str, new_text: str) -> bool:
        """Replace one exact passage of a block. Returns whether it changed."""
        if block not in BLOCKS:
            raise ValueError(f"block must be one of {', '.join(BLOCKS)}")
        content = _replace_once(self.blocks()[block], old_text, new_text, BLOCKS[block][0])
        return self.rewrite(block, content)

    def notes(self) -> list[dict]:
        """Every note's name, description and size, by name."""
        rows = self.conn.execute(
            "SELECT name, description, length(content) AS size FROM notes ORDER BY name"
        )
        return [dict(row) for row in rows]

    def read_note(self, name: str) -> dict:
        name = _note_name(name)
        row = self.conn.execute(
            "SELECT name, description, content FROM notes WHERE name = ?", (name,)
        ).fetchone()
        if row is None:
            raise LookupError(f"There's no note '{name}'. Notes: {self.describe_notes()}.")
        return dict(row)

    def write_note(self, name: str, content: str, description: str | None = None) -> dict:
        """Create a note, or replace an existing one's content (and description, if given)."""
        name = _note_name(name)
        content = content.strip()
        if not content:
            raise ValueError("A note can't be empty; delete it with delete_note instead")
        if len(content) > NOTE_MAX_LENGTH:
            raise ValueError(
                f"Note '{name}' would be {len(content):,} characters; the limit is"
                f" {NOTE_MAX_LENGTH:,}. Condense it or split it into more notes."
            )
        old = self.conn.execute(
            "SELECT description, content FROM notes WHERE name = ?", (name,)
        ).fetchone()
        if description is not None:
            description = _description(description)
        elif old is None:
            raise ValueError(f"A new note needs a description of what '{name}' is for")
        else:
            description = old["description"]

        now = to_iso(self.clock())
        with self.conn:
            if old is None:
                self.conn.execute(
                    "INSERT INTO notes (name, description, content, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (name, description, content, now, now),
                )
            elif (old["description"], old["content"]) != (description, content):
                self._keep_version(name, old["description"], old["content"], now)
                self.conn.execute(
                    "UPDATE notes SET description = ?, content = ?, updated_at = ? WHERE name = ?",
                    (description, content, now, name),
                )
        return {"name": name, "description": description, "size": len(content)}

    def edit_note(self, name: str, old_text: str, new_text: str) -> dict:
        """Replace one exact passage of a note."""
        note = self.read_note(name)
        content = _replace_once(note["content"], old_text, new_text, f"Note '{note['name']}'")
        return self.write_note(note["name"], content)

    def delete_note(self, name: str) -> str:
        """Delete a note (keeping it as a version). Returns its normalised name."""
        note = self.read_note(name)
        now = to_iso(self.clock())
        with self.conn:
            self._keep_version(note["name"], note["description"], note["content"], now)
            self.conn.execute("DELETE FROM notes WHERE name = ?", (note["name"],))
        return note["name"]

    def describe_notes(self) -> str:
        return ", ".join(note["name"] for note in self.notes()) or "none yet"

    def _keep_version(self, name: str, description: str, content: str, now: str) -> None:
        self.conn.execute(
            "INSERT INTO note_versions (name, description, content, replaced_at)"
            " VALUES (?, ?, ?, ?)",
            (name, description, content, now),
        )


def _replace_once(text: str, old_text: str, new_text: str, where: str) -> str:
    if not text:
        raise ValueError(f"{where} is empty, so there's nothing to replace; write it whole")
    if not old_text:
        raise ValueError("old_text must not be empty")
    count = text.count(old_text)
    if count == 0:
        raise ValueError(f"{where} doesn't contain old_text; copy the passage exactly")
    if count > 1:
        raise ValueError(
            f"old_text appears {count} times in {where}; include more of the surrounding text"
            " so it matches once"
        )
    return text.replace(old_text, new_text, 1)


def _note_name(name: str) -> str:
    return normalize(name, kind="Note", max_length=NOTE_NAME_MAX_LENGTH)


def _description(description: str) -> str:
    description = " ".join(description.split())
    if not description:
        raise ValueError("A note's description must not be empty")
    if len(description) > DESCRIPTION_MAX_LENGTH:
        raise ValueError(
            f"A note's description must be at most {DESCRIPTION_MAX_LENGTH} characters"
        )
    return description
