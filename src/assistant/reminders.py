import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from assistant.conversation import Conversation
from assistant.db import transaction
from assistant.timeutil import format_local, from_iso
from assistant.todos import Todos

POLL_SECONDS = 30
LATE_AFTER = timedelta(minutes=5)
BUTTONS = {
    "done": ("Done", None),
    "30m": ("Snooze 30m", 30),
    "1h": ("Snooze 1h", 60),
}

logger = logging.getLogger(__name__)

Send = Callable[[str, int, datetime], Awaitable[tuple[int, int] | None]]
OnSent = Callable[[dict], object]


async def deliver_due(todos: Todos, send: Send, on_sent: OnSent | None = None) -> None:
    for todo in todos.due_reminders(todos.clock()):
        sent_at = todos.clock()
        remind_at = from_iso(todo["remind_at"])
        text = todo["title"]
        if sent_at - remind_at > LATE_AFTER:
            text += f"\n\n(Late: this was due {format_local(remind_at, todos.tz)})"
        try:
            keyboard = await send(text, todo["id"], sent_at)
        except Exception:
            logger.exception("Failed to send reminder for todo %s; retrying next check", todo["id"])
            continue
        todos.mark_reminded(todo["id"], sent_at, scheduled_at=todo["remind_at"], keyboard=keyboard)
        if on_sent is not None:
            on_sent(todo)


async def run(
    todos: Todos,
    send: Send,
    report_error: Callable[[str], Awaitable[object]],
    on_sent: OnSent | None = None,
    interval: float = POLL_SECONDS,
    *,
    clear_stale_keyboards: Callable[[], Awaitable[None]] | None = None,
) -> None:
    while True:
        try:
            await deliver_due(todos, send, on_sent)
            if clear_stale_keyboards is not None:
                await clear_stale_keyboards()
        except Exception as e:
            logger.exception("Reminder check failed")
            try:
                await report_error(f"Reminder check failed: {type(e).__name__}: {e}")
            except Exception:
                logger.exception("Could not report the reminder check failure")
        await asyncio.sleep(interval)


def apply_action(
    todos: Todos, conversation: Conversation, todo_id: int, sent_at: str, action: str
) -> str | None:
    """Apply a button action once for the current delivery and return its confirmation."""
    label, snooze_minutes = BUTTONS[action]
    tapped_at = todos.clock()
    local = tapped_at.astimezone(todos.tz)
    with transaction(todos.conn):
        try:
            todo = todos.get(todo_id)
        except LookupError:
            return None
        if todo["status"] != "open" or todo["reminded_at"] != sent_at:
            return None

        if snooze_minutes is None:
            todos.complete(todo_id)
            outcome = "Task completed."
        else:
            remind_at = tapped_at.astimezone(UTC) + timedelta(minutes=snooze_minutes)
            todos.update(todo_id, remind_at=remind_at)
            next_time = remind_at.astimezone(todos.tz)
            if next_time.date() == local.date():
                outcome = f"Next reminder at {next_time:%H:%M}."
            else:
                outcome = f"Next reminder on {next_time:%d %b %Y} at {next_time:%H:%M}."

        note = f"[{local:%d %b %Y, %H:%M}] Tapped {label} on task #{todo_id} “{todo['title']}”."
        conversation.append([{"role": "user", "content": f"{note} {outcome}"}])
    return outcome
