import asyncio
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, tzinfo

from assistant.timeutil import format_local, from_iso, to_iso, utcnow

POLL_SECONDS = 30
LATE_AFTER = timedelta(minutes=5)
# Leaves room within Telegram's 4096-character message limit for the late note.
MAX_TEXT_LENGTH = 4000

logger = logging.getLogger(__name__)

Send = Callable[[str], Awaitable[object]]


class Reminders:
    def __init__(
        self,
        conn: sqlite3.Connection,
        tz: tzinfo,
        clock: Callable[[], datetime] = utcnow,
    ):
        self.conn = conn
        self.tz = tz
        self.clock = clock

    def create(self, text: str, fire_at: datetime) -> dict:
        text = text.strip()
        if not text:
            raise ValueError("Reminder text must not be empty")
        if len(text) > MAX_TEXT_LENGTH:
            raise ValueError(f"Reminder text is longer than {MAX_TEXT_LENGTH} characters")
        now = self.clock()
        if fire_at <= now:
            raise ValueError(
                f"Reminder time {format_local(fire_at, self.tz)} is not in the future"
                f" (it is now {format_local(now, self.tz)})"
            )
        with self.conn:
            cursor = self.conn.execute(
                "INSERT INTO reminders (text, fire_at_utc, created_at) VALUES (?, ?, ?)",
                (text, to_iso(fire_at), to_iso(now)),
            )
        return {"id": cursor.lastrowid, "text": text, "fire_at_utc": to_iso(fire_at)}

    def due(self, now: datetime) -> list[dict]:
        rows = self.conn.execute(
            "SELECT id, text, fire_at_utc FROM reminders"
            " WHERE status = 'pending' AND fire_at_utc <= ? ORDER BY fire_at_utc, id",
            (to_iso(now),),
        ).fetchall()
        return [dict(row) for row in rows]

    def mark_sent(self, reminder_id: int, now: datetime) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE reminders SET status = 'sent', sent_at = ? WHERE id = ?",
                (to_iso(now), reminder_id),
            )


async def deliver_due(reminders: Reminders, send: Send) -> None:
    now = reminders.clock()
    for reminder in reminders.due(now):
        fire_at = from_iso(reminder["fire_at_utc"])
        text = reminder["text"]
        if now - fire_at > LATE_AFTER:
            text += f"\n\n(Late: this was due {format_local(fire_at, reminders.tz)})"
        try:
            await send(text)
        except Exception:
            logger.exception("Failed to send reminder %s; retrying next check", reminder["id"])
            continue
        reminders.mark_sent(reminder["id"], now)


async def run(reminders: Reminders, send: Send, interval: float = POLL_SECONDS) -> None:
    while True:
        try:
            await deliver_due(reminders, send)
        except Exception as e:
            logger.exception("Reminder check failed")
            try:
                await send(f"Reminder check failed: {type(e).__name__}: {e}")
            except Exception:
                logger.exception("Could not report the reminder check failure")
        await asyncio.sleep(interval)
