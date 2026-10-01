import json

import pytest

from assistant.memories import Memories
from assistant.profile import Profile
from assistant.todos import Todos
from assistant.tools import SCHEMAS, Toolbox
from tests.fakes import IST


@pytest.fixture
def toolbox(conn, embedder, clock):
    return Toolbox(
        Memories(conn, embedder, clock), Todos(conn, IST, clock), Profile(conn, clock), IST
    )


async def call(toolbox: Toolbox, tool: str, **args) -> dict:
    return json.loads(await toolbox.call(tool, json.dumps(args)))


def test_schema_names():
    names = [schema["function"]["name"] for schema in SCHEMAS]
    assert names == [
        "search_memory",
        "create_memory",
        "update_memory",
        "delete_memory",
        "create_todo",
        "list_todos",
        "update_todo",
        "complete_todo",
        "delete_todo",
        "create_tag",
        "rename_tag",
        "delete_tag",
        "update_profile",
    ]


async def test_create_todo_with_reminder_uses_local_time(toolbox, conn):
    result = await call(toolbox, "create_todo", title="Buy milk", remind_at="2026-09-27T17:00")
    assert result == {
        "created": {
            "id": 1,
            "title": "Buy milk",
            "status": "open",
            "priority": "none",
            "tags": [],
            "due_period": "day",
            "due_start": "2026-09-27",
            "due_end": "2026-09-27",
            "remind_at": "2026-09-27T17:00+05:30",
            "reminder_sent": False,
            "overdue": False,
            "completed_at": None,
        }
    }
    stored = conn.execute("SELECT remind_at FROM todos").fetchone()[0]
    assert stored == "2026-09-27T11:30:00+00:00"


async def test_priority_and_tags(toolbox):
    assert await call(toolbox, "create_tag", name="#Shopping") == {"created": "shopping"}
    await call(toolbox, "create_tag", name="bills")
    created = await call(
        toolbox, "create_todo", title="Buy eggs", priority="high", tags=["shopping", "#Bills"]
    )
    todo = created["created"]
    assert (todo["priority"], todo["tags"]) == ("high", ["bills", "shopping"])

    updated = await call(toolbox, "update_todo", id=todo["id"], priority="none", tags=["bills"])
    assert (updated["updated"]["priority"], updated["updated"]["tags"]) == ("none", ["bills"])
    cleared = await call(toolbox, "update_todo", id=todo["id"], tags=[])
    assert cleared["updated"]["tags"] == []

    await call(toolbox, "update_todo", id=todo["id"], tags=["shopping"])
    tagged = await call(toolbox, "list_todos", view="all", filter="shopping")
    assert [t["title"] for t in tagged["todos"]] == ["Buy eggs"]
    assert (await call(toolbox, "list_todos", view="all", filter="bills"))["todos"] == []


async def test_negated_filter(toolbox):
    await call(toolbox, "create_tag", name="work")
    await call(toolbox, "create_todo", title="Report", tags=["work"])
    await call(toolbox, "create_todo", title="Call mum")
    personal = await call(toolbox, "list_todos", view="all", filter="!work")
    assert [t["title"] for t in personal["todos"]] == ["Call mum"]
    work = await call(toolbox, "list_todos", view="all", filter="work")
    assert [t["title"] for t in work["todos"]] == ["Report"]
    lone = await call(toolbox, "list_todos", view="all", filter="! work")
    assert lone["error"].startswith("ValueError: '!' must be directly followed by a tag")


async def test_tag_errors(toolbox):
    await call(toolbox, "create_tag", name="shopping")
    unknown = await call(toolbox, "create_todo", title="Buy eggs", tags=["shoping"])
    assert unknown["error"] == "LookupError: There's no tag 'shoping'. Tags: shopping."
    assert "already exists" in (await call(toolbox, "create_tag", name="Shopping"))["error"]
    as_string = await call(toolbox, "create_todo", title="Buy eggs", tags="shopping")
    assert as_string["error"] == "ValueError: tags must be a list of tag names"
    bad_priority = await call(toolbox, "create_todo", title="Buy eggs", priority="urgent")
    assert "priority must be one of none, low, medium, high" in bad_priority["error"]
    missing = await call(toolbox, "list_todos", view="all", filter="travel")
    assert missing["error"] == "LookupError: There's no tag 'travel'. Tags: shopping."
    old_option = await call(toolbox, "list_todos", view="all", tag="shopping")
    assert old_option["error"].startswith("TypeError")


