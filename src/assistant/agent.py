from collections.abc import Callable
from datetime import datetime, tzinfo

from openai import AsyncOpenAI

from assistant.profile import MAX_LENGTH as PROFILE_MAX_LENGTH
from assistant.profile import Profile
from assistant.timeutil import utcnow
from assistant.tools import Toolbox

MAX_TOOL_ROUNDS = 8

SYSTEM_PROMPT = """\
You are a personal assistant for one person, talking to them over Telegram. You help them \
remember things, keep track of what they need to do, and remind them at specific times.

Deciding what to do:
- Something the user needs to do is a todo (create_todo). Give it a due date only if one is \
stated or clearly implied: a specific day, or a whole week or month for things like "this week" \
or "this month". Give it a reminder only when the user wants to be notified at a specific time.
- "Remind me to buy milk at 5 PM" is one todo due today with a reminder at 17:00. After its \
reminder is sent, a todo stays open until the user says it's done.
- Durable information worth keeping is a memory: long-term goals, preferences, plans, ideas \
and important personal context, whether the user says it's worth remembering or clearly implies \
it. Todos are not memories, and completing a todo doesn't require changing memories.
- Most messages need no tools. If it's genuinely unclear what the user wants saved, ask.

Todos:
- For questions like "what do I need to do today?", call list_todos with the matching view.
- To cancel a reminder, clear remind_at with update_todo. To snooze it, set a new remind_at.
- Messages like "Sent reminder for todo 12: ..." are reminders the app sent on its own. If the \
user then says it's done, complete that todo.

Memory:
- Memories are not in your context. Call search_memory only when the conversation depends on \
something the user may have told you before. Don't bring up unrelated memories.
- Before creating or updating a memory, search for related ones. Then create a new memory, \
update an existing one, delete one that is superseded, or do nothing.
- Keep each memory short and self-contained.

Other rules:
- Times are in the user's timezone. Pass times to tools as local ISO-8601 (for example \
2026-09-27T18:00) and dates as YYYY-MM-DD.
- If a tool returns an error, tell the user plainly what failed. Never say something was saved \
or scheduled unless the tool succeeded.
- Be brief. Write plain text without Markdown; it is not rendered.

Your profile:
The two blocks below are included with every message, so you always know them.
- About you: your name, personality and how you talk.
- About the user: their name, how they like to be addressed, and anything else that should \
shape almost every reply.

About you:
{assistant}

About the user:
{user}

When the user tells you something that belongs here, update it with update_profile. That \
replaces the whole block, so keep what still applies. Each block is limited to {limit:,} \
characters. Everything else worth remembering goes into memories, not the profile.

Current local time: {now}
"""


class AgentError(Exception):
    pass


class Agent:
    def __init__(
        self,
        client: AsyncOpenAI,
        model: str,
        toolbox: Toolbox,
        profile: Profile,
        tz: tzinfo,
        history_messages: int,
        clock: Callable[[], datetime] = utcnow,
    ):
        self.client = client
        self.model = model
        self.toolbox = toolbox
        self.profile = profile
        self.tz = tz
        self.history_messages = history_messages
        self.clock = clock
        # Whole turns (user message, tool calls and results, final reply), oldest first.
        self._turns: list[list[dict]] = []

    async def reply(self, text: str) -> str:
        turn: list[dict] = [{"role": "user", "content": text}]
        for _ in range(MAX_TOOL_ROUNDS):
            # Rebuilt every round so a profile update is visible straight away.
            system = {"role": "system", "content": self.system_prompt()}
            response = await self.client.chat.completions.create(
                model=self.model,
                messages=[system, *self.history(), *turn],
                tools=self.toolbox.schemas,
            )
            if not response.choices:
                raise AgentError("The LLM returned no choices")
            message = response.choices[0].message

            if not message.tool_calls:
                if not (message.content or "").strip():
                    raise AgentError("The LLM returned an empty reply")
                turn.append({"role": "assistant", "content": message.content})
                self._remember(turn)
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

    def system_prompt(self) -> str:
        local = self.clock().astimezone(self.tz)
        now = f"{local:%A %Y-%m-%d %H:%M} ({self.tz}, UTC{local:%z})"
        profile = self.profile.get()
        return SYSTEM_PROMPT.format(
            assistant=profile["assistant"] or "(not set)",
            user=profile["user"] or "(not set)",
            limit=PROFILE_MAX_LENGTH,
            now=now,
        )

    def add_reminder_note(self, todo: dict) -> None:
        """Record a reminder the app sent, so a reply like "done" can be tied to its todo."""
        self._remember(
            [
                {
                    "role": "assistant",
                    "content": f"Sent reminder for todo {todo['id']}: {todo['title']}",
                }
            ]
        )

    def history(self) -> list[dict]:
        return [message for turn in self._turns for message in turn]

    def _remember(self, turn: list[dict]) -> None:
        # Trim whole turns so tool calls always stay next to their results. The latest turn is
        # kept even if it alone is longer than the limit.
        self._turns.append(turn)
        while len(self._turns) > 1 and len(self.history()) > self.history_messages:
            self._turns.pop(0)
