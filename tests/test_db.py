import sqlite3

import pytest

from assistant import db
from assistant.db import (
    ABOUT_ME_SEED,
    IMPORTED_MEMORIES_HEADER,
    MIGRATIONS,
    Migration,
    MigrationError,
)
from tests.fakes import IST


def v2_database(path) -> None:
    """A database as the v2 app left it: the baseline tables, some data, no schema version."""
    conn = sqlite3.connect(path)
    for statement in MIGRATIONS[0].statements:
        conn.execute(statement)
    conn.execute(
        "INSERT INTO todos (title, created_at, updated_at) VALUES ('Buy milk', 'then', 'then')"
    )
    conn.commit()
    conn.close()


def v3_database(path) -> None:
    """A database as v3 left it (schema version 2), with memories."""
    conn = sqlite3.connect(path)
    db.migrate(conn, None, IST, MIGRATIONS[:2])
    memory = (
        "INSERT INTO memories (content, embedding, embedding_model, created_at, updated_at,"
        " deleted_at) VALUES (?, x'00', 'model', 'then', 'then', ?)"
    )
    conn.execute(memory, ("Shopping list: eggs, milk", None))
    conn.execute(memory, ("Deleted memory", "then"))
    conn.execute(memory, ("Preparing for the GRE", None))
    conn.commit()
    conn.close()


def columns(conn, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def blocks(conn) -> dict[str, str]:
    return dict(conn.execute("SELECT name, content FROM blocks").fetchall())


def backups(tmp_path) -> list[str]:
    folder = tmp_path / "backups"
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def test_new_database_gets_every_migration_and_no_backup(tmp_path):
    conn = db.connect(str(tmp_path / "assistant.db"), IST)
    assert db.schema_version(conn) == len(MIGRATIONS)
    assert "priority" in columns(conn, "todos")
    assert columns(conn, "tags") == ["id", "name", "created_at"]
    assert columns(conn, "notes") == ["name", "description", "content", "created_at", "updated_at"]
    assert columns(conn, "conversation_log") == [
        "id",
        "at",
        "role",
        "content",
        "tool_calls",
        "tool_call_id",
    ]
    assert blocks(conn) == {"about_me": ABOUT_ME_SEED, "about_user": "", "working_memory": ""}
    assert columns(conn, "reminder_keyboards") == ["chat_id", "message_id", "todo_id", "sent_at"]
    assert columns(conn, "profile") == []
    assert backups(tmp_path) == []


def test_v2_database_is_backed_up_and_upgraded_with_its_data(tmp_path):
    path = tmp_path / "assistant.db"
    v2_database(path)
    conn = db.connect(str(path), IST)
    assert db.schema_version(conn) == len(MIGRATIONS)
    row = conn.execute("SELECT title, priority FROM todos").fetchone()
    assert tuple(row) == ("Buy milk", 0)
    assert blocks(conn) == {"about_me": ABOUT_ME_SEED, "about_user": "", "working_memory": ""}

    [backup] = backups(tmp_path)
    assert backup.startswith(f"assistant-before-schema-{len(MIGRATIONS)}-") and backup.endswith(
        ".db"
    )
    old = sqlite3.connect(tmp_path / "backups" / backup)
    assert old.execute("PRAGMA user_version").fetchone()[0] == 0
    assert "priority" not in columns(old, "todos")
    old.close()


def test_v3_memories_are_carried_over(tmp_path):
    path = tmp_path / "assistant.db"
    v3_database(path)
    conn = db.connect(str(path), IST)
    assert db.schema_version(conn) == len(MIGRATIONS)
    assert blocks(conn) == {
        "about_me": ABOUT_ME_SEED,
        "about_user": "",
        "working_memory": (
            f"{IMPORTED_MEMORIES_HEADER}\n- Shopping list: eggs, milk\n- Preparing for the GRE"
        ),
    }
    # The old memory tables are left in place, unused. The profile is gone.
    assert conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 3
    assert columns(conn, "profile") == []
    [backup] = backups(tmp_path)
    assert backup.startswith(f"assistant-before-schema-{len(MIGRATIONS)}-")


def test_reminder_keyboard_migration_preserves_existing_reminder(tmp_path):
    path = tmp_path / "assistant.db"
    conn = sqlite3.connect(path)
    db.migrate(conn, None, IST, MIGRATIONS[:3])
    reminder = "2026-09-27T11:30:00+00:00"
    with conn:
        conn.execute(
            "INSERT INTO todos (title, created_at, updated_at, remind_at, reminded_at)"
            " VALUES ('Buy milk', 'then', 'then', ?, ?)",
            (reminder, reminder),
        )
    conn.close()

    conn = db.connect(str(path), IST)
    row = conn.execute("SELECT remind_at, reminded_at FROM todos").fetchone()
    assert tuple(row) == (reminder, reminder)
    assert conn.execute("SELECT COUNT(*) FROM reminder_keyboards").fetchone()[0] == 0
    conn.close()


def test_up_to_date_database_is_not_backed_up_again(tmp_path):
    path = str(tmp_path / "assistant.db")
    db.connect(path, IST).close()
    v2 = tmp_path / "v2.db"
    v2_database(v2)
    db.connect(str(v2), IST).close()
    db.connect(str(v2), IST).close()
    assert len(backups(tmp_path)) == 1


def test_failed_migration_changes_nothing_and_keeps_the_backup(tmp_path):
    path = tmp_path / "assistant.db"
    v2_database(path)
    broken = (
        *MIGRATIONS,
        Migration(
            "Broken", ("CREATE TABLE extra (id INTEGER)", "ALTER TABLE missing ADD COLUMN x")
        ),
    )
    conn = sqlite3.connect(path)
    with pytest.raises(MigrationError) as error:
        db.migrate(conn, path, IST, broken)
    message = str(error.value)
    assert message.startswith(f"Migration {len(broken)} (Broken) failed: no such table: missing.")
    assert "still at schema version 0" in message
    assert "The backup is at" in message
    # Every migration ran in the same transaction, so all of them were rolled back.
    assert db.schema_version(conn) == 0
    assert "priority" not in columns(conn, "todos")
    assert columns(conn, "blocks") == []
    assert "section" in columns(conn, "profile")
    assert columns(conn, "extra") == []
    assert len(backups(tmp_path)) == 1


def test_newer_database_is_refused(tmp_path):
    path = tmp_path / "assistant.db"
    newer_version = len(MIGRATIONS) + 1
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA user_version = {newer_version}")
    conn.close()
    with pytest.raises(
        MigrationError, match=f"schema version {newer_version}, but this version of the app"
    ):
        db.connect(str(path), IST)


def test_backup_failure_stops_before_migrating(tmp_path):
    path = tmp_path / "assistant.db"
    v2_database(path)
    (tmp_path / "backups").write_text("a file where the backups folder should be")
    with pytest.raises(MigrationError, match="Couldn't back up the database"):
        db.connect(str(path), IST)
    conn = sqlite3.connect(path)
    assert db.schema_version(conn) == 0


def test_in_memory_database(conn):
    assert db.schema_version(conn) == len(MIGRATIONS)
