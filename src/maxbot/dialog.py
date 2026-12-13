"""Сценарии чата. Статусы меняет сервис, здесь только шаги и кнопки."""

from __future__ import annotations

import json
import logging
import re

from maxbot.appeals import ANSWER_PREPARING, FORWARDED, INFO_REQUESTED, IN_PROGRESS, NEW, Appeals
from maxbot.clock import Clock, format_date
from maxbot.db import Appeal, DialogState, Subcategory, User, seed
from maxbot.errors import Conflict, NotFound, PermissionDenied, ValidationError
from maxbot.keyboards import cb, column, page
from maxbot.stats import build_csv, build_stats
from maxbot.users import ADMIN, EXECUTOR, MODERATOR
from maxbot.validation import normalize_address, normalize_description, normalize_fio, normalize_phone, parse_event_datetime

logger = logging.getLogger("maxbot")
_DOMAIN = (ValidationError, PermissionDenied, Conflict, NotFound)


class Dialog:
    def __init__(self, session, messenger, clock: Clock | None = None, storage=None, downloader=None, initial_admin_max_id: int | None = None) -> None:
        self.session = session
        self.messenger = messenger
        self.clock = clock or Clock()
        self.storage = storage
        self.downloader = downloader or (lambda _url: b"")
        self.appeals = Appeals(session, self.clock)
        self.appeals.users.initial_admin_max_id = initial_admin_max_id
        self.users = self.appeals.users
        self._pending: list[tuple] = []

    def handle(self, update: dict) -> None:
        seed(self.session)
        self._pending = []
        try:
            incoming = parse_update(update)
            if incoming is None:
                self.session.commit()
                return
            user = self.users.upsert(incoming["user_id"], incoming["chat_id"], incoming["name"], incoming["username"])
            self._route(user, incoming)
            self.session.commit()
        except _DOMAIN as exc:
            self.session.rollback()
            self._pending.clear()
            user_id = _user_id(update)
            if user_id is not None:
                self.messenger.send(user_id, str(exc), None)
            self._ack(update)
            return
        self._ack(update)
        try:
            self._deliver()
        finally:
            for user_id, text, buttons in self._pending:
                self.messenger.send(user_id, text, buttons)

    def _route(self, user, incoming: dict) -> None:
        payload = incoming["payload"]
        text = incoming["text"].strip()
        lowered = text.lower()
        if payload:
            self._on_payload(user, payload)
            return
        if incoming["kind"] == "bot_started" or lowered in {"/start", "start", "начать"}:
            self._greet(user)
            return
        if lowered in {"/status", "статус"}:
            self._my_appeals(user, 0)
            return
        if lowered in {"/menu", "меню"}:
            self._menu(user)
            return
        if lowered == "/stats":
            self._stats(user)
            return
        self._on_text(user, text, incoming["attachments"])

    def _greet(self, user) -> None:
        name = user.display_name or "житель"
        if user.consent_at is None:
            self._set(user, "consent", {})
            self._say(
                user.max_user_id,
                (
                    f"Здравствуйте, {name}! Я бот обращений в органы власти Костромской области. "
                    "Чтобы подать обращение, нужно согласие на обработку персональных данных."
                ),
                column([cb("Согласен", "consent:yes"), cb("Не согласен", "consent:no")]),
            )
            return
        if not self.users.profile_complete(user):
            self._ask_fio(user)
            return
        profile = self.users.profile_of(user)
        self._set(user, "confirm_profile", {})
        self._say(
            user.max_user_id,
            (
                f"Здравствуйте, {name}.\n"
                f"ФИО: {profile.full_name}\nАдрес: {profile.address}\n"
                f"Телефон: {profile.phone}\nEmail: {profile.email}\n"
                "Подтвердите данные или измените их."
            ),
            column([cb("Подтвердить", "menu:home"), cb("Изменить", "profile:edit")]),
        )

    def _ask_fio(self, user) -> None:
        self._set(user, "fio", {})
        self._say(user.max_user_id, "Введите ФИО полностью.", None)

    def _menu(self, user) -> None:
        if user.consent_at is None:
            self._greet(user)
            return
        if not self.users.profile_complete(user):
            self._ask_fio(user)
            return
        self._set(user, "menu", {})
        buttons = [cb("Подать обращение", "menu:new"), cb("Мои обращения", "menu:mine")]
        extra = (
            self.session.query(Appeal)
            .filter(Appeal.citizen_id == user.id, Appeal.status == INFO_REQUESTED)
            .count()
        )
        if extra:
            buttons.append(cb("Дополнить обращение", "menu:supplement"))
        if user.role == MODERATOR and not user.blocked:
            buttons.extend([cb("Модерация", "menu:moderation"), cb("Согласования", "menu:review")])
        elif user.role == EXECUTOR and not user.blocked:
            buttons.extend([cb("В работе", "menu:work"), cb("Нагрузка", "menu:load")])
        elif user.role == ADMIN and not user.blocked:
            buttons.append(cb("Администрирование", "menu:admin"))
        profile = self.users.profile_of(user)
        self._say(user.max_user_id, f"{profile.full_name}, выберите действие.", column(buttons))

    def _on_payload(self, user, payload: str) -> None:
        if payload == "consent:no":
            self._set(user, "consent", {})
            self._say(
                user.max_user_id,
                "Без согласия на обработку персональных данных бот не может принять обращение.",
                column([cb("Согласен", "consent:yes")]),
            )
            return
        if payload == "consent:yes":
            self.users.give_consent(user)
            self._ask_fio(user)
            return
        if user.consent_at is None:
            self._greet(user)
            return
        if payload == "profile:edit":
            self._ask_fio(user)
            return
        if payload == "menu:home":
            self._menu(user)
            return
        if payload == "menu:new":
            self._categories(user, 0)
            return
        if payload == "menu:mine":
            self._my_appeals(user, 0)
            return
        if payload == "menu:supplement":
            self._pick_supplement(user)
            return
        if payload == "menu:moderation":
            self._queue(user, "moderation")
            return
        if payload == "menu:review":
            self._queue(user, "review")
            return
        if payload == "menu:work":
            self._queue(user, "work")
            return
        if payload == "menu:load":
            count = self.appeals.executor_load(user)
            self._say(user.max_user_id, f"Сейчас в работе: {count}.", column([cb("В меню", "menu:home")]))
            return
        if payload == "menu:admin":
            self._admin_menu(user)
            return
        if payload.startswith("page:"):
            _prefix, name, raw = payload.split(":")
            self._page(user, name, int(raw))
            return
        if payload.startswith("cat:"):
            self._choose_category(user, int(payload.split(":")[1]))
            return
        if payload.startswith("sub:"):
            self._choose_subcategory(user, int(payload.split(":")[1]))
            return
        if payload == "files:next":
            self._ask_address(user)
            return
        if payload == "addr:profile":
            profile = self.users.profile_of(user)
            _step, draft = self._get(user)
            draft["address"] = profile.address
            self._ask_time(user, draft)
            return
        if payload == "time:skip":
            _step, draft = self._get(user)
            draft["event_at"] = None
            self._confirm(user, draft)
            return
        if payload == "appeal:cancel":
            self._menu(user)
            return
        if payload == "appeal:send":
            self._send(user)
            return
        if payload.startswith("open:"):
            self._open(user, int(payload.split(":")[1]))
            return
        if payload.startswith("mod:"):
            self._moderate(user, payload)
            return
        if payload.startswith("rev:"):
            self._review(user, payload)
            return
        if payload.startswith("ex:"):
            self._execute(user, payload)
            return
        if payload.startswith("rate:"):
            self._rate(user, payload)
            return
        if payload.startswith("supp:"):
            self._set(user, "supplement", {"appeal_id": int(payload.split(":")[1])})
            self._say(user.max_user_id, "Напишите дополнение к обращению.", None)
            return
        if payload.startswith("adm:"):
            self._admin_payload(user, payload)
            return
        if payload.startswith("role:"):
            self._apply_role(user, payload)
            return
        if payload.startswith("route:"):
            _tag, sub_id, executor_id = payload.split(":")
            self.appeals.set_route(user, int(sub_id), int(executor_id), True)
            self._say(user.max_user_id, "Исполнитель закреплён.", column([cb("В меню", "menu:home")]))
            return
        if payload.startswith("give:"):
            _tag, appeal_id, executor_id = payload.split(":")
            self.appeals.reassign(user, int(appeal_id), int(executor_id))
            self._say(user.max_user_id, "Обращение переназначено.", column([cb("В меню", "menu:home")]))
            return
        self._say(user.max_user_id, "Кнопка устарела. Откройте меню.", column([cb("В меню", "menu:home")]))

    def _on_text(self, user, text: str, attachments: list) -> None:
        step, draft = self._get(user)
        if step == "fio":
            draft["full_name"] = normalize_fio(text)
            self._set(user, "address", draft)
            self._say(user.max_user_id, "Введите адрес проживания.", None)
            return
        if step == "address":
            draft["address"] = normalize_address(text)
            self._set(user, "phone", draft)
            self._say(
                user.max_user_id,
                "Номер телефона. Можно отправить контакт или ввести +7XXXXXXXXXX.",
                [[{"type": "request_contact", "text": "Отправить телефон"}]],
            )
            return
        if step == "phone":
            phone = _phone_from(attachments) or text
            draft["phone"] = normalize_phone(phone)
            self._set(user, "email", draft)
            self._say(user.max_user_id, "Введите email.", None)
            return
        if step == "email":
            self.users.save_profile(user, draft["full_name"], draft["address"], draft["phone"], text)
            self._menu(user)
            return
        if step == "description":
            draft["description"] = normalize_description(text)
            draft.setdefault("files", [])
            self._set(user, "files", draft)
            self._say(
                user.max_user_id,
                "Пришлите фото или видео, до 5 файлов, или нажмите «Далее».",
                column([cb("Далее", "files:next")]),
            )
            return
        if step == "files":
            self._take_files(user, draft, attachments)
            return
        if step == "event_address":
            draft["address"] = text
            self._ask_time(user, draft)
            return
        if step == "event_time":
            draft["event_at"] = parse_event_datetime(text).isoformat()
            self._confirm(user, draft)
            return
        if step == "supplement":
            self.appeals.supplement(user, draft["appeal_id"], text)
            self._say(user.max_user_id, "Дополнение принято.", column([cb("В меню", "menu:home")]))
            return
        if step == "reject_reason":
            self.appeals.reject(user, draft["appeal_id"], text)
            self._say(user.max_user_id, "Обращение отклонено.", column([cb("В меню", "menu:home")]))
            return
        if step == "info_comment":
            self.appeals.request_info(user, draft["appeal_id"], text)
            self._say(user.max_user_id, "Запрос дополнения отправлен.", column([cb("В меню", "menu:home")]))
            return
        if step == "answer_text":
            self.appeals.submit_answer(user, draft["appeal_id"], text)
            self._say(user.max_user_id, "Ответ отправлен модератору на согласование.", column([cb("В меню", "menu:home")]))
            return
        if step == "return_comment":
            self.appeals.review_return(user, draft["appeal_id"], text)
            self._say(user.max_user_id, "Ответ возвращён исполнителю.", column([cb("В меню", "menu:home")]))
            return
        if step == "decline_reason":
            self.appeals.decline(user, draft["appeal_id"], text)
            self._say(user.max_user_id, "Обращение возвращено администратору.", column([cb("В меню", "menu:home")]))
            return
        if step == "clarify":
            self.appeals.request_clarification(user, draft["appeal_id"], text)
            self._say(user.max_user_id, "Уточнение запрошено.", column([cb("В меню", "menu:home")]))
            return
        if step == "rating_comment":
            self.appeals.rate(user, draft["appeal_id"], False, text)
            self._say(user.max_user_id, "Спасибо, обращение закрыто.", column([cb("В меню", "menu:home")]))
            return
        if step == "admin_user":
            draft["target"] = text
            self._set(user, "admin_user", draft)
            self._say(user.max_user_id, "Выберите действие с пользователем.", self._role_buttons())
            return
        if step == "admin_deadline":
            parts = text.split()
            if len(parts) != 2:
                raise ValidationError("Введите два числа: срок ответа и срок первой реакции")
            self.appeals.set_deadlines(user, int(parts[0]), int(parts[1]))
            self._say(user.max_user_id, "Сроки сохранены и применятся к новым обращениям.", column([cb("В меню", "menu:home")]))
            return
        if step == "admin_category":
            self.appeals.add_category(user, text)
            self._say(user.max_user_id, "Категория добавлена.", column([cb("В меню", "menu:home")]))
            return
        self._menu(user)

    def _categories(self, user, page_index: int) -> None:
        items = [(item.title, f"cat:{item.id}") for item in self.appeals.categories()]
        self._set(user, "category", {"page": page_index})
        self._say(user.max_user_id, "Выберите категорию обращения.", page(items, page_index, "cat"))

    def _choose_category(self, user, category_id: int) -> None:
        items = [(item.title, f"sub:{item.id}") for item in self.appeals.subcategories(category_id)]
        self._set(user, "subcategory", {"category_id": category_id})
        self._say(user.max_user_id, "Выберите подкатегорию.", page(items, 0, f"sub-{category_id}"))

    def _choose_subcategory(self, user, subcategory_id: int) -> None:
        _step, draft = self._get(user)
        draft["subcategory_id"] = subcategory_id
        self._set(user, "description", draft)
        self._say(user.max_user_id, "Опишите проблему, до 2000 символов.", None)

    def _take_files(self, user, draft: dict, attachments: list) -> None:
        files = list(draft.get("files") or [])
        for item in attachments:
            if item.get("type") not in {"image", "video", "file"}:
                continue
            data = _bytes_of(item, self.downloader)
            if not data:
                raise ValidationError("Не удалось прочитать файл")
            if len(data) > 20 * 1024 * 1024:
                raise ValidationError("Файл больше 20 МБ")
            if len(files) >= 5:
                raise ValidationError("Можно приложить не больше 5 файлов")
            filename = item.get("filename") or (item.get("payload") or {}).get("filename") or "file"
            if self.storage is None:
                raise ValidationError("Хранилище файлов не настроено")
            key = self.storage.save(data, filename, item.get("content_type") or "application/octet-stream")
            files.append({"key": key, "filename": filename, "content_type": item.get("content_type") or "application/octet-stream", "size": len(data)})
        if not files and attachments:
            raise ValidationError("Пришлите фото, видео или нажмите «Далее»")
        draft["files"] = files
        self._set(user, "files", draft)
        self._say(
            user.max_user_id,
            f"Файлов: {len(files)} из 5. Можно прислать ещё или нажать «Далее».",
            column([cb("Далее", "files:next")]),
        )

    def _ask_address(self, user) -> None:
        _step, draft = self._get(user)
        self._set(user, "event_address", draft)
        self._say(
            user.max_user_id,
            "Адрес, где произошло событие.",
            column([cb("Адрес из профиля", "addr:profile"), cb("В меню", "menu:home")]),
        )

    def _ask_time(self, user, draft: dict) -> None:
        self._set(user, "event_time", draft)
        self._say(
            user.max_user_id,
            "Дата и время события в формате ДД.ММ.ГГГГ ЧЧ:ММ. Можно пропустить.",
            column([cb("Пропустить", "time:skip")]),
        )

    def _confirm(self, user, draft: dict) -> None:
        self._set(user, "confirm", draft)
        when = "не указано"
        if draft.get("event_at"):
            from datetime import datetime

            when = format_date(datetime.fromisoformat(draft["event_at"]))
        self._say(
            user.max_user_id,
            (
                f"Проверьте обращение.\n{draft.get('description', '')}\n"
                f"Адрес: {draft.get('address', '')}\nДата: {when}\n"
                f"Файлов: {len(draft.get('files') or [])}"
            ),
            column([cb("Отправить", "appeal:send"), cb("Начать заново", "appeal:cancel")]),
        )

    def _send(self, user) -> None:
        _step, draft = self._get(user)
        event_at = None
        if draft.get("event_at"):
            from datetime import datetime

            event_at = datetime.fromisoformat(draft["event_at"])
        category_id = self.session.get(Subcategory, draft["subcategory_id"]).category_id
        self.appeals.create(
            user,
            category_id,
            draft["subcategory_id"],
            draft["description"],
            draft["address"],
            event_at,
            draft.get("files") or [],
        )
        self._menu(user)

    def _my_appeals(self, user, page_index: int) -> None:
        if user.consent_at is None:
            self._greet(user)
            return
        items = [(f"{item.number} · {item.status}", f"open:{item.id}") for item in self.appeals.list_for_citizen(user)]
        if not items:
            self._say(user.max_user_id, "У вас пока нет обращений.", column([cb("В меню", "menu:home")]))
            return
        self._say(user.max_user_id, "Ваши обращения.", page(items, page_index, "mine"))

    def _queue(self, user, kind: str) -> None:
        if kind == "moderation":
            appeals = self.appeals.moderation_queue(user)
            title = "Новые обращения."
        elif kind == "review":
            appeals = self.appeals.review_queue(user)
            title = "Ответы на согласование."
        else:
            appeals = self.appeals.executor_queue(user)
            title = "Ваши обращения в работе."
        if not appeals:
            self._say(user.max_user_id, "Очередь пуста.", column([cb("В меню", "menu:home")]))
            return
        rows = [[cb(item.number, f"open:{item.id}")] for item in appeals[:6]]
        rows.append([cb("В меню", "menu:home")])
        self._say(user.max_user_id, title, rows)

    def _open(self, user, appeal_id: int) -> None:
        if user.role == EXECUTOR and not user.blocked:
            appeal = self.appeals._assigned(user, appeal_id, IN_PROGRESS, FORWARDED, ANSWER_PREPARING, INFO_REQUESTED)
            self._say(user.max_user_id, f"{appeal.number}, статус: {appeal.status}\n{appeal.description}", self._executor_buttons(appeal))
            return
        if user.role in {MODERATOR, ADMIN} and not user.blocked:
            card = self.appeals.card(user, appeal_id)
            appeal = self.appeals._appeal(appeal_id)
            lines = [
                card["number"],
                card["full_name"],
                f"{card['category']} / {card['subcategory']}",
                card["description"],
                card["address"],
                f"Статус: {card['status']}",
                "Файлы: " + (", ".join(card["attachments"]) or "нет"),
            ]
            self._say(user.max_user_id, "\n".join(lines), self._staff_buttons(user, appeal))
            return
        appeal = self.appeals.get_for_citizen(user, appeal_id)
        when = format_date(appeal.event_at) if appeal.event_at else "не указана"
        self._say(
            user.max_user_id,
            f"{appeal.number}\nСтатус: {appeal.status}\n{appeal.description}\nАдрес: {appeal.address}\nДата: {when}",
            column([cb("В меню", "menu:home")]),
        )

    def _moderate(self, user, payload: str) -> None:
        action, raw = payload.split(":")[1:]
        appeal_id = int(raw)
        if action == "approve":
            self.appeals.approve(user, appeal_id)
            self._say(user.max_user_id, "Обращение одобрено.", column([cb("В меню", "menu:home")]))
            return
        if action == "reject":
            self._set(user, "reject_reason", {"appeal_id": appeal_id})
            self._say(user.max_user_id, "Напишите причину отклонения.", None)
            return
        if action == "info":
            self._set(user, "info_comment", {"appeal_id": appeal_id})
            self._say(user.max_user_id, "Напишите, чего не хватает.", None)

    def _review(self, user, payload: str) -> None:
        action, raw = payload.split(":")[1:]
        appeal_id = int(raw)
        if action == "approve":
            self.appeals.review_approve(user, appeal_id)
            self._say(user.max_user_id, "Ответ согласован и отправлен гражданину.", column([cb("В меню", "menu:home")]))
            return
        self._set(user, "return_comment", {"appeal_id": appeal_id})
        self._say(user.max_user_id, "Комментарий для доработки ответа.", None)

    def _execute(self, user, payload: str) -> None:
        action, raw = payload.split(":")[1:]
        appeal_id = int(raw)
        if action == "accept":
            self.appeals.accept(user, appeal_id)
            self._say(user.max_user_id, "Обращение принято в работу.", column([cb("В меню", "menu:home")]))
            return
        step = {"answer": "answer_text", "info": "clarify", "decline": "decline_reason"}[action]
        self._set(user, step, {"appeal_id": appeal_id})
        prompts = {
            "answer_text": "Напишите ответ гражданину. Он уйдёт модератору, не гражданину.",
            "clarify": "Что нужно уточнить у гражданина?",
            "decline_reason": "Почему обращение не в вашей компетенции?",
        }
        self._say(user.max_user_id, prompts[step], None)

    def _rate(self, user, payload: str) -> None:
        _tag, answer, raw = payload.split(":")
        appeal_id = int(raw)
        if answer == "yes":
            self.appeals.rate(user, appeal_id, True)
            self._say(user.max_user_id, "Спасибо, обращение закрыто.", column([cb("В меню", "menu:home")]))
            return
        self._set(user, "rating_comment", {"appeal_id": appeal_id})
        self._say(user.max_user_id, "Напишите, что не устроило.", None)

    def _admin_menu(self, user) -> None:
        self.users.require_role(user, ADMIN)
        self._say(
            user.max_user_id,
            "Администрирование.",
            column(
                [
                    cb("Роли", "adm:roles"),
                    cb("Маршрутизация", "adm:routes"),
                    cb("Категория", "adm:addcat"),
                    cb("Сроки", "adm:deadlines"),
                    cb("Статистика", "adm:stats"),
                    cb("Журнал", "adm:journal"),
                    cb("Нераспределённые", "adm:inbox"),
                    cb("В меню", "menu:home"),
                ]
            ),
        )

    def _admin_payload(self, user, payload: str) -> None:
        action = payload.split(":")[1]
        if action == "roles":
            lines = [f"{item.max_user_id} @{item.username or '—'} {item.role}" for item in self.users.list_users(user)]
            self._set(user, "admin_user", {})
            self._say(
                user.max_user_id,
                ("Пользователи:\n" + "\n".join(lines) + "\nВведите MAX ID или ник.").strip(),
                None,
            )
            return
        if action == "routes":
            items = []
            for category in self.appeals.categories(active_only=False):
                for sub in self.appeals.subcategories(category.id):
                    items.append((sub.title, f"adm:sub:{sub.id}"))
            self._say(user.max_user_id, "Подкатегория для закрепления.", page(items, 0, "routes"))
            return
        if action == "deadlines":
            self._set(user, "admin_deadline", {})
            self._say(user.max_user_id, "Введите два числа через пробел: срок ответа и первая реакция, например 30 3.", None)
            return
        if action == "stats":
            self._stats(user)
            return
        if action == "csv":
            self._csv(user)
            return
        if action == "journal":
            lines = [f"{format_date(item.created_at)} {item.action} {item.details}" for item in self.appeals.list_audit(user)]
            self._say(user.max_user_id, "\n".join(lines[:10]) or "Журнал пуст.", column([cb("В меню", "menu:home")]))
            return
        if action == "inbox":
            from maxbot.db import Appeal

            rows = (
                self.session.query(Appeal)
                .filter(Appeal.status == FORWARDED, Appeal.executor_id.is_(None))
                .order_by(Appeal.id)
                .limit(6)
                .all()
            )
            if not rows:
                self._say(user.max_user_id, "Нераспределённых нет.", column([cb("В меню", "menu:home")]))
                return
            self._say(
                user.max_user_id,
                "Выберите обращение.",
                [[cb(item.number, f"open:{item.id}")] for item in rows] + [[cb("В меню", "menu:home")]],
            )
            return
        if action == "addcat":
            self._set(user, "admin_category", {})
            self._say(user.max_user_id, "Название новой категории.", None)
            return
        if action == "sub":
            sub_id = int(payload.split(":")[2])
            executors = self.session.query(User).filter(User.role == EXECUTOR, User.blocked.is_(False)).order_by(User.id).limit(6).all()
            buttons = [cb(item.username or str(item.max_user_id), f"route:{sub_id}:{item.id}") for item in executors]
            buttons.append(cb("В меню", "menu:home"))
            self._say(user.max_user_id, "Кого закрепить?", column(buttons))

    def _apply_role(self, user, payload: str) -> None:
        _step, draft = self._get(user)
        target = str(draft.get("target") or "")
        action = payload.split(":")[1]
        max_id = int(target) if target.isdigit() else None
        username = None if max_id is not None else target
        if action == "block":
            self.users.set_blocked(user, True, max_id, username)
            text = "Пользователь заблокирован для ролевых действий."
        elif action == "unblock":
            self.users.set_blocked(user, False, max_id, username)
            text = "Блокировка снята."
        else:
            role = {"moderator": MODERATOR, "executor": EXECUTOR, "admin": ADMIN, "citizen": "citizen"}[action]
            self.users.set_role(user, role, max_id, username)
            text = "Роль сохранена."
        self._say(user.max_user_id, text, column([cb("В меню", "menu:home")]))

    def _stats(self, user) -> None:
        stats = build_stats(self.session, user, self.clock)
        average = "нет" if stats["average_days"] is None else f"{stats['average_days']:.1f}"
        share = "нет" if stats["satisfaction"] is None else f"{stats['satisfaction'] * 100:.0f}%"
        text = (
            f"Всего: {stats['total']}. В работе: {stats['in_progress']}. "
            f"Просрочено: {stats['overdue']}. Закрыто: {stats['closed']}.\n"
            f"Средний срок ответа, дней: {average}. Доля довольных: {share}."
        )
        self._say(
            user.max_user_id,
            text,
            column([cb("CSV", "adm:csv"), cb("В меню", "menu:home")]),
        )

    def _csv(self, user) -> None:
        table = build_csv(self.session, user, self.clock)
        sent = False
        if hasattr(self.messenger, "send_file"):
            sent = self.messenger.send_file(user.max_user_id, "appeals.csv", table.encode("utf-8"), "Выгрузка обращений")
        if not sent:
            self._say(user.max_user_id, "Файл в чат не отправился. Сводка уже в предыдущем сообщении.", column([cb("В меню", "menu:home")]))
            return
        self._say(user.max_user_id, "Файл выгрузки отправлен.", column([cb("В меню", "menu:home")]))

    def _page(self, user, name: str, page_index: int) -> None:
        if name == "cat":
            self._categories(user, page_index)
            return
        if name == "mine":
            self._my_appeals(user, page_index)
            return
        if name == "routes":
            items = []
            for category in self.appeals.categories(active_only=False):
                for sub in self.appeals.subcategories(category.id):
                    items.append((sub.title, f"adm:sub:{sub.id}"))
            self._say(user.max_user_id, "Подкатегория для закрепления.", page(items, page_index, "routes"))
            return
        if name.startswith("sub-"):
            category_id = int(name.split("-")[1])
            items = [(item.title, f"sub:{item.id}") for item in self.appeals.subcategories(category_id)]
            self._say(user.max_user_id, "Выберите подкатегорию.", page(items, page_index, name))

    def _pick_supplement(self, user) -> None:
        from maxbot.db import Appeal

        rows = (
            self.session.query(Appeal)
            .filter(Appeal.citizen_id == user.id, Appeal.status == INFO_REQUESTED)
            .order_by(Appeal.id)
            .all()
        )
        items = [(item.number, f"supp:{item.id}") for item in rows]
        self._say(user.max_user_id, "Какое обращение дополнить?", page(items, 0, "supp"))

    def _staff_buttons(self, user, appeal) -> list:
        buttons = []
        if appeal.status == NEW and user.role in {MODERATOR, ADMIN}:
            buttons.extend(
                [
                    cb("Одобрить", f"mod:approve:{appeal.id}"),
                    cb("Отклонить", f"mod:reject:{appeal.id}"),
                    cb("Запросить дополнение", f"mod:info:{appeal.id}"),
                ]
            )
        if appeal.status == ANSWER_PREPARING and user.role in {MODERATOR, ADMIN}:
            buttons.extend(
                [
                    cb("Согласовать", f"rev:approve:{appeal.id}"),
                    cb("Вернуть", f"rev:return:{appeal.id}"),
                ]
            )
        if user.role == ADMIN and appeal.executor_id is None and appeal.status == FORWARDED:
            executors = (
                self.session.query(User).filter(User.role == EXECUTOR, User.blocked.is_(False)).order_by(User.id).limit(4).all()
            )
            buttons.extend(cb(item.username or str(item.max_user_id), f"give:{appeal.id}:{item.id}") for item in executors)
        buttons.append(cb("В меню", "menu:home"))
        return column(buttons)

    def _executor_buttons(self, appeal) -> list:
        buttons = []
        if appeal.status in {IN_PROGRESS, FORWARDED}:
            buttons.append(cb("Принять в работу", f"ex:accept:{appeal.id}"))
        if appeal.status == IN_PROGRESS:
            buttons.extend(
                [
                    cb("Подготовить ответ", f"ex:answer:{appeal.id}"),
                    cb("Запросить уточнение", f"ex:info:{appeal.id}"),
                    cb("Не моя тема", f"ex:decline:{appeal.id}"),
                ]
            )
        buttons.append(cb("В меню", "menu:home"))
        return column(buttons)

    def _role_buttons(self) -> list:
        return column(
            [
                cb("Модератор", "role:moderator"),
                cb("Исполнитель", "role:executor"),
                cb("Администратор", "role:admin"),
                cb("Снять роль", "role:citizen"),
                cb("Заблокировать", "role:block"),
                cb("Разблокировать", "role:unblock"),
            ]
        )

    def _say(self, user_id: int, text: str, buttons) -> None:
        if buttons:
            count = sum(len(row) for row in buttons)
            if count > 8:
                raise RuntimeError("На экране больше 8 кнопок")
        self._pending.append((user_id, text, buttons))

    def _set(self, user, step: str, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False)
        state = self.session.get(DialogState, user.id)
        if state is None:
            self.session.add(DialogState(user_id=user.id, step=step, payload_json=raw, updated_at=self.clock.now()))
        else:
            state.step = step
            state.payload_json = raw
            state.updated_at = self.clock.now()
        self.session.flush()

    def _get(self, user) -> tuple[str, dict]:
        state = self.session.get(DialogState, user.id)
        if state is None:
            return "consent", {}
        return state.step, json.loads(state.payload_json or "{}")

    def _deliver(self) -> None:
        from maxbot.db import Notification

        pending = self.session.query(Notification).filter(Notification.sent_at.is_(None)).order_by(Notification.id).all()
        for item in pending:
            recipient = self.session.get(User, item.user_id)
            buttons = json.loads(item.buttons_json) if item.buttons_json else None
            self.messenger.send(recipient.max_user_id, item.text, buttons)
            item.sent_at = self.clock.now()
        self.session.commit()

    def _ack(self, update: dict) -> None:
        if update.get("update_type") != "message_callback":
            return
        callback = update.get("callback") or {}
        callback_id = callback.get("callback_id")
        if not callback_id or not hasattr(self.messenger, "answer_callback"):
            return
        text = None
        buttons = None
        index = None
        user_id = _user_id(update)
        for position, item in enumerate(self._pending):
            if item[0] == user_id:
                text = item[1]
                buttons = item[2]
                index = position
                break
        try:
            self.messenger.answer_callback(callback_id, None, text, buttons)
        except Exception:
            logger.exception("callback answer failed")
            return
        if index is not None:
            self._pending.pop(index)


