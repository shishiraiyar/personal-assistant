import asyncio
import sqlite3
from contextlib import closing
from datetime import timedelta
from itertools import count
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram import Update, User
from telegram.error import BadRequest, Conflict, NetworkError, TimedOut
from telegram.ext import CommandHandler

from assistant import db
from assistant.agent import Agent
from assistant.bot import COMMANDS, TelegramBot, split_message
from assistant.conversation import Conversation
from assistant.dreamer import Dream, Dreamer
from assistant.memory import Memory
from assistant.reminders import deliver_due, run
from assistant.timeutil import to_iso
from assistant.todos import Todos
from assistant.tools import Toolbox
from tests.fakes import IST, FakeLLM, text_reply, tool_reply


def test_split_message():
    assert split_message("hello") == ["hello"]
    assert split_message("") == []
    assert split_message("a" * 10, limit=4) == ["aaaa", "aaaa", "aa"]
    assert split_message("aaa\nbbb\nccc", limit=8) == ["aaa\nbbb", "ccc"]


class FakeAgent:
    def __init__(self, reply: str):
        self._reply = reply
        self.received: list[str] = []
        self.refreshes = 0

    async def reply(self, text: str) -> str:
        self.received.append(text)
        return self._reply

    def refresh(self) -> None:
        self.refreshes += 1


class FakeDreamer:
    result: Dream | Exception = Dream(False, "")

    async def dream(self) -> Dream:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.fixture
def bot(monkeypatch, conn, clock):
    todos = Todos(conn, IST, clock)
    memory = Memory(conn, clock)
    bot = TelegramBot("123456:TEST-TOKEN", 42, FakeAgent("x" * 5000), todos, memory, FakeDreamer())
    bot.sent_to_user = []
    bot.silent = []

    async def send_to_user(text: str, silent: bool = False) -> None:
        bot.sent_to_user.append(text)
        bot.silent.append(silent)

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


@pytest.fixture
def reminder_bot(bot, conn, clock, monkeypatch):
    conversation = Conversation(conn, clock)
    bot.agent = Agent(
        FakeLLM(text_reply("You already handled it.")),
        "chat-model",
        Toolbox(bot.todos, bot.memory, IST),
        bot.memory,
        bot.todos.tags,
        conversation,
        IST,
        clock,
    )
    bot.dreamer = Dreamer(
        FakeLLM(text_reply("The task is done.")),
        "dream-model",
        bot.memory,
        conversation,
        bot.todos,
        IST,
        clock,
    )
    message_ids = count(1)
    telegram = SimpleNamespace(
        send=AsyncMock(
            side_effect=lambda **kwargs: SimpleNamespace(
                chat_id=kwargs["chat_id"], message_id=next(message_ids)
            )
        ),
        answer=AsyncMock(),
        edit=AsyncMock(),
        edit_keyboard=AsyncMock(),
    )
    monkeypatch.setattr(type(bot.app.bot), "send_message", telegram.send)
    monkeypatch.setattr(type(bot.app.bot), "answer_callback_query", telegram.answer)
    monkeypatch.setattr(type(bot.app.bot), "edit_message_text", telegram.edit)
    monkeypatch.setattr(type(bot.app.bot), "edit_message_reply_markup", telegram.edit_keyboard)
    return bot, telegram


async def send_test_reminder(bot, telegram, clock):
    todo = bot.todos.create("Call the bank", remind_at=clock() + timedelta(minutes=1))
    clock.advance(minutes=1)
    await deliver_due(bot.todos, bot._send_reminder, bot.agent.add_reminder_note)
    sent = telegram.send.call_args.kwargs
    assert sent["text"] == "Call the bank"
    buttons = sent["reply_markup"].inline_keyboard[0]
    assert [button.text for button in buttons] == ["Done", "Snooze 30m", "Snooze 1h"]
    return todo, buttons


