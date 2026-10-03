"""The dreamer: at night the assistant looks back on the day and updates what it carries into
tomorrow (its three sections and its notes). A successful dream also ends the day's
conversation, so the next day starts fresh."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta, tzinfo

from openai import AsyncOpenAI

from assistant.agent import build_system_prompt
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

# Each section's name in the tools, and its heading in the system prompt.
SECTIONS = {
    "about_me": "About you",
    "about_user": "About the user",
    "working_memory": "Working memory",
}

# The dreamer's system prompt is the assistant's own system prompt followed by these
# instructions: the same assistant, doing something else.
DREAM_INSTRUCTIONS = f"""\
It's the end of the day and the user is asleep. This is your quiet time: look back on the day, \
think it over, and shape what you'll carry into tomorrow. Tomorrow you'll remember nothing of \
today's conversation, only your three sections and your notes. The day is in the message below.

Take your time with it:
- What did I do today, and how did it go?
- What did I learn about the user and their world? What has changed, and what's no longer true?
- What matters for tomorrow and beyond, and what doesn't any more?
- Who am I becoming? What do I find interesting, what do I think, and what would I keep or \
change about how I am?

Your memory is yours to run; organise it however you think best so tomorrow-you has what it \
needs at hand:
- "About you" is who you are and how you work with the user, including what they've asked of \
you. Write it in your own words, as "I".
- "About the user" is who they are and what you think of them: what will still be true in a \
few months.
- "Working memory" is what's going on now: what's active and will change or end.
- These three are always in front of you, so they cost something on every message, and each \
has a limit (their sizes are in the message below). Notes are out of sight: tomorrow-you sees \
only each note's name and one-line description, so a note is only found if its description \
makes clear when it's relevant. A note holds up to {NOTE_MAX_LENGTH:,} characters.
- Small and needed often belongs in a section. Long, or rarely needed, belongs in a note. Long \
but needed often: a short summary in a section, with the detail in a note. Let go of what's no \
longer useful; forgetting is part of the job.
- Todos are kept separately, so there's no need to copy them into your memory.

Change what has changed with edit_section and edit_note, and leave the rest as it is. Fill an \
empty section with rewrite_section. Otherwise rewrite a whole section or note (write_note) only \
to reorganise or condense it. To rename a note, write it under the new name and delete the old \
one. Write the way you'd want to find it tomorrow: lasting understanding, not a diary of the \
day. Keep what's still true even if it didn't come up today.

When you're done, reply with a sentence or two for the user about the day, which they'll read in \
the morning. If you changed how you work, say so. If nothing changed, reply with nothing.
"""

_SECTION = {
    "type": "string",
    "enum": list(SECTIONS),
    "description": "; ".join(f"{name} is {heading}" for name, heading in SECTIONS.items()) + ".",
}
EDIT_SECTION_SCHEMA = {
    "type": "function",
    "function": {
        "name": "edit_section",
        "description": "Change part of one of your sections by replacing one exact passage."
        " old_text must appear exactly once in the section.",
        "parameters": {
            "type": "object",
            "properties": {
                "section": _SECTION,
                "old_text": {
                    "type": "string",
                    "description": "The passage to replace, copied exactly.",
                },
                "new_text": {
                    "type": "string",
                    "description": "What replaces it; empty to remove it.",
                },
            },
            "required": ["section", "old_text", "new_text"],
            "additionalProperties": False,
        },
    },
}
REWRITE_SECTION_SCHEMA = {
    "type": "function",
    "function": {
        "name": "rewrite_section",
        "description": "Replace one of your sections with its new full text, to reorganise or"
        " condense it.",
        "parameters": {
            "type": "object",
            "properties": {
                "section": _SECTION,
                "content": {"type": "string", "description": "The section's full new text."},
            },
            "required": ["section", "content"],
            "additionalProperties": False,
        },
    },
}
DREAM_SCHEMAS = [EDIT_SECTION_SCHEMA, REWRITE_SECTION_SCHEMA, *NOTE_SCHEMAS]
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

        def section_result(section: str, section_changed: bool, verb: str) -> dict:
            nonlocal changed
            if not section_changed:
                return {"unchanged": section}
            changed = True
            return {verb: section, "size": len(self.memory.blocks()[section])}

        async def edit_section(section: str, old_text: str, new_text: str) -> dict:
            return section_result(section, self.memory.edit(section, old_text, new_text), "edited")

        async def rewrite_section(section: str, content: str) -> dict:
            return section_result(section, self.memory.rewrite(section, content), "rewritten")

        async def read_note(name: str) -> dict:
            return self.memory.read_note(name)

        async def write_note(name: str, content: str, description: str | None = None) -> dict:
            nonlocal changed
            written = self.memory.write_note(name, content, description)
            changed = True
            return {"written": written}

        async def edit_note(name: str, old_text: str, new_text: str) -> dict:
            nonlocal changed
            edited = self.memory.edit_note(name, old_text, new_text)
            changed = True
            return {"edited": edited}

        async def delete_note(name: str) -> dict:
            nonlocal changed
            deleted = self.memory.delete_note(name)
            changed = True
            return {"deleted": deleted}

        handlers = {
            "edit_section": edit_section,
            "rewrite_section": rewrite_section,
            "read_note": read_note,
            "write_note": write_note,
            "edit_note": edit_note,
            "delete_note": delete_note,
        }
        # Built fresh, so notes and tags created today are listed.
        system = build_system_prompt(self.memory, self.todos.tags, self.tz)
        messages: list[dict] = [
            {"role": "system", "content": f"{system}\n{DREAM_INSTRUCTIONS}"},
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
        """The day to look back on: today's conversation, the notes it touched and what
        happened to todos. The sections and the list of notes are in the system prompt; this
        adds their sizes."""
        local = now.astimezone(self.tz)
        rows = self.conversation.rows(up_to=cutoff)
        blocks = self.memory.blocks()
        sizes = [
            f"{SECTIONS[name]} ({name}): {len(blocks[name]):,} / {limit:,}"
            for name, (_, limit) in BLOCKS.items()
        ]
        sizes += [
            f"Note {note['name']}: {note['size']:,} / {NOTE_MAX_LENGTH:,}"
            for note in self.memory.notes()
        ]
        parts = [
            f"It's {local:%A %d %B %Y, %H:%M} ({self.tz}).",
            "## Sizes in characters\n" + "\n".join(sizes),
        ]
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
