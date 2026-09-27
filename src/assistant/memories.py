import re
import sqlite3
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime
from typing import Protocol

import numpy as np

from assistant.timeutil import to_iso, utcnow

CANDIDATES = 20
MIN_SIMILARITY = 0.3
RRF_K = 60
MAX_LIMIT = 20


class Embedder(Protocol):
    model: str

    async def embed(self, text: str) -> np.ndarray: ...


class Memories:
    def __init__(
        self,
        conn: sqlite3.Connection,
        embedder: Embedder,
        clock: Callable[[], datetime] = utcnow,
    ):
        self.conn = conn
        self.embedder = embedder
        self.clock = clock

    async def create(self, content: str) -> dict:
        content = _require_text(content)
        embedding = (await self._embed(content)).tobytes()
        now = to_iso(self.clock())
        with self.conn:
            cursor = self.conn.execute(
                "INSERT INTO memories (content, embedding, embedding_model, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (content, embedding, self.embedder.model, now, now),
            )
        return {"id": cursor.lastrowid, "content": content}

    async def update(self, memory_id: int, content: str) -> dict:
        content = _require_text(content)
        embedding = (await self._embed(content)).tobytes()
        with self.conn:
            cursor = self.conn.execute(
                "UPDATE memories"
                " SET content = ?, embedding = ?, embedding_model = ?, updated_at = ?"
                " WHERE id = ? AND deleted_at IS NULL",
                (content, embedding, self.embedder.model, to_iso(self.clock()), memory_id),
            )
        if cursor.rowcount == 0:
            raise LookupError(f"Memory {memory_id} not found")
        return {"id": memory_id, "content": content}

    def delete(self, memory_id: int) -> None:
        with self.conn:
            cursor = self.conn.execute(
                "UPDATE memories SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
                (to_iso(self.clock()), memory_id),
            )
        if cursor.rowcount == 0:
            raise LookupError(f"Memory {memory_id} not found")

    async def search(self, query: str, limit: int = 5) -> list[dict]:
        query = _require_text(query)
        if not 1 <= limit <= MAX_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_LIMIT}")
        query_vector = await self._embed(query)

        scores: dict[int, float] = defaultdict(float)
        for ranked in (self._keyword_matches(query), self._vector_matches(query_vector)):
            for rank, memory_id in enumerate(ranked):
                scores[memory_id] += 1 / (RRF_K + rank + 1)
        top = sorted(scores, key=scores.__getitem__, reverse=True)[:limit]
        if not top:
            return []

        placeholders = ", ".join("?" * len(top))
        rows = self.conn.execute(
            f"SELECT id, content, updated_at FROM memories WHERE id IN ({placeholders})", top
        ).fetchall()
        by_id = {row["id"]: dict(row) for row in rows}
        return [by_id[memory_id] for memory_id in top]

    def list_recent(self, limit: int) -> list[dict]:
        rows = self.conn.execute(
            "SELECT id, content, updated_at FROM memories WHERE deleted_at IS NULL"
            " ORDER BY updated_at DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    def count_other_models(self) -> int:
        """Live memories embedded with a model other than the configured one."""
        return self.conn.execute(
            "SELECT COUNT(*) FROM memories WHERE deleted_at IS NULL AND embedding_model != ?",
            (self.embedder.model,),
        ).fetchone()[0]

    async def _embed(self, text: str) -> np.ndarray:
        """Embed text and return it as a unit vector, so cosine similarity is a dot product."""
        vector = np.asarray(await self.embedder.embed(text), dtype=np.float32)
        norm = float(np.linalg.norm(vector))
        if vector.ndim != 1 or norm == 0:
            raise ValueError(f"Embedding model {self.embedder.model} returned an unusable vector")
        return vector / norm

    def _keyword_matches(self, query: str) -> list[int]:
        # Quote every word so FTS5 operators and punctuation in the query can't break the syntax.
        words = re.findall(r"\w+", query)
        if not words:
            return []
        match = " OR ".join(f'"{word}"' for word in words)
        rows = self.conn.execute(
            "SELECT memories.id FROM memories_fts"
            " JOIN memories ON memories.id = memories_fts.rowid"
            " WHERE memories_fts MATCH ? AND memories.deleted_at IS NULL"
            " ORDER BY bm25(memories_fts) LIMIT ?",
            (match, CANDIDATES),
        ).fetchall()
        return [row["id"] for row in rows]

    def _vector_matches(self, query_vector: np.ndarray) -> list[int]:
        rows = self.conn.execute(
            "SELECT id, embedding FROM memories WHERE deleted_at IS NULL"
        ).fetchall()
        if not rows:
            return []
        matrix = np.vstack([np.frombuffer(row["embedding"], dtype=np.float32) for row in rows])
        similarities = matrix @ query_vector
        best = np.argsort(-similarities)[:CANDIDATES]
        return [rows[i]["id"] for i in best if similarities[i] >= MIN_SIMILARITY]


def _require_text(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("Text must not be empty")
    return value