async def tap(bot, button, user_id=42, *, message_id=1):
    update = Update.de_json(
        {
            "update_id": 2,
            "callback_query": {
                "id": "button-tap",
                "from": {"id": user_id, "is_bot": False, "first_name": "u"},
                "chat_instance": "private-chat",
                "data": button.callback_data,
                "message": {
                    "message_id": message_id,
                    "date": 1,
                    "chat": {"id": 42, "type": "private"},
                    "text": "Call the bank",
                },
            },
        },
        bot.app.bot,
    )
    handler = handler_for(bot, update)
    assert handler.callback == bot._on_reminder_action
    await handler.callback(update, None)


@pytest.mark.parametrize(
    ("button_index", "minutes", "outcome"),
    [
        (0, 0, "Task completed."),
        (1, 30, "Next reminder at 14:36."),
        (2, 60, "Next reminder at 15:06."),
    ],
)
async def test_reminder_button_updates_task_and_next_chat(
    reminder_bot, clock, button_index, minutes, outcome
):
    bot, telegram = reminder_bot
    original, buttons = await send_test_reminder(bot, telegram, clock)
    clock.advance(minutes=5)
    button = buttons[button_index]
    await tap(bot, button)

    saved = bot.todos.get(original["id"])
    assert saved["due_start"] == original["due_start"]
    if minutes:
        assert saved["status"] == "open"
        assert saved["remind_at"] == to_iso(clock() + timedelta(minutes=minutes))
        assert saved["reminded_at"] is None
    else:
        assert saved["status"] == "done"
        assert saved["completed_at"] == to_iso(clock())

    event = {
        "role": "user",
        "content": (
            f"[27 Sep 2026, 14:06] Tapped {button.text} on task #1 “Call the bank”. {outcome}"
        ),
    }
    assert bot.agent.history()[-1] == event
    assert not bot.agent.client.requests and not bot.dreamer.client.requests
    assert telegram.edit.call_args.kwargs["text"] == f"Call the bank\n\n{outcome}"
    assert telegram.edit.call_args.kwargs["reply_markup"] is None
    await bot._clear_stale_reminder_keyboards()
    telegram.edit_keyboard.assert_not_awaited()

    await tap(bot, button)
    assert len(bot.agent.history()) == 2
    assert telegram.edit.await_count == 1
    await bot.agent.reply("Did I do it?")
    assert bot.agent.client.requests[0]["messages"][-2] == event


async def change_task_in_chat(bot, tool, **arguments):
    bot.agent.client.responses[:] = [tool_reply((tool, arguments)), text_reply("Updated.")]
    reply_text = AsyncMock()
    update = SimpleNamespace(message=SimpleNamespace(text="Update the task", reply_text=reply_text))
    await bot._on_text(update, None)
    reply_text.assert_awaited_once_with("Updated.")


@pytest.mark.parametrize(
    ("tool", "arguments", "clears_keyboard"),
    [
        ("complete_todo", {}, True),
        ("update_todo", {"remind_at": "2026-09-27T14:30"}, True),
        ("update_todo", {"remind_at": ""}, True),
        ("update_todo", {"due_date": "2026-09-28"}, False),
    ],
)
async def test_chat_changes_clear_only_outdated_buttons(
    reminder_bot, clock, tool, arguments, clears_keyboard
):
    bot, telegram = reminder_bot
    todo, _ = await send_test_reminder(bot, telegram, clock)
    await change_task_in_chat(bot, tool, id=todo["id"], **arguments)

    if clears_keyboard:
        telegram.edit_keyboard.assert_awaited_once_with(chat_id=42, message_id=1, reply_markup=None)
        telegram.edit.assert_not_awaited()
    else:
        telegram.edit_keyboard.assert_not_awaited()
        assert bot.todos.get(todo["id"])["due_start"] == "2026-09-28"
    assert bot.todos.stale_reminder_keyboards() == []


