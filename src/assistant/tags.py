import sqlite3
import unicodedata
from collections.abc import Callable, Iterable
from datetime import datetime

from assistant.timeutil import to_iso, utcnow

MAX_LENGTH = 30
MAX_PER_TODO = 10


def normalize(name: str) -> str:
    """ "#Travel Plans" -> "travel-plans". Raises ValueError for anything else invalid."""
    tag = "-".join(name.strip().removeprefix("#").lower().split())
    if not tag:
        raise ValueError("Tag name must not be empty")
    if len(tag) > MAX_LENGTH:
        raise ValueError(f"Tag {tag!r} is longer than {MAX_LENGTH} characters")
    if not all(part and all(map(_word_character, part)) for part in tag.split("-")):
        raise ValueError(
            f"Tag {tag!r} is invalid; use letters and digits, with hyphens between words"
        )
    return tag


def _word_character(ch: str) -> bool:
    # Combining marks count too, so words in scripts like Kannada or Devanagari are valid.
    return ch.isalnum() or unicodedata.category(ch).startswith("M")


class Tags:
    """Tags exist on their own, from creation until deletion, whatever happens to todos."""

    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], datetime] = utcnow):
        self.conn = conn
        self.clock = clock

    def names(self) -> list[str]:
        return [row[0] for row in self.conn.execute("SELECT name FROM tags ORDER BY name")]

    def create(self, name: str) -> str:
        tag = normalize(name)
        if self._find(tag) is not None:
            raise ValueError(f"Tag '{tag}' already exists")
        with self.conn:
            self.conn.execute(
                "INSERT INTO tags (name, created_at) VALUES (?, ?)", (tag, to_iso(self.clock()))
            )
        return tag

    def rename(self, name: str, new_name: str) -> dict:
        """Rename a tag. Renaming onto an existing tag merges the two."""
        old_id, old = self.require(name)
        new = normalize(new_name)
        if new == old:
            raise ValueError(f"Tag '{old}' already has that name")
        target = self._find(new)
        with self.conn:
            if target is None:
                self.conn.execute("UPDATE tags SET name = ? WHERE id = ?", (new, old_id))
            else:
                # INSERT OR IGNORE skips todos that already have the target tag.
                self.conn.execute(
                    "INSERT OR IGNORE INTO todo_tags (todo_id, tag_id)"
                    " SELECT todo_id, ? FROM todo_tags WHERE tag_id = ?",
                    (target, old_id),
                )
                self.conn.execute("DELETE FROM todo_tags WHERE tag_id = ?", (old_id,))
                self.conn.execute("DELETE FROM tags WHERE id = ?", (old_id,))
        return {"renamed": old, "to": new, "merged": target is not None}

    def delete(self, name: str) -> int:
        """Delete a tag and remove it from every todo. Returns how many todos lost it."""
        tag_id, _ = self.require(name)
        untagged = self.conn.execute(
            "SELECT COUNT(*) FROM todo_tags JOIN todos ON todos.id = todo_tags.todo_id"
            " WHERE tag_id = ? AND todos.deleted_at IS NULL",
            (tag_id,),
        ).fetchone()[0]
        with self.conn:
            self.conn.execute("DELETE FROM todo_tags WHERE tag_id = ?", (tag_id,))
            self.conn.execute("DELETE FROM tags WHERE id = ?", (tag_id,))
        return untagged

    def require(self, name: str) -> tuple[int, str]:
        """The id and normalised name of an existing tag; LookupError if there's no such tag."""
        tag = normalize(name)
        tag_id = self._find(tag)
        if tag_id is None:
            raise LookupError(f"There's no tag '{tag}'. Tags: {self.describe()}.")
        return tag_id, tag

    def ids_for(self, names: Iterable[str]) -> list[int]:
        """Ids for a todo's tags. Every tag must already exist."""
        tags = sorted({normalize(name) for name in names})
        if len(tags) > MAX_PER_TODO:
            raise ValueError(f"A todo can have at most {MAX_PER_TODO} tags")
        return [self.require(tag)[0] for tag in tags]

    def describe(self) -> str:
        return ", ".join(self.names()) or "none yet"

    def _find(self, tag: str) -> int | None:
        row = self.conn.execute("SELECT id FROM tags WHERE name = ?", (tag,)).fetchone()
        return row[0] if row else None
