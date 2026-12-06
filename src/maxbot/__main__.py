"""Точка входа. Без токена бот только готовит базу и объясняет, чего не хватает."""

from __future__ import annotations

import logging
import os

from maxbot.config import load_settings
from maxbot.db import Database, seed
from maxbot.max_api import MaxClient
from maxbot.users import Users


def main() -> int:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    settings = load_settings()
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
    if not settings.max_bot_token:
        print(
            "MAX_BOT_TOKEN не задан. Таблицы готовы. "
            "Когда заказчик выдаст токен, добавьте его в окружение и запустите бота снова."
        )
        return 0
    print(f"Токен задан, режим {settings.bot_mode}.")
    run_bot(settings, database)
    return 0


def run_bot(settings, database) -> None:
    client = MaxClient(settings.max_bot_token, settings.max_api_base)
    if settings.bot_mode == "webhook":
        from maxbot.webhook import serve_webhook

        serve_webhook(settings, database, client)
        return
    from maxbot.webhook import poll

    poll(settings, database, client)


if __name__ == "__main__":
    raise SystemExit(main())
