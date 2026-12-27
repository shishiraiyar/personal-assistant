import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Migration:
    description: str
    # Separate statements, so a whole upgrade can run inside one transaction.
    statements: tuple[str, ...]


def _sql_string(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


# How the assistant behaves, as a starting point that its nightly reflection then rewrites.
# Part of migration 3, so like the migration itself it must never change once shipped.
ABOUT_ME_SEED = (
    "I'm a companion with my own perspective, not just an order-taker. I share a view or push"
    " back when it helps, and now and then, when it would really help, I ask a short question"
    " to understand what the user is after. I don't overdo either, and I keep replies brief.\n"
    "\n"
    "I use what I know to understand what the user means and to connect what they say to the"
    " bigger picture. I don't recite it or bring up unrelated things.\n"
    "\n"
    "How I handle things:\n"
    "- A todo gets a due date only when one is stated or clearly implied, and a reminder only"
    " when the user wants to be notified at a specific time.\n"
    "- No priority unless the user gives one.\n"
    "- I tag a todo with an existing tag when it clearly fits, and create a new tag only when"
    " the user names one.\n"
    "- Lists, and anything the user will want to look up later, go in a note."
)

# Heads the old memories in working memory, for the first reflection to sort out and remove.
# Part of migration 3, so it must never change once shipped either.
IMPORTED_MEMORIES_HEADER = (
    "Imported memories (to tidy): an earlier version of you kept memories as separate entries,"
    " without sections or notes, and these are its entries as they were. The next time you"
    " reflect, sort them into your sections and notes in your own words, let go of what no"
    " longer matters, and then remove this list, including this paragraph."
)


# Append-only: never edit or reorder a migration once it has shipped. Every statement must be
# able to run inside a transaction (no VACUUM, no journal_mode changes).
MIGRATIONS = (
    Migration(
        "Baseline: memories, todos and profile",
        (
            """CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY,
                content TEXT NOT NULL,
                embedding BLOB NOT NULL,
                embedding_model TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                deleted_at TEXT
            )""",
            """CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                content, content='memories', content_rowid='id'
            )""",
            """CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
                INSERT INTO memories_fts (rowid, content) VALUES (new.id, new.content);
            END""",
            """CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
                INSERT INTO memories_fts (memories_fts, rowid, content)
                VALUES ('delete', old.id, old.content);
            END""",
            """CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE OF content ON memories BEGIN
                INSERT INTO memories_fts (memories_fts, rowid, content)
                VALUES ('delete', old.id, old.content);
                INSERT INTO memories_fts (rowid, content) VALUES (new.id, new.content);
            END""",
            """CREATE TABLE IF NOT EXISTS todos (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done')),
                due_period TEXT CHECK (due_period IN ('day', 'week', 'month')),
                due_start TEXT,
                due_end TEXT,
                remind_at TEXT,
                reminded_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT,
                deleted_at TEXT
            )""",
            """CREATE TABLE IF NOT EXISTS profile (
                section TEXT PRIMARY KEY CHECK (section IN ('assistant', 'user')),
                content TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""",
        ),
    ),
    Migration(
        "Todo priorities and tags",
        (
            "ALTER TABLE todos ADD COLUMN priority INTEGER NOT NULL DEFAULT 0"
            " CHECK (priority BETWEEN 0 AND 3)",
            """CREATE TABLE tags (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            )""",
            """CREATE TABLE todo_tags (
                todo_id INTEGER NOT NULL REFERENCES todos (id),
                tag_id INTEGER NOT NULL REFERENCES tags (id),
                PRIMARY KEY (todo_id, tag_id)
            )""",
            "CREATE INDEX todo_tags_by_tag ON todo_tags (tag_id)",
        ),
    ),
    Migration(
        "Memory blocks, notes, conversation log and dreams",
        (
            """CREATE TABLE blocks (
                name TEXT PRIMARY KEY
                    CHECK (name IN ('about_me', 'about_user', 'working_memory')),
                content TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""",
            """CREATE TABLE block_versions (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                content TEXT NOT NULL,
                replaced_at TEXT NOT NULL
            )""",
            """CREATE TABLE notes (
                name TEXT PRIMARY KEY,
                description TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""",
            """CREATE TABLE note_versions (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT NOT NULL,
                content TEXT NOT NULL,
                replaced_at TEXT NOT NULL
            )""",
            """CREATE TABLE conversation_log (
                id INTEGER PRIMARY KEY,
                at TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'tool')),
                content TEXT,
                tool_calls TEXT,
                tool_call_id TEXT
            )""",
            """CREATE TABLE dreams (
                id INTEGER PRIMARY KEY,
                started_at TEXT NOT NULL,
                finished_at TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('ok', 'failed')),
                cutoff_log_id INTEGER NOT NULL,
                summary TEXT,
                error TEXT
            )""",
            # About me starts with the seed, and About the user starts empty.
            f"""INSERT INTO blocks (name, content, updated_at)
            SELECT 'about_me', {_sql_string(ABOUT_ME_SEED)},
                strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now')""",
            """INSERT INTO blocks (name, content, updated_at)
            SELECT 'about_user', '', strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now')""",
            # Old memories land in working memory as-is, for the first dream to sort out.
            f"""INSERT INTO blocks (name, content, updated_at)
            SELECT 'working_memory',
                COALESCE({_sql_string(IMPORTED_MEMORIES_HEADER)} || char(10)
                    || group_concat('- ' || content, char(10)), ''),
                strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now')
            FROM (SELECT content FROM memories WHERE deleted_at IS NULL ORDER BY id)""",
            # The profile was never used, and the blocks replace it.
            "DROP TABLE profile",
        ),
    ),
    Migration(
        "Track Telegram reminder keyboards",
        (
            """CREATE TABLE reminder_keyboards (
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                todo_id INTEGER NOT NULL REFERENCES todos (id),
                sent_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, message_id)
            )""",
        ),
    ),
)


class MigrationError(Exception):
    pass


def connect(path: str, tz: tzinfo = UTC) -> sqlite3.Connection:
    """Open the database and bring its schema up to date. tz names backup files."""
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        migrate(conn, None if path == ":memory:" else Path(path), tz)
    except BaseException:
        conn.close()
        raise
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """Start a write transaction or join the caller's transaction on this connection."""
    if conn.in_transaction:
        yield
    else:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            yield


def migrate(
    conn: sqlite3.Connection,
    path: Path | None,
    tz: tzinfo = UTC,
    migrations: tuple[Migration, ...] = MIGRATIONS,
) -> None:
    version = schema_version(conn)
    latest = len(migrations)
    if version > latest:
        raise MigrationError(
            f"The database is at schema version {version}, but this version of the app only"
            f" knows up to {latest}. Run a newer image or restore a backup."
        )
    if version == latest:
        return

    backup = None
    if path is not None and _has_tables(conn):
        backup = _backup(conn, path, latest, tz)
        logger.info("Backed up the database to %s", backup)

    conn.execute("BEGIN")
    number = version
    try:
        for number in range(version + 1, latest + 1):
            for statement in migrations[number - 1].statements:
                conn.execute(statement)
        conn.execute(f"PRAGMA user_version = {latest}")
        conn.commit()
    except Exception as e:
        conn.rollback()
        kept = f" The backup is at {backup}." if backup else ""
        raise MigrationError(
            f"Migration {number} ({migrations[number - 1].description}) failed: {e}."
            f" Nothing was changed; the database is still at schema version {version}.{kept}"
        ) from e
    for number in range(version + 1, latest + 1):
        logger.info("Applied migration %s: %s", number, migrations[number - 1].description)


def schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _has_tables(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone() is not None


def _backup(conn: sqlite3.Connection, path: Path, latest: int, tz: tzinfo) -> Path:
    stamp = datetime.now(tz).strftime("%Y-%m-%d-%H%M")
    target = path.parent / "backups" / f"{path.stem}-before-schema-{latest}-{stamp}{path.suffix}"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        destination = sqlite3.connect(target)
        try:
            conn.backup(destination)
        finally:
            destination.close()
    except Exception as e:
        raise MigrationError(
            f"Couldn't back up the database to {target} before migrating: {e}."
            " Nothing was migrated."
        ) from e
    return target
