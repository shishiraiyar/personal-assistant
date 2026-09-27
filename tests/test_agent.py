import copy
import json
from types import SimpleNamespace

import pytest

from assistant.agent import MAX_TOOL_ROUNDS, Agent, AgentError
from assistant.memories import Memories
from assistant.reminders import Reminders
from assistant.tasks import Tasks
from assistant.tools import Toolbox
from tests.fakes import IST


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
def toolbox(conn, embedder, clock):
    return Toolbox(
        Memories(conn, embedder, clock), Tasks(conn, clock), Reminders(conn, IST, clock), IST
    )


def make_agent(llm, toolbox, clock, history_messages=20) -> Agent:
    return Agent(llm, "test-model", toolbox, IST, history_messages, clock)


async def test_plain_reply(toolbox, clock):
    llm = FakeLLM(text_reply("Hi!"))
    agent = make_agent(llm, toolbox, clock)
    assert await agent.reply("hello") == "Hi!"

    [request] = llm.requests
    assert request["model"] == "test-model"
    assert request["tools"] == toolbox.schemas
    system, user = request["messages"]
    assert system["role"] == "system"
    expected = "Current local time: Sunday 2026-09-27 14:00 (Asia/Kolkata, UTC+0530)"
    assert expected in system["content"]
    assert user == {"role": "user", "content": "hello"}


async def test_tool_calls_are_run_and_kept_in_history(toolbox, clock, conn):
    llm = FakeLLM(
        tool_reply(("create_task", {"title": "Call the bank", "due_date": "2026-09-28"})),
        text_reply("Added."),
        text_reply("You're welcome."),
    )
    agent = make_agent(llm, toolbox, clock)
    assert await agent.reply("I should call the bank tomorrow") == "Added."
    assert conn.execute("SELECT title FROM tasks").fetchone()[0] == "Call the bank"

    second_request = llm.requests[1]["messages"]
    assert [m["role"] for m in second_request] == ["system", "user", "assistant", "tool"]
    assert second_request[2]["tool_calls"][0]["function"]["name"] == "create_task"
    tool_message = second_request[3]
    assert tool_message["tool_call_id"] == "call_0"
    assert json.loads(tool_message["content"])["created"]["title"] == "Call the bank"

    await agent.reply("thanks")
    roles = [m["role"] for m in llm.requests[2]["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "user"]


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
    llm = FakeLLM(*[tool_reply(("list_tasks", {})) for _ in range(MAX_TOOL_ROUNDS)])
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


async def test_history_is_trimmed_by_whole_turns(toolbox, clock):
    llm = FakeLLM(
        text_reply("one"),
        text_reply("two"),
        tool_reply(("list_tasks", {})),
        text_reply("three"),
    )
    agent = make_agent(llm, toolbox, clock, history_messages=4)
    await agent.reply("first")
    await agent.reply("second")
    assert [m["content"] for m in agent.history()] == ["first", "one", "second", "two"]

    # The latest turn has 4 messages, so both older turns are dropped.
    await agent.reply("third")
    history = agent.history()
    assert [m["role"] for m in history] == ["user", "assistant", "tool", "assistant"]
    assert history[0]["content"] == "third"


async def test_latest_turn_is_kept_even_if_longer_than_the_limit(toolbox, clock):
    llm = FakeLLM(tool_reply(("list_tasks", {}), ("list_tasks", {})), text_reply("done"))
    agent = make_agent(llm, toolbox, clock, history_messages=2)
    await agent.reply("go")
    assert len(agent.history()) == 5
