import json
import logging
from datetime import tzinfo

from assistant.memories import MAX_LIMIT, Memories
from assistant.reminders import Reminders
from assistant.tasks import Tasks
from assistant.timeutil import parse_date, parse_local_datetime, to_local_iso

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
        " preferences, plans, ideas or important personal context. Not for tasks or reminders.",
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
        "create_task",
        "Create a short-term task: something the user needs to do.",
        {
            "title": {"type": "string"},
            "due_date": {"type": "string", "description": "Optional local date, YYYY-MM-DD."},
        },
        ("title",),
    ),
    _tool(
        "list_tasks",
        "List the user's tasks.",
        {
            "status": {
                "type": "string",
                "enum": ["open", "done", "all"],
                "description": "Default open.",
            }
        },
    ),
    _tool(
        "update_task",
        "Change a task's title or due date.",
        {
            "id": _ID,
            "title": {"type": "string"},
            "due_date": {
                "type": "string",
                "description": "New local date YYYY-MM-DD, or an empty string to remove it.",
            },
        },
        ("id",),
    ),
    _tool("complete_task", "Mark a task as done.", {"id": _ID}, ("id",)),
    _tool("delete_task", "Delete a task.", {"id": _ID}, ("id",)),
    _tool(
        "create_reminder",
        "Schedule a one-time reminder. At that time the text is sent to the user exactly as"
        " written, without involving you.",
        {
            "time": {
                "type": "string",
                "description": "Local ISO-8601 datetime, for example 2026-09-27T18:00.",
            },
            "text": {
                "type": "string",
                "description": "The message the user will receive, for example 'Buy milk'.",
            },
        },
        ("time", "text"),
    ),
]


class Toolbox:
    schemas = SCHEMAS

    def __init__(self, memories: Memories, tasks: Tasks, reminders: Reminders, tz: tzinfo):
        self.memories = memories
        self.tasks = tasks
        self.reminders = reminders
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

    async def _create_task(self, title: str, due_date: str | None = None) -> dict:
        task = self.tasks.create(title, parse_date(due_date) if due_date else None)
        return {"created": self._task(task)}

    async def _list_tasks(self, status: str = "open") -> dict:
        return {"tasks": [self._task(task) for task in self.tasks.list_by_status(status)]}

    async def _update_task(
        self, id: int, title: str | None = None, due_date: str | None = None
    ) -> dict:
        task = self.tasks.update(
            int(id),
            title=title,
            due_date=parse_date(due_date) if due_date else None,
            clear_due_date=due_date == "",
        )
        return {"updated": self._task(task)}

    async def _complete_task(self, id: int) -> dict:
        return {"completed": self._task(self.tasks.complete(int(id)))}

    async def _delete_task(self, id: int) -> dict:
        self.tasks.delete(int(id))
        return {"deleted": int(id)}

    async def _create_reminder(self, time: str, text: str) -> dict:
        reminder = self.reminders.create(text, parse_local_datetime(time, self.tz))
        return {
            "created": {
                "id": reminder["id"],
                "text": reminder["text"],
                "time": self._local(reminder["fire_at_utc"]),
            }
        }

    def _task(self, task: dict) -> dict:
        return {**task, "completed_at": self._local(task["completed_at"])}

    def _local(self, value: str | None) -> str | None:
        return to_local_iso(value, self.tz)
