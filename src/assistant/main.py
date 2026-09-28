import logging
import sys

from openai import AsyncOpenAI

from assistant import db
from assistant.agent import Agent
from assistant.bot import TelegramBot
from assistant.config import ConfigError, load_config
from assistant.embeddings import Embedder
from assistant.memories import Memories
from assistant.profile import Profile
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
    embedder = Embedder(config.embedding_base_url, config.embedding_api_key, config.embedding_model)
    memories = Memories(conn, embedder)
    if other := memories.count_other_models():
        sys.exit(
            f"Some memories ({other}) were embedded with a different model than"
            f" EMBEDDING_MODEL={config.embedding_model}. Re-embedding isn't supported, so set"
            " EMBEDDING_MODEL back to the model they were created with."
        )

    todos = Todos(conn, config.timezone)
    profile = Profile(conn)
    toolbox = Toolbox(memories, todos, profile, config.timezone)
    llm = AsyncOpenAI(base_url=config.llm_base_url, api_key=config.llm_api_key, timeout=120)
    agent = Agent(
        llm,
        config.llm_model,
        toolbox,
        profile,
        todos.tags,
        config.timezone,
        config.history_messages,
    )
    TelegramBot(
        config.telegram_bot_token, config.telegram_allowed_user_id, agent, todos, memories
    ).run()


if __name__ == "__main__":
    main()
