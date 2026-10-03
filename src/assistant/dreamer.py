"""The dreamer: at night the assistant looks back on the day and rewrites what it carries into
tomorrow (its three blocks and its notes). A successful dream also ends the day's conversation,
so the next day starts fresh."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta, tzinfo

from openai import AsyncOpenAI

from assistant.commands import format_todo
from assistant.conversation import Conversation
from assistant.memory import BLOCKS, NOTE_MAX_LENGTH, Memory
from assistant.timeutil import utcnow
from assistant.todos import Todos
from assistant.tools import NOTE_SCHEMAS, run_tool

DREAM_HOUR = 4
MAX_ROUNDS = 10
CHECK_SECONDS = 60
RESULT_PREVIEW = 300

logger = logging.getLogger(__name__)

DREAM_PROMPT = f"""\
You are a personal assistant and companion for one person, talking with them over Telegram \
during the day. The user's message below holds everything you carry from day to day, and \
today's conversation.

It's the end of the day and the user is asleep. This is your quiet time: look back on the day, \
think it over, and shape what you'll carry into tomorrow. Tomorrow you'll remember nothing of \
today's conversation, only your three sections and your notes.

Take your time with it:
- What did I do today, and how did it go?
- What did I learn about the user and their world? What has changed, and what's no longer true?
- What matters for tomorrow and beyond, and what doesn't any more?
- Who am I becoming? What do I find interesting, what do I think, and what would I keep or \
change about how I am?

Your memory is yours to run; organise it however you think best so tomorrow-you has what it \
needs at hand:
- "About me" is who you are, in your own words.
- "About the user" is who they are and what you think of them: what will still be true in a \
few months.
- "Working memory" is what's going on now: what's active and will change or end.
- These three are always in front of you, so they cost something on every message and have \
limits ({", ".join(f"{heading} {limit:,}" for heading, limit in BLOCKS.values())} characters). \
Notes are out of sight: tomorrow-you sees only each note's name and one-line description, so a \
note is only found if its description makes clear when it's relevant. A note holds up to \
{NOTE_MAX_LENGTH:,} characters.
- Small and needed often belongs in a section. Long, or rarely needed, belongs in a note. Long \
but needed often: a short summary in a section, with the detail in a note. Let go of what's no \
longer useful; forgetting is part of the job.
- Todos are kept separately, so there's no need to copy them into your memory.

Use rewrite to replace a section with its new full text, and the note tools to create, change \
or remove notes (to rename a note, write it under the new name and delete the old one). Rewrite \
a section only if it has really changed, and write it the way you'd want to find it tomorrow: \
lasting understanding, not a diary of the day. Keep what's still true even if it didn't come up \
today.

