import sqlite3
from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta, tzinfo

from assistant.db import transaction
from assistant.tags import Tags
from assistant.timeutil import (
    format_local,
    from_iso,
    local_midnight,
    period_range,
    to_iso,
    utcnow,
)

PERIODS = ("day", "week", "month")
VIEWS = ("today", "this_week", "this_month", "all", "done")
# Index = the stored value, so higher is more important.
PRIORITIES = ("none", "low", "medium", "high")
# The title is sent as the reminder message; this leaves room for the late note within
# Telegram's 4096-character limit.
MAX_TITLE_LENGTH = 4000
DONE_LIMIT = 20

_COLUMNS = (
    "id, title, status, priority, due_period, due_start, due_end, remind_at, reminded_at,"
    " completed_at, (SELECT group_concat(tags.name, ',') FROM todo_tags"
    " JOIN tags ON tags.id = todo_tags.tag_id WHERE todo_tags.todo_id = todos.id) AS tags"
)
_DUE_COLUMNS = ("due_period", "due_start", "due_end")
# Date first; priority only orders todos that share a date.
_ORDER = "ORDER BY due_start IS NULL, due_start, priority DESC, remind_at IS NULL, remind_at, id"


class Todos:
    def __init__(
        self, conn: sqlite3.Connection, tz: tzinfo, clock: Callable[[], datetime] = utcnow
    ):
        self.conn = conn
        self.tz = tz
        self.clock = clock
        self.tags = Tags(conn, clock)

    def today(self) -> date:
        return self.clock().astimezone(self.tz).date()

    def create(
        self,
        title: str,
        due_date: date | None = None,
        due_period: str | None = None,
        remind_at: datetime | None = None,
        priority: str = "none",
        tags: Iterable[str] = (),
    ) -> dict:
        title = _require_title(title)
        level = _priority(priority)
        tag_ids = self.tags.ids_for(tags)
        if remind_at is not None:
            self._require_future(remind_at)
        due = self._due(due_date, due_period, remind_at)
        now = to_iso(self.clock())
        with self.conn:
            cursor = self.conn.execute(
                "INSERT INTO todos (title, priority, due_period, due_start, due_end, remind_at,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (title, level, *due, _iso(remind_at), now, now),
            )
            self._link(cursor.lastrowid, tag_ids)
        return self.get(cursor.lastrowid)

    def get(self, todo_id: int) -> dict:
        row = self.conn.execute(
            f"SELECT {_COLUMNS} FROM todos WHERE id = ? AND deleted_at IS NULL", (todo_id,)
        ).fetchone()
        if row is None:
            raise LookupError(f"Todo {todo_id} not found")
        return self._row(row)

    def update(
        self,
        todo_id: int,
        *,
        title: str | None = None,
        due_date: date | None = None,
        due_period: str | None = None,
        clear_due: bool = False,
        remind_at: datetime | None = None,
        clear_reminder: bool = False,
        priority: str | None = None,
        tags: Iterable[str] | None = None,
    ) -> dict:
        """Change a todo. tags replaces the whole list; an empty list removes every tag."""
        if clear_due and (due_date is not None or due_period is not None):
            raise ValueError("Pass either a new due date or clear it, not both")
        if clear_reminder and remind_at is not None:
            raise ValueError("Pass either a new reminder time or clear it, not both")
        current = self.get(todo_id)
        if current["status"] == "done":
            raise ValueError(f"Todo {todo_id} is already done")

        changes: dict = {}
        if title is not None:
            changes["title"] = _require_title(title)
        if priority is not None:
            changes["priority"] = _priority(priority)
        tag_ids = self.tags.ids_for(tags) if tags is not None else None

        reminder = from_iso(current["remind_at"]) if current["remind_at"] else None
        if clear_reminder:
            reminder = None
            changes.update(remind_at=None, reminded_at=None)
        elif remind_at is not None:
            self._require_future(remind_at)
            reminder = remind_at
            # A new time re-arms a reminder that was already sent.
            changes.update(remind_at=to_iso(remind_at), reminded_at=None)

        if clear_due:
            changes.update(zip(_DUE_COLUMNS, self._due(None, None, reminder), strict=True))
        elif due_date is not None or due_period is not None:
            if due_date is None and current["due_start"]:
                due_date = date.fromisoformat(current["due_start"])
            period = due_period or current["due_period"]
            changes.update(zip(_DUE_COLUMNS, self._due(due_date, period, reminder), strict=True))
        elif current["due_start"] is None and reminder is not None:
            changes.update(zip(_DUE_COLUMNS, self._due(None, None, reminder), strict=True))

        if not changes and tag_ids is None:
            raise ValueError("Nothing to update")
        changes["updated_at"] = to_iso(self.clock())
        assignments = ", ".join(f"{column} = ?" for column in changes)
        with transaction(self.conn):
            self.conn.execute(
                f"UPDATE todos SET {assignments} WHERE id = ?", (*changes.values(), todo_id)
            )
            if tag_ids is not None:
                self.conn.execute("DELETE FROM todo_tags WHERE todo_id = ?", (todo_id,))
                self._link(todo_id, tag_ids)
        return self.get(todo_id)

    def complete(self, todo_id: int) -> dict:
        if self.get(todo_id)["status"] == "done":
            raise ValueError(f"Todo {todo_id} is already done")
        now = to_iso(self.clock())
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE todos SET status = 'done', completed_at = ?, updated_at = ? WHERE id = ?",
                (now, now, todo_id),
            )
        return self.get(todo_id)

    def delete(self, todo_id: int) -> None:
        self.get(todo_id)
        with self.conn:
            self.conn.execute(
                "UPDATE todos SET deleted_at = ? WHERE id = ?", (to_iso(self.clock()), todo_id)
            )

    def list_view(self, view: str, tag_filter: str | None = None) -> list[dict]:
        """Open todos for a view, overdue ones included; or recently completed for "done".
        tag_filter is a filter like "shopping !work" (see Tags.parse_filter)."""
        if view not in VIEWS:
            raise ValueError(f"view must be one of {', '.join(VIEWS)}")
        tag_where, tag_params = self.tags.parse_filter(tag_filter or "").sql()

        if view == "done":
            rows = self.conn.execute(
                f"SELECT {_COLUMNS} FROM todos WHERE deleted_at IS NULL AND status = 'done'"
                f"{tag_where} ORDER BY completed_at DESC, id DESC LIMIT ?",
                (*tag_params, DONE_LIMIT),
            ).fetchall()
            return [self._row(row) for row in rows]

        where, params = "", ()
        if view != "all":
            today = self.today()
            periods, (start, end) = {
                "today": (("day",), (today, today)),
                "this_week": (("day", "week"), period_range(today, "week")),
                "this_month": (PERIODS, period_range(today, "month")),
            }[view]
            where = (
                " AND (due_end < ?"
                f" OR (due_period IN ({', '.join('?' * len(periods))})"
                " AND due_start BETWEEN ? AND ?)"
                " OR (remind_at >= ? AND remind_at < ?))"
            )
            params = (
                today.isoformat(),
                *periods,
                start.isoformat(),
                end.isoformat(),
                to_iso(local_midnight(start, self.tz)),
                to_iso(local_midnight(end + timedelta(days=1), self.tz)),
            )
        rows = self.conn.execute(
            f"SELECT {_COLUMNS} FROM todos WHERE deleted_at IS NULL AND status = 'open'"
            f"{where}{tag_where} {_ORDER}",
            (*params, *tag_params),
        ).fetchall()
        return [self._row(row) for row in rows]

    def due_reminders(self, now: datetime) -> list[dict]:
        rows = self.conn.execute(
            f"SELECT {_COLUMNS} FROM todos WHERE deleted_at IS NULL AND status = 'open'"
            " AND reminded_at IS NULL AND remind_at <= ? ORDER BY remind_at, id",
            (to_iso(now),),
        ).fetchall()
        return [self._row(row) for row in rows]

    def mark_reminded(
        self,
        todo_id: int,
        now: datetime,
        *,
        scheduled_at: str | None = None,
        keyboard: tuple[int, int] | None = None,
    ) -> None:
        sent_at = to_iso(now)
        with transaction(self.conn):
            # The reminder can be rescheduled or canceled while the Telegram send is in flight.
            self.conn.execute(
                "UPDATE todos SET reminded_at = ? WHERE id = ?"
                " AND remind_at = COALESCE(?, remind_at)"
                " AND reminded_at IS NULL AND status = 'open' AND deleted_at IS NULL",
                (sent_at, todo_id, scheduled_at),
            )
            # Track the keyboard even if the task changed while Telegram was sending it.
            if keyboard is not None:
                self.conn.execute(
                    "INSERT INTO reminder_keyboards (chat_id, message_id, todo_id, sent_at)"
                    " VALUES (?, ?, ?, ?)",
                    (*keyboard, todo_id, sent_at),
                )

    def stale_reminder_keyboards(self) -> list[tuple[int, int]]:
        rows = self.conn.execute(
            "SELECT k.chat_id, k.message_id FROM reminder_keyboards AS k"
            " LEFT JOIN todos AS t ON t.id = k.todo_id AND t.status = 'open'"
            " AND t.deleted_at IS NULL AND t.reminded_at = k.sent_at"
            " WHERE t.id IS NULL"
        ).fetchall()
        return [(row["chat_id"], row["message_id"]) for row in rows]

    def forget_reminder_keyboard(self, chat_id: int, message_id: int) -> None:
        with self.conn:
            self.conn.execute(
                "DELETE FROM reminder_keyboards WHERE chat_id = ? AND message_id = ?",
                (chat_id, message_id),
            )

    def activity_since(self, moment: datetime) -> dict[str, list[dict]]:
        """Todos created, completed and deleted since a moment, deleted ones included."""
        since = to_iso(moment)
        activity = {}
        for kind, column in (
            ("created", "created_at"),
            ("completed", "completed_at"),
            ("deleted", "deleted_at"),
        ):
            rows = self.conn.execute(
                f"SELECT {_COLUMNS} FROM todos WHERE {column} >= ? ORDER BY {column}, id",
                (since,),
            ).fetchall()
            activity[kind] = [self._row(row) for row in rows]
        return activity

    def _link(self, todo_id: int, tag_ids: list[int]) -> None:
        self.conn.executemany(
            "INSERT INTO todo_tags (todo_id, tag_id) VALUES (?, ?)",
            [(todo_id, tag_id) for tag_id in tag_ids],
        )

    def _due(
        self, due_date: date | None, due_period: str | None, remind_at: datetime | None
    ) -> tuple[str | None, str | None, str | None]:
        if due_period is not None and due_period not in PERIODS:
            raise ValueError(f"due_period must be one of {', '.join(PERIODS)}")
        if due_date is None:
            if due_period is not None:
                raise ValueError("due_period needs a due_date (any date inside the period)")
            if remind_at is None:
                return None, None, None
            # A todo with a reminder but no date is due on the reminder's day.
            due_date = remind_at.astimezone(self.tz).date()
        period = due_period or "day"
        start, end = period_range(due_date, period)
        return period, start.isoformat(), end.isoformat()

    def _require_future(self, remind_at: datetime) -> None:
        now = self.clock()
        if remind_at <= now:
            raise ValueError(
                f"Reminder time {format_local(remind_at, self.tz)} is not in the future"
                f" (it is now {format_local(now, self.tz)})"
            )

    def _row(self, row: sqlite3.Row) -> dict:
        todo = dict(row)
        todo["priority"] = PRIORITIES[todo["priority"]]
        todo["tags"] = sorted(todo["tags"].split(",")) if todo["tags"] else []
        todo["overdue"] = (
            todo["status"] == "open"
            and todo["due_end"] is not None
            and todo["due_end"] < self.today().isoformat()
        )
        return todo


def _require_title(title: str) -> str:
    title = title.strip()
    if not title:
        raise ValueError("Todo title must not be empty")
    if len(title) > MAX_TITLE_LENGTH:
        raise ValueError(f"Todo title is longer than {MAX_TITLE_LENGTH} characters")
    return title


def _priority(value: str) -> int:
    if value not in PRIORITIES:
        raise ValueError(f"priority must be one of {', '.join(PRIORITIES)}")
    return PRIORITIES.index(value)


def _iso(value: datetime | None) -> str | None:
    return to_iso(value) if value else None
