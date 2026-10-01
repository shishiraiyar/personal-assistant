import asyncio
import contextlib
import logging

from telegram import BotCommand, Update
from telegram.error import NetworkError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from assistant import commands
from assistant import reminders as reminder_loop
from assistant.agent import Agent
from assistant.memories import Memories
from assistant.todos import Todos

TELEGRAM_LIMIT = 4096

COMMANDS = [
    BotCommand("today", "Today's todos; filter like !work"),
    BotCommand("todos", "All open todos; filter like shopping !work"),
    BotCommand("memories", "Recent memories, or search: /memories <query>"),
    BotCommand("new", "Start a new conversation"),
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
        self, token: str, allowed_user_id: int, agent: Agent, todos: Todos, memories: Memories
    ):
        self.allowed_user_id = allowed_user_id
        self.agent = agent
        self.todos = todos
        self.memories = memories
        self._reminder_task: asyncio.Task | None = None

        self.app = (
            ApplicationBuilder()
            .token(token)
            .post_init(self._start)
            .post_shutdown(self._stop_reminders)
            .build()
        )
        user = filters.User(user_id=allowed_user_id)
        # Command handlers come first, so these commands never reach the LLM.
        self.app.add_handler(CommandHandler("today", self._on_today, filters=user))
        self.app.add_handler(CommandHandler("todos", self._on_todos, filters=user))
        self.app.add_handler(CommandHandler("memories", self._on_memories, filters=user))
        self.app.add_handler(CommandHandler("new", self._on_new, filters=user))
        self.app.add_handler(MessageHandler(user & filters.TEXT, self._on_text))
        self.app.add_handler(MessageHandler(user & ~filters.TEXT, self._on_other))
        self.app.add_error_handler(self._on_error)

    def run(self) -> None:
        self.app.run_polling(allowed_updates=[Update.MESSAGE])

    async def send_to_user(self, text: str) -> None:
        await self.app.bot.send_message(chat_id=self.allowed_user_id, text=text)

    async def _on_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._reply(update, await self.agent.reply(update.message.text))

    async def _on_today(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        tag_filter = " ".join(context.args or [])
        await self._reply(update, commands.today_text(self.todos, tag_filter))

    async def _on_todos(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        tag_filter = " ".join(context.args or [])
        await self._reply(update, commands.todos_text(self.todos, tag_filter))

    async def _on_memories(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = " ".join(context.args or [])
        await self._reply(update, await commands.memories_text(self.memories, query))

    async def _on_new(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        self.agent.reset()
        await self._reply(update, "Started a new conversation.")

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

    async def _start(self, app: Application) -> None:
        await app.bot.set_my_commands(COMMANDS)
        self._reminder_task = asyncio.create_task(
            reminder_loop.run(self.todos, self.send_to_user, self.agent.add_reminder_note)
        )

    async def _stop_reminders(self, app: Application) -> None:
        if self._reminder_task is not None:
            self._reminder_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reminder_task