async def test_retry_removes_only_the_old_delivery_after_rescheduling(reminder_bot, clock):
    bot, telegram = reminder_bot
    todo, _ = await send_test_reminder(bot, telegram, clock)
    telegram.edit_keyboard.side_effect = [TimedOut(), None]
    await change_task_in_chat(bot, "update_todo", id=todo["id"], remind_at="2026-09-27T14:30")
    assert bot.todos.stale_reminder_keyboards() == [(42, 1)]

    clock.advance(minutes=29)
    await deliver_due(bot.todos, bot._send_reminder, bot.agent.add_reminder_note)
    await bot._clear_stale_reminder_keyboards()
    assert [call.kwargs["message_id"] for call in telegram.edit_keyboard.await_args_list] == [1, 1]
    assert bot.todos.stale_reminder_keyboards() == []

    done, *_ = telegram.send.call_args.kwargs["reply_markup"].inline_keyboard[0]
    await tap(bot, done, message_id=2)
    assert bot.todos.get(todo["id"])["status"] == "done"


async def test_reminder_loop_retries_pending_cleanup_after_restart(reminder_bot, clock, tmp_path):
    bot, telegram = reminder_bot
    path = str(tmp_path / "assistant.db")
    telegram.edit_keyboard.side_effect = [TimedOut(), BadRequest("Message is not modified")]
    with closing(db.connect(path)) as conn:
        bot.todos = Todos(conn, IST, clock)
        bot.agent.conversation = Conversation(conn, clock)
        todo, _ = await send_test_reminder(bot, telegram, clock)
        bot.todos.complete(todo["id"])
        await bot._clear_stale_reminder_keyboards()
        assert bot.todos.stale_reminder_keyboards() == [(42, 1)]

    with closing(db.connect(path)) as conn:
        bot.todos = Todos(conn, IST, clock)

        async def clean_once():
            await bot._clear_stale_reminder_keyboards()
            raise asyncio.CancelledError

        with pytest.raises(asyncio.CancelledError):
            await run(
                bot.todos, bot._send_reminder, bot.send_to_user, clear_stale_keyboards=clean_once
            )
        assert bot.todos.stale_reminder_keyboards() == []
    assert telegram.edit_keyboard.await_count == 2


async def test_other_user_and_old_reminder_cannot_change_task(reminder_bot, clock):
    bot, telegram = reminder_bot
    todo, buttons = await send_test_reminder(bot, telegram, clock)
    await tap(bot, buttons[0], user_id=7)
    assert bot.todos.get(todo["id"])["status"] == "open"
    assert len(bot.agent.history()) == 1

    await tap(bot, buttons[1])
    clock.advance(minutes=30)
    await deliver_due(bot.todos, bot._send_reminder, bot.agent.add_reminder_note)
    await tap(bot, buttons[0])
    assert bot.todos.get(todo["id"])["status"] == "open"
    assert len(bot.agent.history()) == 3
    assert telegram.answer.call_args.kwargs["text"] == "This reminder is no longer current."


async def test_button_only_activity_triggers_reflection(reminder_bot, clock):
    bot, telegram = reminder_bot
    _, buttons = await send_test_reminder(bot, telegram, clock)
    next_reflection = clock() + timedelta(hours=14)
    assert not bot.dreamer.due(next_reflection)
    await tap(bot, buttons[0])
    clock.advance(hours=14)
    assert bot.dreamer.due(clock())
    await bot.dreamer.dream()
    report = bot.dreamer.client.requests[0]["messages"][1]["content"]
    assert "Tapped Done on task #1 “Call the bank”. Task completed." in report
    assert "Completed: Call the bank" in report


