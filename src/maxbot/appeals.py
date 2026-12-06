"""Приём обращения: каталог, номер и карточка."""

from __future__ import annotations

from datetime import timedelta

import json

from maxbot.clock import Clock, as_moscow, format_date
from maxbot.db import (
    Answer,
    Appeal,
    Attachment,
    Category,
    Notification,
    NumberCounter,
    Route,
    RuntimeSettings,
    Subcategory,
    User,
)
from maxbot.errors import Conflict, NotFound, PermissionDenied, ValidationError
from maxbot.users import ADMIN, EXECUTOR, MODERATOR, Users, write_audit
from maxbot.validation import normalize_address, normalize_description, require_reason

NEW = "новое"
IN_PROGRESS = "в работе"
REJECTED = "отклонено"
INFO_REQUESTED = "запрошена информация"
ANSWER_PREPARING = "ответ готовится"
APPROVED = "согласовано"
ANSWERED = "ответ дан"
CLOSED = "закрыто"
FORWARDED = "переадресовано"
LOAD_STATUSES = (IN_PROGRESS, INFO_REQUESTED, ANSWER_PREPARING, APPROVED, FORWARDED)
ESCALATION_STATUSES = (NEW, IN_PROGRESS, INFO_REQUESTED, ANSWER_PREPARING, APPROVED, FORWARDED)
MAX_FILES = 5
MAX_FILE_BYTES = 20 * 1024 * 1024