async def test_rename_and_delete_tags(toolbox):
    for name in ("groceries", "shopping", "travel"):
        await call(toolbox, "create_tag", name=name)
    first = await call(toolbox, "create_todo", title="Buy eggs", tags=["groceries"])
    both = await call(toolbox, "create_todo", title="Buy milk", tags=["groceries", "shopping"])

    merged = await call(toolbox, "rename_tag", name="groceries", new_name="shopping")
    assert merged == {"renamed": "groceries", "to": "shopping", "merged": True}
    for todo in (first, both):
        listed = await call(toolbox, "list_todos", view="all", filter="shopping")
        assert todo["created"]["id"] in [t["id"] for t in listed["todos"]]

    renamed = await call(toolbox, "rename_tag", name="travel", new_name="Trips")
    assert renamed == {"renamed": "travel", "to": "trips", "merged": False}
    assert await call(toolbox, "delete_tag", name="shopping") == {
        "deleted": "shopping",
        "todos_untagged": 2,
    }
    assert toolbox.todos.tags.names() == ["trips"]
    remaining = await call(toolbox, "list_todos", view="all")
    assert [t["tags"] for t in remaining["todos"]] == [[], []]


async def test_todo_lifecycle(toolbox):
    created = await call(
        toolbox, "create_todo", title="Renew passport", due_date="2026-09-30", due_period="week"
    )
    todo_id = created["created"]["id"]
    assert created["created"]["due_start"] == "2026-09-28"
    assert (await call(toolbox, "list_todos", view="today"))["todos"] == []
    assert len((await call(toolbox, "list_todos", view="all"))["todos"]) == 1

    reminded = await call(toolbox, "update_todo", id=todo_id, remind_at="2026-09-29T10:00")
    assert reminded["updated"]["remind_at"] == "2026-09-29T10:00+05:30"
    cleared = await call(toolbox, "update_todo", id=todo_id, due_date="", remind_at="")
    assert cleared["updated"]["due_period"] is None
    assert cleared["updated"]["remind_at"] is None

    completed = await call(toolbox, "complete_todo", id=todo_id)
    assert completed["completed"]["completed_at"] == "2026-09-27T14:00+05:30"
    done = await call(toolbox, "list_todos", view="done")
    assert [t["title"] for t in done["todos"]] == ["Renew passport"]
    assert await call(toolbox, "delete_todo", id=todo_id) == {"deleted": todo_id}
    assert (await call(toolbox, "list_todos", view="done"))["todos"] == []


async def test_errors_are_returned_to_the_llm(toolbox):
    past = await call(toolbox, "create_todo", title="Buy milk", remind_at="2026-09-27T09:00")
    assert past["error"].startswith("ValueError: Reminder time")
    missing = await call(toolbox, "complete_todo", id=7)
    assert missing["error"] == "LookupError: Todo 7 not found"
    assert "Unknown tool" in (await call(toolbox, "create_reminder"))["error"]
    extra = await call(toolbox, "create_todo", title="x", color="red")
    assert extra["error"].startswith("TypeError")
    assert (await call(toolbox, "list_todos"))["error"].startswith("TypeError")
    bad_date = await call(toolbox, "create_todo", title="x", due_date="next week")
    assert "YYYY-MM-DD" in bad_date["error"]


async def test_malformed_arguments(toolbox):
    assert "JSONDecodeError" in json.loads(await toolbox.call("list_todos", "{not json"))["error"]
    assert "JSON object" in json.loads(await toolbox.call("list_todos", "[1]"))["error"]


async def test_memory_tools(toolbox):
    created = await call(toolbox, "create_memory", content="Wants to run a marathon in 2027")
    memory_id = created["created"]["id"]
    found = await call(toolbox, "search_memory", query="marathon")
    assert found == {
        "memories": [
            {
                "id": memory_id,
                "content": "Wants to run a marathon in 2027",
                "updated_at": "2026-09-27T14:00+05:30",
            }
        ]
    }
    await call(toolbox, "update_memory", id=memory_id, content="Wants to run a marathon in 2028")
    assert await call(toolbox, "delete_memory", id=memory_id) == {"deleted": memory_id}
    assert await call(toolbox, "search_memory", query="marathon") == {"memories": []}


async def test_embedding_failure_is_reported_and_nothing_is_stored(toolbox, embedder, conn):
    embedder.fail = True
    result = await call(toolbox, "create_memory", content="Likes jazz")
    assert result["error"].startswith("EmbeddingError: ")
    assert conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 0


async def test_update_profile(toolbox):
    assert await call(toolbox, "update_profile", section="assistant", content="Name: Friday") == {
        "updated": "assistant"
    }
    assert toolbox.profile.get()["assistant"] == "Name: Friday"
    too_long = await call(toolbox, "update_profile", section="user", content="x" * 1001)
    assert too_long["error"].startswith("ValueError: The user block is 1001 characters")
