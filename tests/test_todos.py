from datetime import UTC, date, datetime

import pytest

from assistant.todos import DONE_LIMIT, MAX_TITLE_LENGTH, Todos
from tests.fakes import IST, FakeClock

# Sunday 2026-09-27 14:00 IST (the default fake clock): the last day of the week Sep 21-27.
SUNDAY = date(2026, 9, 27)
# Wednesday 2026-09-30 12:00 IST: its week (Sep 28 - Oct 4) crosses into October.
WEDNESDAY = datetime(2026, 9, 30, 6, 30, tzinfo=UTC)


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST)


def due(todo: dict) -> tuple:
    return todo["due_period"], todo["due_start"], todo["due_end"]


def titles(items: list[dict]) -> list[str]:
    return [item["title"] for item in items]


@pytest.fixture
def todos(conn, clock):
    return Todos(conn, IST, clock)


def test_defaults(todos):
    todo = todos.create("Buy milk")
    assert (todo["priority"], todo["tags"]) == ("none", [])


def test_priority_breaks_ties_within_the_same_date_only(todos):
    todos.create("tuesday none", date(2026, 9, 29))
    todos.create("friday high", date(2026, 10, 2), priority="high")
    todos.create("friday none", date(2026, 10, 2))
    todos.create("friday low", date(2026, 10, 2), priority="low")
    todos.create(
        "friday medium, reminder", date(2026, 10, 2), "day", at(date(2026, 10, 2), 9), "medium"
    )
    todos.create("someday high", priority="high")
    todos.create("someday none")
    assert titles(todos.list_view("all")) == [
        "tuesday none",
        "friday high",
        "friday medium, reminder",
        "friday low",
        "friday none",
        "someday high",
        "someday none",
    ]


def test_update_priority(todos):
    todo = todos.create("Call the bank")
    assert todos.update(todo["id"], priority="high")["priority"] == "high"
    assert todos.update(todo["id"], priority="none")["priority"] == "none"
    with pytest.raises(ValueError, match="priority must be one of"):
        todos.update(todo["id"], priority="urgent")
    with pytest.raises(ValueError, match="priority must be one of"):
        todos.create("x", priority="urgent")


def test_tags_on_todos(todos):
    for name in ("shopping", "bills", "home"):
        todos.tags.create(name)
    todo = todos.create("Buy eggs", tags=["Shopping", "#home", "shopping"])
    assert todo["tags"] == ["home", "shopping"]
    assert todos.update(todo["id"], tags=["bills"])["tags"] == ["bills"]
    assert todos.update(todo["id"], title="Buy 12 eggs")["tags"] == ["bills"]
    assert todos.update(todo["id"], tags=[])["tags"] == []


def test_only_existing_tags_can_be_used(todos, conn):
    todos.tags.create("shopping")
    with pytest.raises(LookupError, match="There's no tag 'shoping'. Tags: shopping."):
        todos.create("Buy eggs", tags=["shoping"])
    assert conn.execute("SELECT COUNT(*) FROM todos").fetchone()[0] == 0
    todo = todos.create("Buy eggs", tags=["shopping"])
    with pytest.raises(LookupError):
        todos.update(todo["id"], tags=["shopping", "travel"])
    assert todos.get(todo["id"])["tags"] == ["shopping"]


def test_filter_by_tag(todos, clock):
    todos.tags.create("shopping")
    todos.tags.create("work")
    todos.create("Buy eggs", tags=["shopping"])
    todos.create("Buy milk today", SUNDAY, tags=["shopping"])
    todos.create("Report", SUNDAY, tags=["work"])
    done = todos.create("Buy bread", tags=["shopping"])
    todos.complete(done["id"])
    assert titles(todos.list_view("all", "shopping")) == ["Buy milk today", "Buy eggs"]
    assert titles(todos.list_view("today", "#Shopping")) == ["Buy milk today"]
    assert titles(todos.list_view("done", "shopping")) == ["Buy bread"]
    assert todos.list_view("done", "work") == []
    with pytest.raises(LookupError, match="There's no tag 'travel'"):
        todos.list_view("all", "travel")


def test_negated_filter_includes_untagged_todos(todos):
    for name in ("work", "shopping", "errands"):
        todos.tags.create(name)
    todos.create("Report", SUNDAY, tags=["work"])
    todos.create("Expenses", tags=["work", "errands"])
    todos.create("Buy eggs", tags=["shopping"])
    todos.create("Post letter", tags=["errands"])
    todos.create("Call mum", SUNDAY)
    done = todos.create("Old report", tags=["work"])
    personal_done = todos.create("Old groceries", tags=["shopping"])
    todos.complete(done["id"])
    todos.complete(personal_done["id"])

    assert titles(todos.list_view("all", "!work")) == ["Call mum", "Buy eggs", "Post letter"]
    assert titles(todos.list_view("today", "!work")) == ["Call mum"]
    assert titles(todos.list_view("done", "!work")) == ["Old groceries"]
    assert titles(todos.list_view("all", "!work !errands")) == ["Call mum", "Buy eggs"]
    assert titles(todos.list_view("all", "errands !work")) == ["Post letter"]
    assert titles(todos.list_view("all", "  !#Work   shopping ")) == ["Buy eggs"]
    assert todos.list_view("all", "work !work") == []
    assert len(todos.list_view("all", "")) == len(todos.list_view("all")) == 5


