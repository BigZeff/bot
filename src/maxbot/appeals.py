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
from maxbot.errors import NotFound, PermissionDenied, ValidationError
from maxbot.users import Users, write_audit
from maxbot.validation import normalize_address, normalize_description

NEW = "новое"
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
