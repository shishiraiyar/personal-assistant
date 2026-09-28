import os
from collections.abc import Mapping
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

REQUIRED = (
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_ALLOWED_USER_ID",
    "LLM_BASE_URL",
    "LLM_API_KEY",
    "LLM_MODEL",
    "EMBEDDING_BASE_URL",
    "EMBEDDING_API_KEY",
    "EMBEDDING_MODEL",
)


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    telegram_bot_token: str
    telegram_allowed_user_id: int
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    embedding_base_url: str
    embedding_api_key: str
    embedding_model: str
    timezone: ZoneInfo
    db_path: str
    history_messages: int


def load_config(env: Mapping[str, str] = os.environ) -> Config:
    values = {name: env.get(name, "").strip() for name in REQUIRED}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise ConfigError("Missing required environment variables: " + ", ".join(missing))

    user_id = _int(values["TELEGRAM_ALLOWED_USER_ID"], "TELEGRAM_ALLOWED_USER_ID")
    return Config(
        telegram_bot_token=values["TELEGRAM_BOT_TOKEN"],
        telegram_allowed_user_id=user_id,
        llm_base_url=values["LLM_BASE_URL"],
        llm_api_key=values["LLM_API_KEY"],
        llm_model=values["LLM_MODEL"],
        embedding_base_url=values["EMBEDDING_BASE_URL"],
        embedding_api_key=values["EMBEDDING_API_KEY"],
        embedding_model=values["EMBEDDING_MODEL"],
        timezone=_timezone(env.get("TIMEZONE", "").strip() or "Asia/Kolkata"),
        db_path=env.get("DB_PATH", "").strip() or "/data/assistant.db",
        history_messages=_history_messages(env.get("HISTORY_MESSAGES", "").strip() or "50"),
    )


def _int(value: str, name: str) -> int:
    try:
        return int(value)
    except ValueError:
        raise ConfigError(f"{name} must be an integer, got {value!r}") from None


def _history_messages(value: str) -> int:
    number = _int(value, "HISTORY_MESSAGES")
    if number < 1:
        raise ConfigError(f"HISTORY_MESSAGES must be at least 1, got {number}")
    return number


def _timezone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ConfigError(f"TIMEZONE {name!r} is not a known IANA timezone") from None