def test_invalid_filters(todos):
    todos.tags.create("work")
    with pytest.raises(ValueError, match="directly followed by a tag"):
        todos.list_view("all", "! work")
    with pytest.raises(ValueError, match="invalid"):
        todos.list_view("all", "!!work")
    with pytest.raises(ValueError, match="invalid"):
        todos.list_view("all", "work || home")
    with pytest.raises(LookupError, match="There's no tag 'travel'. Tags: work."):
        todos.list_view("all", "!travel")


@pytest.fixture
def wednesday(conn):
    return Todos(conn, IST, FakeClock(WEDNESDAY))


def test_undated_todo(todos):
    todo = todos.create("  Learn Rust  ")
    assert todo["title"] == "Learn Rust"
    assert due(todo) == (None, None, None)
    assert (todo["status"], todo["remind_at"], todo["overdue"]) == ("open", None, False)


def test_periods_are_normalised(todos):
    anchor = date(2026, 9, 30)
    assert due(todos.create("day", anchor)) == ("day", "2026-09-30", "2026-09-30")
    assert due(todos.create("week", anchor, "week")) == ("week", "2026-09-28", "2026-10-04")
    assert due(todos.create("month", anchor, "month")) == ("month", "2026-09-01", "2026-09-30")
    february = todos.create("feb", date(2028, 2, 10), "month")
    assert due(february) == ("month", "2028-02-01", "2028-02-29")


def test_reminder_without_date_is_due_on_its_local_day(todos):
    milk = todos.create("Buy milk", remind_at=at(SUNDAY, 17))
    assert due(milk) == ("day", "2026-09-27", "2026-09-27")
    assert milk["remind_at"] == "2026-09-27T11:30:00+00:00"
    # 01:00 IST on Monday is still Sunday in UTC.
    early = todos.create("Early", remind_at=at(date(2026, 9, 28), 1))
    assert due(early) == ("day", "2026-09-28", "2026-09-28")


def test_reminder_with_a_period(todos):
    report = todos.create("Report", SUNDAY, "week", remind_at=at(SUNDAY, 18))
    assert due(report) == ("week", "2026-09-21", "2026-09-27")


def test_invalid_create(todos):
    with pytest.raises(ValueError, match="not in the future"):
        todos.create("Buy milk", remind_at=at(SUNDAY, 9))
    with pytest.raises(ValueError, match="needs a due_date"):
        todos.create("Renew passport", due_period="week")
    with pytest.raises(ValueError, match="due_period"):
        todos.create("x", SUNDAY, "year")
    with pytest.raises(ValueError, match="empty"):
        todos.create("  ")
    with pytest.raises(ValueError, match=str(MAX_TITLE_LENGTH)):
        todos.create("x" * (MAX_TITLE_LENGTH + 1))


def test_views(wednesday):
    t = wednesday
    t.create("today", date(2026, 9, 30))
    t.create("friday", date(2026, 10, 2))
    t.create("this week", date(2026, 9, 30), "week")
    t.create("september", date(2026, 9, 30), "month")
    t.create("october", date(2026, 10, 1), "month")
    t.create("october, reminder friday", date(2026, 10, 1), "month", at(date(2026, 10, 2), 10))
    t.create("mid october", date(2026, 10, 15))
    t.create("someday")
    t.create("yesterday", date(2026, 9, 29))
    t.create("last week", date(2026, 9, 21), "week")

    overdue = {"yesterday", "last week"}
    assert set(titles(t.list_view("today"))) == {"today"} | overdue
    assert (
        set(titles(t.list_view("this_week")))
        == {
            "today",
            "friday",
            "this week",
            "october, reminder friday",
        }
        | overdue
    )
    assert set(titles(t.list_view("this_month"))) == {"today", "this week", "september"} | overdue
    assert titles(t.list_view("all")) == [
        "september",
        "last week",
        "this week",
        "yesterday",
        "today",
        "october, reminder friday",
        "october",
        "friday",
        "mid october",
        "someday",
    ]
    assert {todo["title"] for todo in t.list_view("all") if todo["overdue"]} == overdue


def test_today_view_includes_reminders_today_but_not_week_or_month_todos(todos):
    todos.create("today", SUNDAY)
    todos.create("this week", SUNDAY, "week")
    todos.create("this month", SUNDAY, "month")
    todos.create("this week, reminder tonight", SUNDAY, "week", at(SUNDAY, 20))
    assert set(titles(todos.list_view("today"))) == {"today", "this week, reminder tonight"}


def test_week_is_not_overdue_on_its_last_day(todos):
    assert todos.create("this week", SUNDAY, "week")["overdue"] is False


