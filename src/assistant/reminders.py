import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta

from assistant.timeutil import format_local, from_iso
from assistant.todos import Todos

POLL_SECONDS = 30
LATE_AFTER = timedelta(minutes=5)

logger = logging.getLogger(__name__)

Send = Callable[[str], Awaitable[object]]
OnSent = Callable[[dict], object]


async def deliver_due(todos: Todos, send: Send, on_sent: OnSent | None = None) -> None:
    now = todos.clock()
    for todo in todos.due_reminders(now):
        remind_at = from_iso(todo["remind_at"])
        text = todo["title"]
        if now - remind_at > LATE_AFTER:
            text += f"\n\n(Late: this was due {format_local(remind_at, todos.tz)})"
        try:
            await send(text)
        except Exception:
            logger.exception("Failed to send reminder for todo %s; retrying next check", todo["id"])
            continue
        todos.mark_reminded(todo["id"], now)
        if on_sent is not None:
            on_sent(todo)


async def run(
    todos: Todos, send: Send, on_sent: OnSent | None = None, interval: float = POLL_SECONDS
) -> None:
    while True:
        try:
            await deliver_due(todos, send, on_sent)
        except Exception as e:
            logger.exception("Reminder check failed")
            try:
                await send(f"Reminder check failed: {type(e).__name__}: {e}")
            except Exception:
                logger.exception("Could not report the reminder check failure")
        await asyncio.sleep(interval)
