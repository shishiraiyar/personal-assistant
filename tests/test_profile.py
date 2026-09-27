import pytest

from assistant.profile import MAX_LENGTH, Profile


@pytest.fixture
def profile(conn, clock):
    return Profile(conn, clock)


def test_empty_profile(profile):
    assert profile.get() == {"assistant": None, "user": None}


def test_update_replaces_the_whole_block(profile):
    profile.update("assistant", "Your name is Jarvis.")
    profile.update("assistant", "  Your name is Friday. You are dry and brief.  ")
    profile.update("user", "The user is Shishir.")
    assert profile.get() == {
        "assistant": "Your name is Friday. You are dry and brief.",
        "user": "The user is Shishir.",
    }


def test_empty_content_clears_a_block(profile):
    profile.update("user", "The user is Shishir.")
    profile.update("user", "")
    assert profile.get()["user"] is None


def test_limits(profile):
    profile.update("user", "x" * MAX_LENGTH)
    with pytest.raises(ValueError, match="limit is 1000"):
        profile.update("user", "x" * (MAX_LENGTH + 1))
    with pytest.raises(ValueError, match="section"):
        profile.update("friends", "x")
    assert profile.get()["user"] == "x" * MAX_LENGTH
