import pytest

from assistant.db import ABOUT_ME_SEED
from assistant.memory import BLOCKS, NOTE_MAX_LENGTH, Memory


@pytest.fixture
def memory(conn, clock):
    return Memory(conn, clock)


def versions(conn, table: str) -> list[tuple]:
    return [tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY id")]


def test_about_me_starts_with_its_seed(memory):
    assert memory.blocks() == {"about_me": ABOUT_ME_SEED, "about_user": "", "working_memory": ""}


def test_rewrite_replaces_a_block_and_keeps_the_old_version(memory, conn, clock):
    assert memory.rewrite("about_me", "  I'm Friday.  ") is True
    clock.advance(days=1)
    assert memory.rewrite("about_me", "I'm Friday. I like puns.") is True
    assert memory.blocks()["about_me"] == "I'm Friday. I like puns."
    assert versions(conn, "block_versions") == [
        (1, "about_me", ABOUT_ME_SEED, "2026-09-27T08:30:00+00:00"),
        (2, "about_me", "I'm Friday.", "2026-09-28T08:30:00+00:00"),
    ]


def test_unchanged_rewrite_keeps_no_version(memory, conn):
    memory.rewrite("working_memory", "GRE on 15 Nov")
    assert memory.rewrite("working_memory", "GRE on 15 Nov\n") is False
    assert len(versions(conn, "block_versions")) == 1


@pytest.mark.parametrize(("block", "limit"), [(name, limit) for name, (_, limit) in BLOCKS.items()])
def test_block_limits(memory, block, limit):
    memory.rewrite(block, "x" * limit)
    with pytest.raises(ValueError, match=f"limit is {limit:,}. Condense it"):
        memory.rewrite(block, "x" * (limit + 1))
    assert len(memory.blocks()[block]) == limit


def test_unknown_block(memory):
    with pytest.raises(ValueError, match="block must be one of"):
        memory.rewrite("observations", "x")
    with pytest.raises(ValueError, match="block must be one of"):
        memory.edit("observations", "a", "b")


def test_edit_replaces_one_passage_and_keeps_the_old_version(memory, conn):
    memory.rewrite("working_memory", "GRE on 15 Nov.\nInterview on Friday.")
    assert memory.edit("working_memory", "15 Nov", "22 Nov") is True
    assert memory.edit("working_memory", "\nInterview on Friday.", "") is True
    assert memory.blocks()["working_memory"] == "GRE on 22 Nov."
    assert [row[2] for row in versions(conn, "block_versions")] == [
        "",
        "GRE on 15 Nov.\nInterview on Friday.",
        "GRE on 22 Nov.\nInterview on Friday.",
    ]
    assert memory.edit("working_memory", "22 Nov", "22 Nov") is False
    assert len(versions(conn, "block_versions")) == 3


def test_edit_needs_exactly_one_match(memory):
    with pytest.raises(ValueError, match="About the user is empty, so there's nothing to replace"):
        memory.edit("about_user", "(nothing yet)", "Shishir.")
    memory.rewrite("about_user", "Likes tea. Likes chess.")
    with pytest.raises(ValueError, match="About the user doesn't contain old_text"):
        memory.edit("about_user", "Likes coffee", "x")
    with pytest.raises(ValueError, match="appears 2 times in About the user"):
        memory.edit("about_user", "Likes", "Loves")
    with pytest.raises(ValueError, match="old_text must not be empty"):
        memory.edit("about_user", "", "x")
    assert memory.blocks()["about_user"] == "Likes tea. Likes chess."


def test_edit_keeps_to_the_limit(memory):
    limit = BLOCKS["about_user"][1]
    memory.rewrite("about_user", "x" * (limit - 1) + "y")
    with pytest.raises(ValueError, match=f"limit is {limit:,}. Condense it"):
        memory.edit("about_user", "y", "yz")


def test_write_read_and_list_notes(memory):
    written = memory.write_note("#Shopping List", "eggs\nmilk", "Things to buy")
    assert written == {"name": "shopping-list", "description": "Things to buy", "size": 9}
    memory.write_note("bot-ideas", "voice notes", "  Ideas for\n this bot ")
    assert memory.read_note("shopping-list") == {
        "name": "shopping-list",
        "description": "Things to buy",
        "content": "eggs\nmilk",
    }
    assert memory.notes() == [
        {"name": "bot-ideas", "description": "Ideas for this bot", "size": 11},
        {"name": "shopping-list", "description": "Things to buy", "size": 9},
    ]
    assert memory.describe_notes() == "bot-ideas, shopping-list"


def test_rewriting_a_note_keeps_its_description_and_old_version(memory, conn):
    memory.write_note("shopping-list", "eggs", "Things to buy")
    memory.write_note("shopping-list", "eggs\nbread")
    assert memory.read_note("shopping-list")["description"] == "Things to buy"
    memory.write_note("shopping-list", "eggs\nbread", "Groceries to buy")
    memory.write_note("shopping-list", "eggs\nbread", "Groceries to buy")
    assert [row[1:4] for row in versions(conn, "note_versions")] == [
        ("shopping-list", "Things to buy", "eggs"),
        ("shopping-list", "Things to buy", "eggs\nbread"),
    ]


def test_edit_note_replaces_one_passage(memory, conn):
    memory.write_note("shopping-list", "- eggs\n- milk", "Things to buy")
    edited = memory.edit_note("Shopping List", "- milk", "- milk\n- bread")
    assert edited == {"name": "shopping-list", "description": "Things to buy", "size": 21}
    assert memory.read_note("shopping-list")["content"] == "- eggs\n- milk\n- bread"
    assert [row[3] for row in versions(conn, "note_versions")] == ["- eggs\n- milk"]


def test_edit_note_errors(memory):
    memory.write_note("shopping-list", "- eggs", "Things to buy")
    with pytest.raises(ValueError, match="Note 'shopping-list' doesn't contain old_text"):
        memory.edit_note("shopping-list", "- cheese", "")
    with pytest.raises(ValueError, match="can't be empty"):
        memory.edit_note("shopping-list", "- eggs", "")
    with pytest.raises(LookupError, match="There's no note 'ideas'"):
        memory.edit_note("ideas", "a", "b")
    assert memory.read_note("shopping-list")["content"] == "- eggs"


def test_delete_note_keeps_a_version(memory, conn):
    memory.write_note("old-plan", "details", "A plan that's done")
    assert memory.delete_note("Old Plan") == "old-plan"
    assert memory.notes() == []
    assert [row[1:4] for row in versions(conn, "note_versions")] == [
        ("old-plan", "A plan that's done", "details")
    ]
    with pytest.raises(LookupError, match="There's no note 'old-plan'. Notes: none yet."):
        memory.delete_note("old-plan")


def test_invalid_notes(memory):
    with pytest.raises(ValueError, match="needs a description"):
        memory.write_note("shopping-list", "eggs")
    with pytest.raises(ValueError, match="can't be empty"):
        memory.write_note("shopping-list", "  ", "Things to buy")
    with pytest.raises(ValueError, match=f"limit is {NOTE_MAX_LENGTH:,}"):
        memory.write_note("big", "x" * (NOTE_MAX_LENGTH + 1), "Too big")
    with pytest.raises(ValueError, match="at most 100 characters"):
        memory.write_note("long", "x", "y" * 101)
    with pytest.raises(ValueError, match="Note 'a,b' is invalid"):
        memory.write_note("a,b", "x", "Bad name")
    with pytest.raises(LookupError, match="There's no note 'missing'"):
        memory.read_note("missing")
    assert memory.notes() == []
