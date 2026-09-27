import numpy as np
import pytest

from assistant.embeddings import EmbeddingError
from assistant.memories import Memories
from tests.fakes import FakeEmbedder

PARTNER = "Partner is called Asha"
LOCKER = "Locker code is 4821"
JAZZ = "Likes jazz"

VECTORS = {
    PARTNER: [1, 0, 0, 0],
    LOCKER: [0, 1, 0, 0],
    JAZZ: [0, 0, 0, 1],
    # No words in common with PARTNER, but close in meaning.
    "wife name?": [0.9, 0.1, 0, 0],
    # Shares a keyword with LOCKER but is unrelated in meaning.
    "4821": [0, 0, 1, 0],
    "1111": [0, 0, 1, 0],
}


@pytest.fixture
def embedder():
    return FakeEmbedder(VECTORS)


@pytest.fixture
def memories(conn, embedder, clock):
    return Memories(conn, embedder, clock)


def count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]


async def test_create_stores_unit_vector_and_model(memories, conn):
    created = await memories.create("  Likes jazz  ")
    assert created["content"] == JAZZ
    row = conn.execute("SELECT * FROM memories").fetchone()
    vector = np.frombuffer(row["embedding"], dtype=np.float32)
    assert np.isclose(np.linalg.norm(vector), 1)
    assert row["embedding_model"] == "fake-embedding-model"


async def test_failed_embedding_stores_nothing(memories, embedder, conn):
    embedder.fail = True
    with pytest.raises(EmbeddingError):
        await memories.create(JAZZ)
    assert count(conn) == 0


async def test_empty_content_is_rejected_before_embedding(memories, embedder):
    with pytest.raises(ValueError):
        await memories.create("   ")
    assert embedder.calls == []


async def test_update_replaces_content_and_keyword_index(memories):
    created = await memories.create("Locker code is 1111")
    await memories.update(created["id"], LOCKER)
    assert [m["content"] for m in await memories.search("4821")] == [LOCKER]
    assert await memories.search("1111") == []


async def test_failed_update_keeps_old_content(memories, embedder, conn):
    created = await memories.create(JAZZ)
    embedder.fail = True
    with pytest.raises(EmbeddingError):
        await memories.update(created["id"], "Likes blues")
    assert conn.execute("SELECT content FROM memories").fetchone()[0] == JAZZ


async def test_update_and_delete_unknown_memory(memories):
    with pytest.raises(LookupError):
        await memories.update(99, JAZZ)
    with pytest.raises(LookupError):
        memories.delete(99)


async def test_deleted_memory_is_hidden_and_cannot_be_changed(memories):
    created = await memories.create(PARTNER)
    memories.delete(created["id"])
    assert await memories.search("Partner Asha") == []
    assert await memories.search("wife name?") == []
    with pytest.raises(LookupError):
        memories.delete(created["id"])
    with pytest.raises(LookupError):
        await memories.update(created["id"], JAZZ)


async def test_search_finds_meaning_without_shared_words(memories):
    for text in (PARTNER, LOCKER, JAZZ):
        await memories.create(text)
    assert [m["content"] for m in await memories.search("wife name?")] == [PARTNER]


async def test_search_finds_exact_keyword_without_similar_meaning(memories):
    for text in (PARTNER, LOCKER, JAZZ):
        await memories.create(text)
    assert [m["content"] for m in await memories.search("4821")] == [LOCKER]


async def test_memory_matching_both_ways_ranks_first(conn, clock):
    embedder = FakeEmbedder(
        {
            "Asha likes green tea": [1, 0, 0, 0],
            "Asha lives in Pune": [0, 1, 0, 0],
            "Prefers herbal drinks": [0.9, 0.1, 0, 0],
            "Asha tea": [0.95, 0.05, 0, 0],
        }
    )
    memories = Memories(conn, embedder, clock)
    for text in ("Asha lives in Pune", "Prefers herbal drinks", "Asha likes green tea"):
        await memories.create(text)
    results = [m["content"] for m in await memories.search("Asha tea")]
    assert results[0] == "Asha likes green tea"
    assert set(results) == {"Asha likes green tea", "Asha lives in Pune", "Prefers herbal drinks"}


async def test_search_result_fields(memories):
    created = await memories.create(JAZZ)
    [result] = await memories.search("jazz")
    assert result == {
        "id": created["id"],
        "content": JAZZ,
        "updated_at": "2026-09-27T08:30:00+00:00",
    }


async def test_search_fails_when_embedding_fails(memories, embedder):
    await memories.create(LOCKER)
    embedder.fail = True
    with pytest.raises(EmbeddingError):
        await memories.search("4821")


async def test_search_query_with_fts_syntax_does_not_break(memories, embedder):
    await memories.create(LOCKER)
    query = 'code" OR (4821* AND NEAR('
    embedder.vectors[query] = [0, 0, 1, 0]
    assert [m["content"] for m in await memories.search(query)] == [LOCKER]


async def test_search_limit(memories):
    for i in range(5):
        await memories.create(f"note number {i}")
    assert len(await memories.search("note", limit=2)) == 2
    with pytest.raises(ValueError):
        await memories.search("note", limit=0)
    with pytest.raises(ValueError):
        await memories.search("note", limit=21)


async def test_list_recent(memories, clock):
    await memories.create(JAZZ)
    clock.advance(minutes=1)
    partner = await memories.create(PARTNER)
    clock.advance(minutes=1)
    locker = await memories.create(LOCKER)
    memories.delete(partner["id"])
    assert [m["content"] for m in memories.list_recent(5)] == [LOCKER, JAZZ]
    assert [m["id"] for m in memories.list_recent(1)] == [locker["id"]]


async def test_count_other_models(conn, clock):
    old = FakeEmbedder()
    old.model = "old-model"
    old_memory = await Memories(conn, old, clock).create(JAZZ)
    current = Memories(conn, FakeEmbedder(), clock)
    assert current.count_other_models() == 1
    await current.create(PARTNER)
    assert current.count_other_models() == 1
    current.delete(old_memory["id"])
    assert current.count_other_models() == 0
