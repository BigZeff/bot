from datetime import datetime, timedelta, timezone

import pytest

from maxbot.appeals import INFO_REQUESTED, IN_PROGRESS, NEW, REJECTED, Appeals
from maxbot.clock import FrozenClock
from maxbot.db import AuditLog, Database, Notification, Route, seed
from maxbot.errors import Conflict, PermissionDenied, ValidationError
from maxbot.users import EXECUTOR, MODERATOR, Users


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
    users.save_profile(citizen, "Иванова Анна", "г. Кострома, ул. Ленина, 1", "+79001112233", "anna@example.com")
    moderator = users.upsert(20, 20, "Модест", "mod")
    moderator.role = MODERATOR
    roads = appeals.find_category("Дороги и транспорт")
    housing = appeals.find_category("ЖКХ и коммунальные сети")
    yield session, appeals, citizen, moderator, roads, housing
    session.close()


def _submit(appeals, citizen, category, text="Яма у остановки"):
    sub = appeals.subcategories(category.id)[0]
    return appeals.create(citizen, category.id, sub.id, text, "г. Кострома, ул. Советская, 5", None, [])


def test_queue_filter_card_and_approve(env):
    session, appeals, citizen, moderator, roads, housing = env
    first = _submit(appeals, citizen, roads)
    second = _submit(appeals, citizen, housing, "Нет воды")
    second.created_at = first.created_at + timedelta(days=2)
    session.flush()
    assert [item.id for item in appeals.moderation_queue(moderator)] == [first.id, second.id]
    only_roads = appeals.moderation_queue(moderator, category_id=roads.id)
    assert [item.id for item in only_roads] == [first.id]
    later = appeals.moderation_queue(moderator, created_from=second.created_at)
    assert [item.id for item in later] == [second.id]
    shown = appeals.card(moderator, first.id)
    assert shown["full_name"] == "Иванова Анна"
    assert shown["category"] == "Дороги и транспорт"
    assert shown["description"] == "Яма у остановки"
    audit = session.query(AuditLog).filter_by(action="pd_view").one()
    assert "Иванова" not in audit.details
    executor = appeals.users.upsert(30, 30, "Илья", "ilya")
    executor.role = EXECUTOR
    session.add(Route(subcategory_id=first.subcategory_id, executor_id=executor.id, active=True))
    session.flush()
    appeals.approve(moderator, first.id)
    assert first.status == IN_PROGRESS
    assert first.executor_id == executor.id
    assert session.query(Notification).filter_by(user_id=citizen.id, appeal_id=first.id).count() >= 2
    with pytest.raises(Conflict):
        appeals.approve(moderator, first.id)
    with pytest.raises(PermissionDenied):
        appeals.approve(citizen, second.id)


def test_reject_and_supplement(env):
    session, appeals, citizen, moderator, roads, _housing = env
    appeal = _submit(appeals, citizen, roads)
    with pytest.raises(ValidationError):
        appeals.reject(moderator, appeal.id, "")
    assert appeal.status == NEW
    appeals.reject(moderator, appeal.id, "Не хватает адреса события")
    assert appeal.status == REJECTED
    text = session.query(Notification).filter_by(user_id=citizen.id, appeal_id=appeal.id).all()[-1].text
    assert "Не хватает адреса события" in text
    another = _submit(appeals, citizen, roads, "Темно во дворе")
    appeals.request_info(moderator, another.id, "Пришлите фото")
    assert another.status == INFO_REQUESTED
    appeals.supplement(citizen, another.id, "Добавил подробности")
    assert another.status == NEW
    assert another.description == "Темно во дворе"
    assert another.supplement_text == "Добавил подробности"
    assert appeals.moderation_queue(moderator)[-1].id == another.id


def test_whitespace_reason_is_rejected(env):
    _session, appeals, citizen, moderator, roads, _housing = env
    appeal = _submit(appeals, citizen, roads)
    with pytest.raises(ValidationError):
        appeals.reject(moderator, appeal.id, "   \n")
    with pytest.raises(ValidationError):
        appeals.request_info(moderator, appeal.id, "  ")
    assert appeal.status == NEW
