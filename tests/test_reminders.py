import asyncio
from datetime import datetime

import pytest

from assistant import reminders as reminder_loop
from assistant.reminders import deliver_due
from assistant.todos import Todos
from tests.fakes import IST


class FakeSender:
    def __init__(self):
        self.sent: list[str] = []
        self.fail = False

    async def __call__(self, text: str, todo_id: int, sent_at: datetime) -> None:
        if self.fail:
            raise ConnectionError("Telegram is unreachable")
        self.sent.append(text)


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 9, 27, hour, minute, tzinfo=IST)


@pytest.fixture
def todos(conn, clock):
    return Todos(conn, IST, clock)


@pytest.fixture
def send():
    return FakeSender()


async def test_due_reminder_is_sent_once_and_todo_stays_open(todos, send, clock):
    todo = todos.create("Buy milk", remind_at=at(17))
    sent_todos = []
    await deliver_due(todos, send, sent_todos.append)
    assert send.sent == []

    clock.advance(hours=3)
    await deliver_due(todos, send, sent_todos.append)
    await deliver_due(todos, send, sent_todos.append)
    assert send.sent == ["Buy milk"]
    assert [t["id"] for t in sent_todos] == [todo["id"]]
    stored = todos.get(todo["id"])
    assert (stored["status"], stored["reminded_at"]) == ("open", "2026-09-27T11:30:00+00:00")


async def test_completed_todo_is_not_reminded(todos, send, clock):
    todo = todos.create("Buy milk", remind_at=at(17))
    todos.complete(todo["id"])
    clock.advance(hours=3)
    await deliver_due(todos, send)
    assert send.sent == []


async def test_failed_send_is_retried(todos, send, clock):
    todo = todos.create("Buy milk", remind_at=at(14, 1))
    clock.advance(minutes=1)
    send.fail = True
    sent_todos = []
    await deliver_due(todos, send, sent_todos.append)
    assert todos.get(todo["id"])["reminded_at"] is None
    assert sent_todos == []

    send.fail = False
    clock.advance(seconds=30)
    await deliver_due(todos, send, sent_todos.append)
    assert send.sent == ["Buy milk"]
    assert len(sent_todos) == 1


async def test_late_reminder_gets_a_note(todos, send, clock):
    todos.create("Buy milk", remind_at=at(18))
    clock.advance(hours=4, minutes=5)
    todos.create("Call mum", remind_at=at(18, 6))
    clock.advance(minutes=1)
    await deliver_due(todos, send)
    assert send.sent == [
        "Buy milk\n\n(Late: this was due Sun 27 Sep 2026, 18:00)",
        "Call mum",
    ]


async def test_reschedule_during_delivery_leaves_the_new_reminder_armed(todos, clock):
    todo = todos.create("Buy milk", remind_at=at(15))
    clock.advance(hours=1)

    async def reschedule(text, todo_id, sent_at):
        todos.update(todo_id, remind_at=at(16))
        return 42, 1

    await deliver_due(todos, reschedule)
    assert todos.get(todo["id"])["reminded_at"] is None
    assert todos.due_reminders(at(16))[0]["id"] == todo["id"]
    assert todos.stale_reminder_keyboards() == [(42, 1)]


async def test_loop_reports_unexpected_errors(todos, send, monkeypatch):
    def broken(now):
        raise RuntimeError("database is locked")

    errors = []

    async def report_error(text):
        errors.append(text)

    monkeypatch.setattr(todos, "due_reminders", broken)
    task = asyncio.create_task(reminder_loop.run(todos, send, report_error, interval=0.01))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert errors[0] == "Reminder check failed: RuntimeError: database is locked"
