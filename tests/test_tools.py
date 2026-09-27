import json

import pytest

from assistant.memories import Memories
from assistant.reminders import Reminders
from assistant.tasks import Tasks
from assistant.tools import SCHEMAS, Toolbox
from tests.fakes import IST


@pytest.fixture
def toolbox(conn, embedder, clock):
    return Toolbox(
        Memories(conn, embedder, clock), Tasks(conn, clock), Reminders(conn, IST, clock), IST
    )


async def call(toolbox: Toolbox, name: str, **args) -> dict:
    return json.loads(await toolbox.call(name, json.dumps(args)))


def test_schema_names_are_unique():
    names = [schema["function"]["name"] for schema in SCHEMAS]
    assert len(names) == len(set(names)) == 10


async def test_create_reminder_uses_local_time(toolbox, conn):
    result = await call(toolbox, "create_reminder", time="2026-09-27T18:00", text="Buy milk")
    assert result == {"created": {"id": 1, "text": "Buy milk", "time": "2026-09-27T18:00+05:30"}}
    stored = conn.execute("SELECT fire_at_utc FROM reminders").fetchone()[0]
    assert stored == "2026-09-27T12:30:00+00:00"


async def test_errors_are_returned_to_the_llm(toolbox):
    past = await call(toolbox, "create_reminder", time="2026-09-27T09:00", text="Buy milk")
    assert past["error"].startswith("ValueError: Reminder time")
    missing = await call(toolbox, "complete_task", id=7)
    assert missing["error"] == "LookupError: Task 7 not found"
    assert "Unknown tool" in (await call(toolbox, "send_email"))["error"]
    extra = await call(toolbox, "create_task", title="x", priority="high")
    assert extra["error"].startswith("TypeError")
    assert (await call(toolbox, "create_task"))["error"].startswith("TypeError")


async def test_malformed_arguments(toolbox):
    assert "JSONDecodeError" in json.loads(await toolbox.call("list_tasks", "{not json"))["error"]
    assert "JSON object" in json.loads(await toolbox.call("list_tasks", "[1]"))["error"]
    assert json.loads(await toolbox.call("list_tasks", "")) == {"tasks": []}


async def test_task_tools(toolbox):
    created = await call(toolbox, "create_task", title="Call the bank", due_date="2026-09-28")
    task_id = created["created"]["id"]
    cleared = await call(toolbox, "update_task", id=task_id, due_date="")
    assert cleared["updated"]["due_date"] is None
    completed = await call(toolbox, "complete_task", id=task_id)
    assert completed["completed"]["completed_at"] == "2026-09-27T14:00+05:30"
    done = await call(toolbox, "list_tasks", status="done")
    assert done["tasks"][0]["title"] == "Call the bank"
    assert await call(toolbox, "delete_task", id=task_id) == {"deleted": task_id}
    assert await call(toolbox, "list_tasks", status="all") == {"tasks": []}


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