def test_done_view_and_completed_todos_leave_open_views(todos):
    first = todos.create("first", SUNDAY)
    second = todos.create("second", SUNDAY)
    todos.complete(first["id"])
    todos.complete(second["id"])
    assert titles(todos.list_view("done")) == ["second", "first"]
    assert todos.list_view("today") == []
    done = todos.get(first["id"])
    assert (done["status"], done["completed_at"]) == ("done", "2026-09-27T08:30:00+00:00")
    assert done["overdue"] is False


def test_done_view_is_limited(todos):
    for i in range(DONE_LIMIT + 3):
        todos.complete(todos.create(f"todo {i}")["id"])
    assert len(todos.list_view("done")) == DONE_LIMIT


def test_invalid_view(todos):
    with pytest.raises(ValueError, match="view"):
        todos.list_view("tomorrow")


def test_update_title_and_date_keeps_period(todos):
    todo = todos.create("Renew passport", SUNDAY, "week")
    moved = todos.update(todo["id"], title="Renew passport!", due_date=date(2026, 10, 1))
    assert moved["title"] == "Renew passport!"
    assert due(moved) == ("week", "2026-09-28", "2026-10-04")


def test_update_period_uses_existing_date(todos):
    todo = todos.create("Plan trip", date(2026, 9, 30))
    assert due(todos.update(todo["id"], due_period="month")) == (
        "month",
        "2026-09-01",
        "2026-09-30",
    )


def test_update_period_on_undated_todo_needs_a_date(todos):
    todo = todos.create("Plan trip")
    with pytest.raises(ValueError, match="needs a due_date"):
        todos.update(todo["id"], due_period="week")


def test_clear_due(todos):
    todo = todos.create("Plan trip", SUNDAY, "week")
    assert due(todos.update(todo["id"], clear_due=True)) == (None, None, None)


def test_clear_due_keeps_a_reminder_todo_on_its_day(todos):
    todo = todos.create("Call mum", date(2026, 10, 5), "month", at(SUNDAY, 18))
    assert due(todos.update(todo["id"], clear_due=True)) == ("day", "2026-09-27", "2026-09-27")


def test_adding_a_reminder_to_an_undated_todo_dates_it(todos):
    todo = todos.create("Call the bank")
    updated = todos.update(todo["id"], remind_at=at(date(2026, 9, 29), 10))
    assert due(updated) == ("day", "2026-09-29", "2026-09-29")


def test_new_reminder_time_rearms_and_clearing_removes_it(todos, clock):
    todo = todos.create("Buy milk", remind_at=at(SUNDAY, 15))
    clock.advance(hours=1)
    todos.mark_reminded(todo["id"], clock.now)
    assert todos.get(todo["id"])["reminded_at"] is not None

    snoozed = todos.update(todo["id"], remind_at=at(SUNDAY, 16))
    assert (snoozed["remind_at"], snoozed["reminded_at"]) == ("2026-09-27T10:30:00+00:00", None)
    cleared = todos.update(todo["id"], clear_reminder=True)
    assert (cleared["remind_at"], cleared["reminded_at"]) == (None, None)
    assert due(cleared) == ("day", "2026-09-27", "2026-09-27")


def test_invalid_updates(todos):
    todo = todos.create("Buy milk", SUNDAY)
    with pytest.raises(ValueError, match="Nothing to update"):
        todos.update(todo["id"])
    with pytest.raises(ValueError, match="not both"):
        todos.update(todo["id"], due_date=SUNDAY, clear_due=True)
    with pytest.raises(ValueError, match="not both"):
        todos.update(todo["id"], remind_at=at(SUNDAY, 18), clear_reminder=True)
    with pytest.raises(ValueError, match="not in the future"):
        todos.update(todo["id"], remind_at=at(SUNDAY, 9))
    todos.complete(todo["id"])
    with pytest.raises(ValueError, match="already done"):
        todos.update(todo["id"], title="x")
    with pytest.raises(ValueError, match="already done"):
        todos.complete(todo["id"])


def test_deleted_todo_is_hidden(todos):
    todo = todos.create("Buy milk", SUNDAY)
    todos.delete(todo["id"])
    assert todos.list_view("all") == []
    for action in (todos.delete, todos.complete, lambda i: todos.update(i, title="x")):
        with pytest.raises(LookupError):
            action(todo["id"])


def test_due_reminders(todos, clock):
    due_now = todos.create("due", remind_at=at(SUNDAY, 15))
    todos.create("later", remind_at=at(SUNDAY, 18))
    completed = todos.create("completed", remind_at=at(SUNDAY, 15))
    deleted = todos.create("deleted", remind_at=at(SUNDAY, 15))
    todos.complete(completed["id"])
    todos.delete(deleted["id"])
    todos.create("no reminder", SUNDAY)

    clock.advance(hours=1)
    assert titles(todos.due_reminders(clock.now)) == ["due"]
    todos.mark_reminded(due_now["id"], clock.now)
    assert todos.due_reminders(clock.now) == []