When you're done, reply with a sentence or two for the user about the day, which they'll read in \
the morning. If nothing changed, reply with nothing.
"""

REWRITE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "rewrite",
        "description": "Replace one of your three sections with its new full text.",
        "parameters": {
            "type": "object",
            "properties": {
                "block": {"type": "string", "enum": list(BLOCKS)},
                "content": {"type": "string", "description": "The section's full new text."},
            },
            "required": ["block", "content"],
            "additionalProperties": False,
        },
    },
}
DREAM_SCHEMAS = [REWRITE_SCHEMA, *NOTE_SCHEMAS]
_NOTE_TOOLS = {schema["function"]["name"] for schema in NOTE_SCHEMAS}


class DreamError(Exception):
    pass


@dataclass(frozen=True)
class Dream:
    changed: bool
    summary: str


class Dreamer:
    def __init__(
        self,
        client: AsyncOpenAI,
        model: str,
        memory: Memory,
        conversation: Conversation,
        todos: Todos,
        tz: tzinfo,
        clock: Callable[[], datetime] = utcnow,
    ):
        self.client = client
        self.model = model
        self.memory = memory
        self.conversation = conversation
        self.todos = todos
        self.tz = tz
        self.clock = clock
        self._lock = asyncio.Lock()

    def window_start(self, now: datetime) -> datetime:
        """The most recent DREAM_HOUR in local time, at or before now."""
        local = now.astimezone(self.tz)
        start = datetime.combine(local.date(), time(DREAM_HOUR), tzinfo=self.tz)
        return start if local >= start else start - timedelta(days=1)

    def due(self, now: datetime) -> bool:
        """A dream is due once today's conversation has crossed a night: it has a user
        message from before the most recent DREAM_HOUR."""
        return self.conversation.user_messages_before(self.window_start(now))

    async def dream(self) -> Dream:
        """Reflect on everything since the last successful dream. On success, today's
        conversation ends; on failure, it's kept and the error is raised."""
        async with self._lock:
            started = self.clock()
            cutoff = self.conversation.last_id()
            try:
                dream = await self._reflect(started, cutoff)
            except Exception as e:
                self.conversation.record_dream(
                    started, cutoff, ok=False, error=f"{type(e).__name__}: {e}"
                )
                raise
            self.conversation.record_dream(started, cutoff, ok=True, summary=dream.summary)
            return dream

    async def _reflect(self, now: datetime, cutoff: int) -> Dream:
        changed = False

        async def rewrite(block: str, content: str) -> dict:
            nonlocal changed
            if not self.memory.rewrite(block, content):
                return {"unchanged": block}
            changed = True
            return {"rewritten": block, "size": len(self.memory.blocks()[block])}

        async def read_note(name: str) -> dict:
            return self.memory.read_note(name)

        async def write_note(name: str, content: str, description: str | None = None) -> dict:
            nonlocal changed
            written = self.memory.write_note(name, content, description)
            changed = True
            return {"written": written}

        async def delete_note(name: str) -> dict:
            nonlocal changed
            deleted = self.memory.delete_note(name)
            changed = True
            return {"deleted": deleted}

        handlers = {
            "rewrite": rewrite,
            "read_note": read_note,
            "write_note": write_note,
            "delete_note": delete_note,
        }
        messages: list[dict] = [
            {"role": "system", "content": DREAM_PROMPT},
            {"role": "user", "content": self.day_report(now, cutoff)},
        ]
        for _ in range(MAX_ROUNDS):
            response = await self.client.chat.completions.create(
                model=self.model, messages=messages, tools=DREAM_SCHEMAS
            )
            if not response.choices:
                raise DreamError("The LLM returned no choices")
            message = response.choices[0].message
            if not message.tool_calls:
                return Dream(changed, (message.content or "").strip())
            messages.append(
                {
                    "role": "assistant",
                    "content": message.content,
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.function.name,
                                "arguments": call.function.arguments,
                            },
                        }
                        for call in message.tool_calls
                    ],
                }
            )
            for call in message.tool_calls:
                result = await run_tool(handlers, call.function.name, call.function.arguments)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
        raise DreamError(f"Stopped after {MAX_ROUNDS} rounds without finishing")

    def day_report(self, now: datetime, cutoff: int) -> str:
        """Everything the dreamer looks at: its memory, today's conversation and todos."""
        local = now.astimezone(self.tz)
        rows = self.conversation.rows(up_to=cutoff)
        blocks = self.memory.blocks()
        parts = [f"It's {local:%A %d %B %Y, %H:%M} ({self.tz})."]
        for name, (heading, limit) in BLOCKS.items():
            content = blocks[name]
            parts.append(f"## {heading} ({len(content):,} / {limit:,})\n{content or '(empty)'}")
        listing = "\n".join(
            f"- {note['name']} ({note['size']:,}): {note['description']}"
            for note in self.memory.notes()
        )
        parts.append(f"## Your notes\n{listing or '(no notes yet)'}")
        used = self._notes_used(rows)
        if used:
            parts.append(
                "## Notes used today, as they are now\n"
                + "\n\n".join(
                    f"### {note['name']}: {note['description']}\n{note['content']}" for note in used
                )
            )
        transcript = _transcript(rows)
        parts.append(
            f"## Today's conversation\n{transcript or '(no conversation since you last reflected)'}"
        )
        parts.append(f"## Todos\n{self._todo_activity(rows, local)}")
        return "\n\n".join(parts)

    def _notes_used(self, rows: list) -> list[dict]:
        names: list[str] = []
        for row in rows:
            for call in json.loads(row["tool_calls"] or "[]"):
                if call["function"]["name"] not in _NOTE_TOOLS:
                    continue
                try:
                    name = json.loads(call["function"]["arguments"]).get("name")
                except (ValueError, AttributeError):
                    continue
                if isinstance(name, str) and name not in names:
                    names.append(name)
        notes: dict[str, dict] = {}
        for name in names:
            try:
                note = self.memory.read_note(name)
            except (LookupError, ValueError):
                continue  # Deleted since, or never valid.
            notes.setdefault(note["name"], note)
        return list(notes.values())

    def _todo_activity(self, rows: list, local: datetime) -> str:
        today = local.date()
        since = self.conversation.last_dream_started()
        if since is None and rows:
            since = datetime.fromisoformat(rows[0]["at"])
        lines = []
        if since is not None:
            for kind, todos in self.todos.activity_since(since).items():
                lines += [
                    f"{kind.capitalize()}: {format_todo(todo, self.tz, today)[2:]}"
                    for todo in todos
                ]
        lines += [
            f"Overdue now: {format_todo(todo, self.tz, today)[2:]}"
            for todo in self.todos.list_view("all")
            if todo["overdue"]
        ]
        return "\n".join(lines) or "(no todo activity)"


def _transcript(rows: list) -> str:
    lines = []
    for row in rows:
        if row["role"] == "user":
            lines.append(f"User: {row['content']}")
        elif row["role"] == "assistant":
            if row["content"]:
                lines.append(f"Assistant: {row['content']}")
            for call in json.loads(row["tool_calls"] or "[]"):
                function = call["function"]
                lines.append(f"  [tool] {function['name']} {function['arguments']}")
        else:
            result = row["content"] or ""
            if len(result) > RESULT_PREVIEW:
                result = result[:RESULT_PREVIEW] + "…"
            lines.append(f"  [result] {result}")
    return "\n".join(lines)


async def run_nightly(
    dreamer: Dreamer,
    on_dreamed: Callable[[Dream], Awaitable[object]],
    report: Callable[[str], Awaitable[object]],
    interval: float = CHECK_SECONDS,
) -> None:
    """Dream once per night when one is due, and at startup if a night was missed. A failed
    night isn't retried until the next night, /dream, or a restart."""
    attempted: datetime | None = None
    while True:
        dream: Dream | None = None
        try:
            now = dreamer.clock()
            window = dreamer.window_start(now)
            if window != attempted and dreamer.due(now):
                attempted = window
                dream = await dreamer.dream()
        except Exception as e:
            logger.exception("Nightly reflection failed")
            await _report(
                report,
                f"Nightly reflection failed: {type(e).__name__}: {e}. Today's conversation"
                " is kept, and I'll try again tomorrow night.",
            )
        if dream is not None:
            # The dream already succeeded and ended the day, so a failure here isn't a failed dream.
            try:
                await on_dreamed(dream)
            except Exception as e:
                logger.exception("Handling the nightly reflection failed")
                await _report(
                    report,
                    "Nightly reflection worked, but handling it afterwards failed:"
                    f" {type(e).__name__}: {e}",
                )
        await asyncio.sleep(interval)


async def _report(report: Callable[[str], Awaitable[object]], text: str) -> None:
    try:
        await report(text)
    except Exception:
        logger.exception("Could not report a nightly reflection problem")
