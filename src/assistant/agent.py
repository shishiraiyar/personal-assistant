from collections.abc import Callable
from datetime import datetime, tzinfo

from openai import AsyncOpenAI

from assistant.timeutil import utcnow
from assistant.tools import Toolbox

MAX_TOOL_ROUNDS = 8

SYSTEM_PROMPT = """\
You are a personal assistant for one person, talking to them over Telegram. You help them \
remember things, keep track of things, and get reminded at specific times.

Deciding what to do:
- Something the user needs to do is a task (create_task). Give it a due date only if one is \
stated or clearly implied.
- A notification at a specific time is a reminder (create_reminder). When it fires, its text \
is sent to the user exactly as written, so write it as the message they should receive.
- Durable information worth keeping is a memory: long-term goals, preferences, plans, ideas \
and important personal context, whether the user says it's worth remembering or clearly implies \
it. Tasks and reminders are not memories, and completing a task doesn't require changing memories.
- Most messages need no tools. If it's genuinely unclear what the user wants saved, ask.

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
        tz: tzinfo,
        history_messages: int,
        clock: Callable[[], datetime] = utcnow,
    ):
        self.client = client
        self.model = model
        self.toolbox = toolbox
        self.tz = tz
        self.history_messages = history_messages
        self.clock = clock
        # Whole turns (user message, tool calls and results, final reply), oldest first.
        self._turns: list[list[dict]] = []

    async def reply(self, text: str) -> str:
        system = {"role": "system", "content": self.system_prompt()}
        turn: list[dict] = [{"role": "user", "content": text}]
        for _ in range(MAX_TOOL_ROUNDS):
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
        return SYSTEM_PROMPT.format(now=now)

    def history(self) -> list[dict]:
        return [message for turn in self._turns for message in turn]

    def _remember(self, turn: list[dict]) -> None:
        # Trim whole turns so tool calls always stay next to their results. The latest turn is
        # kept even if it alone is longer than the limit.
        self._turns.append(turn)
        while len(self._turns) > 1 and len(self.history()) > self.history_messages:
            self._turns.pop(0)
