from datetime import date

import pytest

from assistant.tasks import Tasks


@pytest.fixture
def tasks(conn, clock):
    return Tasks(conn, clock)


def titles(items: list[dict]) -> list[str]:
    return [item["title"] for item in items]


def test_create_and_list_open_tasks_by_due_date(tasks):
    tasks.create("no date")
    tasks.create("later", date(2026, 10, 5))
    tasks.create("sooner", date(2026, 9, 28))
    assert titles(tasks.list_by_status()) == ["sooner", "later", "no date"]
    assert tasks.list_by_status()[0] == {
        "id": 3,
        "title": "sooner",
        "status": "open",
        "due_date": "2026-09-28",
        "completed_at": None,
    }


def test_complete_moves_task_to_done(tasks):
    task = tasks.create("call the bank")
    done = tasks.complete(task["id"])
    assert done["status"] == "done"
    assert done["completed_at"] == "2026-09-27T08:30:00+00:00"
    assert tasks.list_by_status("open") == []
    assert titles(tasks.list_by_status("done")) == ["call the bank"]
    with pytest.raises(ValueError, match="already done"):
        tasks.complete(task["id"])


def test_list_all_shows_open_tasks_first(tasks):
    done = tasks.create("done task")
    tasks.complete(done["id"])
    tasks.create("open task")
    assert titles(tasks.list_by_status("all")) == ["open task", "done task"]


def test_update_title_and_due_date(tasks):
    task = tasks.create("research", date(2026, 9, 28))
    updated = tasks.update(task["id"], title="research X", due_date=date(2026, 9, 30))
    assert (updated["title"], updated["due_date"]) == ("research X", "2026-09-30")
    cleared = tasks.update(task["id"], clear_due_date=True)
    assert (cleared["title"], cleared["due_date"]) == ("research X", None)


def test_update_needs_a_valid_change(tasks):
    task = tasks.create("research")
    with pytest.raises(ValueError, match="Nothing to update"):
        tasks.update(task["id"])
    with pytest.raises(ValueError):
        tasks.update(task["id"], title="  ")


def test_delete_hides_task(tasks):
    task = tasks.create("research")
    tasks.delete(task["id"])
    assert tasks.list_by_status("all") == []
    for action in (tasks.delete, tasks.complete, lambda i: tasks.update(i, title="x")):
        with pytest.raises(LookupError):
            action(task["id"])


def test_invalid_input(tasks):
    with pytest.raises(ValueError):
        tasks.create("  ")
    with pytest.raises(ValueError, match="status"):
        tasks.list_by_status("pending")
