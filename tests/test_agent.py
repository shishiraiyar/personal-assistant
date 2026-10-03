import json
from types import SimpleNamespace

import pytest

from assistant.agent import MAX_TOOL_ROUNDS, Agent, AgentError
from assistant.conversation import Conversation
from assistant.db import ABOUT_ME_SEED
from assistant.memory import Memory
from assistant.todos import Todos
from assistant.tools import Toolbox
from tests.fakes import IST, FakeLLM, text_reply, tool_reply

LIST = ("list_todos", {"view": "all"})
STAMP = "[Sun 27 Sep 2026 14:00]"


@pytest.fixture
def memory(conn, clock):
    return Memory(conn, clock)


@pytest.fixture
def todos(conn, clock):
    return Todos(conn, IST, clock)


@pytest.fixture
def conversation(conn, clock):
    return Conversation(conn, clock)


@pytest.fixture
def make_agent(todos, memory, conversation, clock):
    def make(llm) -> Agent:
        toolbox = Toolbox(todos, memory, IST)
        return Agent(llm, "test-model", toolbox, memory, todos.tags, conversation, IST, clock)

    return make


async def test_plain_reply(make_agent):
    llm = FakeLLM(text_reply("Hi!"))
    agent = make_agent(llm)
    assert await agent.reply("hello") == "Hi!"

    [request] = llm.requests
    assert request["model"] == "test-model"
    assert request["tools"] == agent.toolbox.schemas
    system, user = request["messages"]
    assert system["role"] == "system"
    assert "All times are in Asia/Kolkata, and the newest timestamp" in system["content"]
    assert user == {"role": "user", "content": f"{STAMP} hello"}


async def test_a_new_prompt(make_agent, memory):
    prompt = make_agent(FakeLLM()).system_prompt()
    assert f"About you:\n{ABOUT_ME_SEED}\n\n" in prompt
    assert "About the user:\n(nothing yet)\n" in prompt
    assert "Working memory:\n(nothing yet)\n" in prompt
    assert "Your notes:\n(no notes yet)\n" in prompt
    assert "Existing tags: none yet\n" in prompt
    assert "Current local time" not in prompt
    memory.rewrite("about_me", "")
    assert "About you:\n(You haven't written anything about yourself yet.)\n" in (
        make_agent(FakeLLM()).system_prompt()
    )


async def test_blocks_notes_and_tags_are_in_the_prompt(make_agent, memory, todos):
    memory.rewrite("about_me", "I'm Friday.")
    memory.rewrite("about_user", "Shishir, an engineer.")
    memory.rewrite("working_memory", "GRE on 15 Nov.")
    memory.write_note("shopping-list", "eggs", "Things to buy")
    todos.tags.create("work")
    prompt = make_agent(FakeLLM()).system_prompt()
    assert "About you:\nI'm Friday.\n\nAbout the user:\nShishir, an engineer.\n" in prompt
    assert "Working memory:\nGRE on 15 Nov.\n\nYour notes:\n- shopping-list: Things to buy\n" in (
        prompt
    )
    assert "Existing tags: work\n" in prompt


async def test_the_prompt_stays_the_same_until_refreshed(make_agent, memory, todos, clock):
    agent = make_agent(FakeLLM())
    before = agent.system_prompt()
    memory.write_note("shopping-list", "eggs", "Things to buy")
    todos.tags.create("work")
    clock.advance(hours=5)
    assert agent.system_prompt() == before
    agent.refresh()
    assert "- shopping-list: Things to buy" in agent.system_prompt()
    assert "Existing tags: work" in agent.system_prompt()


async def test_each_message_keeps_the_time_it_was_sent(make_agent, clock):
    llm = FakeLLM(text_reply("one"), text_reply("two"))
    agent = make_agent(llm)
    await agent.reply("first")
    clock.advance(hours=26, minutes=5)
    await agent.reply("second")
    first, second = llm.requests
    assert second["messages"][1]["content"] == f"{STAMP} first"
    assert second["messages"][3]["content"] == "[Mon 28 Sep 2026 16:05] second"
    # Everything before the new message is identical to the previous request, so a provider
    # can serve it from its cache.
    assert second["messages"][:2] == first["messages"]


