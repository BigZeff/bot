"""Настройки из окружения. Секреты не попадают в текстовое представление."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from maxbot.errors import ConfigError

Env = Mapping[str, str]


def _text(env: Env, key: str) -> str | None:
    value = env.get(key)
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _int(env: Env, key: str) -> int | None:
    raw = _text(env, key)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} должен быть целым числом") from exc


@dataclass
class Settings:
    max_bot_token: str | None
    max_api_base: str
    database_url: str
    bot_mode: str
    webhook_secret: str | None
    webhook_host: str
    webhook_port: int
    initial_admin_max_id: int | None
    storage_dir: str
    s3_endpoint: str | None
    s3_bucket: str | None
    s3_access_key: str | None
    s3_secret_key: str | None
    s3_region: str
    appeals_root: str | None

    def __repr__(self) -> str:
        return (
            "Settings("
            f"max_bot_token={'задан' if self.max_bot_token else 'не задан'}, "
            f"webhook_secret={'задан' if self.webhook_secret else 'не задан'}, "
            f"s3_secret_key={'задан' if self.s3_secret_key else 'не задан'}, "
            f"database_url={self.database_url!r}, "
            f"bot_mode={self.bot_mode!r}, "
            f"initial_admin_max_id={self.initial_admin_max_id!r})"
        )


def load_settings(env: Env | None = None) -> Settings:
    source: Env = os.environ if env is None else env
    port_raw = _text(source, "WEBHOOK_PORT") or "8080"
    try:
        port = int(port_raw)
    except ValueError as exc:
        raise ConfigError("WEBHOOK_PORT должен быть целым числом") from exc
    if not 1 <= port <= 65535:
        raise ConfigError("WEBHOOK_PORT вне диапазона 1–65535")
    mode = (_text(source, "BOT_MODE") or "polling").lower()
    if mode not in {"polling", "webhook"}:
        raise ConfigError("BOT_MODE должен быть polling или webhook")
    return Settings(
        max_bot_token=_text(source, "MAX_BOT_TOKEN"),
        max_api_base=(_text(source, "MAX_API_BASE") or "https://platform-api2.max.ru").rstrip("/"),
        database_url=_text(source, "DATABASE_URL") or "sqlite:///data/kostroma.db",
        bot_mode=mode,
        webhook_secret=_text(source, "MAX_WEBHOOK_SECRET"),
        webhook_host=_text(source, "WEBHOOK_HOST") or "0.0.0.0",
        webhook_port=port,
        initial_admin_max_id=_int(source, "INITIAL_ADMIN_MAX_ID"),
        storage_dir=_text(source, "STORAGE_DIR") or "data/files",
        s3_endpoint=_text(source, "S3_ENDPOINT"),
        s3_bucket=_text(source, "S3_BUCKET"),
        s3_access_key=_text(source, "S3_ACCESS_KEY"),
        s3_secret_key=_text(source, "S3_SECRET_KEY"),
        s3_region=_text(source, "S3_REGION") or "us-east-1",
        appeals_root=_text(source, "APPEALS_ROOT"),
    )
