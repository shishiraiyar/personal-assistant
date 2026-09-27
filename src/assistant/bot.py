import asyncio
import contextlib
import logging

from telegram import Update
from telegram.error import NetworkError
from telegram.ext import Application, ApplicationBuilder, ContextTypes, MessageHandler, filters

from assistant import reminders as reminder_loop
from assistant.agent import Agent
from assistant.reminders import Reminders

TELEGRAM_LIMIT = 4096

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
    def __init__(self, token: str, allowed_user_id: int, agent: Agent, reminders: Reminders):
        self.allowed_user_id = allowed_user_id
        self.agent = agent
        self.reminders = reminders
        self._reminder_task: asyncio.Task | None = None

        self.app = (
            ApplicationBuilder()
            .token(token)
            .post_init(self._start_reminders)
            .post_shutdown(self._stop_reminders)
            .build()
        )
        user = filters.User(user_id=allowed_user_id)
        self.app.add_handler(MessageHandler(user & filters.TEXT, self._on_text))
        self.app.add_handler(MessageHandler(user & ~filters.TEXT, self._on_other))
        self.app.add_error_handler(self._on_error)

    def run(self) -> None:
        self.app.run_polling(allowed_updates=[Update.MESSAGE])

    async def send_to_user(self, text: str) -> None:
        await self.app.bot.send_message(chat_id=self.allowed_user_id, text=text)

    async def _on_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        reply = await self.agent.reply(update.message.text)
        for chunk in split_message(reply):
            await update.message.reply_text(chunk)

    async def _on_other(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text("I can only handle text messages for now.")

    async def _on_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        error = context.error
        logger.error("Unhandled error", exc_info=error)
        if update is None and isinstance(error, NetworkError):
            # A network blip while polling; the updater retries on its own.
            return
        await self.send_to_user(f"Error: {type(error).__name__}: {error}"[:TELEGRAM_LIMIT])

    async def _start_reminders(self, app: Application) -> None:
        self._reminder_task = asyncio.create_task(
            reminder_loop.run(self.reminders, self.send_to_user)
        )

    async def _stop_reminders(self, app: Application) -> None:
        if self._reminder_task is not None:
            self._reminder_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reminder_task
