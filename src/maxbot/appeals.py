"""Приём обращения: каталог, номер и карточка."""

from __future__ import annotations

from datetime import timedelta

from maxbot.clock import Clock, as_moscow, format_date
from maxbot.db import (
    Appeal,
    Attachment,
    Category,
    Notification,
    NumberCounter,
    RuntimeSettings,
    Subcategory,
)
from maxbot.errors import Conflict, NotFound, PermissionDenied, ValidationError
from maxbot.users import ADMIN, MODERATOR, Users, write_audit
from maxbot.validation import normalize_address, normalize_description

NEW = "новое"
IN_PROGRESS = "в работе"
REJECTED = "отклонено"
INFO_REQUESTED = "запрошена информация"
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
        self._change_status(appeal, IN_PROGRESS, actor, "approve")
        self._notify(appeal.citizen_id, appeal.id, f"Обращение {appeal.number} переведено в статус «в работе».")
        return appeal

    def reject(self, actor, appeal_id: int, reason: str) -> Appeal:
        self.users.require_role(actor, MODERATOR, ADMIN)
        if reason is None or reason == "":
            raise ValidationError("Укажите причину отклонения")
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
        if comment is None or comment == "":
            raise ValidationError("Напишите, чего не хватает в обращении")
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
        return appeal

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
        write_audit(
            self.session,
            self.clock,
            actor.id,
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

    def _notify(self, user_id: int, appeal_id: int | None, text: str) -> None:
        self.session.add(
            Notification(
                user_id=user_id,
                appeal_id=appeal_id,
                text=text,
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
            )

    def _notify_moderators(self, appeal: Appeal, text: str) -> None:
        from maxbot.db import User

        moderators = (
            self.session.query(User).filter(User.role == MODERATOR, User.blocked.is_(False)).all()
        )
        for moderator in moderators:
            self._notify(moderator.id, appeal.id, text)
