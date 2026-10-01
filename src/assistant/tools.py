import json
import logging
from datetime import tzinfo

from assistant.memories import MAX_LIMIT, Memories
from assistant.profile import MAX_LENGTH as PROFILE_MAX_LENGTH
from assistant.profile import SECTIONS, Profile
from assistant.timeutil import parse_date, parse_local_datetime, to_local_iso
from assistant.todos import PERIODS, PRIORITIES, VIEWS, Todos

logger = logging.getLogger(__name__)


def _tool(name: str, description: str, properties: dict, required: tuple[str, ...] = ()) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": list(required),
                "additionalProperties": False,
            },
        },
    }


_ID = {"type": "integer"}
_DUE_DATE = {
    "type": "string",
    "description": "Local date YYYY-MM-DD. For a week or month, any date inside it.",
}
_DUE_PERIOD = {
    "type": "string",
    "enum": list(PERIODS),
    "description": "Whether the todo is for that day (default), its Monday-Sunday week, or its"
    " calendar month. Needs due_date.",
}
_REMIND_AT = {
    "type": "string",
    "description": "Local ISO-8601 datetime in the future, for example 2026-09-27T17:00. At that"
    " time the todo's title is sent to the user as-is.",
}
_PRIORITY = {
    "type": "string",
    "enum": list(PRIORITIES),
    "description": "Only when the user states a priority or uses a clear word for it. Default"
    " none.",
}
_TAGS = {
    "type": "array",
    "items": {"type": "string"},
    "description": "Existing tag names only. Replaces all of the todo's tags.",
}
_TAG = {"type": "string", "description": "A tag name."}
_FILTER = {
    "type": "string",
    "description": "Space-separated tag terms that must all match. 'work': has the tag."
    " '!work': doesn't have it (untagged todos count). For example '!work' for everything"
    " except work (e.g. personal todos when there's no personal tag), or 'shopping !work'.",
}

SCHEMAS = [
    _tool(
        "search_memory",
        "Search long-term memories about the user. Use it only when the conversation depends on"
        " something the user may have told you before, and before creating or updating a memory.",
        {
            "query": {"type": "string"},
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_LIMIT,
                "description": "Maximum number of results. Default 5.",
            },
        },
        ("query",),
    ),
    _tool(
        "create_memory",
        "Store a new long-term memory: durable information about the user, such as goals,"
        " preferences, plans, ideas or important personal context. Not for todos.",
        {"content": {"type": "string", "description": "A short, self-contained statement."}},
        ("content",),
    ),
    _tool(
        "update_memory",
        "Replace the content of an existing memory.",
        {"id": _ID, "content": {"type": "string"}},
        ("id", "content"),
    ),
    _tool("delete_memory", "Delete a memory that is wrong or superseded.", {"id": _ID}, ("id",)),
    _tool(
        "create_todo",
        "Create a todo: something the user needs to do. Optionally due on a day, in a week or in"
        " a month, and optionally with a reminder at a specific time. A reminder without a"
        " due_date makes the todo due on the reminder's day.",
        {
            "title": {
                "type": "string",
                "description": "Short, and written as the reminder message the user should get.",
            },
            "due_date": _DUE_DATE,
            "due_period": _DUE_PERIOD,
            "remind_at": _REMIND_AT,
            "priority": _PRIORITY,
            "tags": _TAGS,
        },
        ("title",),
    ),
    _tool(
        "list_todos",
        "List todos. today: due today or with a reminder today. this_week: due on a day this"
        " week or in this week (not this month's). this_month: anything due this month. all:"
        " every open todo, including undated ones. done: recently completed. Every view except"
        " done also includes overdue todos, marked overdue. With filter, only todos matching"
        " it.",
        {"view": {"type": "string", "enum": list(VIEWS)}, "filter": _FILTER},
        ("view",),
    ),
    _tool(
        "update_todo",
        "Change a todo's title, due date, reminder, priority or tags. An empty string for"
        " due_date or remind_at removes it. Setting remind_at again after a reminder was sent"
        " schedules a new one (snooze). tags replaces the whole list, so include the tags that"
        " still apply; an empty list removes them all.",
        {
            "id": _ID,
            "title": {"type": "string"},
            "due_date": _DUE_DATE,
            "due_period": _DUE_PERIOD,
            "remind_at": _REMIND_AT,
            "priority": _PRIORITY,
            "tags": _TAGS,
        },
        ("id",),
    ),
    _tool(
        "complete_todo",
        "Mark a todo as done. This also cancels its reminder.",
        {"id": _ID},
        ("id",),
    ),
    _tool("delete_todo", "Delete a todo and its reminder.", {"id": _ID}, ("id",)),
    _tool(
        "create_tag",
        "Create a new tag. Only when the user names a tag that doesn't exist yet.",
        {"name": _TAG},
        ("name",),
    ),
    _tool(
        "rename_tag",
        "Rename a tag on every todo that has it. Renaming onto an existing tag merges the two."
        " Only when the user asks.",
        {"name": _TAG, "new_name": _TAG},
        ("name", "new_name"),
    ),
    _tool(
        "delete_tag",
        "Delete a tag and remove it from every todo. The todos themselves are kept. Only when"
        " the user asks.",
        {"name": _TAG},
        ("name",),
    ),
    _tool(
        "update_profile",
        "Replace one block of the profile that is included with every message. The content"
        " replaces the whole block, so include what still applies. An empty string clears it.",
        {
            "section": {
                "type": "string",
                "enum": list(SECTIONS),
                "description": "assistant: about you. user: about the user.",
            },
            "content": {
                "type": "string",
                "description": f"At most {PROFILE_MAX_LENGTH} characters.",
            },
        },
        ("section", "content"),
    ),
]


