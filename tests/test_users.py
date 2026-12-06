from datetime import datetime, timezone

import pytest

from maxbot.clock import FrozenClock
from maxbot.db import AuditLog, Database, seed
from maxbot.errors import Conflict, PermissionDenied
from maxbot.users import ADMIN, CITIZEN, MODERATOR, Users


@pytest.fixture
def env():
    database = Database("sqlite://")
    database.create_schema()
    session = database.session()
    seed(session)
    clock = FrozenClock(datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc))
    users = Users(session, clock, initial_admin_max_id=100)
    yield session, users
    session.close()


def test_first_visit_is_citizen_and_repeat_keeps_id(env):
    session, users = env
    first = users.upsert(10, 10, "Анна", "Anna")
    again = users.upsert(10, 11, "Анна И.", "@anna")
    assert first.id == again.id
    assert again.role == CITIZEN
    assert again.username == "anna"
    assert again.max_chat_id == 11
    assert session.query(AuditLog).filter_by(action="user_registered").count() == 1


def test_profile_requires_consent_and_stores_normalized_phone(env):
    session, users = env
    user = users.upsert(10, 10, "Анна", "anna")
    with pytest.raises(PermissionDenied):
        users.save_profile(user, "Иванова Анна", "г. Кострома, ул. Ленина, 1", "+79001112233", "anna@example.com")
    users.give_consent(user)
    first_consent = user.consent_at
    users.give_consent(user)
    assert user.consent_at == first_consent
    profile = users.save_profile(
        user,
        "  Иванова   Анна ",
        "г. Кострома, ул. Ленина, 1",
        "8 (900) 111-22-33",
        "Anna@Example.com",
    )
    assert profile.full_name == "Иванова Анна"
    assert profile.phone == "+79001112233"
    assert profile.email == "anna@example.com"
    assert users.profile_complete(user)
    audit = session.query(AuditLog).filter_by(action="pd_update").one()
    assert "Иванова" not in audit.details
    assert "anna@example.com" not in audit.details
    assert "fields=" in audit.details


def test_admin_assigns_role_by_username_and_cannot_remove_last_admin(env):
    session, users = env
    admin = users.upsert(100, 100, "Админ", "boss")
    session.commit()
    citizen = users.upsert(10, 10, "Анна", "anna")
    assert admin.role == ADMIN
    users.set_role(admin, MODERATOR, username="@Anna")
    assert citizen.role == MODERATOR
    with pytest.raises(PermissionDenied):
        users.set_role(citizen, ADMIN, max_user_id=100)
    with pytest.raises(Conflict):
        users.set_role(admin, CITIZEN, max_user_id=100)
    with pytest.raises(Conflict):
        users.set_blocked(admin, True, max_user_id=100)
    users.set_role(admin, MODERATOR, max_user_id=10)
    second = users.upsert(101, 101, "Второй", "two")
    users.set_role(admin, ADMIN, max_user_id=101)
    users.set_role(admin, CITIZEN, max_user_id=100)
    assert admin.role == CITIZEN
    assert second.role == ADMIN
    users.set_blocked(second, True, username="anna")
    assert citizen.blocked
    with pytest.raises(PermissionDenied):
        users.list_users(citizen)


def test_duplicate_username_is_not_stolen(env):
    session, users = env
    first = users.upsert(1, 1, "Один", "same")
    second = users.upsert(2, 2, "Два", "@Same")
    assert first.username == "same"
    assert second.username is None
    assert users.find(username="same").id == first.id
    session.commit()


def test_demoted_initial_admin_is_not_promoted_again(env):
    session, users = env
    admin = users.upsert(100, 100, "Админ", "boss")
    session.commit()
    spare = users.upsert(101, 101, "Второй", "two")
    users.set_role(admin, ADMIN, max_user_id=101)
    users.set_role(admin, CITIZEN, max_user_id=100)
    session.commit()
    again = Users(session, users.clock, initial_admin_max_id=100)
    again.bootstrap_admin()
    assert admin.role == CITIZEN
    assert spare.role == ADMIN
