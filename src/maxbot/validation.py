"""Проверка полей, которые человек вводит в чате."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from maxbot.clock import MOSCOW
from maxbot.errors import ValidationError

_FIO = re.compile(r"^[А-Яа-яЁёA-Za-z]+(?:[ -][А-Яа-яЁёA-Za-z]+)+$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalize_fio(value: str) -> str:
    cleaned = " ".join(value.split())
    if not _FIO.fullmatch(cleaned) or len(cleaned) < 5:
        raise ValidationError("Введите ФИО: фамилию и имя, только буквы, пробел и дефис")
    return cleaned


def normalize_address(value: str) -> str:
    cleaned = " ".join(value.split())
    if len(cleaned) < 5:
        raise ValidationError("Адрес слишком короткий")
    if len(cleaned) > 500:
        raise ValidationError("Адрес не длиннее 500 символов")
    return cleaned


def normalize_phone(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    if len(digits) == 11 and digits[0] in "78":
        return "+7" + digits[1:]
    if len(digits) == 10:
        return "+7" + digits
    raise ValidationError("Введите телефон в формате +7XXXXXXXXXX")


def normalize_email(value: str) -> str:
    cleaned = value.strip().lower()
    if not _EMAIL.fullmatch(cleaned) or len(cleaned) > 254:
        raise ValidationError("Введите email в формате name@example.com")
    return cleaned


def normalize_description(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValidationError("Описание не может быть пустым")
    if len(cleaned) > 2000:
        raise ValidationError("Описание не длиннее 2000 символов")
    return cleaned


def require_reason(value: str | None) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        raise ValidationError("Укажите причину, пустое сообщение не принимается")
    if len(cleaned) > 2000:
        raise ValidationError("Текст не длиннее 2000 символов")
    return cleaned


def parse_event_datetime(value: str) -> datetime:
    raw = " ".join(value.split())
    for fmt in ("%d.%m.%Y %H:%M", "%d.%m.%Y"):
        try:
            local = datetime.strptime(raw, fmt).replace(tzinfo=MOSCOW)
        except ValueError:
            continue
        return local.astimezone(timezone.utc)
    raise ValidationError("Дата в формате ДД.ММ.ГГГГ или ДД.ММ.ГГГГ ЧЧ:ММ")
