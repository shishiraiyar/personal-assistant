from zoneinfo import ZoneInfo

import pytest

from assistant.config import REQUIRED, ConfigError, load_config

FULL = {name: "value" for name in REQUIRED} | {"TELEGRAM_ALLOWED_USER_ID": "42"}


def test_required_values():
    assert REQUIRED == (
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_ALLOWED_USER_ID",
        "LLM_BASE_URL",
        "LLM_API_KEY",
        "LLM_MODEL",
        "DREAM_MODEL",
    )


def test_missing_values_are_all_listed():
    with pytest.raises(ConfigError) as error:
        load_config({})
    for name in REQUIRED:
        assert name in str(error.value)


def test_blank_value_counts_as_missing():
    with pytest.raises(ConfigError, match="DREAM_MODEL"):
        load_config(FULL | {"DREAM_MODEL": "   "})


def test_defaults_for_optional_values():
    config = load_config(FULL)
    assert config.telegram_allowed_user_id == 42
    assert config.dream_model == "value"
    assert config.timezone == ZoneInfo("Asia/Kolkata")
    assert config.db_path == "/data/assistant.db"


def test_optional_values_can_be_overridden():
    config = load_config(FULL | {"TIMEZONE": "Europe/London", "DB_PATH": "x.db"})
    assert config.timezone == ZoneInfo("Europe/London")
    assert config.db_path == "x.db"


def test_settings_from_earlier_versions_are_ignored():
    old = {"EMBEDDING_MODEL": "x", "EMBEDDING_BASE_URL": "x", "HISTORY_MESSAGES": "oops"}
    assert load_config(FULL | old) == load_config(FULL)


@pytest.mark.parametrize(
    ("override", "name"),
    [
        ({"TELEGRAM_ALLOWED_USER_ID": "me"}, "TELEGRAM_ALLOWED_USER_ID"),
        ({"TIMEZONE": "Mars/Olympus_Mons"}, "TIMEZONE"),
    ],
)
def test_invalid_values_are_rejected(override, name):
    with pytest.raises(ConfigError, match=name):
        load_config(FULL | override)
