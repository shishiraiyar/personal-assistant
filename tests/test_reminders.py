import asyncio
from datetime import timedelta

import pytest

from assistant import reminders as reminder_loop
from assistant.reminders import MAX_TEXT_LENGTH, Reminders, deliver_due
from tests.fakes import IST, NOW


class FakeSender:
    def __init__(self):
        self.sent: list[str] = []
        self.fail = False

    async def __call__(self, text: str) -> None:
        if self.fail:
            raise ConnectionError("Telegram is unreachable")
        self.sent.append(text)


@pytest.fixture
def reminders(conn, clock):
    return Reminders(conn, IST, clock)


@pytest.fixture
def send():
    return FakeSender()


def status(conn, reminder_id: int) -> str:
    return conn.execute("SELECT status FROM reminders WHERE id = ?", (reminder_id,)).fetchone()[0]


def test_create_validates_input(reminders):
    with pytest.raises(ValueError, match="not in the future"):
        reminders.create("Buy milk", NOW)
    with pytest.raises(ValueError, match="empty"):
        reminders.create("  ", NOW + timedelta(hours=1))
    with pytest.raises(ValueError, match=str(MAX_TEXT_LENGTH)):
        reminders.create("x" * (MAX_TEXT_LENGTH + 1), NOW + timedelta(hours=1))


def test_past_time_error_uses_local_time(reminders):
    with pytest.raises(ValueError, match="Sun 27 Sep 2026, 13:00"):
        reminders.create("Buy milk", NOW - timedelta(hours=1))


async def test_due_reminder_is_sent_once(reminders, send, clock, conn):
    reminder = reminders.create("Buy milk", NOW + timedelta(hours=4))
    await deliver_due(reminders, send)
    assert send.sent == []

    clock.advance(hours=4)
    await deliver_due(reminders, send)
    await deliver_due(reminders, send)
    assert send.sent == ["Buy milk"]
    assert status(conn, reminder["id"]) == "sent"


async def test_failed_send_is_retried(reminders, send, clock, conn):
    reminder = reminders.create("Buy milk", NOW + timedelta(minutes=1))
    clock.advance(minutes=1)
    send.fail = True
    await deliver_due(reminders, send)
    assert status(conn, reminder["id"]) == "pending"

    send.fail = False
    clock.advance(seconds=30)
    await deliver_due(reminders, send)
    assert send.sent == ["Buy milk"]
    assert status(conn, reminder["id"]) == "sent"


async def test_late_reminder_gets_a_note(reminders, send, clock):
    reminders.create("Buy milk", NOW + timedelta(hours=4))
    clock.advance(hours=4, minutes=5)
    reminders.create("Call mum", clock.now + timedelta(minutes=1))
    clock.advance(minutes=1)
    await deliver_due(reminders, send)
    assert send.sent == [
        "Buy milk\n\n(Late: this was due Sun 27 Sep 2026, 18:00)",
        "Call mum",
    ]


async def test_loop_reports_unexpected_errors(reminders, send, monkeypatch):
    def broken(now):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(reminders, "due", broken)
    task = asyncio.create_task(reminder_loop.run(reminders, send, interval=0.01))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert send.sent[0] == "Reminder check failed: RuntimeError: database is locked"