def parse_update(update: dict) -> dict | None:
    kind = update.get("update_type")
    if kind == "bot_started":
        user = update.get("user") or {}
        if user.get("user_id") is None:
            return None
        return _incoming(kind, user, update.get("chat_id"), "", "", [])
    if kind == "message_callback":
        callback = update.get("callback") or {}
        user = callback.get("user") or {}
        if user.get("user_id") is None:
            return None
        return _incoming(kind, user, user.get("user_id"), "", callback.get("payload") or "", [])
    if kind == "message_created":
        message = update.get("message") or {}
        user = message.get("sender") or {}
        if user.get("user_id") is None:
            return None
        body = message.get("body") or {}
        chat_id = (message.get("recipient") or {}).get("chat_id")
        return _incoming(kind, user, chat_id, body.get("text") or "", "", body.get("attachments") or [])
    return None


def _incoming(kind, user, chat_id, text, payload, attachments) -> dict:
    return {
        "kind": kind,
        "user_id": user.get("user_id"),
        "chat_id": chat_id,
        "name": user.get("name"),
        "username": user.get("username"),
        "text": text or "",
        "payload": payload or "",
        "attachments": attachments or [],
    }


def _user_id(update: dict) -> int | None:
    incoming = parse_update(update)
    if incoming is None:
        return None
    return incoming["user_id"]


def _phone_from(attachments: list) -> str | None:
    for item in attachments:
        if item.get("type") != "contact":
            continue
        payload = item.get("payload") or {}
        for key in ("phone", "vcf_phone", "phone_number"):
            if payload.get(key):
                return str(payload[key])
        match = re.search(r"TEL[^:]*:([+\d][\d \-()]*)", payload.get("vcf_info") or "")
        if match:
            return match.group(1)
    return None


def _bytes_of(item: dict, downloader) -> bytes:
    if isinstance(item.get("data"), bytes):
        return item["data"]
    url = (item.get("payload") or {}).get("url")
    if url:
        return downloader(url)
    return b""
