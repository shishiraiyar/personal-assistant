from collections.abc import Callable
from datetime import datetime, tzinfo

from openai import AsyncOpenAI

from assistant.profile import MAX_LENGTH as PROFILE_MAX_LENGTH
from assistant.profile import Profile
from assistant.tags import Tags
from assistant.timeutil import utcnow
from assistant.tools import Toolbox

MAX_TOOL_ROUNDS = 8

# No clock in here: the system prompt comes before the history, so anything that changes on
# every message would stop the provider from caching the history.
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
- Give a todo an existing tag when it clearly fits. Only use tags from this list.
- Create a new tag (create_tag) only when the user names one, then use it.
- Don't rename, merge or delete tags unless the user asks.
- When you change a todo's tags, send the full list; it replaces the old one.

Memory:
- Memories are not in your context. Call search_memory only when the conversation depends on \
something the user may have told you before. Don't bring up unrelated memories.
- Before creating or updating a memory, search for related ones. Then create a new memory, \
update an existing one, delete one that is superseded, or do nothing.
- Keep each memory short and self-contained.

Other rules:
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
        tags: Tags,
        tz: tzinfo,
        history_messages: int,
        clock: Callable[[], datetime] = utcnow,
    ):
        self.client = client
        self.model = model
        self.toolbox = toolbox
        self.profile = profile
        self.tags = tags
        self.tz = tz
        # How many items (user messages or sent reminders) the history may hold.
        self.history_messages = history_messages
        self.clock = clock
        # One item per user message (with the tool calls and reply it led to) or sent
        # reminder, oldest first. Items are only ever appended until the limit is reached, so
        # the provider can reuse its cache of everything before the newest message.
        self._turns: list[list[dict]] = []

    async def reply(self, text: str) -> str:
        local = self.clock().astimezone(self.tz)
        turn: list[dict] = [{"role": "user", "content": f"[{local:%a %d %b %Y %H:%M}] {text}"}]
        for _ in range(MAX_TOOL_ROUNDS):
            # Rebuilt every round so a profile or tag change is visible straight away.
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
        profile = self.profile.get()
        return SYSTEM_PROMPT.format(
            timezone=self.tz,
            tags=self.tags.describe(),
            assistant=profile["assistant"] or "(not set)",
            user=profile["user"] or "(not set)",
            limit=PROFILE_MAX_LENGTH,
        )

    def add_reminder_note(self, todo: dict) -> None:
        """Record a reminder the app sent, so a reply like "done" can be tied to its todo."""
        local = self.clock().astimezone(self.tz)
        note = (
            f"Sent reminder at {local:%H:%M} on {local:%a %d %b %Y}"
            f" for todo {todo['id']}: {todo['title']}"
        )
        self._remember([{"role": "assistant", "content": note}])

    def reset(self) -> None:
        self._turns.clear()

    def history(self) -> list[dict]:
        return [message for turn in self._turns for message in turn]

    def _remember(self, turn: list[dict]) -> None:
        # Past the limit, drop the oldest half in one go rather than one item per message:
        # every drop changes the start of the history and so breaks the provider's cache.
        # Whole items are dropped, so tool calls always stay next to their results.
        self._turns.append(turn)
        if len(self._turns) > self.history_messages:
            del self._turns[: max(1, self.history_messages // 2)]
