from datetime import date, datetime

import pytest

from assistant import commands
from assistant.db import ABOUT_ME_SEED
from assistant.memory import Memory
from assistant.todos import Todos
from tests.fakes import IST

SUNDAY = date(2026, 9, 27)


def at(day: date, hour: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=IST)


@pytest.fixture
def todos(conn, clock):
    return Todos(conn, IST, clock)


def test_empty_lists(todos):
    assert commands.today_text(todos) == "Nothing for today."
    assert commands.todos_text(todos) == "No open todos."


def test_priority_and_tags_are_shown(todos):
    todos.tags.create("shopping")
    todos.tags.create("admin")
    todos.tags.create("travel")
    todos.create("Buy milk", remind_at=at(SUNDAY, 17), priority="high", tags=["shopping"])
    todos.create("Renew passport", date(2026, 10, 5), "week", tags=["travel", "admin"])
    todos.create("Call mum", priority="low")
    assert commands.todos_text(todos) == (
        "Today\n"
        "- Buy milk (high; reminder 17:00) #shopping [#1]\n"
        "\n"
        "Later\n"
        "- Renew passport (week of Mon 05 Oct) #admin #travel [#2]\n"
        "\n"
        "No date\n"
        "- Call mum (low) [#3]"
    )


def test_todos_with_a_filter(todos):
    todos.tags.create("shopping")
    todos.tags.create("travel")
    todos.tags.create("work")
    todos.create("Buy milk", SUNDAY, tags=["shopping"])
    todos.create("Buy eggs", tags=["shopping"])
    todos.create("Book flights", SUNDAY)
    todos.create("Report", SUNDAY, tags=["work"])
    assert commands.todos_text(todos, "#Shopping") == (
        "Today\n- Buy milk #shopping [#1]\n\nNo date\n- Buy eggs #shopping [#2]"
    )
    assert commands.todos_text(todos, "!work") == (
        "Today\n"
        "- Buy milk #shopping [#1]\n"
        "- Book flights [#3]\n"
        "\n"
        "No date\n"
        "- Buy eggs #shopping [#2]"
    )
    assert commands.todos_text(todos, "travel") == "No open todos matching 'travel'."
    assert commands.todos_text(todos, "#Shopping  !#Work !shopping") == (
        "No open todos matching 'shopping !work !shopping'."
    )
    assert commands.todos_text(todos, "shoping") == (
        "There's no tag 'shoping'. Tags: shopping, travel, work."
    )
    assert "invalid" in commands.todos_text(todos, "a,b")
    assert "directly followed by a tag" in commands.todos_text(todos, "! work")


def test_today_with_a_filter(todos):
    todos.tags.create("work")
    todos.create("Report", SUNDAY, tags=["work"])
    todos.create("Call mum", SUNDAY)
    todos.create("Gym", date(2026, 9, 28))
    assert commands.today_text(todos, "!work") == "Today\n- Call mum [#2]"
    assert commands.today_text(todos, "work") == "Today\n- Report #work [#1]"
    todos.complete(2)
    assert commands.today_text(todos, "!work") == "Nothing for today matching '!work'."
    assert commands.today_text(todos, "!travel") == "There's no tag 'travel'. Tags: work."


def test_today(todos):
    todos.create("Buy milk", remind_at=at(SUNDAY, 17))
    todos.create("Water plants", SUNDAY)
    todos.create("Pay rent", date(2026, 8, 1), "month")
    todos.create("Renew passport", SUNDAY, "week")
    assert commands.today_text(todos) == (
        "Overdue\n"
        "- Pay rent (August 2026) [#3]\n"
        "\n"
        "Today\n"
        "- Buy milk (reminder 17:00) [#1]\n"
        "- Water plants [#2]"
    )


def test_todos_groups_each_todo_once(todos, clock):
    todos.create("Yesterday", date(2026, 9, 26))
    todos.create("Today", SUNDAY)
    todos.create("This week", SUNDAY, "week")
    todos.create("This month", SUNDAY, "month")
    todos.create("Tuesday", date(2026, 9, 29), remind_at=at(date(2026, 9, 29), 9))
    todos.create("Someday")
    sent = todos.create("Reminded", remind_at=at(SUNDAY, 15))
    todos.create("October", date(2026, 10, 10))
    clock.advance(hours=1)
    todos.mark_reminded(sent["id"], clock.now)

    assert commands.todos_text(todos) == (
        "Overdue\n"
        "- Yesterday (Sat 26 Sep) [#1]\n"
        "\n"
        "Today\n"
        "- Reminded (reminder 15:00, sent) [#7]\n"
        "- Today [#2]\n"
        "\n"
        "This week\n"
        "- This week (week of Mon 21 Sep) [#3]\n"
        "\n"
        "This month\n"
        "- This month (September 2026) [#4]\n"
        "- Tuesday (Tue 29 Sep; reminder Tue 29 Sep 09:00) [#5]\n"
        "\n"
        "Later\n"
        "- October (Sat 10 Oct) [#8]\n"
        "\n"
        "No date\n"
        "- Someday [#6]"
    )


def test_notes(conn, clock):
    memory = Memory(conn, clock)
    assert commands.notes_text(memory) == (
        f"About me ({len(ABOUT_ME_SEED):,} / 4,000)\n{ABOUT_ME_SEED}\n\n"
        "About the user (0 / 4,000)\n(empty)\n\n"
        "Working memory (0 / 6,000)\n(empty)\n\n"
        "Notes\n(no notes yet)"
    )
    memory.rewrite("about_me", "I'm Friday.")
    memory.write_note("shopping-list", "eggs\nmilk", "Things to buy")
    text = commands.notes_text(memory)
    assert text.startswith("About me (11 / 4,000)\nI'm Friday.\n\n")
    assert text.endswith("Notes\n- shopping-list (9): Things to buy")


def test_one_note(conn, clock):
    memory = Memory(conn, clock)
    memory.write_note("shopping-list", "eggs\nmilk", "Things to buy")
    assert (
        commands.notes_text(memory, "Shopping List") == "shopping-list: Things to buy\n\neggs\nmilk"
    )
    assert commands.notes_text(memory, "ideas") == (
        "There's no note 'ideas'. Notes: shopping-list."
    )
    assert "invalid" in commands.notes_text(memory, "a,b")
