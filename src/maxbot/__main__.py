"""Точка входа. Без токена бот только готовит базу и объясняет, чего не хватает."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from maxbot.config import load_settings
from maxbot.db import Database, seed
from maxbot.max_api import MaxClient
from maxbot.users import Users


def _load_dotenv() -> None:
    path = Path(".env")
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


def _prepare_local(settings):
    os.makedirs("data", exist_ok=True)
    database = Database(settings.database_url)
    database.create_schema()
    session = database.session()
    try:
        seed(session)
        Users(session, initial_admin_max_id=settings.initial_admin_max_id).bootstrap_admin()
        session.commit()
    finally:
        session.close()
    return database


def main() -> int:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    _load_dotenv()
    settings = load_settings()
    if not settings.max_bot_token:
        if settings.appeals_root:
            print(
                "MAX_BOT_TOKEN не задан. "
                "Когда заказчик выдаст токен, добавьте его в окружение и запустите бота снова.",
                flush=True,
            )
            return 0
        _prepare_local(settings)
        print(
            "MAX_BOT_TOKEN не задан. Таблицы готовы. "
            "Когда заказчик выдаст токен, добавьте его в окружение и запустите бота снова.",
            flush=True,
        )
        return 0
    print(f"Токен задан, режим {settings.bot_mode}.", flush=True)
    database = None if settings.appeals_root else _prepare_local(settings)
    run_bot(settings, database)
    return 0


def run_bot(settings, database) -> None:
    if settings.appeals_root:
        print("Подключена база сайта обращений.", flush=True)
        from maxbot.site_runner import run_site_bot

        run_site_bot(settings)
        return
    client = MaxClient(settings.max_bot_token, settings.max_api_base)
    if settings.bot_mode == "webhook":
        from maxbot.webhook import serve_webhook

        serve_webhook(settings, database, client)
        return
    from maxbot.webhook import poll

    poll(settings, database, client)


if __name__ == "__main__":
    raise SystemExit(main())
