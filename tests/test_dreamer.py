import asyncio
import json
from datetime import date, datetime

import pytest

from assistant.conversation import Conversation
from assistant.dreamer import MAX_ROUNDS, Dream, Dreamer, DreamError, run_nightly
from assistant.memory import Memory
from assistant.todos import Todos
from tests.fakes import IST, FakeLLM, text_reply, tool_reply


@pytest.fixture
def memory(conn, clock):
    return Memory(conn, clock)


@pytest.fixture
def conversation(conn, clock):
    return Conversation(conn, clock)


@pytest.fixture
def todos(conn, clock):
    return Todos(conn, IST, clock)


@pytest.fixture
def make_dreamer(memory, conversation, todos, clock):
    def make(llm) -> Dreamer:
        return Dreamer(llm, "dream-model", memory, conversation, todos, IST, clock)

    return make


def chat(conversation: Conversation, text: str, reply: str = "Sure.") -> None:
    conversation.append(
        [
            {"role": "user", "content": f"[Sun 27 Sep 2026 14:00] {text}"},
            {"role": "assistant", "content": reply},
        ]
    )


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST)


async def test_a_dream_rewrites_memory_and_ends_the_day(make_dreamer, memory, conversation):
    chat(conversation, "My GRE is on 15 Nov")
    llm = FakeLLM(
        tool_reply(
            ("rewrite", {"block": "working_memory", "content": "GRE on 15 Nov."}),
            (
                "write_note",
                {"name": "gre-prep", "content": "Verbal is weaker.", "description": "GRE prep"},
            ),
        ),
        text_reply("You told me about your GRE; I'll keep it in mind."),
    )
    dream = await make_dreamer(llm).dream()
    assert dream == Dream(True, "You told me about your GRE; I'll keep it in mind.")
    assert memory.blocks()["working_memory"] == "GRE on 15 Nov."
    assert memory.read_note("gre-prep")["content"] == "Verbal is weaker."
    assert conversation.today() == []

    request = llm.requests[0]
    assert request["model"] == "dream-model"
    assert [tool["function"]["name"] for tool in request["tools"]] == [
        "rewrite",
        "read_note",
        "write_note",
        "delete_note",
    ]
    system, report = request["messages"]
    assert "This is your quiet time" in system["content"]
    assert "Working memory 6,000" in system["content"]
    assert "User: [Sun 27 Sep 2026 14:00] My GRE is on 15 Nov" in report["content"]
    tool_results = llm.requests[1]["messages"][3:]
    assert [json.loads(result["content"]) for result in tool_results] == [
        {"rewritten": "working_memory", "size": 14},
        {"written": {"name": "gre-prep", "description": "GRE prep", "size": 17}},
    ]


async def test_a_quiet_dream_changes_nothing(make_dreamer, memory, conversation):
    memory.rewrite("about_me", "I'm Friday.")
    chat(conversation, "hi")
    llm = FakeLLM(
        tool_reply(("rewrite", {"block": "about_me", "content": "I'm Friday."})),
        text_reply(""),
    )
    assert await make_dreamer(llm).dream() == Dream(False, "")
    assert json.loads(llm.requests[1]["messages"][-1]["content"]) == {"unchanged": "about_me"}
    assert conversation.today() == []


async def test_tool_errors_go_back_to_the_dreamer(make_dreamer, memory):
    llm = FakeLLM(
        tool_reply(("rewrite", {"block": "about_user", "content": "x" * 4001})),
        tool_reply(("rewrite", {"block": "about_user", "content": "Shishir."})),
        text_reply("Tidied up."),
    )
    assert await make_dreamer(llm).dream() == Dream(True, "Tidied up.")
    error = json.loads(llm.requests[1]["messages"][-1]["content"])["error"]
    assert error.startswith("ValueError: About the user would be 4,001 characters")
    assert memory.blocks()["about_user"] == "Shishir."


async def test_a_failed_dream_keeps_the_day(make_dreamer, conversation, conn):
    chat(conversation, "hi")
    with pytest.raises(ConnectionError):
        await make_dreamer(FakeLLM(ConnectionError("LLM down"))).dream()
    assert len(conversation.today()) == 2
    status, error = conn.execute("SELECT status, error FROM dreams").fetchone()
    assert (status, error) == ("failed", "ConnectionError: LLM down")


async def test_a_dream_that_never_finishes_fails(make_dreamer, conversation):
    chat(conversation, "hi")
    llm = FakeLLM(*[tool_reply(("read_note", {"name": "x"})) for _ in range(MAX_ROUNDS)])
    with pytest.raises(DreamError, match=f"{MAX_ROUNDS} rounds"):
        await make_dreamer(llm).dream()
    assert len(conversation.today()) == 2


async def test_messages_during_a_dream_belong_to_the_next_day(make_dreamer, conversation):
    chat(conversation, "before")

    class LateMessageLLM(FakeLLM):
        async def _create(self, **kwargs):
            chat(conversation, "during the dream")
            return await super()._create(**kwargs)

    await make_dreamer(LateMessageLLM(text_reply(""))).dream()
    assert [m["content"] for m in conversation.today()] == [
        "[Sun 27 Sep 2026 14:00] during the dream",
        "Sure.",
    ]


