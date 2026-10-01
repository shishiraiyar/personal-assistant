from types import SimpleNamespace

import pytest
from telegram import Update, User
from telegram.error import Conflict, NetworkError, TimedOut
from telegram.ext import CommandHandler

from assistant.bot import COMMANDS, TelegramBot, split_message
from assistant.memories import Memories
from assistant.todos import Todos
from tests.fakes import IST


def test_split_message():
    assert split_message("hello") == ["hello"]
    assert split_message("") == []
    assert split_message("a" * 10, limit=4) == ["aaaa", "aaaa", "aa"]
    assert split_message("aaa\nbbb\nccc", limit=8) == ["aaa\nbbb", "ccc"]


class FakeAgent:
    def __init__(self, reply: str):
        self._reply = reply
        self.received: list[str] = []
        self.resets = 0

    async def reply(self, text: str) -> str:
        self.received.append(text)
        return self._reply

    def reset(self) -> None:
        self.resets += 1


@pytest.fixture
def bot(monkeypatch, conn, clock, embedder):
    todos = Todos(conn, IST, clock)
    memories = Memories(conn, embedder, clock)
    bot = TelegramBot("123456:TEST-TOKEN", 42, FakeAgent("x" * 5000), todos, memories)
    bot.sent_to_user = []

    async def send_to_user(text: str) -> None:
        bot.sent_to_user.append(text)

    monkeypatch.setattr(bot, "send_to_user", send_to_user)
    return bot


def message(bot: TelegramBot, user_id: int, text: str) -> Update:
    content = {"text": text}
    if text.startswith("/"):
        length = len(text.split()[0])
        content["entities"] = [{"type": "bot_command", "offset": 0, "length": length}]
    return Update.de_json(
        {
            "update_id": 1,
            "message": {
                "message_id": 1,
                "date": 0,
                "chat": {"id": user_id, "type": "private"},
                "from": {"id": user_id, "is_bot": False, "first_name": "u"},
                **content,
            },
        },
        bot.app.bot,
    )


def handler_for(bot: TelegramBot, update: Update):
    return next((h for h in bot.app.handlers[0] if h.check_update(update)), None)


def test_commands_are_registered_and_skip_the_llm(bot, monkeypatch):
    # CommandHandler matches "/cmd@botname" too, so it needs the bot's username, which is
    # normally fetched from Telegram at startup.
    me = User(id=1, is_bot=True, first_name="Assistant", username="assistant_bot")
    monkeypatch.setattr(bot.app.bot, "_bot_user", me)
    registered = {
        c for h in bot.app.handlers[0] if isinstance(h, CommandHandler) for c in h.commands
    }
    assert registered == {command.command for command in COMMANDS}
    assert handler_for(bot, message(bot, 42, "/today")).callback == bot._on_today
    assert handler_for(bot, message(bot, 42, "/today !work")).callback == bot._on_today
    assert handler_for(bot, message(bot, 42, "/todos shopping")).callback == bot._on_todos
    assert handler_for(bot, message(bot, 42, "/memories jazz")).callback == bot._on_memories
    assert handler_for(bot, message(bot, 42, "/new")).callback == bot._on_new
    assert handler_for(bot, message(bot, 42, "/start")).callback == bot._on_text
    assert handler_for(bot, message(bot, 42, "what's on today?")).callback == bot._on_text
    assert handler_for(bot, message(bot, 7, "/today")) is None
    assert handler_for(bot, message(bot, 7, "/new")) is None
    assert handler_for(bot, message(bot, 7, "hi")) is None
    assert [command.command for command in COMMANDS] == ["today", "todos", "memories", "new"]


async def test_command_replies(bot):
    replies = []

    async def reply_text(text):
        replies.append(text)

    update = SimpleNamespace(message=SimpleNamespace(reply_text=reply_text))
    bot.todos.tags.create("travel")
    await bot._on_today(update, SimpleNamespace(args=[]))
    await bot._on_today(update, SimpleNamespace(args=["!travel"]))
    await bot._on_todos(update, SimpleNamespace(args=[]))
    await bot._on_todos(update, SimpleNamespace(args=["travel"]))
    await bot._on_todos(update, SimpleNamespace(args=["!travel"]))
    await bot._on_todos(update, SimpleNamespace(args=["trips"]))
    await bot._on_memories(update, SimpleNamespace(args=["jazz"]))
    await bot._on_memories(update, SimpleNamespace(args=[]))
    await bot._on_new(update, None)
    assert replies == [
        "Nothing for today.",
        "Nothing for today matching '!travel'.",
        "No open todos.",
        "No open todos matching 'travel'.",
        "No open todos matching '!travel'.",
        "There's no tag 'trips'. Tags: travel.",
        "No memories match that.",
        "No memories yet.",
        "Started a new conversation.",
    ]
    assert bot.agent.received == []
    assert bot.agent.resets == 1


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