@pytest.mark.parametrize("button_index", [0, 1])
async def test_task_update_rolls_back_if_button_history_cannot_be_saved(
    reminder_bot, conn, clock, button_index
):
    bot, telegram = reminder_bot
    todo, buttons = await send_test_reminder(bot, telegram, clock)
    before = bot.todos.get(todo["id"])
    conn.execute(
        "CREATE TRIGGER fail_button_log BEFORE INSERT ON conversation_log"
        " WHEN NEW.role = 'user' BEGIN SELECT RAISE(ABORT, 'failed to log'); END"
    )
    with pytest.raises(sqlite3.IntegrityError, match="failed to log"):
        await tap(bot, buttons[button_index])
    assert bot.todos.get(todo["id"]) == before
    assert len(bot.agent.history()) == 1
    telegram.edit.assert_not_awaited()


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
    assert handler_for(bot, message(bot, 42, "/notes shopping-list")).callback == bot._on_notes
    assert handler_for(bot, message(bot, 42, "/dream")).callback == bot._on_dream
    assert handler_for(bot, message(bot, 42, "/start")).callback == bot._on_text
    assert handler_for(bot, message(bot, 42, "/new")).callback == bot._on_text
    assert handler_for(bot, message(bot, 42, "what's on today?")).callback == bot._on_text
    assert handler_for(bot, message(bot, 7, "/today")) is None
    assert handler_for(bot, message(bot, 7, "/dream")) is None
    assert handler_for(bot, message(bot, 7, "hi")) is None
    assert [command.command for command in COMMANDS] == ["today", "todos", "notes", "dream"]


async def test_command_replies(bot):
    replies = []

    async def reply_text(text):
        replies.append(text)

    update = SimpleNamespace(message=SimpleNamespace(reply_text=reply_text))
    bot.todos.tags.create("travel")
    bot.memory.write_note("shopping-list", "eggs", "Things to buy")
    await bot._on_today(update, SimpleNamespace(args=[]))
    await bot._on_today(update, SimpleNamespace(args=["!travel"]))
    await bot._on_todos(update, SimpleNamespace(args=[]))
    await bot._on_todos(update, SimpleNamespace(args=["travel"]))
    await bot._on_todos(update, SimpleNamespace(args=["!travel"]))
    await bot._on_todos(update, SimpleNamespace(args=["trips"]))
    await bot._on_notes(update, SimpleNamespace(args=["shopping-list"]))
    await bot._on_notes(update, SimpleNamespace(args=[]))
    assert replies[:7] == [
        "Nothing for today.",
        "Nothing for today matching '!travel'.",
        "No open todos.",
        "No open todos matching 'travel'.",
        "No open todos matching '!travel'.",
        "There's no tag 'trips'. Tags: travel.",
        "shopping-list: Things to buy\n\neggs",
    ]
    assert replies[7].endswith("Notes\n- shopping-list (4): Things to buy")
    assert bot.agent.received == []


@pytest.mark.parametrize(
    ("dream", "reply"),
    [
        (Dream(True, "Learned about your GRE."), "Learned about your GRE."),
        (Dream(True, ""), "Done. I've updated my notes."),
        (Dream(False, ""), "Done. Nothing changed; starting a fresh conversation."),
    ],
)
async def test_dream_command(bot, dream, reply):
    replies = []

    async def reply_text(text):
        replies.append(text)

    bot.dreamer.result = dream
    await bot._on_dream(SimpleNamespace(message=SimpleNamespace(reply_text=reply_text)), None)
    assert replies == ["Reflecting on the day. This can take a minute.", reply]
    assert bot.agent.refreshes == 1


async def test_a_failed_dream_command_keeps_the_day(bot):
    replies = []

    async def reply_text(text):
        replies.append(text)

    bot.dreamer.result = ConnectionError("LLM down")
    await bot._on_dream(SimpleNamespace(message=SimpleNamespace(reply_text=reply_text)), None)
    assert replies[-1] == (
        "Reflection failed: ConnectionError: LLM down. Today's conversation is kept."
    )
    assert bot.agent.refreshes == 0


async def test_nightly_dream_refreshes_and_reports_silently(bot):
    await bot._after_nightly_dream(Dream(True, "Learned about your GRE."))
    await bot._after_nightly_dream(Dream(False, ""))
    await bot._after_nightly_dream(Dream(True, ""))
    assert bot.agent.refreshes == 3
    assert bot.sent_to_user == ["Learned about your GRE."]
    assert bot.silent == [True]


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
