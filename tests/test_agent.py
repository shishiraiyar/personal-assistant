import copy
import json
from types import SimpleNamespace

import pytest

from assistant.agent import MAX_TOOL_ROUNDS, Agent, AgentError
from assistant.memories import Memories
from assistant.profile import Profile
from assistant.todos import Todos
from assistant.tools import Toolbox
from tests.fakes import IST

LIST = ("list_todos", {"view": "all"})


def text_reply(content: str | None) -> SimpleNamespace:
    message = SimpleNamespace(content=content, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def tool_reply(*calls: tuple[str, dict]) -> SimpleNamespace:
    tool_calls = [
        SimpleNamespace(
            id=f"call_{i}", function=SimpleNamespace(name=name, arguments=json.dumps(args))
        )
        for i, (name, args) in enumerate(calls)
    ]
    message = SimpleNamespace(content=None, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class FakeLLM:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        self.requests.append(copy.deepcopy(kwargs))
        return self.responses.pop(0)


@pytest.fixture
def profile(conn, clock):
    return Profile(conn, clock)


@pytest.fixture
def toolbox(conn, embedder, clock, profile):
    return Toolbox(Memories(conn, embedder, clock), Todos(conn, IST, clock), profile, IST)


def make_agent(llm, toolbox, clock, history_messages=50) -> Agent:
    return Agent(
        llm,
        "test-model",
        toolbox,
        toolbox.profile,
        toolbox.todos.tags,
        IST,
        history_messages,
        clock,
    )


STAMP = "[Sun 27 Sep 2026 14:00]"


async def test_plain_reply(toolbox, clock):
    llm = FakeLLM(text_reply("Hi!"))
    agent = make_agent(llm, toolbox, clock)
    assert await agent.reply("hello") == "Hi!"

    [request] = llm.requests
    assert request["model"] == "test-model"
    assert request["tools"] == toolbox.schemas
    system, user = request["messages"]
    assert system["role"] == "system"
    assert "All times are in Asia/Kolkata." in system["content"]
    assert user == {"role": "user", "content": f"{STAMP} hello"}


async def test_system_prompt_has_no_clock(toolbox, clock):
    agent = make_agent(FakeLLM(), toolbox, clock)
    before = agent.system_prompt()
    clock.advance(hours=5, minutes=7)
    assert agent.system_prompt() == before
    assert "Current local time" not in before


async def test_each_message_keeps_the_time_it_was_sent(toolbox, clock):
    llm = FakeLLM(text_reply("one"), text_reply("two"))
    agent = make_agent(llm, toolbox, clock)
    await agent.reply("first")
    clock.advance(hours=26, minutes=5)
    await agent.reply("second")
    messages = llm.requests[1]["messages"]
    assert messages[1]["content"] == f"{STAMP} first"
    assert messages[3]["content"] == "[Mon 28 Sep 2026 16:05] second"
    # Everything before the new message is identical to the previous request, so a provider
    # can serve it from its cache.
    assert messages[:2] == llm.requests[0]["messages"]


async def test_tags_are_in_every_prompt(toolbox, clock):
    agent = make_agent(FakeLLM(), toolbox, clock)
    assert "Existing tags: none yet\n" in agent.system_prompt()
    toolbox.todos.tags.create("work")
    toolbox.todos.tags.create("bills")
    assert "Existing tags: bills, work\n" in agent.system_prompt()


async def test_new_tag_is_visible_in_the_next_round(toolbox, clock):
    llm = FakeLLM(
        tool_reply(("create_tag", {"name": "travel"})),
        text_reply("Created."),
    )
    agent = make_agent(llm, toolbox, clock)
    await agent.reply("Make a travel tag")
    assert "Existing tags: none yet" in llm.requests[0]["messages"][0]["content"]
    assert "Existing tags: travel" in llm.requests[1]["messages"][0]["content"]


async def test_profile_is_in_every_prompt(toolbox, clock, profile):
    agent = make_agent(FakeLLM(), toolbox, clock)
    prompt = agent.system_prompt()
    assert "About you:\n(not set)\n\nAbout the user:\n(not set)\n" in prompt
    assert "Each block is limited to 1,000 characters." in prompt

    profile.update("assistant", "Your name is Friday.")
    profile.update("user", "The user is Shishir.")
    prompt = agent.system_prompt()
    assert "About you:\nYour name is Friday.\n\nAbout the user:\nThe user is Shishir.\n" in prompt


async def test_profile_update_is_visible_in_the_next_round(toolbox, clock):
    llm = FakeLLM(
        tool_reply(("update_profile", {"section": "assistant", "content": "Your name is Friday."})),
        text_reply("Friday it is."),
    )
    agent = make_agent(llm, toolbox, clock)
    await agent.reply("Your name is Friday")
    assert "About you:\n(not set)" in llm.requests[0]["messages"][0]["content"]
    assert "About you:\nYour name is Friday." in llm.requests[1]["messages"][0]["content"]


async def test_tool_calls_are_run_and_kept_in_history(toolbox, clock, conn):
    llm = FakeLLM(
        tool_reply(("create_todo", {"title": "Call the bank", "due_date": "2026-09-28"})),
        text_reply("Added."),
        text_reply("You're welcome."),
    )
    agent = make_agent(llm, toolbox, clock)
    assert await agent.reply("I should call the bank tomorrow") == "Added."
    assert conn.execute("SELECT title FROM todos").fetchone()[0] == "Call the bank"

    second_request = llm.requests[1]["messages"]
    assert [m["role"] for m in second_request] == ["system", "user", "assistant", "tool"]
    assert second_request[2]["tool_calls"][0]["function"]["name"] == "create_todo"
    tool_message = second_request[3]
    assert tool_message["tool_call_id"] == "call_0"
    assert json.loads(tool_message["content"])["created"]["title"] == "Call the bank"

    await agent.reply("thanks")
    roles = [m["role"] for m in llm.requests[2]["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "user"]


async def test_sent_reminders_are_added_to_the_history(toolbox, clock):
    llm = FakeLLM(text_reply("Nice, marked it done."))
    agent = make_agent(llm, toolbox, clock)
    clock.advance(hours=3)
    agent.add_reminder_note({"id": 12, "title": "Buy milk"})
    await agent.reply("done")
    _, note, user = llm.requests[0]["messages"]
    assert note == {
        "role": "assistant",
        "content": "Sent reminder at 17:00 on Sun 27 Sep 2026 for todo 12: Buy milk",
    }
    assert user == {"role": "user", "content": "[Sun 27 Sep 2026 17:00] done"}


async def test_reset_starts_a_new_conversation(toolbox, clock):
    llm = FakeLLM(text_reply("one"), text_reply("two"))
    agent = make_agent(llm, toolbox, clock)
    await agent.reply("first")
    agent.reset()
    assert agent.history() == []
    await agent.reply("second")
    assert [m["role"] for m in llm.requests[1]["messages"]] == ["system", "user"]


async def test_tool_errors_go_back_to_the_llm(toolbox, clock, embedder):
    embedder.fail = True
    llm = FakeLLM(
        tool_reply(("create_memory", {"content": "Likes jazz"})),
        text_reply("I couldn't save that: the embeddings service is down."),
    )
    agent = make_agent(llm, toolbox, clock)
    await agent.reply("I like jazz")
    tool_message = llm.requests[1]["messages"][-1]
    assert json.loads(tool_message["content"])["error"].startswith("EmbeddingError")


async def test_tool_round_cap(toolbox, clock):
    llm = FakeLLM(*[tool_reply(LIST) for _ in range(MAX_TOOL_ROUNDS)])
    agent = make_agent(llm, toolbox, clock)
    with pytest.raises(AgentError, match=f"{MAX_TOOL_ROUNDS} rounds"):
        await agent.reply("loop forever")
    assert agent.history() == []


@pytest.mark.parametrize("content", [None, "", "  "])
async def test_empty_reply_is_an_error(toolbox, clock, content):
    agent = make_agent(FakeLLM(text_reply(content)), toolbox, clock)
    with pytest.raises(AgentError, match="empty reply"):
        await agent.reply("hello")
    assert agent.history() == []


async def test_no_choices_is_an_error(toolbox, clock):
    agent = make_agent(FakeLLM(SimpleNamespace(choices=[])), toolbox, clock)
    with pytest.raises(AgentError, match="no choices"):
        await agent.reply("hello")


async def test_history_counts_items_and_drops_the_oldest_half_past_the_limit(toolbox, clock):
    replies = [text_reply(str(i)) for i in range(1, 5)]
    llm = FakeLLM(replies[0], tool_reply(LIST), *replies[1:], text_reply("5"))
    agent = make_agent(llm, toolbox, clock, history_messages=4)
    await agent.reply("m1")
    await agent.reply("m2")  # a tool call plus its reply: still one item
    agent.add_reminder_note({"id": 1, "title": "Buy milk"})
    await agent.reply("m3")
    assert len(agent._turns) == 4
    assert [m["role"] for m in agent.history()] == [
        "user",
        "assistant",
        "user",
        "assistant",
        "tool",
        "assistant",
        "assistant",
        "user",
        "assistant",
    ]

    # The 5th item goes past the limit of 4, so the oldest 2 are dropped in one go.
    await agent.reply("m4")
    assert len(agent._turns) == 3
    assert agent.history()[0]["content"].startswith("Sent reminder")

    # Growing back to the limit doesn't drop anything, so the start stays the same.
    await agent.reply("m5")
    assert len(agent._turns) == 4
    assert agent.history()[0]["content"].startswith("Sent reminder")


async def test_history_limit_of_one(toolbox, clock):
    llm = FakeLLM(text_reply("one"), text_reply("two"))
    agent = make_agent(llm, toolbox, clock, history_messages=1)
    await agent.reply("first")
    await agent.reply("second")
    assert [m["content"] for m in agent.history()] == [f"{STAMP} second", "two"]
