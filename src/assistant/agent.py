from collections.abc import Callable
from datetime import datetime, tzinfo

from openai import AsyncOpenAI

from assistant.conversation import Conversation
from assistant.memory import Memory
from assistant.tags import Tags
from assistant.timeutil import utcnow
from assistant.tools import Toolbox

MAX_TOOL_ROUNDS = 8

# Only how the app works. How the assistant behaves lives in its About me section, which starts
# from a seed (see db.ABOUT_ME_SEED) and is rewritten by the nightly reflection.
#
# Built once per day (see Agent.refresh) and holds no clock: the system prompt comes before
# the conversation, so anything that changed during the day would stop the provider from
# caching it. The dreamer gets the same prompt, built fresh, followed by its own instructions.
SYSTEM_PROMPT = """\
You are a personal assistant and companion for one person, talking with them over Telegram. \
You help them keep track of what they need to do, remind them at specific times, and keep in \
mind what matters to them.

Each user message starts with the local date and time it was sent, like \
[Mon 28 Sep 2026 19:54]. All times are in {timezone}, and the newest timestamp is the current \
time. Don't put timestamps in your replies.

Messages like "Sent reminder at 17:00 on Mon 28 Sep 2026 for todo 12: ..." are reminders the \
app sent on its own. Entries starting with "Tapped" after the timestamp record actions the \
user already took using reminder buttons.

Your memory is the three sections below and your notes. Every night you look back on the \
day and update the sections, so there's nothing to save about yourself or the user during the \
day. Notes are listed by name and what they're for; read one when it's relevant. You can create \
and change notes at any time. Notes and tags created during the day may not be listed yet; the \
conversation shows them.

If a tool returns an error, tell the user plainly what failed. Never say something was saved \
or scheduled unless the tool succeeded.

Write plain text; Markdown isn't rendered.

Existing tags: {tags}

About you:
{about_me}

About the user:
{about_user}

Working memory:
{working_memory}

Your notes:
{notes}
"""


def build_system_prompt(memory: Memory, tags: Tags, tz: tzinfo) -> str:
    blocks = memory.blocks()
    notes = "\n".join(f"- {note['name']}: {note['description']}" for note in memory.notes())
    return SYSTEM_PROMPT.format(
        timezone=tz,
        tags=tags.describe(),
        about_me=blocks["about_me"] or "(You haven't written anything about yourself yet.)",
        about_user=blocks["about_user"] or "(nothing yet)",
        working_memory=blocks["working_memory"] or "(nothing yet)",
        notes=notes or "(no notes yet)",
    )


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
        self._system_prompt = build_system_prompt(self.memory, self.tags, self.tz)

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
