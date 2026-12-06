"""Кнопки MAX. На одном экране не больше восьми."""

from __future__ import annotations

MAX_BUTTONS = 8


def cb(text: str, payload: str) -> dict:
    return {"type": "callback", "text": text[:40], "payload": payload}


def column(buttons: list[dict]) -> list[list[dict]]:
    if len(buttons) > MAX_BUTTONS:
        raise ValueError("На экране больше 8 кнопок")
    return [[button] for button in buttons]


def page(items: list[tuple[str, str]], page_index: int, prefix: str) -> list[list[dict]]:
    size = 6
    start = page_index * size
    chunk = items[start : start + size]
    rows = [[cb(label, payload)] for label, payload in chunk]
    if start + size < len(items):
        rows.append([cb("Далее", f"page:{prefix}:{page_index + 1}")])
    if page_index > 0:
        rows.append([cb("Назад", f"page:{prefix}:{page_index - 1}")])
    else:
        rows.append([cb("В меню", "menu:home")])
    if len(rows) > MAX_BUTTONS:
        raise ValueError("На экране больше 8 кнопок")
    return rows