class Appeals:
    def __init__(self, session, clock: Clock | None = None) -> None:
        self.session = session
        self.clock = clock or Clock()
        self.users = Users(session, self.clock)

    def categories(self, active_only: bool = True) -> list[Category]:
        query = self.session.query(Category).order_by(Category.position, Category.id)
        if active_only:
            query = query.filter(Category.active.is_(True))
        return query.all()

    def subcategories(self, category_id: int) -> list[Subcategory]:
        return (
            self.session.query(Subcategory)
            .filter(Subcategory.category_id == category_id, Subcategory.active.is_(True))
            .order_by(Subcategory.position, Subcategory.id)
            .all()
        )

    def find_category(self, title: str) -> Category | None:
        return self.session.query(Category).filter(Category.title == title).one_or_none()

    def create(
        self,
        citizen,
        category_id: int,
        subcategory_id: int,
        description: str,
        address: str,
        event_at,
        files: list[dict],
    ) -> Appeal:
        self.users.require_consent(citizen)
        if not self.users.profile_complete(citizen):
            raise PermissionDenied("Сначала заполните ФИО, адрес, телефон и email")
        category = self.session.get(Category, category_id)
        subcategory = self.session.get(Subcategory, subcategory_id)
        if category is None or not category.active or subcategory is None or not subcategory.active:
            raise NotFound("Категория недоступна")
        if subcategory.category_id != category.id:
            raise ValidationError("Подкатегория не относится к выбранной категории")
        text = normalize_description(description)
        place = normalize_address(address)
        stored = self._checked_files(files)
        now = self.clock.now()
        settings = self.session.get(RuntimeSettings, 1)
        days = settings.response_days if settings else 30
        appeal = Appeal(
            number=self._next_number(as_moscow(now).year),
            citizen_id=citizen.id,
            category_id=category.id,
            subcategory_id=subcategory.id,
            description=text,
            address=place,
            event_at=event_at,
            status=NEW,
            due_at=now + timedelta(days=days),
            created_at=now,
        )
        self.session.add(appeal)
        self.session.flush()
        for item in stored:
            self.session.add(
                Attachment(
                    appeal_id=appeal.id,
                    storage_key=item["key"],
                    filename=item["filename"],
                    content_type=item["content_type"],
                    size=item["size"],
                    created_at=now,
                )
            )
        write_audit(
            self.session,
            self.clock,
            citizen.id,
            "appeal_created",
            "appeal",
            appeal.id,
            f"number={appeal.number};status={NEW}",
        )
        self._notify(
            citizen.id,
            appeal.id,
            (
                f"Ваше обращение принято. Регистрационный номер: {appeal.number}. "
                f"Срок ответа — до {format_date(appeal.due_at)}. "
                "Вы получите уведомление о статусе в этом чате."
            ),
        )
        self._notify_role_later(appeal)
        self.session.flush()
        return appeal

    def list_for_citizen(self, citizen) -> list[Appeal]:
        self.users.require_consent(citizen)
        return (
            self.session.query(Appeal)
            .filter(Appeal.citizen_id == citizen.id)
            .order_by(Appeal.id.desc())
            .all()
        )

    def get_for_citizen(self, citizen, appeal_id: int) -> Appeal:
        appeal = self.session.get(Appeal, appeal_id)
        if appeal is None or appeal.citizen_id != citizen.id:
            raise NotFound("Обращение не найдено")
        self.users.require_consent(citizen)
        return appeal

    def moderation_queue(self, actor, category_id: int | None = None, created_from=None, created_to=None):
        self.users.require_role(actor, MODERATOR, ADMIN)
        query = self.session.query(Appeal).filter(Appeal.status == NEW)
        if category_id is not None:
            query = query.filter(Appeal.category_id == category_id)
        if created_from is not None:
            query = query.filter(Appeal.created_at >= created_from)
        if created_to is not None:
            query = query.filter(Appeal.created_at <= created_to)
        return query.order_by(Appeal.id).all()

    def card(self, actor, appeal_id: int) -> dict:
        self.users.require_role(actor, MODERATOR, ADMIN)
        appeal = self._appeal(appeal_id)
        from maxbot.db import User

        citizen = self.session.get(User, appeal.citizen_id)
        profile = self.users.profile_of(citizen)
        category = self.session.get(Category, appeal.category_id)
        subcategory = self.session.get(Subcategory, appeal.subcategory_id)
        files = self.session.query(Attachment).filter(Attachment.appeal_id == appeal.id).all()
        write_audit(
            self.session,
            self.clock,
            actor.id,
            "pd_view",
            "appeal",
            appeal.id,
            "fields=full_name,address",
        )
        return {
            "number": appeal.number,
            "status": appeal.status,
            "full_name": profile.full_name if profile else "",
            "category": category.title,
            "subcategory": subcategory.title,
            "description": appeal.description,
            "supplement": appeal.supplement_text or "",
            "address": appeal.address,
            "event_at": appeal.event_at,
            "attachments": [item.filename for item in files],
        }

    def approve(self, actor, appeal_id: int) -> Appeal:
        self.users.require_role(actor, MODERATOR, ADMIN)
        appeal = self._require_status(appeal_id, NEW)
        executor = self.choose_executor(appeal.subcategory_id)
        if executor is None:
            appeal.executor_id = None
            self._change_status(appeal, FORWARDED, actor, "approve_unassigned")
            self._notify(
                appeal.citizen_id,
                appeal.id,
                f"Обращение {appeal.number} принято и передано администратору для назначения исполнителя.",
            )
            self._notify_admins(
                appeal,
                f"Обращение {appeal.number} некому назначить, нужно распределить вручную.",
            )
            return appeal
        appeal.executor_id = executor.id
        appeal.first_reaction_due_at = self.clock.now() + timedelta(days=self._reaction_days())
        appeal.first_reaction_notified_at = None
        self._change_status(appeal, IN_PROGRESS, actor, "approve")
        self._notify(appeal.citizen_id, appeal.id, f"Обращение {appeal.number} переведено в статус «в работе».")
        self._notify(executor.id, appeal.id, f"Вам назначено обращение {appeal.number}.")
        return appeal

    def reject(self, actor, appeal_id: int, reason: str) -> Appeal:
        self.users.require_role(actor, MODERATOR, ADMIN)
        reason = require_reason(reason)
        appeal = self._require_status(appeal_id, NEW)
        appeal.rejection_reason = reason
        self._change_status(appeal, REJECTED, actor, "reject")
        self._notify(
            appeal.citizen_id,
            appeal.id,
            f"Обращение {appeal.number} отклонено. Причина: {reason}",
        )
        return appeal

    def request_info(self, actor, appeal_id: int, comment: str) -> Appeal:
        self.users.require_role(actor, MODERATOR, ADMIN)
        comment = require_reason(comment)
        appeal = self._require_status(appeal_id, NEW)
        appeal.resume_status = appeal.status
        self._change_status(appeal, INFO_REQUESTED, actor, "request_info")
        self._notify(
            appeal.citizen_id,
            appeal.id,
            f"По обращению {appeal.number} нужно дополнение: {comment}",
        )
        return appeal

    def supplement(self, citizen, appeal_id: int, text: str, files: list[dict] | None = None) -> Appeal:
        appeal = self.get_for_citizen(citizen, appeal_id)
        if appeal.status != INFO_REQUESTED:
            raise Conflict("Дополнение принимается, только когда его запросили")
        extra = normalize_description(text)
        combined = f"{appeal.supplement_text}\n{extra}".strip() if appeal.supplement_text else extra
        if len(combined) > 2000:
            raise ValidationError("Дополнение не длиннее 2000 символов")
        existing = self.session.query(Attachment).filter(Attachment.appeal_id == appeal.id).count()
        stored = self._checked_files(files or [])
        if existing + len(stored) > MAX_FILES:
            raise ValidationError("Можно приложить не больше 5 файлов")
        appeal.supplement_text = combined
        now = self.clock.now()
        for item in stored:
            self.session.add(
                Attachment(
                    appeal_id=appeal.id,
                    storage_key=item["key"],
                    filename=item["filename"],
                    content_type=item["content_type"],
                    size=item["size"],
                    created_at=now,
                )
            )
        self._change_status(appeal, appeal.resume_status or NEW, citizen, "supplement")
        appeal.resume_status = None
        self._notify_moderators(appeal, f"Гражданин дополнил обращение {appeal.number}.")
        if appeal.executor_id:
            self._notify(appeal.executor_id, appeal.id, f"Гражданин дополнил обращение {appeal.number}.")
        return appeal

    def choose_executor(self, subcategory_id: int) -> User | None:
        routes = (
            self.session.query(Route)
            .filter(Route.subcategory_id == subcategory_id, Route.active.is_(True))
            .order_by(Route.id)
            .all()
        )
        candidates = []
        for route in routes:
            user = self.session.get(User, route.executor_id)
            if user and user.role == EXECUTOR and not user.blocked:
                candidates.append(user)
        if not candidates:
            return None

        def load(user: User) -> int:
            return (
                self.session.query(Appeal)
                .filter(Appeal.executor_id == user.id, Appeal.status.in_(LOAD_STATUSES))
                .count()
            )

        return min(candidates, key=lambda user: (load(user), user.id))

    def set_route(self, actor, subcategory_id: int, executor_id: int, active: bool = True) -> Route:
        self.users.require_role(actor, ADMIN)
        executor = self.session.get(User, executor_id)
        if executor is None or executor.role != EXECUTOR or executor.blocked:
            raise NotFound("Исполнитель не найден")
        if self.session.get(Subcategory, subcategory_id) is None:
            raise NotFound("Подкатегория не найдена")
        route = (
            self.session.query(Route)
            .filter(Route.subcategory_id == subcategory_id, Route.executor_id == executor_id)
            .one_or_none()
        )
        if route is None:
            route = Route(subcategory_id=subcategory_id, executor_id=executor_id, active=active)
            self.session.add(route)
        else:
            route.active = active
        write_audit(
            self.session,
            self.clock,
            actor.id,
            "route_changed",
            "subcategory",
            subcategory_id,
            f"executor_id={executor_id};active={active}",
        )
        self.session.flush()
        return route

    def executor_queue(self, executor) -> list[Appeal]:
        self.users.require_role(executor, EXECUTOR)
        return (
            self.session.query(Appeal)
            .filter(
                Appeal.executor_id == executor.id,
                Appeal.status.in_((IN_PROGRESS, FORWARDED)),
            )
            .order_by(Appeal.id)
            .all()
        )

    def executor_load(self, executor) -> int:
        self.users.require_role(executor, EXECUTOR)
        return (
            self.session.query(Appeal)
            .filter(Appeal.executor_id == executor.id, Appeal.status.in_(LOAD_STATUSES))
            .count()
        )

    def accept(self, executor, appeal_id: int) -> Appeal:
        appeal = self._assigned(executor, appeal_id, IN_PROGRESS, FORWARDED)
        appeal.accepted_at = self.clock.now()
        if appeal.status == FORWARDED:
            self._change_status(appeal, IN_PROGRESS, executor, "accept")
        else:
            write_audit(
                self.session,
                self.clock,
                executor.id,
                "status_changed",
                "appeal",
                appeal.id,
                "action=accept;from=в работе;to=в работе",
            )
        return appeal

    def submit_answer(self, executor, appeal_id: int, text: str) -> Answer:
        appeal = self._assigned(executor, appeal_id, IN_PROGRESS)
        body = require_reason(text)
        pending = (
            self.session.query(Answer)
            .filter(Answer.appeal_id == appeal.id, Answer.status == "pending")
            .one_or_none()
        )
        if pending is not None:
            raise Conflict("Ответ уже на согласовании")
        answer = Answer(
            appeal_id=appeal.id,
            executor_id=executor.id,
            text=body,
            status="pending",
            created_at=self.clock.now(),
        )
        self.session.add(answer)
        self._change_status(appeal, ANSWER_PREPARING, executor, "submit_answer")
        self._notify_moderators(appeal, f"Ответ по обращению {appeal.number} ждёт согласования.")
        self.session.flush()
        return answer

    def request_clarification(self, executor, appeal_id: int, comment: str) -> Appeal:
        appeal = self._assigned(executor, appeal_id, IN_PROGRESS)
        comment = require_reason(comment)
        appeal.resume_status = IN_PROGRESS
        self._change_status(appeal, INFO_REQUESTED, executor, "request_clarification")
        self._notify(
            appeal.citizen_id,
            appeal.id,
            f"По обращению {appeal.number} исполнитель просит уточнение: {comment}",
        )
        return appeal

    def decline(self, executor, appeal_id: int, reason: str) -> Appeal:
        appeal = self._assigned(executor, appeal_id, IN_PROGRESS, FORWARDED)
        reason = require_reason(reason)
        appeal.executor_id = None
        appeal.accepted_at = None
        appeal.rejection_reason = reason
        self._change_status(appeal, FORWARDED, executor, "decline")
        self._notify_admins(appeal, f"Исполнитель вернул обращение {appeal.number}: {reason}")
        return appeal

    def review_queue(self, actor) -> list[Appeal]:
        self.users.require_role(actor, MODERATOR, ADMIN)
        return (
            self.session.query(Appeal)
            .filter(Appeal.status == ANSWER_PREPARING)
            .order_by(Appeal.id)
            .all()
        )

    def review_approve(self, actor, appeal_id: int) -> Appeal:
        self.users.require_role(actor, MODERATOR, ADMIN)
        appeal = self._require_status(appeal_id, ANSWER_PREPARING)
        answer = self._pending_answer(appeal)
        answer.status = "approved"
        answer.reviewer_id = actor.id
        answer.reviewed_at = self.clock.now()
        self._change_status(appeal, APPROVED, actor, "review_approve")
        self._change_status(appeal, ANSWERED, actor, "deliver_answer")
        appeal.answered_at = self.clock.now()
        self._notify(
            appeal.citizen_id,
            appeal.id,
            f"По обращению {appeal.number} готов ответ:\n{answer.text}\nОцените результат: «Доволен» или «Не доволен».",
            [
                [{"type": "callback", "text": "Доволен", "payload": f"rate:yes:{appeal.id}"}],
                [{"type": "callback", "text": "Не доволен", "payload": f"rate:no:{appeal.id}"}],
            ],
        )
        return appeal

    def review_return(self, actor, appeal_id: int, comment: str) -> Appeal:
        self.users.require_role(actor, MODERATOR, ADMIN)
        comment = require_reason(comment)
        appeal = self._require_status(appeal_id, ANSWER_PREPARING)
        answer = self._pending_answer(appeal)
        answer.status = "returned"
        answer.reviewer_id = actor.id
        answer.reviewer_comment = comment
        answer.reviewed_at = self.clock.now()
        self._change_status(appeal, IN_PROGRESS, actor, "review_return")
        if appeal.executor_id:
            self._notify(
                appeal.executor_id,
                appeal.id,
                f"Ответ по обращению {appeal.number} возвращён на доработку: {comment}",
            )
        return appeal

    def rate(self, citizen, appeal_id: int, satisfied: bool, comment: str | None = None) -> Appeal:
        appeal = self.get_for_citizen(citizen, appeal_id)
        if appeal.status != ANSWERED:
            raise Conflict("Оценка доступна после ответа")
        if appeal.satisfaction:
            raise Conflict("Оценка уже сохранена")
        note = None
        if not satisfied:
            note = require_reason(comment)
        appeal.satisfaction = "satisfied" if satisfied else "unsatisfied"
        appeal.satisfaction_comment = note
        self._change_status(appeal, CLOSED, citizen, "rate")
        appeal.closed_at = self.clock.now()
        return appeal

    def reassign(self, actor, appeal_id: int, executor_id: int) -> Appeal:
        self.users.require_role(actor, ADMIN)
        appeal = self._appeal(appeal_id)
        if appeal.status in {REJECTED, CLOSED, ANSWERED}:
            raise Conflict("Это обращение уже завершено")
        executor = self.session.get(User, executor_id)
        if executor is None or executor.role != EXECUTOR or executor.blocked:
            raise NotFound("Исполнитель не найден")
        appeal.executor_id = executor.id
        appeal.accepted_at = None
        appeal.first_reaction_due_at = self.clock.now() + timedelta(days=self._reaction_days())
        appeal.first_reaction_notified_at = None
        self._change_status(appeal, FORWARDED, actor, "reassign")
        self._notify(executor.id, appeal.id, f"Вам переназначено обращение {appeal.number}.")
        self._notify(
            appeal.citizen_id,
            appeal.id,
            f"Обращение {appeal.number} переадресовано другому исполнителю.",
        )
        return appeal

    def _assigned(self, executor, appeal_id: int, *statuses: str) -> Appeal:
        self.users.require_role(executor, EXECUTOR)
        appeal = self._appeal(appeal_id)
        if appeal.executor_id != executor.id or appeal.status not in statuses:
            raise NotFound("Обращение не найдено в вашей очереди")
        return appeal

    def _pending_answer(self, appeal: Appeal) -> Answer:
        answer = (
            self.session.query(Answer)
            .filter(Answer.appeal_id == appeal.id, Answer.status == "pending")
            .one_or_none()
        )
        if answer is None:
            raise Conflict("Нет ответа на согласовании")
        return answer

    def _notify_admins(self, appeal: Appeal, text: str) -> None:
        admins = self.session.query(User).filter(User.role == ADMIN, User.blocked.is_(False)).all()
        for admin in admins:
            self._notify(admin.id, appeal.id, text)

    def _reaction_days(self) -> int:
        settings = self.session.get(RuntimeSettings, 1)
        return settings.first_reaction_days if settings else 3

    def set_deadlines(self, actor, response_days: int, first_reaction_days: int) -> RuntimeSettings:
        self.users.require_role(actor, ADMIN)
        if not 1 <= int(response_days) <= 365 or not 1 <= int(first_reaction_days) <= int(response_days):
            raise ValidationError("Срок ответа от 1 до 365 дней, первая реакция не больше срока ответа")
        settings = self.session.get(RuntimeSettings, 1)
        settings.response_days = int(response_days)
        settings.first_reaction_days = int(first_reaction_days)
        write_audit(
            self.session,
            self.clock,
            actor.id,
            "settings_changed",
            "settings",
            1,
            f"response_days={response_days};first_reaction_days={first_reaction_days}",
        )
        return settings

    def add_category(self, actor, title: str) -> Category:
        self.users.require_role(actor, ADMIN)
        cleaned = " ".join(title.split())
        if len(cleaned) < 3:
            raise ValidationError("Название категории слишком короткое")
        if self.find_category(cleaned) is not None:
            raise Conflict("Такая категория уже есть")
        position = self.session.query(Category).count() + 1
        category = Category(title=cleaned, active=True, position=position)
        self.session.add(category)
        self.session.flush()
        write_audit(self.session, self.clock, actor.id, "category_changed", "category", category.id, "active=true")
        return category

    def add_subcategory(self, actor, category_id: int, title: str) -> Subcategory:
        self.users.require_role(actor, ADMIN)
        if self.session.get(Category, category_id) is None:
            raise NotFound("Категория не найдена")
        cleaned = " ".join(title.split())
        if len(cleaned) < 3:
            raise ValidationError("Название подкатегории слишком короткое")
        position = (
            self.session.query(Subcategory).filter(Subcategory.category_id == category_id).count() + 1
        )
        subcategory = Subcategory(category_id=category_id, title=cleaned, active=True, position=position)
        self.session.add(subcategory)
        self.session.flush()
        write_audit(
            self.session,
            self.clock,
            actor.id,
            "category_changed",
            "subcategory",
            subcategory.id,
            f"category_id={category_id}",
        )
        return subcategory

    def set_category_active(self, actor, category_id: int, active: bool) -> Category:
        self.users.require_role(actor, ADMIN)
        category = self.session.get(Category, category_id)
        if category is None:
            raise NotFound("Категория не найдена")
        category.active = active
        write_audit(
            self.session,
            self.clock,
            actor.id,
            "category_changed",
            "category",
            category.id,
            f"active={str(active).lower()}",
        )
        return category

    def list_audit(self, actor, offset: int = 0, limit: int = 10) -> list:
        self.users.require_role(actor, ADMIN)
        from maxbot.db import AuditLog

        return (
            self.session.query(AuditLog)
            .order_by(AuditLog.id.desc())
            .offset(max(offset, 0))
            .limit(min(max(limit, 1), 10))
            .all()
        )

    def _appeal(self, appeal_id: int) -> Appeal:
        appeal = self.session.get(Appeal, appeal_id)
        if appeal is None:
            raise NotFound("Обращение не найдено")
        return appeal

    def _require_status(self, appeal_id: int, status: str) -> Appeal:
        appeal = self._appeal(appeal_id)
        if appeal.status != status:
            raise Conflict("Действие не подходит к текущему статусу обращения")
        return appeal

    def _change_status(self, appeal: Appeal, status: str, actor, action: str) -> None:
        previous = appeal.status
        appeal.status = status
        actor_id = None if actor is None else actor.id
        write_audit(
            self.session,
            self.clock,
            actor_id,
            "status_changed",
            "appeal",
            appeal.id,
            f"action={action};from={previous};to={status}",
        )

    def _checked_files(self, files: list[dict]) -> list[dict]:
        if len(files) > MAX_FILES:
            raise ValidationError("Можно приложить не больше 5 файлов")
        checked = []
        for item in files:
            size = int(item["size"])
            if size > MAX_FILE_BYTES:
                raise ValidationError("Файл больше 20 МБ")
            if size < 0:
                raise ValidationError("Некорректный файл")
            checked.append(item)
        return checked

    def _next_number(self, year: int) -> str:
        counter = self.session.get(NumberCounter, year)
        if counter is None:
            counter = NumberCounter(year=year, last_value=0)
            self.session.add(counter)
            self.session.flush()
        counter.last_value += 1
        return f"{year}-{counter.last_value:04d}"

    def _notify(self, user_id: int, appeal_id: int | None, text: str, buttons=None) -> None:
        self.session.add(
            Notification(
                user_id=user_id,
                appeal_id=appeal_id,
                text=text,
                buttons_json=json.dumps(buttons, ensure_ascii=False) if buttons else None,
                created_at=self.clock.now(),
                sent_at=None,
            )
        )

    def _notify_role_later(self, appeal: Appeal) -> None:
        from maxbot.users import MODERATOR
        from maxbot.db import User

        moderators = (
            self.session.query(User)
            .filter(User.role == MODERATOR, User.blocked.is_(False))
            .all()
        )
        for moderator in moderators:
            self._notify(
                moderator.id,
                appeal.id,
                f"Новое обращение {appeal.number} ожидает модерации.",
                [[{"type": "callback", "text": "Открыть", "payload": f"open:{appeal.id}"}]],
            )

    def _notify_moderators(self, appeal: Appeal, text: str) -> None:
        from maxbot.db import User

        moderators = (
            self.session.query(User).filter(User.role == MODERATOR, User.blocked.is_(False)).all()
        )
        for moderator in moderators:
            self._notify(moderator.id, appeal.id, text)
