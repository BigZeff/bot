from datetime import datetime, timezone

import pytest

from maxbot.clock import FrozenClock, format_date
from maxbot.config import load_settings
from maxbot.errors import ConfigError


def test_token_is_optional_and_hidden():
    settings = load_settings({"MAX_BOT_TOKEN": "secret-token-value"})
    assert settings.max_bot_token == "secret-token-value"
    rendered = repr(settings)
    assert "secret-token-value" not in rendered
    assert "задан" in rendered
    assert settings.max_api_base == "https://platform-api2.max.ru"
    assert settings.database_url == "sqlite:///data/kostroma.db"


def test_blank_token_means_missing():
    settings = load_settings({"MAX_BOT_TOKEN": "   ", "MAX_WEBHOOK_SECRET": "\n"})
    assert settings.max_bot_token is None
    assert settings.webhook_secret is None
    assert "webhook_secret=не задан" in repr(settings)


def test_invalid_numbers_raise():
    with pytest.raises(ConfigError):
        load_settings({"INITIAL_ADMIN_MAX_ID": "админ"})
    with pytest.raises(ConfigError):
        load_settings({"WEBHOOK_PORT": "ноль"})
    with pytest.raises(ConfigError):
        load_settings({"WEBHOOK_PORT": "0"})
    with pytest.raises(ConfigError):
        load_settings({"BOT_MODE": "socket"})


def test_explicit_database_and_admin():
    settings = load_settings(
        {
            "DATABASE_URL": "postgresql+psycopg://kostroma:kostroma@db:5432/kostroma",
            "INITIAL_ADMIN_MAX_ID": "42",
            "BOT_MODE": "webhook",
            "MAX_API_BASE": "https://platform-api2.max.ru/",
        }
    )
    assert settings.database_url.startswith("postgresql+psycopg://")
    assert settings.initial_admin_max_id == 42
    assert settings.bot_mode == "webhook"
    assert settings.max_api_base == "https://platform-api2.max.ru"


def test_frozen_clock_and_moscow_date():
    clock = FrozenClock(datetime(2026, 12, 6, 21, 30, tzinfo=timezone.utc))
    assert clock.now().year == 2026
    clock.advance(days=30)
    assert format_date(clock.now()) == "06.01.2027"
    with pytest.raises(ValueError):
        FrozenClock(datetime(2026, 1, 1))
