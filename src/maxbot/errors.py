"""Ошибки предметной области. Текст безопасен для показа в чате."""


class BotError(Exception):
    """Базовая ошибка бота."""


class ConfigError(BotError):
    """Некорректные настройки окружения."""


class ValidationError(BotError):
    """Пользователь прислал данные, которые нельзя принять."""


class PermissionDenied(BotError):
    """Роли не хватает для действия, либо нет согласия на ПД."""


class NotFound(BotError):
    """Запись не найдена либо скрыта от этой роли."""


class Conflict(BotError):
    """Действие противоречит текущему статусу обращения."""


class MaxApiError(BotError):
    """MAX API ответил ошибкой. Токен в текст исключения не входит."""
