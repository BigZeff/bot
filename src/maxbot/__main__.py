"""Точка входа. Сетевой цикл подключается, когда собран клиент MAX."""

from __future__ import annotations

from maxbot.config import load_settings


def main() -> int:
    settings = load_settings()
    if not settings.max_bot_token:
        print(
            "MAX_BOT_TOKEN не задан. "
            "Когда заказчик выдаст токен, добавьте его в окружение и запустите бота снова."
        )
        return 0
    print(f"Токен задан, режим {settings.bot_mode}. Приём событий MAX включается модулем webhook.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
