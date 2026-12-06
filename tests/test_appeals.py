from datetime import datetime, timezone

import pytest

from maxbot.appeals import Appeals
from maxbot.clock import FrozenClock
from maxbot.db import AuditLog, Category, Database, Notification, seed
from maxbot.errors import NotFound, PermissionDenied, ValidationError
from maxbot.users import MODERATOR, Users


@pytest.fixture
def env():
    database = Database("sqlite://")
    database.create_schema()
    session = database.session()
    seed(session)
    clock = FrozenClock(datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc))
    users = Users(session, clock)
    appeals = Appeals(session, clock)
    citizen = users.upsert(10, 10, "Анна", "anna")
    users.give_consent(citizen)
    users.save_profile(
        citizen,
        "Иванова Анна",
        "г. Кострома, ул. Ленина, 1",
        "+79001112233",
        "anna@example.com",
    )
    moderator = users.upsert(20, 20, "Модест", "mod")
    moderator.role = MODERATOR
    yield session, users, appeals, citizen
    session.close()


def test_catalog_has_eight_categories_and_ignores_injection(env):
    session, _users, appeals, _citizen = env
    titles = [item.title for item in appeals.categories()]
    assert len(titles) == 8
    assert "Дороги и транспорт" in titles
    assert "Экология и зелёные насаждения" in titles
    assert appeals.find_category("Дороги и транспорт' OR '1'='1") is None
    assert session.query(Category).count() == 8


def test_submission_assigns_number_and_notifies(env):
    session, _users, appeals, citizen = env
    roads = appeals.find_category("Дороги и транспорт")
    sub = appeals.subcategories(roads.id)[0]
    created = appeals.create(
        citizen,
        roads.id,
        sub.id,
        "  Яма у остановки  ",
        "г. Кострома, ул. Советская, 5",
        None,
        [{"key": "f1", "filename": "photo.jpg", "content_type": "image/jpeg", "size": 1200}],
    )
    second = appeals.create(
        citizen,
        roads.id,
        sub.id,
        "Вторая яма",
        "г. Кострома, ул. Советская, 6",
        None,
        [],
    )
    assert created.number == "2026-0001"
    assert created.status == "новое"
    assert second.number == "2026-0002"
    assert created.description == "Яма у остановки"
    notice = session.query(Notification).filter_by(user_id=citizen.id, appeal_id=created.id).one()
    assert "2026-0001" in notice.text
    assert "01.07.2026" in notice.text
    assert "Срок ответа" in notice.text
    assert session.query(Notification).filter_by(appeal_id=created.id).count() == 2
    assert session.query(AuditLog).filter_by(action="appeal_created").count() == 2
    own = appeals.list_for_citizen(citizen)
    assert [item.number for item in own] == ["2026-0002", "2026-0001"]


def test_submission_rejects_bad_card(env):
    _session, users, appeals, citizen = env
    stranger = users.upsert(11, 11, "Пётр", "petr")
    users.give_consent(stranger)
    roads = appeals.find_category("Дороги и транспорт")
    sub = appeals.subcategories(roads.id)[0]
    other = appeals.subcategories(appeals.categories()[0].id)[0]
    with pytest.raises(PermissionDenied):
        appeals.create(stranger, roads.id, sub.id, "Текст", "г. Кострома, ул. Мира, 1", None, [])
    with pytest.raises(ValidationError):
        appeals.create(citizen, roads.id, sub.id, "   ", "г. Кострома, ул. Мира, 1", None, [])
    with pytest.raises(ValidationError):
        appeals.create(citizen, roads.id, sub.id, "А" * 2001, "г. Кострома, ул. Мира, 1", None, [])
    with pytest.raises(ValidationError):
        appeals.create(
            citizen,
            roads.id,
            sub.id,
            "Текст",
            "г. Кострома, ул. Мира, 1",
            None,
            [{"key": str(i), "filename": "a.jpg", "content_type": "image/jpeg", "size": 10} for i in range(6)],
        )
    with pytest.raises(ValidationError):
        appeals.create(citizen, roads.id, other.id, "Текст", "г. Кострома, ул. Мира, 1", None, [])
    created = appeals.create(
        citizen, roads.id, sub.id, "Текст", "г. Кострома, ул. Мира, 1", None, []
    )
    with pytest.raises(NotFound):
        appeals.get_for_citizen(stranger, created.id)


def test_number_uses_moscow_new_year(env):
    session, users, _appeals, _citizen = env
    clock = FrozenClock(datetime(2026, 12, 31, 22, 0, tzinfo=timezone.utc))
    local = Appeals(session, clock)
    citizen = users.upsert(12, 12, "Борис", "boris")
    users.give_consent(citizen)
    users.save_profile(citizen, "Борисов Борис", "г. Кострома, ул. Мира, 2", "+79001112244", "boris@example.com")
    roads = local.find_category("Дороги и транспорт")
    sub = local.subcategories(roads.id)[0]
    created = local.create(citizen, roads.id, sub.id, "Новогодняя яма", "г. Кострома, ул. Мира, 2", None, [])
    assert created.number == "2027-0001"


def test_inactive_category_is_hidden(env):
    session, _users, appeals, citizen = env
    roads = appeals.find_category("Дороги и транспорт")
    roads.active = False
    session.flush()
    assert roads.title not in [item.title for item in appeals.categories()]
    from maxbot.db import Subcategory

    sub = session.query(Subcategory).filter_by(category_id=roads.id).first()
    with pytest.raises(NotFound):
        appeals.create(citizen, roads.id, sub.id, "Текст", "г. Кострома, ул. Мира, 1", None, [])
