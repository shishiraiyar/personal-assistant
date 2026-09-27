import sqlite3
from collections.abc import Callable
from datetime import date, datetime

from assistant.timeutil import to_iso, utcnow

STATUSES = ("open", "done", "all")


class Tasks:
    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], datetime] = utcnow):
        self.conn = conn
        self.clock = clock

    def create(self, title: str, due_date: date | None = None) -> dict:
        title = _require_title(title)
        now = to_iso(self.clock())
        with self.conn:
            cursor = self.conn.execute(
                "INSERT INTO tasks (title, due_date, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (title, _date(due_date), now, now),
            )
        return self.get(cursor.lastrowid)

    def get(self, task_id: int) -> dict:
        row = self.conn.execute(
            "SELECT id, title, status, due_date, completed_at FROM tasks"
            " WHERE id = ? AND deleted_at IS NULL",
            (task_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Task {task_id} not found")
        return dict(row)

    def list_by_status(self, status: str = "open") -> list[dict]:
        if status not in STATUSES:
            raise ValueError(f"status must be one of {', '.join(STATUSES)}")
        where = "deleted_at IS NULL" + ("" if status == "all" else " AND status = ?")
        params = () if status == "all" else (status,)
        rows = self.conn.execute(
            "SELECT id, title, status, due_date, completed_at FROM tasks"
            f" WHERE {where} ORDER BY status DESC, due_date IS NULL, due_date, id",
            params,
        ).fetchall()
        return [dict(row) for row in rows]

    def update(
        self,
        task_id: int,
        *,
        title: str | None = None,
        due_date: date | None = None,
        clear_due_date: bool = False,
    ) -> dict:
        if due_date is not None and clear_due_date:
            raise ValueError("Pass either a new due date or clear it, not both")
        changes = {}
        if title is not None:
            changes["title"] = _require_title(title)
        if due_date is not None or clear_due_date:
            changes["due_date"] = _date(due_date)
        if not changes:
            raise ValueError("Nothing to update")
        self.get(task_id)
        assignments = ", ".join(f"{column} = ?" for column in changes)
        with self.conn:
            self.conn.execute(
                f"UPDATE tasks SET {assignments}, updated_at = ? WHERE id = ?",
                (*changes.values(), to_iso(self.clock()), task_id),
            )
        return self.get(task_id)

    def complete(self, task_id: int) -> dict:
        if self.get(task_id)["status"] == "done":
            raise ValueError(f"Task {task_id} is already done")
        now = to_iso(self.clock())
        with self.conn:
            self.conn.execute(
                "UPDATE tasks SET status = 'done', completed_at = ?, updated_at = ? WHERE id = ?",
                (now, now, task_id),
            )
        return self.get(task_id)

    def delete(self, task_id: int) -> None:
        self.get(task_id)
        with self.conn:
            self.conn.execute(
                "UPDATE tasks SET deleted_at = ? WHERE id = ?", (to_iso(self.clock()), task_id)
            )


def _require_title(title: str) -> str:
    title = title.strip()
    if not title:
        raise ValueError("Task title must not be empty")
    return title


def _date(value: date | None) -> str | None:
    return value.isoformat() if value else None