async def test_tool_calls_are_run_and_logged(make_agent, conn, conversation):
    llm = FakeLLM(
        tool_reply(("create_todo", {"title": "Call the bank", "due_date": "2026-09-28"})),
        text_reply("Added."),
        text_reply("You're welcome."),
    )
    agent = make_agent(llm)
    assert await agent.reply("I should call the bank tomorrow") == "Added."
    assert conn.execute("SELECT title FROM todos").fetchone()[0] == "Call the bank"

    second_request = llm.requests[1]["messages"]
    assert [m["role"] for m in second_request] == ["system", "user", "assistant", "tool"]
    tool_message = second_request[3]
    assert tool_message["tool_call_id"] == "call_0"
    assert json.loads(tool_message["content"])["created"]["title"] == "Call the bank"

    await agent.reply("thanks")
    third_request = llm.requests[2]["messages"]
    assert [m["role"] for m in third_request] == [
        "system",
        "user",
        "assistant",
        "tool",
        "assistant",
        "user",
    ]
    assert third_request[1:5] == conversation.today()[:4]


async def test_todays_conversation_survives_a_restart(make_agent):
    await make_agent(FakeLLM(text_reply("Noted."))).reply("I'm off to Goa on Friday")
    llm = FakeLLM(text_reply("Have fun!"))
    await make_agent(llm).reply("Any tips?")
    assert [m["content"] for m in llm.requests[0]["messages"][1:]] == [
        f"{STAMP} I'm off to Goa on Friday",
        "Noted.",
        f"{STAMP} Any tips?",
    ]


async def test_note_tools_work_in_chat(make_agent, memory):
    llm = FakeLLM(
        tool_reply(
            (
                "write_note",
                {"name": "shopping-list", "content": "eggs", "description": "Things to buy"},
            )
        ),
        text_reply("Added eggs."),
    )
    await make_agent(llm).reply("Add eggs to my shopping list")
    assert memory.read_note("shopping-list")["content"] == "eggs"


async def test_sent_reminders_are_logged(make_agent, clock):
    llm = FakeLLM(text_reply("Nice, marked it done."))
    agent = make_agent(llm)
    clock.advance(hours=3)
    agent.add_reminder_note({"id": 12, "title": "Buy milk"})
    await agent.reply("done")
    _, note, user = llm.requests[0]["messages"]
    assert note == {
        "role": "assistant",
        "content": "Sent reminder at 17:00 on Sun 27 Sep 2026 for todo 12: Buy milk",
    }
    assert user == {"role": "user", "content": "[Sun 27 Sep 2026 17:00] done"}


async def test_history_has_no_size_limit(make_agent, conversation):
    llm = FakeLLM(*[text_reply(str(i)) for i in range(60)])
    agent = make_agent(llm)
    for i in range(60):
        await agent.reply(f"message {i}")
    assert len(conversation.today()) == 120
    assert len(llm.requests[-1]["messages"]) == 1 + 118 + 1


async def test_tool_round_cap_logs_nothing(make_agent, conversation):
    llm = FakeLLM(*[tool_reply(LIST) for _ in range(MAX_TOOL_ROUNDS)])
    with pytest.raises(AgentError, match=f"{MAX_TOOL_ROUNDS} rounds"):
        await make_agent(llm).reply("loop forever")
    assert conversation.today() == []


@pytest.mark.parametrize("content", [None, "", "  "])
async def test_empty_reply_is_an_error(make_agent, conversation, content):
    with pytest.raises(AgentError, match="empty reply"):
        await make_agent(FakeLLM(text_reply(content))).reply("hello")
    assert conversation.today() == []


async def test_no_choices_is_an_error(make_agent):
    with pytest.raises(AgentError, match="no choices"):
        await make_agent(FakeLLM(SimpleNamespace(choices=[]))).reply("hello")
