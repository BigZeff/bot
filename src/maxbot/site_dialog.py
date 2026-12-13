"""Диалог жителя поверх сервисов сайта. Статусы меняет сайт."""

from __future__ import annotations

import logging

from maxbot.dialog import _phone_from, parse_update
from maxbot.errors import ValidationError
from maxbot.keyboards import cb, column, page
from maxbot.notify_text import STATUS_LABEL, deliver_outbox
from maxbot.validation import (
    normalize_address,
    normalize_description,
    normalize_email,
    normalize_fio,
    normalize_phone,
    parse_event_datetime,
)

logger = logging.getLogger("maxbot")

_ERRORS = {
    "forbidden": "Это действие сейчас недоступно.",
    "consent_required": "Сначала нужно согласие на обработку персональных данных.",
    "not_found": "Обращение не найдено.",
    "not_active": "Сейчас это обращение нельзя дополнить или оценить.",
    "already_rated": "Оценка уже сохранена.",
    "too_many_attachments": "Можно приложить не больше пяти файлов.",
    "subcategory_required": "Выберите подкатегорию из списка.",
    "validation_failed": "Проверьте введённые данные.",
}


class SiteDialog:
    def __init__(self, site, store, messenger) -> None:
        self.site = site
        self.store = store
        self.messenger = messenger
        self._pending: list[tuple] = []

    def handle(self, update: dict) -> None:
        self._pending = []
        try:
            incoming = parse_update(update)
            if incoming is not None:
                self._route(incoming)
        except Exception:
            logger.exception("site dialog failed")
            user_id = (parse_update(update) or {}).get("user_id")
            if user_id is not None:
                self._say(user_id, "Не удалось связаться с системой обращений. Попробуйте ещё раз.", None)
        self._flush(update)
        try:
            deliver_outbox(self.site, self.messenger)
        except Exception:
            logger.exception("outbox failed")

    def _route(self, incoming: dict) -> None:
        found = self.site.call(
            "userDirectory",
            "findOrCreateByMaxId",
            str(incoming["user_id"]),
            {"name": incoming.get("name"), "username": incoming.get("username")},
        )
        if not found.get("ok"):
            self._say(incoming["user_id"], _explain(found), None)
            return
        account = found["user"]
        if account.get("is_blocked"):
            self._say(incoming["user_id"], "Учётная запись заблокирована. Обращение не принимается.", None)
            return
        if account.get("role") != "citizen":
            self._staff(incoming, account)
            return
        self._citizen(incoming, account)

    def _staff(self, incoming: dict, account: dict) -> None:
        panel = _panel(self.site)
        text = "Очередь обращений открыта на сайте."
        if panel:
            text += f" Панель: {panel}"
        name = account.get("full_name") or account.get("name") or "коллега"
        self._say(incoming["user_id"], f"{name}, {text[0].lower()}{text[1:]}", None)

    def _citizen(self, incoming: dict, account: dict) -> None:
        user_id = incoming["user_id"]
        payload = incoming["payload"]
        text = incoming["text"].strip()
        step, draft = self.store.get(str(user_id))
        if not account.get("consent_at"):
            self._consent(user_id, account, payload)
            return
        if payload == "profile:edit":
            self._ask_fio(user_id)
            return
        if payload == "menu:home" or text.lower() in {"/start", "start", "начать", "/menu"}:
            self._menu(user_id, account)
            return
        if payload == "menu:mine" or text.lower() in {"/status", "статус"}:
            self._mine(user_id, account)
            return
        if payload == "menu:new":
            self._categories(user_id, draft, 0)
            return
        if payload.startswith("page:"):
            self._page(user_id, account, draft, payload)
            return
        if payload.startswith("cat:"):
            draft["category_id"] = int(payload.split(":", 1)[1])
            self.store.put(str(user_id), "subcategory", draft)
            self._subcategories(user_id, draft, 0)
            return
        if payload.startswith("sub:"):
            draft["subcategory_id"] = int(payload.split(":", 1)[1])
            draft["files"] = []
            self.store.put(str(user_id), "description", draft)
            self._say(user_id, "Опишите проблему. Не больше 2000 символов.", None)
            return
        if payload == "files:next":
            self.store.put(str(user_id), "event_place", draft)
            self._ask_address(user_id, account)
            return
        if payload == "addr:type":
            self.store.put(str(user_id), "event_place", draft)
            self._say(user_id, "Введите адрес, где это произошло.", None)
            return
        if payload == "addr:profile":
            draft["address"] = account.get("address") or ""
            self.store.put(str(user_id), "time", draft)
            self._ask_time(user_id)
            return
        if payload == "time:skip":
            draft["event_at"] = None
            self._confirm(user_id, account, draft)
            return
        if payload == "appeal:send":
            self._send(user_id, account, draft)
            return
        if payload == "phone:skip":
            self._save_profile(user_id, account, draft, phone="")
            return
        if payload == "email:skip":
            self._finish_profile(user_id, account, draft, email="")
            return
        if payload == "address:skip":
            self._after_address(user_id, account, draft, "")
            return
        if payload.startswith("sup:"):
            draft["appeal_id"] = int(payload.split(":", 1)[1])
            self.store.put(str(user_id), "supplement", draft)
            self._say(user_id, "Напишите дополнение к обращению.", None)
            return
        if payload.startswith("rate:"):
            self._rate(user_id, account, payload)
            return
        if payload == "menu:supplement":
            self._pick_supplement(user_id, account)
            return
        self._text(user_id, account, step, draft, text, incoming["attachments"])

    def _consent(self, user_id: int, account: dict, payload: str) -> None:
        if payload == "consent:yes":
            result = self.site.call("consent", "accept", account["id"])
            if not result.get("ok"):
                self._say(user_id, _explain(result), None)
                return
            account.update(result.get("user") or {})
            if account.get("full_name"):
                self._menu(user_id, account)
            else:
                self._ask_fio(user_id)
            return
        if payload == "consent:no":
            self.site.call("consent", "decline", account["id"])
            self._say(
                user_id,
                "Без согласия на обработку персональных данных бот не может принять обращение.",
                column([cb("Согласен", "consent:yes")]),
            )
            return
        name = account.get("name") or "житель"
        self._say(
            user_id,
            f"Здравствуйте, {name}. Чтобы подать обращение, нужно согласие на обработку персональных данных.",
            column([cb("Согласен", "consent:yes"), cb("Не согласен", "consent:no")]),
        )

    def _text(self, user_id, account, step, draft, text, attachments) -> None:
        if step == "fio":
            try:
                draft["full_name"] = normalize_fio(text)
            except ValidationError as exc:
                self._say(user_id, str(exc), None)
                return
            self.store.put(str(user_id), "home", draft)
            self._say(
                user_id,
                "Введите адрес. Его можно пропустить.",
                column([cb("Пропустить", "address:skip")]),
            )
            return
        if step == "home":
            try:
                cleaned = normalize_address(text)
            except ValidationError as exc:
                self._say(user_id, str(exc), column([cb("Пропустить", "address:skip")]))
                return
            self._after_address(user_id, account, draft, cleaned)
            return
        if step == "phone":
            phone = _phone_from(attachments) or text
            try:
                cleaned = normalize_phone(phone)
            except ValidationError as exc:
                self._say(user_id, str(exc), _phone_buttons())
                return
            self._save_profile(user_id, account, draft, phone=cleaned)
            return
        if step == "email":
            try:
                cleaned = normalize_email(text)
            except ValidationError as exc:
                self._say(user_id, str(exc), column([cb("Пропустить", "email:skip")]))
                return
            self._finish_profile(user_id, account, draft, email=cleaned)
            return
        if step == "description":
            try:
                draft["description"] = normalize_description(text)
            except ValidationError as exc:
                self._say(user_id, str(exc), None)
                return
            self.store.put(str(user_id), "files", draft)
            self._say(
                user_id,
                "Пришлите ссылку на файл, до пяти штук, или нажмите «Далее».",
                column([cb("Далее", "files:next")]),
            )
            return
        if step == "files":
            url = text.strip()
            if not url.lower().startswith(("http://", "https://")):
                self._say(user_id, "Нужна ссылка, которая начинается с http:// или https://.", column([cb("Далее", "files:next")]))
                return
            files = list(draft.get("files") or [])
            if len(files) >= 5:
                self._say(user_id, "Уже пять файлов. Нажмите «Далее».", column([cb("Далее", "files:next")]))
                return
            files.append(url)
            draft["files"] = files
            self.store.put(str(user_id), "files", draft)
            self._say(user_id, f"Файл {len(files)} из 5 сохранён.", column([cb("Далее", "files:next")]))
            return
        if step == "event_place":
            try:
                draft["address"] = normalize_address(text)
            except ValidationError as exc:
                self._say(user_id, str(exc), column([cb("Адрес из анкеты", "addr:profile")]))
                return
            self.store.put(str(user_id), "time", draft)
            self._ask_time(user_id)
            return
        if step == "time":
            try:
                draft["event_at"] = parse_event_datetime(text).isoformat()
            except ValidationError as exc:
                self._say(user_id, str(exc), column([cb("Пропустить", "time:skip")]))
                return
            self._confirm(user_id, account, draft)
            return
        if step == "supplement":
            result = self.site.call(
                "appeals",
                "supplement",
                _actor(account),
                {"appealId": draft.get("appeal_id"), "text": text, "attachments": []},
            )
            if not result.get("ok"):
                self._say(user_id, _explain(result), None)
                return
            self._menu(user_id, account)
            return
        self._menu(user_id, account)

    def _after_address(self, user_id, account, draft, address: str) -> None:
        draft["address"] = address
        self.store.put(str(user_id), "phone", draft)
        self._say(user_id, "Введите телефон или отправьте контакт. Телефон можно пропустить.", _phone_buttons())

    def _save_profile(self, user_id, account, draft, phone: str) -> None:
        draft["phone"] = phone
        self.store.put(str(user_id), "email", draft)
        self._say(user_id, "Введите email. Его можно пропустить.", column([cb("Пропустить", "email:skip")]))

    def _finish_profile(self, user_id, account, draft, email: str) -> None:
        result = self.site.call(
            "profile",
            "update",
            _actor(account),
            {
                "full_name": draft.get("full_name") or account.get("full_name") or "",
                "address": draft.get("address") or "",
                "phone": draft.get("phone") or "",
                "email": email,
            },
        )
        if not result.get("ok"):
            self._say(user_id, _explain(result), None)
            return
        profile = result.get("profile") or {}
        account["full_name"] = profile.get("full_name") or draft.get("full_name")
        account["address"] = profile.get("address")
        self._menu(user_id, account)

    def _ask_fio(self, user_id: int) -> None:
        self.store.put(str(user_id), "fio", {})
        self._say(user_id, "Введите ФИО полностью.", None)

    def _menu(self, user_id: int, account: dict) -> None:
        if not account.get("full_name"):
            self._ask_fio(user_id)
            return
        self.store.put(str(user_id), "menu", {})
        buttons = [cb("Подать обращение", "menu:new"), cb("Мои обращения", "menu:mine"), cb("Изменить анкету", "profile:edit")]
        waiting = [item for item in self.site.mine(account["id"]) if item.get("status") == "info_requested"]
        if waiting:
            buttons.insert(2, cb("Дополнить", "menu:supplement"))
        self._say(user_id, f"{account['full_name']}, выберите действие.", column(buttons))

    def _categories(self, user_id: int, draft: dict, page_index: int) -> None:
        catalog = self.site.catalog()
        items = [(item["name"], f"cat:{item['id']}") for item in catalog.get("categories") or []]
        draft["page"] = page_index
        self.store.put(str(user_id), "category", draft)
        if not items:
            self._say(user_id, "Справочник категорий пуст. Его заполняют на сайте.", column([cb("В меню", "menu:home")]))
            return
        self._say(user_id, "Выберите категорию.", page(items, page_index, "cat"))

    def _subcategories(self, user_id: int, draft: dict, page_index: int) -> None:
        catalog = self.site.catalog()
        category_id = draft.get("category_id")
        items = [
            (item["name"], f"sub:{item['id']}")
            for item in catalog.get("subcategories") or []
            if item.get("category_id") == category_id
        ]
        if not items:
            self._say(user_id, "В этой категории нет подкатегорий.", column([cb("В меню", "menu:home")]))
            return
        self._say(user_id, "Выберите подкатегорию.", page(items, page_index, "sub"))

    def _page(self, user_id, account, draft, payload: str) -> None:
        _prefix, kind, raw = payload.split(":")
        index = int(raw)
        if kind == "cat":
            self._categories(user_id, draft, index)
            return
        if kind == "sub":
            self._subcategories(user_id, draft, index)
            return
        self._menu(user_id, account)

    def _ask_address(self, user_id: int, account: dict) -> None:
        buttons = [cb("Ввести другой", "addr:type")]
        if account.get("address"):
            buttons.insert(0, cb("Адрес из анкеты", "addr:profile"))
        self._say(user_id, "Где произошло событие?", column(buttons))

    def _ask_time(self, user_id: int) -> None:
        self._say(
            user_id,
            "Когда это было? Формат ДД.ММ.ГГГГ или ДД.ММ.ГГГГ ЧЧ:ММ. Можно пропустить.",
            column([cb("Пропустить", "time:skip")]),
        )

    def _confirm(self, user_id: int, account: dict, draft: dict) -> None:
        self.store.put(str(user_id), "confirm", draft)
        self._say(
            user_id,
            "Проверьте обращение и отправьте его.\n" + (draft.get("description") or ""),
            column([cb("Отправить", "appeal:send"), cb("В меню", "menu:home")]),
        )

    def _send(self, user_id: int, account: dict, draft: dict) -> None:
        result = self.site.call(
            "appeals",
            "create",
            _actor(account),
            {
                "subcategory_id": draft.get("subcategory_id"),
                "description": draft.get("description") or "",
                "address": draft.get("address") or account.get("address") or "",
                "event_at": draft.get("event_at"),
                "attachments": [
                    {"url": url, "kind": "file", "file_name": "file"}
                    for url in draft.get("files") or []
                ],
            },
        )
        if not result.get("ok"):
            self._say(user_id, _explain(result), column([cb("В меню", "menu:home")]))
            return
        self.store.put(str(user_id), "menu", {})

    def _mine(self, user_id: int, account: dict) -> None:
        rows = self.site.mine(account["id"]) or []
        if not rows:
            self._say(user_id, "У вас пока нет обращений.", column([cb("Подать обращение", "menu:new")]))
            return
        lines = []
        for item in rows[:8]:
            label = STATUS_LABEL.get(item.get("status"), item.get("status"))
            lines.append(f"{item.get('reg_number')} · {label}")
        self._say(user_id, "Ваши обращения:\n" + "\n".join(lines), column([cb("В меню", "menu:home")]))

    def _pick_supplement(self, user_id: int, account: dict) -> None:
        waiting = [item for item in self.site.mine(account["id"]) if item.get("status") == "info_requested"]
        if not waiting:
            self._menu(user_id, account)
            return
        if len(waiting) == 1:
            draft = {"appeal_id": waiting[0]["id"]}
            self.store.put(str(user_id), "supplement", draft)
            self._say(user_id, f"Дополнение к {waiting[0]['reg_number']}. Напишите текст.", None)
            return
        buttons = [cb(item["reg_number"], f"sup:{item['id']}") for item in waiting[:7]]
        buttons.append(cb("В меню", "menu:home"))
        self._say(user_id, "Какое обращение дополнить?", column(buttons))

    def _rate(self, user_id: int, account: dict, payload: str) -> None:
        _prefix, value, raw_id = payload.split(":")
        result = self.site.call(
            "ratings",
            "submit",
            _actor(account),
            {"appealId": int(raw_id), "value": value},
        )
        if not result.get("ok"):
            self._say(user_id, _explain(result), None)
            return
        self._say(user_id, "Спасибо, оценка сохранена. Обращение закрыто.", column([cb("В меню", "menu:home")]))

    def _say(self, user_id: int, text: str, buttons) -> None:
        if buttons:
            count = sum(len(row) for row in buttons)
            if count > 8:
                raise RuntimeError("На экране больше 8 кнопок")
        self._pending.append((user_id, text, buttons))

    def _flush(self, update: dict) -> None:
        callback_id = ((update.get("callback") or {}).get("callback_id")) if update.get("update_type") == "message_callback" else None
        index = None
        if callback_id and self._pending and hasattr(self.messenger, "answer_callback"):
            index = 0
            _user_id, text, buttons = self._pending[0]
            try:
                self.messenger.answer_callback(callback_id, None, text, buttons)
            except Exception:
                logger.exception("callback answer failed")
                index = None
        start = 1 if index == 0 else 0
        for user_id, text, buttons in self._pending[start:]:
            self.messenger.send(user_id, text, buttons)


def _actor(account: dict) -> dict:
    return {
        "id": account["id"],
        "role": account.get("role") or "citizen",
        "is_blocked": bool(account.get("is_blocked")),
        "full_name": account.get("full_name"),
        "name": account.get("name"),
    }


def _explain(result: dict) -> str:
    fields = result.get("fieldErrors") or {}
    if fields:
        return " ".join(str(value) for value in fields.values())
    return _ERRORS.get(result.get("error"), "Не получилось выполнить действие.")


def _panel(site) -> str:
    try:
        return str((site.meta() or {}).get("publicUrl") or "").rstrip("/")
    except Exception:
        return ""


def _phone_buttons():
    return [
        [{"type": "request_contact", "text": "Отправить номер"}],
        [cb("Пропустить", "phone:skip")],
    ]