async def test_the_day_report(make_dreamer, memory, conversation, todos, clock):
    memory.rewrite("about_me", "I'm Friday.")
    memory.write_note("shopping-list", "eggs", "Things to buy")
    memory.write_note("old", "stale", "Something old")
    chat(conversation, "earlier")
    clock.advance(minutes=1)
    milk = todos.create("Buy milk")
    todos.create("Pay rent", date(2026, 9, 1))
    todos.complete(milk["id"])
    todos.delete(todos.create("Oops")["id"])
    conversation.append(
        [
            {"role": "user", "content": "[Sun 27 Sep 2026 14:01] What's on my list?"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "read_note",
                            "arguments": json.dumps({"name": "shopping-list"}),
                        },
                    },
                    {
                        "id": "c2",
                        "type": "function",
                        "function": {"name": "delete_note", "arguments": '{"name": "gone"}'},
                    },
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "r" * 400},
            {"role": "tool", "tool_call_id": "c2", "content": '{"error": "..."}'},
            {"role": "assistant", "content": "Eggs."},
            {
                "role": "assistant",
                "content": "Sent reminder at 17:00 on Sun 27 Sep 2026 for todo 1",
            },
        ]
    )
    dreamer = make_dreamer(FakeLLM())
    report = dreamer.day_report(clock(), conversation.last_id())
    assert report.startswith("It's Sunday 27 September 2026, 14:01 (Asia/Kolkata).")
    assert "## About me (11 / 3,000)\nI'm Friday." in report
    assert "## About the user (0 / 4,000)\n(empty)" in report
    assert "## Your notes\n- old (5): Something old\n- shopping-list (4): Things to buy" in report
    assert "## Notes used today, as they are now\n### shopping-list: Things to buy\neggs" in report
    assert "### old" not in report
    assert "User: [Sun 27 Sep 2026 14:00] earlier\nAssistant: Sure." in report
    assert '  [tool] read_note {"name": "shopping-list"}' in report
    assert f"  [result] {'r' * 300}…" in report
    assert "Assistant: Sent reminder at 17:00 on Sun 27 Sep 2026 for todo 1" in report
    assert "Created: Buy milk [#1]" in report
    assert "Completed: Buy milk [#1]" in report
    assert "Deleted: Oops [#3]" in report
    assert "Overdue now: Pay rent (Tue 01 Sep) [#2]" in report


async def test_an_empty_day_report(make_dreamer, clock, conversation):
    report = make_dreamer(FakeLLM()).day_report(clock(), conversation.last_id())
    assert "## Today's conversation\n(no conversation since you last reflected)" in report
    assert "## Todos\n(no todo activity)" in report


def test_a_dream_is_due_once_the_day_has_crossed_a_night(make_dreamer, conversation, clock):
    dreamer = make_dreamer(FakeLLM())
    sunday, monday = date(2026, 9, 27), date(2026, 9, 28)
    assert dreamer.window_start(at(sunday, 14)) == at(sunday, 4)
    assert dreamer.window_start(at(monday, 3, 59)) == at(sunday, 4)
    assert dreamer.window_start(at(monday, 4)) == at(monday, 4)

    assert dreamer.due(at(monday, 4)) is False
    chat(conversation, "hi")  # Sunday 14:00
    assert dreamer.due(at(sunday, 23)) is False
    assert dreamer.due(at(monday, 3, 59)) is False
    assert dreamer.due(at(monday, 4)) is True
    # A restart after a missed night catches up.
    assert dreamer.due(at(monday, 9)) is True
    conversation.record_dream(clock(), conversation.last_id(), ok=True)
    assert dreamer.due(at(monday, 9)) is False


async def run_loop_for(dreamer, on_dreamed, report, seconds=0.05):
    task = asyncio.create_task(run_nightly(dreamer, on_dreamed, report, interval=0.01))
    await asyncio.sleep(seconds)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_nightly_loop_dreams_when_due(make_dreamer, conversation, clock):
    chat(conversation, "hi")
    clock.now = at(date(2026, 9, 28), 4, 1)
    dreams, reports = [], []

    async def on_dreamed(dream):
        dreams.append(dream)

    async def report(text):
        reports.append(text)

    await run_loop_for(make_dreamer(FakeLLM(text_reply("Good night."))), on_dreamed, report)
    assert dreams == [Dream(False, "Good night.")]
    assert reports == []


async def test_nightly_loop_reports_a_failure_once_per_night(make_dreamer, conversation, clock):
    chat(conversation, "hi")
    clock.now = at(date(2026, 9, 28), 4, 1)
    reports = []

    async def report(text):
        reports.append(text)

    llm = FakeLLM(ConnectionError("LLM down"), text_reply("unused"))
    await run_loop_for(make_dreamer(llm), lambda dream: None, report)
    assert reports == [
        "Nightly reflection failed: ConnectionError: LLM down. Today's conversation is kept,"
        " and I'll try again tomorrow night."
    ]
    assert len(llm.requests) == 1
    assert len(conversation.today()) == 2


async def test_nightly_loop_reports_a_failure_after_a_successful_dream(
    make_dreamer, conversation, clock
):
    chat(conversation, "hi")
    clock.now = at(date(2026, 9, 28), 4, 1)
    reports = []

    async def on_dreamed(dream):
        raise TimeoutError("Telegram timed out")

    async def report(text):
        reports.append(text)

    llm = FakeLLM(text_reply("Good night."), text_reply("unused"))
    await run_loop_for(make_dreamer(llm), on_dreamed, report)
    assert reports == [
        "Nightly reflection worked, but handling it afterwards failed:"
        " TimeoutError: Telegram timed out"
    ]
    assert len(llm.requests) == 1
    assert conversation.today() == []