class Toolbox:
    schemas = SCHEMAS

    def __init__(self, memories: Memories, todos: Todos, profile: Profile, tz: tzinfo):
        self.memories = memories
        self.todos = todos
        self.profile = profile
        self.tz = tz
        self._handlers = {
            schema["function"]["name"]: getattr(self, "_" + schema["function"]["name"])
            for schema in SCHEMAS
        }

    async def call(self, name: str, arguments: str) -> str:
        """Run a tool and return its JSON result. Failures become {"error": ...} for the LLM."""
        try:
            handler = self._handlers.get(name)
            if handler is None:
                raise ValueError(f"Unknown tool {name!r}")
            args = json.loads(arguments or "{}")
            if not isinstance(args, dict):
                raise ValueError("Tool arguments must be a JSON object")
            result = await handler(**args)
        except Exception as e:
            logger.exception("Tool %s failed", name)
            result = {"error": f"{type(e).__name__}: {e}"}
        return json.dumps(result, ensure_ascii=False)

    async def _search_memory(self, query: str, limit: int = 5) -> dict:
        found = await self.memories.search(query, int(limit))
        return {"memories": [{**m, "updated_at": self._local(m["updated_at"])} for m in found]}

    async def _create_memory(self, content: str) -> dict:
        return {"created": await self.memories.create(content)}

    async def _update_memory(self, id: int, content: str) -> dict:
        return {"updated": await self.memories.update(int(id), content)}

    async def _delete_memory(self, id: int) -> dict:
        self.memories.delete(int(id))
        return {"deleted": int(id)}

    async def _create_todo(
        self,
        title: str,
        due_date: str | None = None,
        due_period: str | None = None,
        remind_at: str | None = None,
        priority: str | None = None,
        tags: list[str] | None = None,
    ) -> dict:
        todo = self.todos.create(
            title,
            due_date=parse_date(due_date) if due_date else None,
            due_period=due_period or None,
            remind_at=parse_local_datetime(remind_at, self.tz) if remind_at else None,
            priority=priority or "none",
            tags=_tag_list(tags) or (),
        )
        return {"created": self._todo(todo)}

    async def _list_todos(self, view: str, filter: str | None = None) -> dict:
        return {"todos": [self._todo(todo) for todo in self.todos.list_view(view, filter)]}

    async def _update_todo(
        self,
        id: int,
        title: str | None = None,
        due_date: str | None = None,
        due_period: str | None = None,
        remind_at: str | None = None,
        priority: str | None = None,
        tags: list[str] | None = None,
    ) -> dict:
        todo = self.todos.update(
            int(id),
            title=title,
            due_date=parse_date(due_date) if due_date else None,
            due_period=due_period or None,
            clear_due=due_date == "",
            remind_at=parse_local_datetime(remind_at, self.tz) if remind_at else None,
            clear_reminder=remind_at == "",
            priority=priority or None,
            tags=_tag_list(tags),
        )
        return {"updated": self._todo(todo)}

    async def _complete_todo(self, id: int) -> dict:
        return {"completed": self._todo(self.todos.complete(int(id)))}

    async def _delete_todo(self, id: int) -> dict:
        self.todos.delete(int(id))
        return {"deleted": int(id)}

    async def _create_tag(self, name: str) -> dict:
        return {"created": self.todos.tags.create(name)}

    async def _rename_tag(self, name: str, new_name: str) -> dict:
        return self.todos.tags.rename(name, new_name)

    async def _delete_tag(self, name: str) -> dict:
        tag = self.todos.tags.require(name)[1]
        return {"deleted": tag, "todos_untagged": self.todos.tags.delete(tag)}

    async def _update_profile(self, section: str, content: str) -> dict:
        self.profile.update(section, content)
        return {"updated": section}

    def _todo(self, todo: dict) -> dict:
        return {
            "id": todo["id"],
            "title": todo["title"],
            "status": todo["status"],
            "priority": todo["priority"],
            "tags": todo["tags"],
            "due_period": todo["due_period"],
            "due_start": todo["due_start"],
            "due_end": todo["due_end"],
            "remind_at": self._local(todo["remind_at"]),
            "reminder_sent": todo["reminded_at"] is not None,
            "overdue": todo["overdue"],
            "completed_at": self._local(todo["completed_at"]),
        }

    def _local(self, value: str | None) -> str | None:
        return to_local_iso(value, self.tz)


def _tag_list(tags: list[str] | None) -> list[str] | None:
    # A bare string would otherwise be read one character at a time.
    if tags is not None and not isinstance(tags, list):
        raise ValueError("tags must be a list of tag names")
    return tags
