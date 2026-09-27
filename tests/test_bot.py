from types import SimpleNamespace

import pytest
from telegram.error import Conflict, NetworkError, TimedOut

from assistant.bot import TelegramBot, split_message


def test_split_message():
    assert split_message("hello") == ["hello"]
    assert split_message("") == []
    assert split_message("a" * 10, limit=4) == ["aaaa", "aaaa", "aa"]
    assert split_message("aaa\nbbb\nccc", limit=8) == ["aaa\nbbb", "ccc"]


class FakeAgent:
    def __init__(self, reply: str):
        self._reply = reply
        self.received: list[str] = []

    async def reply(self, text: str) -> str:
        self.received.append(text)
        return self._reply


@pytest.fixture
def bot(monkeypatch):
    bot = TelegramBot("123456:TEST-TOKEN", 42, FakeAgent("x" * 5000), reminders=None)
    bot.sent_to_user = []

    async def send_to_user(text: str) -> None:
        bot.sent_to_user.append(text)

    monkeypatch.setattr(bot, "send_to_user", send_to_user)
    return bot


async def test_long_replies_are_split(bot):
    replies = []

    async def reply_text(text):
        replies.append(text)

    update = SimpleNamespace(message=SimpleNamespace(text="hi", reply_text=reply_text))
    await bot._on_text(update, None)
    assert bot.agent.received == ["hi"]
    assert [len(r) for r in replies] == [4096, 904]


async def test_errors_are_reported_to_the_user(bot):
    await bot._on_error(object(), SimpleNamespace(error=RuntimeError("LLM is down")))
    assert bot.sent_to_user == ["Error: RuntimeError: LLM is down"]


async def test_polling_network_blips_are_only_logged(bot):
    await bot._on_error(None, SimpleNamespace(error=NetworkError("connection reset")))
    await bot._on_error(None, SimpleNamespace(error=TimedOut()))
    assert bot.sent_to_user == []


async def test_other_polling_errors_are_reported(bot):
    await bot._on_error(None, SimpleNamespace(error=Conflict("another getUpdates request")))
    assert len(bot.sent_to_user) == 1
    assert bot.sent_to_user[0].startswith("Error: Conflict: ")
