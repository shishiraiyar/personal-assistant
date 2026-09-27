import zlib
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np

from assistant.embeddings import EmbeddingError

IST = ZoneInfo("Asia/Kolkata")
# Sunday 2026-09-27 14:00 in IST.
NOW = datetime(2026, 9, 27, 8, 30, tzinfo=UTC)


class FakeClock:
    def __init__(self, now: datetime = NOW):
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        self.now += timedelta(**kwargs)


class FakeEmbedder:
    """Returns fixed vectors for known texts and a bag-of-words hash vector for anything else."""

    model = "fake-embedding-model"

    def __init__(self, vectors: dict[str, list[float]] | None = None, dim: int = 4):
        self.vectors = vectors or {}
        self.dim = dim
        self.fail = False
        self.calls: list[str] = []

    async def embed(self, text: str) -> np.ndarray:
        self.calls.append(text)
        if self.fail:
            raise EmbeddingError("Embedding request failed: service unavailable")
        if text in self.vectors:
            return np.array(self.vectors[text], dtype=np.float32)
        vector = np.zeros(self.dim, dtype=np.float32)
        for word in text.lower().split():
            vector[zlib.crc32(word.encode()) % self.dim] += 1
        return vector if vector.any() else np.ones(self.dim, dtype=np.float32)
