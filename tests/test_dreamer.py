import asyncio
import json
from datetime import date, datetime

import pytest

from assistant.agent import SYSTEM_PROMPT
from assistant.conversation import Conversation
from assistant.dreamer import (
    DREAM_INSTRUCTIONS,
    MAX_ROUNDS,
    SECTIONS,
    Dream,
    Dreamer,
    DreamError,
    run_nightly,
)
from assistant.memory import BLOCKS, Memory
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


async def test_a_dream_updates_memory_and_ends_the_day(make_dreamer, memory, conversation):
    memory.rewrite("working_memory", "Interview at xyz on Friday.")
    memory.write_note("shopping-list", "eggs", "Things to buy")
    chat(conversation, "My GRE is on 15 Nov")
    llm = FakeLLM(
        tool_reply(
            (
                "edit_section",
                {
                    "section": "working_memory",
                    "old_text": "Friday.",
                    "new_text": "Friday.\nGRE on 15 Nov.",
                },
            ),
            ("rewrite_section", {"section": "about_user", "content": "Shishir."}),
            ("edit_note", {"name": "shopping-list", "old_text": "eggs", "new_text": "eggs, rice"}),
            (
                "write_note",
                {"name": "gre-prep", "content": "Verbal is weaker.", "description": "GRE prep"},
            ),
        ),
        text_reply("You told me about your GRE; I'll keep it in mind."),
    )
    dream = await make_dreamer(llm).dream()
    assert dream == Dream(True, "You told me about your GRE; I'll keep it in mind.")
    assert memory.blocks()["working_memory"] == "Interview at xyz on Friday.\nGRE on 15 Nov."
    assert memory.blocks()["about_user"] == "Shishir."
    assert memory.read_note("shopping-list")["content"] == "eggs, rice"
    assert memory.read_note("gre-prep")["content"] == "Verbal is weaker."
    assert conversation.today() == []

    request = llm.requests[0]
    assert request["model"] == "dream-model"
    assert [tool["function"]["name"] for tool in request["tools"]] == [
        "edit_section",
        "rewrite_section",
        "read_note",
        "write_note",
        "edit_note",
        "delete_note",
    ]
    system, report = request["messages"]
    # The assistant's own system prompt, built fresh, then the dream instructions.
    assert system["content"].startswith("You are a personal assistant and companion")
    assert "Working memory:\nInterview at xyz on Friday.\n" in system["content"]
    assert "Your notes:\n- shopping-list: Things to buy\n" in system["content"]
    assert system["content"].endswith(f"\n{DREAM_INSTRUCTIONS}")
    assert "User: [Sun 27 Sep 2026 14:00] My GRE is on 15 Nov" in report["content"]
    tool_results = llm.requests[1]["messages"][3:]
    assert [json.loads(result["content"]) for result in tool_results] == [
        {"edited": "working_memory", "size": 42},
        {"rewritten": "about_user", "size": 8},
        {"edited": {"name": "shopping-list", "description": "Things to buy", "size": 10}},
        {"written": {"name": "gre-prep", "description": "GRE prep", "size": 17}},
    ]


def test_sections_match_the_system_prompt():
    assert list(SECTIONS) == list(BLOCKS)
    for heading in SECTIONS.values():
        assert f"\n{heading}:\n" in SYSTEM_PROMPT


async def test_a_quiet_dream_changes_nothing(make_dreamer, memory, conversation):
    memory.rewrite("about_me", "I'm Friday.")
    chat(conversation, "hi")
    llm = FakeLLM(
        tool_reply(
            ("rewrite_section", {"section": "about_me", "content": "I'm Friday."}),
            ("edit_section", {"section": "about_me", "old_text": "Friday", "new_text": "Friday"}),
        ),
        text_reply(""),
    )
    assert await make_dreamer(llm).dream() == Dream(False, "")
    results = [json.loads(m["content"]) for m in llm.requests[1]["messages"][3:]]
    assert results == [{"unchanged": "about_me"}, {"unchanged": "about_me"}]
    assert conversation.today() == []


async def test_tool_errors_go_back_to_the_dreamer(make_dreamer, memory):
    llm = FakeLLM(
        tool_reply(("rewrite_section", {"section": "about_user", "content": "x" * 4001})),
        tool_reply(
            ("edit_section", {"section": "about_user", "old_text": "missing", "new_text": "x"})
        ),
        tool_reply(("rewrite_section", {"section": "about_user", "content": "Shishir."})),
        text_reply("Tidied up."),
    )
    assert await make_dreamer(llm).dream() == Dream(True, "Tidied up.")
    too_long = json.loads(llm.requests[1]["messages"][-1]["content"])["error"]
    assert too_long.startswith("ValueError: About the user would be 4,001 characters")
    empty = json.loads(llm.requests[2]["messages"][-1]["content"])["error"]
    assert empty.startswith("ValueError: About the user is empty, so there's nothing to replace")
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
    memory.write_note("ideas", "voice notes", "Bot ideas")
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
                    {
                        "id": "c3",
                        "type": "function",
                        "function": {
                            "name": "edit_note",
                            "arguments": json.dumps(
                                {"name": "ideas", "old_text": "voice", "new_text": "Voice"}
                            ),
                        },
                    },
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "r" * 400},
            {"role": "tool", "tool_call_id": "c2", "content": '{"error": "..."}'},
            {"role": "tool", "tool_call_id": "c3", "content": '{"edited": "..."}'},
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
    # The sections and the list of notes are in the system prompt; the report has their sizes.
    assert "I'm Friday." not in report
    assert (
        "## Sizes in characters\n"
        "About you (about_me): 11 / 4,000\n"
        "About the user (about_user): 0 / 4,000\n"
        "Working memory (working_memory): 0 / 6,000\n"
        "Note ideas: 11 / 6,000\n"
        "Note old: 5 / 6,000\n"
        "Note shopping-list: 4 / 6,000\n"
    ) in report
    assert (
        "## Notes used today, as they are now\n"
        "### shopping-list: Things to buy\neggs\n\n"
        "### ideas: Bot ideas\nvoice notes\n"
    ) in report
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
