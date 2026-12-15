"""Тексты outbox для MAX. В сообщение не попадают ФИО, телефон, email и описание."""

from __future__ import annotations

import json
from datetime import datetime

from maxbot.clock import format_date
from maxbot.keyboards import cb, column

STATUS_LABEL = {
    "new": "Новое",
    "in_work": "В работе",
    "rejected": "Отклонено",
    "info_requested": "Запрошена информация",
    "answer_preparing": "Ответ готовится",
    "approved": "Согласовано",
    "answered": "Ответ дан",
    "closed": "Закрыто",
    "forwarded": "Переадресовано",
}


def render_notification(row: dict, panel_url: str = "") -> tuple[str, list | None]:
    payload = row.get("payload") or {}
    if isinstance(payload, str):
        payload = {}
    number = str(payload.get("reg_number") or row.get("appeal_number") or "").strip()
    title = f"Обращение {number}".strip()
    kind = row.get("kind")
    appeal_id = row.get("appeal_id")
    status = STATUS_LABEL.get(str(payload.get("status") or ""), "")
    link = _link(panel_url, appeal_id)
    buttons = None

    if kind == "registered":
        due = _due(row.get("deadline_at") or payload.get("deadline_at"))
        text = f"{title} зарегистрировано. Статус: Новое."
        if due:
            text += f" Срок ответа: {due}."
        buttons = column([cb("Мои обращения", "menu:mine"), cb("В меню", "menu:home")])
    elif kind == "new_appeal":
        place = " / ".join(part for part in (payload.get("category"), payload.get("subcategory")) if part)
        text = f"Новое обращение {number}."
        if place:
            text += f" {place}."
        if payload.get("supplemented"):
            text += " Житель прислал дополнение."
        if link:
            text += f" Откройте панель: {link}"
    elif kind == "status_changed":
        text = f"{title}: {status or 'статус изменён'}."
        reason = str(payload.get("reason") or "").strip()
        question = str(payload.get("question") or "").strip()
        if reason and reason != "no_executor_for_subcategory":
            text += f" Причина: {reason}."
        if question:
            text += f" Вопрос: {question}."
        if payload.get("status") == "info_requested" and appeal_id:
            buttons = column([cb("Дополнить", f"sup:{appeal_id}")])
    elif kind == "assigned":
        text = f"Вам назначено {title.lower()}."
        if payload.get("supplemented"):
            text += " Есть дополнение жителя."
        if link:
            text += f" Откройте панель: {link}"
    elif kind == "answer_to_approve":
        text = f"Ответ по обращению {number} ждёт согласования."
        if link:
            text += f" Откройте панель: {link}"
    elif kind == "answer_ready":
        text = f"По обращению {number} дан ответ."
        answer = str(row.get("answer_text") or "").strip()
        if answer:
            text += "\n\n" + answer
        text = text[:4000]
    elif kind == "rate_request":
        text = f"Оцените ответ по обращению {number}."
        if appeal_id:
            buttons = column([
                cb("Доволен", f"rate:satisfied:{appeal_id}"),
                cb("Не доволен", f"rate:unsatisfied:{appeal_id}"),
            ])
    elif kind == "answer_returned":
        text = f"Ответ по обращению {number} возвращён на доработку."
        comment = str(payload.get("comment") or "").strip()
        if comment:
            text += f" Комментарий: {comment}."
        if link:
            text += f" Откройте панель: {link}"
    elif kind == "deadline_soon":
        text = f"Срок по обращению {number} скоро истекает."
        if link:
            text += f" Откройте панель: {link}"
    elif kind == "needs_assignment":
        text = f"Обращение {number} нужно назначить исполнителю." if number else "Нужно назначить исполнителя."
        if link:
            text += f" Откройте панель: {link}"
    elif kind == "escalation":
        text = f"Просрочено обращение {number}." if number else "Есть просроченное обращение."
        if link:
            text += f" Откройте панель: {link}"
    elif kind == "system_error":
        text = "В системе обращений сбой. Проверьте панель."
        if link:
            text += f" {link}"
    else:
        text = f"Обновление по обращению {number}." if number else "Есть новое уведомление в панели обращений."
    return text, buttons


def deliver_outbox(site, messenger) -> int:
    panel = ""
    try:
        panel = str((site.meta() or {}).get("publicUrl") or "")
    except Exception:
        panel = ""
    sent = 0
    for row in site.claim_notifications() or []:
        note_id = row.get("id")
        max_id = str(row.get("max_id") or "").strip()
        if not max_id.isdigit():
            site.mark_notification(note_id, "no_max_id")
            continue
        text, buttons = render_notification(row, panel)
        try:
            images = _load_photos(site, row.get("photos"))
            if images:
                messenger.send_images(int(max_id), text, images)
            else:
                messenger.send(int(max_id), text, buttons)
        except Exception:
            site.mark_notification(note_id, "send_failed")
            continue
        site.mark_notification(note_id, None)
        sent += 1
    return sent


def _load_photos(site, raw) -> list[tuple[str, bytes]]:
    photos = raw
    if isinstance(photos, str):
        try:
            photos = json.loads(photos)
        except json.JSONDecodeError:
            photos = []
    if not photos:
        return []
    if not isinstance(photos, list):
        raise LookupError("photo")
    loaded = []
    for photo in photos:
        if not isinstance(photo, dict):
            raise LookupError("photo")
        if not _max_can_show(photo):
            continue
        name = str(photo.get("name") or "")
        data = site.read_photo(name)
        if not data:
            raise LookupError("photo")
        loaded.append((_image_filename(photo), bytes(data)))
    return loaded


def _max_can_show(photo: dict) -> bool:
    name = str(photo.get("name") or "").lower()
    mime = str(photo.get("mime") or "").lower()
    if name.endswith(".webp") or mime == "image/webp":
        return False
    return True


def _image_filename(photo: dict) -> str:
    mime = str(photo.get("mime") or "")
    ext = {
        "image/png": "png",
        "image/gif": "gif",
    }.get(mime, "jpg")
    return f"photo.{ext}"


def _link(panel_url: str, appeal_id) -> str:
    base = (panel_url or "").rstrip("/")
    if not base or not appeal_id:
        return base
    return f"{base}/appeals/{appeal_id}"


def _due(value) -> str | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return format_date(value)
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return format_date(moment)
