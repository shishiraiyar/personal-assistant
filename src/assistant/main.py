import logging
import sys

from openai import AsyncOpenAI

from assistant import db
from assistant.agent import Agent
from assistant.bot import TelegramBot
from assistant.config import ConfigError, load_config
from assistant.conversation import Conversation
from assistant.dreamer import Dreamer
from assistant.memory import Memory
from assistant.todos import Todos
from assistant.tools import Toolbox


def main() -> None:
    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO
    )
    # httpx logs every request URL at INFO, and Telegram API URLs contain the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)

    try:
        config = load_config()
    except ConfigError as e:
        sys.exit(f"Configuration error: {e}")

    try:
        conn = db.connect(config.db_path, config.timezone)
    except db.MigrationError as e:
        sys.exit(f"Database error: {e}")

    todos = Todos(conn, config.timezone)
    memory = Memory(conn)
    conversation = Conversation(conn)
    agent = Agent(
        AsyncOpenAI(base_url=config.llm_base_url, api_key=config.llm_api_key, timeout=120),
        config.llm_model,
        Toolbox(todos, memory, config.timezone),
        memory,
        todos.tags,
        conversation,
        config.timezone,
    )
    # A reasoning model reflecting on a whole day can take a while.
    dreamer = Dreamer(
        AsyncOpenAI(base_url=config.llm_base_url, api_key=config.llm_api_key, timeout=900),
        config.dream_model,
        memory,
        conversation,
        todos,
        config.timezone,
    )
    TelegramBot(
        config.telegram_bot_token, config.telegram_allowed_user_id, agent, todos, memory, dreamer
    ).run()


if __name__ == "__main__":
    main()
