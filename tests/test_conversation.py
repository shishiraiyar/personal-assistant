from datetime import timedelta

import pytest

from assistant.conversation import Conversation
from tests.fakes import NOW

TURN = [
    {"role": "user", "content": "[Sun 27 Sep 2026 14:00] Buy milk"},
    {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call_0",
                "type": "function",
                "function": {"name": "create_todo", "arguments": '{"title": "Buy milk"}'},
            }
        ],
    },
    {"role": "tool", "tool_call_id": "call_0", "content": '{"created": {"id": 1}}'},
    {"role": "assistant", "content": "Added."},
]


@pytest.fixture
def conversation(conn, clock):
    return Conversation(conn, clock)


def test_today_rebuilds_messages_exactly(conversation):
    conversation.append(TURN)
    today = conversation.today()
    assert today == TURN
    # Same keys in the same order, so a rebuilt request is byte-identical.
    assert [list(message) for message in today] == [list(message) for message in TURN]


def test_a_successful_dream_ends_the_day(conversation, clock):
    conversation.append(TURN)
    cutoff = conversation.last_id()
    conversation.append([{"role": "user", "content": "[Sun 27 Sep 2026 14:05] late"}])
    conversation.record_dream(clock(), cutoff, ok=True, summary="Nice day.")
    assert conversation.today() == [{"role": "user", "content": "[Sun 27 Sep 2026 14:05] late"}]
    assert conversation.last_dream_started() == NOW


def test_a_failed_dream_keeps_the_day(conversation, clock):
    conversation.append(TURN)
    conversation.record_dream(clock(), conversation.last_id(), ok=False, error="boom")
    assert conversation.today() == TURN
    assert conversation.last_dream_started() is None


def test_rows_up_to(conversation):
    conversation.append(TURN)
    first = conversation.last_id()
    conversation.append([{"role": "user", "content": "later"}])
    assert [row["id"] for row in conversation.rows(up_to=first)] == [1, 2, 3, 4]
    assert len(conversation.rows()) == 5


def test_user_messages_before(conversation, clock):
    assert conversation.user_messages_before(NOW + timedelta(days=1)) is False
    conversation.append([{"role": "assistant", "content": "Sent reminder"}])
    assert conversation.user_messages_before(NOW + timedelta(days=1)) is False
    conversation.append([{"role": "user", "content": "hi"}])
    assert conversation.user_messages_before(NOW) is False
    assert conversation.user_messages_before(NOW + timedelta(seconds=1)) is True
    conversation.record_dream(clock(), conversation.last_id(), ok=True)
    assert conversation.user_messages_before(NOW + timedelta(days=1)) is False
