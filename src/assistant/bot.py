import asyncio
import contextlib
import logging
import re
from datetime import datetime

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.error import BadRequest, NetworkError, TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from assistant import commands
from assistant import reminders as reminder_loop
from assistant.agent import Agent
from assistant.dreamer import Dream, Dreamer, run_nightly
from assistant.memory import Memory
from assistant.timeutil import to_iso
from assistant.todos import Todos

TELEGRAM_LIMIT = 4096
REMINDER_CALLBACK = re.compile(r"reminder:([^:]+):([0-9]{1,19}):(.+)")

COMMANDS = [
    BotCommand("today", "Today's todos; filter like !work"),
    BotCommand("todos", "All open todos; filter like shopping !work"),
    BotCommand("notes", "What I remember, and my notes; /notes <name> shows one"),
    BotCommand("dream", "Reflect on the day now and start a fresh conversation"),
]

logger = logging.getLogger(__name__)


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Split text into Telegram-sized chunks, preferring to break at newlines."""
    chunks = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(text[:cut])
        text = text[cut:].lstrip("\n")
    if text:
        chunks.append(text)
    return chunks


class TelegramBot:
    def __init__(
        self,
        token: str,
        allowed_user_id: int,
        agent: Agent,
        todos: Todos,
        memory: Memory,
        dreamer: Dreamer,
    ):
        self.allowed_user_id = allowed_user_id
        self.agent = agent
        self.todos = todos
        self.memory = memory
        self.dreamer = dreamer
        self._tasks: list[asyncio.Task] = []
        self._keyboard_cleanup_lock = asyncio.Lock()

        self.app = (
            ApplicationBuilder()
            .token(token)
            .post_init(self._start)
            .post_shutdown(self._stop)
            .build()
        )
        user = filters.User(user_id=allowed_user_id)
        # Command handlers come first, so these commands never reach the LLM.
        self.app.add_handler(CommandHandler("today", self._on_today, filters=user))
        self.app.add_handler(CommandHandler("todos", self._on_todos, filters=user))
        self.app.add_handler(CommandHandler("notes", self._on_notes, filters=user))
        self.app.add_handler(CommandHandler("dream", self._on_dream, filters=user))
        self.app.add_handler(CallbackQueryHandler(self._on_reminder_action, pattern=r"^reminder:"))
        self.app.add_handler(MessageHandler(user & filters.TEXT, self._on_text))
        self.app.add_handler(MessageHandler(user & ~filters.TEXT, self._on_other))
        self.app.add_error_handler(self._on_error)

    def run(self) -> None:
        self.app.run_polling(allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY])

    async def send_to_user(self, text: str, silent: bool = False) -> None:
        for chunk in split_message(text):
            await self.app.bot.send_message(
                chat_id=self.allowed_user_id, text=chunk, disable_notification=silent
            )

    async def _send_reminder(
        self, text: str, todo_id: int, sent_at: datetime
    ) -> tuple[int, int] | None:
        chunks = split_message(text)
        if not chunks:
            return None

        delivery = f"{todo_id}:{to_iso(sent_at)}"
        buttons = [
            InlineKeyboardButton(label, callback_data=f"reminder:{action}:{delivery}")
            for action, (label, _) in reminder_loop.BUTTONS.items()
        ]
        for chunk in chunks[:-1]:
            await self.app.bot.send_message(chat_id=self.allowed_user_id, text=chunk)
        sent = await self.app.bot.send_message(
            chat_id=self.allowed_user_id,
            text=chunks[-1],
            reply_markup=InlineKeyboardMarkup([buttons]),
        )
        return sent.chat_id, sent.message_id

    async def _clear_stale_reminder_keyboards(self) -> None:
        if self._keyboard_cleanup_lock.locked():
            return
        async with self._keyboard_cleanup_lock:
            for chat_id, message_id in self.todos.stale_reminder_keyboards():
                try:
                    await self.app.bot.edit_message_reply_markup(
                        chat_id=chat_id, message_id=message_id, reply_markup=None
                    )
                except TelegramError as error:
                    if not isinstance(error, BadRequest) or not str(error).lower().startswith(
                        (
                            "message is not modified",
                            "message to edit not found",
                            "message can't be edited",
                        )
                    ):
                        logger.warning(
                            "Could not remove reminder buttons from %s: %s", message_id, error
                        )
                        continue
                self.todos.forget_reminder_keyboard(chat_id, message_id)

    async def _on_reminder_action(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        message = query.message
        if (
            query.from_user.id != self.allowed_user_id
            or not isinstance(message, Message)
            or message.chat_id != self.allowed_user_id
        ):
            await query.answer()
            return

        match = REMINDER_CALLBACK.fullmatch(query.data or "")
        if match is None or match[1] not in reminder_loop.BUTTONS or int(match[2]) >= 2**63:
            await query.answer("Invalid reminder action.")
            return
        action, todo_id, sent_at = match.groups()
        outcome = reminder_loop.apply_action(
            self.todos, self.agent.conversation, int(todo_id), sent_at, action
        )
        if outcome is None:
            await query.answer("This reminder is no longer current.")
            return

        await query.answer()
        suffix = f"\n\n{outcome}"
        text = (message.text or "")[: TELEGRAM_LIMIT - len(suffix)] + suffix
        try:
            await query.edit_message_text(text, reply_markup=None)
        except TelegramError:
            logger.warning("Could not edit reminder for todo %s", todo_id, exc_info=True)
            await self.send_to_user(outcome)
        else:
            self.todos.forget_reminder_keyboard(message.chat_id, message.message_id)

    async def _on_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._reply(update, await self.agent.reply(update.message.text))
        await self._clear_stale_reminder_keyboards()

    async def _on_today(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        tag_filter = " ".join(context.args or [])
        await self._reply(update, commands.today_text(self.todos, tag_filter))

    async def _on_todos(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        tag_filter = " ".join(context.args or [])
        await self._reply(update, commands.todos_text(self.todos, tag_filter))

    async def _on_notes(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        name = " ".join(context.args or [])
        await self._reply(update, commands.notes_text(self.memory, name))

    async def _on_dream(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._reply(update, "Reflecting on the day. This can take a minute.")
        try:
            dream = await self.dreamer.dream()
        except Exception as e:
            logger.exception("Reflection failed")
            await self._reply(
                update,
                f"Reflection failed: {type(e).__name__}: {e}. Today's conversation is kept.",
            )
            return
        self.agent.refresh()
        if dream.changed:
            await self._reply(update, dream.summary or "Done. I've updated my notes.")
        else:
            await self._reply(update, "Done. Nothing changed; starting a fresh conversation.")

    async def _on_other(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text("I can only handle text messages for now.")

    async def _on_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        error = context.error
        logger.error("Unhandled error", exc_info=error)
        if update is None and isinstance(error, NetworkError):
            # A network blip while polling; the updater retries on its own.
            return
        await self.send_to_user(f"Error: {type(error).__name__}: {error}"[:TELEGRAM_LIMIT])

    async def _reply(self, update: Update, text: str) -> None:
        for chunk in split_message(text):
            await update.message.reply_text(chunk)

    async def _after_nightly_dream(self, dream: Dream) -> None:
        self.agent.refresh()
        if dream.changed and dream.summary:
            # Sent at night, so without a notification sound.
            await self.send_to_user(dream.summary, silent=True)

    async def _start(self, app: Application) -> None:
        await app.bot.set_my_commands(COMMANDS)
        self._tasks = [
            asyncio.create_task(
                reminder_loop.run(
                    self.todos,
                    self._send_reminder,
                    self.send_to_user,
                    self.agent.add_reminder_note,
                    clear_stale_keyboards=self._clear_stale_reminder_keyboards,
                )
            ),
            asyncio.create_task(
                run_nightly(self.dreamer, self._after_nightly_dream, self.send_to_user)
            ),
        ]

    async def _stop(self, app: Application) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
