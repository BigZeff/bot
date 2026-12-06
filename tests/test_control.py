from datetime import datetime, timezone

import pytest

from maxbot.appeals import Appeals
from maxbot.clock import FrozenClock
from maxbot.db import Database, seed
from maxbot.errors import PermissionDenied
from maxbot.maintenance import run_maintenance
from maxbot.stats import build_csv, build_stats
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
    executor = users.upsert(30, 30, "Илья", "ilya")
    executor.role = EXECUTOR
    roads = appeals.find_category("Дороги и транспорт")
    sub = appeals.subcategories(roads.id)[0]
    appeals.set_route(admin, sub.id, executor.id, True)
    yield session, clock, appeals, citizen, moderator, admin, executor, sub
    session.close()


def _open(appeals, citizen, moderator, sub):
    appeal = appeals.create(
        citizen, sub.category_id, sub.id, "Яма у остановки", "г. Кострома, ул. Советская, 5", None, []
    )
    appeals.approve(moderator, appeal.id)
    return appeal


def test_deadlines_apply_only_to_new_appeals(env):
    _session, _clock, appeals, citizen, moderator, admin, _executor, sub = env
    current = _open(appeals, citizen, moderator, sub)
    old_due = current.due_at
    appeals.set_deadlines(admin, 10, 2)
    fresh = appeals.create(
        citizen, sub.category_id, sub.id, "Вторая яма", "г. Кострома, ул. Советская, 6", None, []
    )
    assert current.due_at == old_due
    assert (fresh.due_at - fresh.created_at).days == 10
    with pytest.raises(PermissionDenied):
        appeals.set_deadlines(citizen, 10, 2)


def test_warning_escalation_and_first_reaction(env):
    session, clock, appeals, citizen, moderator, admin, executor, sub = env
    appeal = _open(appeals, citizen, moderator, sub)
    rejected = appeals.create(
        citizen, sub.category_id, sub.id, "Не по адресу", "г. Кострома, ул. Советская, 7", None, []
    )
    appeals.reject(moderator, rejected.id, "Дубликат")
    clock.advance(days=4)
    first = run_maintenance(session, clock)
    assert first["nudged"] == 1
    assert first["escalated"] == 0
    clock.advance(days=24)
    warned = run_maintenance(session, clock)
    assert warned["warned"] == 1
    clock.advance(days=4)
    escalated = run_maintenance(session, clock)
    assert escalated["escalated"] == 1
    assert appeal.escalated_at is not None
    assert rejected.escalated_at is None
    again = run_maintenance(session, clock)
    assert again["escalated"] == 0
    assert again["nudged"] == 0
    journal = appeals.list_audit(admin, limit=10)
    assert any(item.action == "escalated" for item in journal)
    with pytest.raises(PermissionDenied):
        appeals.list_audit(citizen)


def test_rating_timeout_and_stats(env):
    session, clock, appeals, citizen, moderator, admin, executor, sub = env
    appeal = _open(appeals, citizen, moderator, sub)
    appeals.accept(executor, appeal.id)
    appeals.submit_answer(executor, appeal.id, "Сделаем на неделе")
    appeals.review_approve(moderator, appeal.id)
    clock.advance(days=8)
    result = run_maintenance(session, clock)
    assert result["closed"] == 1
    assert appeal.status == "закрыто"
    appeals.add_category(admin, "Проверка связи")
    added = appeals.find_category("Проверка связи")
    assert added is not None
    appeals.set_category_active(admin, added.id, False)
    assert added.title not in [item.title for item in appeals.categories()]
    stats = build_stats(session, admin, clock)
    assert stats["total"] == 1
    assert stats["closed"] == 1
    assert stats["months"]["2026-06"] == 1
    table = build_csv(session, admin, clock)
    assert table.startswith("number,status")
    assert "\ufeff" not in table
    assert appeal.number in table
    assert "Иванова" not in table
    with pytest.raises(PermissionDenied):
        build_stats(session, citizen, clock)
