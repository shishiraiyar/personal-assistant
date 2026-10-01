import pytest

from assistant.tags import MAX_LENGTH, MAX_PER_TODO, Tags, normalize
from assistant.todos import Todos
from tests.fakes import IST


@pytest.fixture
def tags(conn, clock):
    return Tags(conn, clock)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("shopping", "shopping"),
        ("#Shopping", "shopping"),
        ("  Travel Plans  ", "travel-plans"),
        ("Q4  goals", "q4-goals"),
        ("ಕನ್ನಡ", "ಕನ್ನಡ"),
        ("हिंदी नोट्स", "हिंदी-नोट्स"),
        ("x" * MAX_LENGTH, "x" * MAX_LENGTH),
    ],
)
def test_normalize(name, expected):
    assert normalize(name) == expected


@pytest.mark.parametrize(
    "name", ["", "#", "   ", "a,b", "a_b", "-a", "a-", "a--b", "x" * (MAX_LENGTH + 1)]
)
def test_invalid_names(name):
    with pytest.raises(ValueError):
        normalize(name)


def test_create_and_list(tags):
    assert tags.describe() == "none yet"
    assert tags.create("Work") == "work"
    tags.create("bills")
    assert tags.names() == ["bills", "work"]
    assert tags.describe() == "bills, work"
    with pytest.raises(ValueError, match="Tag 'work' already exists"):
        tags.create("#work")


def test_tags_outlive_their_todos(conn, clock):
    todos = Todos(conn, IST, clock)
    todos.tags.create("bills")
    todo = todos.create("Pay rent", tags=["bills"])
    todos.complete(todo["id"])
    other = todos.create("Pay water", tags=["bills"])
    todos.delete(other["id"])
    assert todos.tags.names() == ["bills"]


def test_rename(conn, clock):
    todos = Todos(conn, IST, clock)
    todos.tags.create("travel")
    todo = todos.create("Book flights", tags=["travel"])
    assert todos.tags.rename("travel", "Trips") == {
        "renamed": "travel",
        "to": "trips",
        "merged": False,
    }
    assert todos.get(todo["id"])["tags"] == ["trips"]
    assert todos.tags.names() == ["trips"]
    with pytest.raises(ValueError, match="already has that name"):
        todos.tags.rename("trips", "#Trips")
    with pytest.raises(LookupError, match="There's no tag 'travel'. Tags: trips."):
        todos.tags.rename("travel", "holidays")


def test_rename_onto_an_existing_tag_merges(conn, clock):
    todos = Todos(conn, IST, clock)
    todos.tags.create("groceries")
    todos.tags.create("shopping")
    only_old = todos.create("Buy eggs", tags=["groceries"])
    both = todos.create("Buy milk", tags=["groceries", "shopping"])
    result = todos.tags.rename("groceries", "shopping")
    assert result == {"renamed": "groceries", "to": "shopping", "merged": True}
    assert todos.get(only_old["id"])["tags"] == ["shopping"]
    assert todos.get(both["id"])["tags"] == ["shopping"]
    assert todos.tags.names() == ["shopping"]


def test_delete_untags_todos_but_keeps_them(conn, clock):
    todos = Todos(conn, IST, clock)
    todos.tags.create("travel")
    todos.tags.create("work")
    first = todos.create("Book flights", tags=["travel", "work"])
    done = todos.create("Pack", tags=["travel"])
    todos.complete(done["id"])
    deleted = todos.create("Old", tags=["travel"])
    todos.delete(deleted["id"])

    assert todos.tags.delete("#Travel") == 2
    assert todos.tags.names() == ["work"]
    assert todos.get(first["id"])["tags"] == ["work"]
    assert todos.get(done["id"])["tags"] == []
    with pytest.raises(LookupError):
        todos.tags.delete("travel")


def test_parse_filter(tags):
    for name in ("work", "shopping"):
        tags.create(name)
    parsed = tags.parse_filter("  #Shopping   !#Work ")
    assert str(parsed) == "shopping !work"
    assert [(negated, name) for negated, _, name in parsed.terms] == [
        (False, "shopping"),
        (True, "work"),
    ]
    assert tags.parse_filter("").terms == ()
    assert tags.parse_filter("   ").terms == ()
    assert tags.parse_filter("").sql() == ("", ())


@pytest.mark.parametrize(
    ("text", "error", "match"),
    [
        ("!", ValueError, "directly followed by a tag"),
        ("! work", ValueError, "directly followed by a tag"),
        ("!!work", ValueError, "invalid"),
        ("work && shopping", ValueError, "invalid"),
        ("(work)", ValueError, "invalid"),
        ("!travel", LookupError, "There's no tag 'travel'. Tags: shopping, work."),
    ],
)
def test_invalid_filters(tags, text, error, match):
    tags.create("work")
    tags.create("shopping")
    with pytest.raises(error, match=match):
        tags.parse_filter(text)


def test_ids_for(tags):
    for i in range(MAX_PER_TODO + 1):
        tags.create(f"tag-{i}")
    assert tags.ids_for([]) == []
    assert len(tags.ids_for([f"tag-{i}" for i in range(MAX_PER_TODO)] + ["#Tag-0"])) == 10
    with pytest.raises(ValueError, match=f"at most {MAX_PER_TODO} tags"):
        tags.ids_for([f"tag-{i}" for i in range(MAX_PER_TODO + 1)])
