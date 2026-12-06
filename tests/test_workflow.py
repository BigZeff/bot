from datetime import datetime, timezone

import pytest

from maxbot.appeals import (
    ANSWER_PREPARING,
    ANSWERED,
    APPROVED,
    CLOSED,
    FORWARDED,
    IN_PROGRESS,
    Appeals,
)
from maxbot.clock import FrozenClock
from maxbot.db import AuditLog, Database, Notification, seed
from maxbot.errors import Conflict, NotFound, PermissionDenied, ValidationError
from maxbot.users import ADMIN, EXECUTOR, MODERATOR, Users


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
    admin = users.upsert(40, 40, "Админ", "boss")
    admin.role = ADMIN
    roads = appeals.find_category("Дороги и транспорт")
    sub = appeals.subcategories(roads.id)[0]
    light = users.upsert(31, 31, "Лёгкий", "light")
    light.role = EXECUTOR
    busy = users.upsert(32, 32, "Занятый", "busy")
    busy.role = EXECUTOR
    appeals.set_route(admin, sub.id, light.id, True)
    appeals.set_route(admin, sub.id, busy.id, True)
    yield session, appeals, citizen, moderator, admin, sub, light, busy
    session.close()


def _appeal(appeals, citizen, sub):
    return appeals.create(citizen, sub.category_id, sub.id, "Яма у остановки", "г. Кострома, ул. Советская, 5", None, [])


def test_routes_to_less_loaded_executor(env):
    session, appeals, citizen, moderator, _admin, sub, light, busy = env
    held = _appeal(appeals, citizen, sub)
    appeals.approve(moderator, held.id)
    assert held.executor_id == light.id
    fresh = _appeal(appeals, citizen, sub)
    appeals.approve(moderator, fresh.id)
    assert fresh.executor_id == busy.id
    assert fresh.status == IN_PROGRESS
    assert session.query(Notification).filter_by(user_id=busy.id, appeal_id=fresh.id).count() == 1


def test_missing_executor_goes_to_admin(env):
    session, appeals, citizen, moderator, admin, sub, light, busy = env
    appeals.set_route(admin, sub.id, light.id, False)
    appeals.set_route(admin, sub.id, busy.id, False)
    appeal = _appeal(appeals, citizen, sub)
    appeals.approve(moderator, appeal.id)
    assert appeal.status == FORWARDED
    assert appeal.executor_id is None
    assert session.query(Notification).filter_by(user_id=admin.id, appeal_id=appeal.id).count() == 1


def test_answer_needs_approval_and_rating(env):
    session, appeals, citizen, moderator, _admin, sub, light, busy = env
    appeal = _appeal(appeals, citizen, sub)
    appeals.approve(moderator, appeal.id)
    appeals.accept(light, appeal.id)
    assert appeal.accepted_at is not None
    with pytest.raises(NotFound):
        appeals.submit_answer(busy, appeal.id, "Это не ваша очередь")
    appeals.submit_answer(light, appeal.id, "Яму заделаем до пятницы")
    assert appeal.status == ANSWER_PREPARING
    citizen_notes = [item.text for item in session.query(Notification).filter_by(user_id=citizen.id, appeal_id=appeal.id)]
    assert all("заделаем" not in text for text in citizen_notes)
    with pytest.raises(ValidationError):
        appeals.review_return(moderator, appeal.id, "  ")
    appeals.review_approve(moderator, appeal.id)
    assert appeal.status == ANSWERED
    details = [row.details for row in session.query(AuditLog).filter_by(action="status_changed", entity_id=str(appeal.id))]
    assert any(f"to={APPROVED}" in item for item in details)
    assert any(f"to={ANSWERED}" in item for item in details)
    delivered = session.query(Notification).filter_by(user_id=citizen.id, appeal_id=appeal.id).all()[-1].text
    assert "заделаем" in delivered
    with pytest.raises(ValidationError):
        appeals.rate(citizen, appeal.id, False, " ")
    appeals.rate(citizen, appeal.id, False, "Срок сорван")
    assert appeal.status == CLOSED
    assert appeal.satisfaction == "unsatisfied"
    with pytest.raises(Conflict):
        appeals.rate(citizen, appeal.id, True)


def test_decline_clarification_and_reassign(env):
    session, appeals, citizen, moderator, admin, sub, light, busy = env
    appeal = _appeal(appeals, citizen, sub)
    appeals.approve(moderator, appeal.id)
    appeals.request_clarification(light, appeal.id, "Нужна дата")
    appeals.supplement(citizen, appeal.id, "Произошло 1 июня")
    assert appeal.status == IN_PROGRESS
    appeals.decline(light, appeal.id, "Это не дорожная служба")
    assert appeal.status == FORWARDED
    assert appeal.executor_id is None
    appeals.reassign(admin, appeal.id, busy.id)
    assert appeal.executor_id == busy.id
    assert appeal.status == FORWARDED
    assert [item.id for item in appeals.executor_queue(busy)] == [appeal.id]
    with pytest.raises(PermissionDenied):
        appeals.reassign(light, appeal.id, light.id)
    appeals.accept(busy, appeal.id)
    assert appeal.status == IN_PROGRESS
    assert appeals.executor_load(busy) == 1


def test_equal_load_prefers_smaller_user_id(env):
    _session, appeals, citizen, moderator, admin, sub, light, busy = env
    other = appeals.subcategories(sub.category_id)[1]
    appeals.set_route(admin, other.id, busy.id, True)
    appeals.set_route(admin, other.id, light.id, True)
    appeal = appeals.create(
        citizen,
        other.category_id,
        other.id,
        "Вторая яма",
        "г. Кострома, ул. Советская, 8",
        None,
        [],
    )
    appeals.approve(moderator, appeal.id)
    assert appeal.executor_id == light.id
    assert light.id < busy.id
