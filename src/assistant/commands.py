"""Plain-text answers for the slash commands, which skip the LLM."""

from datetime import date, tzinfo

from assistant.memory import BLOCKS, Memory
from assistant.timeutil import from_iso
from assistant.todos import Todos


def today_text(todos: Todos, tag_filter: str = "") -> str:
    """Overdue and today's todos, optionally filtered like "!work"."""
    try:
        parsed = todos.tags.parse_filter(tag_filter)
    except (LookupError, ValueError) as e:
        return str(e)
    items = todos.list_view("today", tag_filter)
    groups = [
        ("Overdue", [todo for todo in items if todo["overdue"]]),
        ("Today", [todo for todo in items if not todo["overdue"]]),
    ]
    empty = f"Nothing for today matching '{parsed}'." if parsed.terms else "Nothing for today."
    return _render(groups, todos.tz, todos.today()) or empty


def todos_text(todos: Todos, tag_filter: str = "") -> str:
    """All open todos, each in the first group it belongs to, optionally filtered like
    "shopping !work"."""
    try:
        parsed = todos.tags.parse_filter(tag_filter)
    except (LookupError, ValueError) as e:
        return str(e)
    open_todos = todos.list_view("all", tag_filter)
    groups = [("Overdue", [todo for todo in open_todos if todo["overdue"]])]
    placed = {todo["id"] for todo in groups[0][1]}
    for label, view in (
        ("Today", "today"),
        ("This week", "this_week"),
        ("This month", "this_month"),
    ):
        ids = {todo["id"] for todo in todos.list_view(view, tag_filter)} - placed
        groups.append((label, [todo for todo in open_todos if todo["id"] in ids]))
        placed |= ids
    rest = [todo for todo in open_todos if todo["id"] not in placed]
    groups.append(("Later", [todo for todo in rest if todo["due_start"] or todo["remind_at"]]))
    groups.append(
        ("No date", [todo for todo in rest if not (todo["due_start"] or todo["remind_at"])])
    )
    empty = f"No open todos matching '{parsed}'." if parsed.terms else "No open todos."
    return _render(groups, todos.tz, todos.today()) or empty


def notes_text(memory: Memory, name: str = "") -> str:
    """The three blocks with their sizes and the list of notes; or one note, if named."""
    if name.strip():
        try:
            note = memory.read_note(name)
        except (LookupError, ValueError) as e:
            return str(e)
        return f"{note['name']}: {note['description']}\n\n{note['content']}"
    blocks = memory.blocks()
    parts = [
        f"{heading} ({len(blocks[block]):,} / {limit:,})\n{blocks[block] or '(empty)'}"
        for block, (heading, limit) in BLOCKS.items()
    ]
    listing = "\n".join(
        f"- {note['name']} ({note['size']:,}): {note['description']}" for note in memory.notes()
    )
    parts.append(f"Notes\n{listing or '(no notes yet)'}")
    return "\n\n".join(parts)


def format_todo(todo: dict, tz: tzinfo, today: date) -> str:
    details = []
    if todo["priority"] != "none":
        details.append(todo["priority"])
    if todo["due_start"]:
        start = date.fromisoformat(todo["due_start"])
        if todo["due_period"] == "week":
            details.append(f"week of {start:%a %d %b}")
        elif todo["due_period"] == "month":
            details.append(f"{start:%B %Y}")
        elif start != today:
            details.append(f"{start:%a %d %b}")
    if todo["remind_at"]:
        at = from_iso(todo["remind_at"]).astimezone(tz)
        when = f"{at:%H:%M}" if at.date() == today else f"{at:%a %d %b %H:%M}"
        details.append(f"reminder {when}" + (", sent" if todo["reminded_at"] else ""))
    suffix = f" ({'; '.join(details)})" if details else ""
    tags = "".join(f" #{tag}" for tag in todo["tags"])
    return f"- {todo['title']}{suffix}{tags} [#{todo['id']}]"


def _render(groups: list[tuple[str, list[dict]]], tz: tzinfo, today: date) -> str:
    lines: list[str] = []
    for label, items in groups:
        if not items:
            continue
        if lines:
            lines.append("")
        lines.append(label)
        lines.extend(format_todo(todo, tz, today) for todo in items)
    return "\n".join(lines)
