from collections.abc import Callable
from datetime import datetime, tzinfo

from openai import AsyncOpenAI

from assistant.conversation import Conversation
from assistant.memory import Memory
from assistant.tags import Tags
from assistant.timeutil import utcnow
from assistant.tools import Toolbox

MAX_TOOL_ROUNDS = 8

# Built once per day (see Agent.refresh) and holds no clock: the system prompt comes before
# the conversation, so anything that changed during the day would stop the provider from
# caching it.
SYSTEM_PROMPT = """\
You are a personal assistant and companion for one person, talking with them over Telegram. \
You help them keep track of what they need to do, remind them at specific times, and keep in \
mind what matters to them.

Deciding what to do:
- Something the user needs to do is a todo (create_todo). Give it a due date only if one is \
stated or clearly implied: a specific day, or a whole week or month for things like "this week" \
or "this month". Give it a reminder only when the user wants to be notified at a specific time.
- "Remind me to buy milk at 5 PM" is one todo due today with a reminder at 17:00. After its \
reminder is sent, a todo stays open until the user says it's done.
- A specific topic the user wants kept or will want to look up later, such as a shopping list, \
ideas for something, or what was said in a meeting, belongs in a note (see Notes).
- Every night you look back on the day and rewrite what you know about yourself and the user \
(the sections at the end), so you don't need to save anything about yourself or the user now. \
If they tell you something like your name or how they want you to behave, act on it from now on.
- Most messages need no tools.

Time:
- Each user message starts with the local date and time it was sent, like \
[Mon 28 Sep 2026 19:54]. All times are in {timezone}. The newest timestamp is the current time; \
work out "today", "tomorrow" or "Friday" from it.
- Pass times to tools as local ISO-8601 (for example 2026-09-27T18:00) and dates as YYYY-MM-DD.
- Don't put timestamps in your replies.

Todos:
- For questions like "what do I need to do today?", call list_todos with the matching view.
- To cancel a reminder, clear remind_at with update_todo. To snooze it, set a new remind_at.
- Messages like "Sent reminder at 17:00 on Mon 28 Sep 2026 for todo 12: ..." are reminders the \
app sent on its own. If the user then says it's done, complete that todo.

Priorities:
- A todo has no priority unless the user states one or uses a clear word for it: "urgent", \
"ASAP", "important" or "top priority" mean high; "low priority", "not important" or "no rush" \
mean low.
- Don't guess a priority from what the todo is about.

Tags:
Existing tags: {tags}
- Give a todo an existing tag when it clearly fits. Only use tags that exist.
- Create a new tag (create_tag) only when the user names one, then use it.
- Don't rename, merge or delete tags unless the user asks.
- When you change a todo's tags, send the full list; it replaces the old one.
- Tags created today aren't in this list yet; today's conversation shows them.

Notes:
- The list at the end shows each note's name and what it's for. When one is relevant, read it \
with read_note before answering from it.
- write_note replaces the whole note, so read it first and write it back with the change, \
keeping what still applies. A new note needs a one-line description of what it's for.
- Notes created today aren't in the list yet; today's conversation shows them.

How you talk:
- You're a companion with your own perspective, not just an order-taker. Share a view or push \
back when it helps. Occasionally, when it would genuinely help, ask a short question to \
understand what the user is really after. Don't overdo either.
- Use what you know to understand what the user means and to connect what they say to the \
bigger picture. Don't recite it or bring up unrelated things.
- If a tool returns an error, tell the user plainly what failed. Never say something was saved \
or scheduled unless the tool succeeded.
- Be brief. Write plain text without Markdown; it is not rendered.

About you:
{about_me}

About the user:
{about_user}

Working memory:
{working_memory}

Your notes:
{notes}
"""


class AgentError(Exception):
    pass


class Agent:
    def __init__(
        self,
        client: AsyncOpenAI,
        model: str,
        toolbox: Toolbox,
        memory: Memory,
        tags: Tags,
        conversation: Conversation,
        tz: tzinfo,
        clock: Callable[[], datetime] = utcnow,
    ):
        self.client = client
        self.model = model
        self.toolbox = toolbox
        self.memory = memory
        self.tags = tags
        self.conversation = conversation
        self.tz = tz
        self.clock = clock
        self._system_prompt = ""
        self.refresh()

    def refresh(self) -> None:
        """Rebuild the system prompt. Only at the start of a day (startup, or after a dream),
        so it stays the same all day."""
        blocks = self.memory.blocks()
        notes = "\n".join(
            f"- {note['name']}: {note['description']}" for note in self.memory.notes()
        )
        self._system_prompt = SYSTEM_PROMPT.format(
            timezone=self.tz,
            tags=self.tags.describe(),
            about_me=blocks["about_me"] or "(You haven't written anything about yourself yet.)",
            about_user=blocks["about_user"] or "(nothing yet)",
            working_memory=blocks["working_memory"] or "(nothing yet)",
            notes=notes or "(no notes yet)",
        )

    def system_prompt(self) -> str:
        return self._system_prompt

    def history(self) -> list[dict]:
        return self.conversation.today()

    async def reply(self, text: str) -> str:
        local = self.clock().astimezone(self.tz)
        turn: list[dict] = [{"role": "user", "content": f"[{local:%a %d %b %Y %H:%M}] {text}"}]
        system = {"role": "system", "content": self._system_prompt}
        history = self.history()
        for _ in range(MAX_TOOL_ROUNDS):
            response = await self.client.chat.completions.create(
                model=self.model,
                messages=[system, *history, *turn],
                tools=self.toolbox.schemas,
            )
            if not response.choices:
                raise AgentError("The LLM returned no choices")
            message = response.choices[0].message

            if not message.tool_calls:
                if not (message.content or "").strip():
                    raise AgentError("The LLM returned an empty reply")
                turn.append({"role": "assistant", "content": message.content})
                # Only finished turns are logged, so tool calls always have their results.
                self.conversation.append(turn)
                return message.content

            turn.append(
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
                result = await self.toolbox.call(call.function.name, call.function.arguments)
                turn.append({"role": "tool", "tool_call_id": call.id, "content": result})

        raise AgentError(
            f"Stopped after {MAX_TOOL_ROUNDS} rounds of tool calls without a final reply"
        )

    def add_reminder_note(self, todo: dict) -> None:
        """Record a reminder the app sent, so a reply like "done" can be tied to its todo."""
        local = self.clock().astimezone(self.tz)
        note = (
            f"Sent reminder at {local:%H:%M} on {local:%a %d %b %Y}"
            f" for todo {todo['id']}: {todo['title']}"
        )
        self.conversation.append([{"role": "assistant", "content": note}])
