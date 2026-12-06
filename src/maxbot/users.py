"""Житель, согласие на ПД, профиль и роли."""

from __future__ import annotations

from maxbot.clock import Clock
from maxbot.db import AuditLog, Profile, RuntimeSettings, User
from maxbot.errors import Conflict, NotFound, PermissionDenied
from maxbot.validation import normalize_address, normalize_email, normalize_fio, normalize_phone

CITIZEN = "citizen"
MODERATOR = "moderator"
EXECUTOR = "executor"
ADMIN = "admin"
ROLES = {CITIZEN, MODERATOR, EXECUTOR, ADMIN}
STAFF = {MODERATOR, EXECUTOR, ADMIN}


def write_audit(session, clock, actor_id, action, entity_type, entity_id, details="") -> None:
    session.add(
        AuditLog(
            actor_id=actor_id,
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id),
            details=details,
            created_at=clock.now(),
        )
    )


class Users:
    def __init__(self, session, clock: Clock | None = None, initial_admin_max_id: int | None = None) -> None:
        self.session = session
        self.clock = clock or Clock()
        self.initial_admin_max_id = initial_admin_max_id

    def upsert(self, max_user_id: int, chat_id: int | None, name: str | None, username: str | None) -> User:
        user = self.session.query(User).filter(User.max_user_id == max_user_id).one_or_none()
        if user is None:
            user = User(
                max_user_id=max_user_id,
                max_chat_id=chat_id,
                display_name=name,
                username=None,
                role=CITIZEN,
                blocked=False,
                consent_at=None,
                role_assigned_at=None,
                created_at=self.clock.now(),
            )
            self.session.add(user)
            self._claim_username(user, username)
            self.session.flush()
            write_audit(self.session, self.clock, user.id, "user_registered", "user", user.id, "role=citizen")
        else:
            if chat_id is not None:
                user.max_chat_id = chat_id
            if name:
                user.display_name = name
            self._claim_username(user, username)
        self.bootstrap_admin()
        return user

    def bootstrap_admin(self) -> None:
        if self.initial_admin_max_id is None:
            return
        settings = self.session.get(RuntimeSettings, 1)
        if settings is None or settings.admin_bootstrapped:
            return
        user = self.session.query(User).filter(User.max_user_id == self.initial_admin_max_id).one_or_none()
        if user is None:
            return
        user.role = ADMIN
        user.role_assigned_at = self.clock.now()
        settings.admin_bootstrapped = True
        write_audit(
            self.session,
            self.clock,
            None,
            "role_changed",
            "user",
            user.id,
            "role=admin;source=initial",
        )

    def give_consent(self, user: User) -> None:
        if user.consent_at is None:
            user.consent_at = self.clock.now()
            write_audit(self.session, self.clock, user.id, "consent_given", "user", user.id, "fields=consent_at")

    def profile_of(self, user: User) -> Profile | None:
        return self.session.get(Profile, user.id)

    def profile_complete(self, user: User) -> bool:
        return self.profile_of(user) is not None

    def save_profile(self, user: User, full_name: str, address: str, phone: str, email: str) -> Profile:
        self.require_consent(user)
        profile = self.profile_of(user)
        payload = dict(
            full_name=normalize_fio(full_name),
            address=normalize_address(address),
            phone=normalize_phone(phone),
            email=normalize_email(email),
            updated_at=self.clock.now(),
        )
        if profile is None:
            profile = Profile(user_id=user.id, **payload)
            self.session.add(profile)
        else:
            for key, value in payload.items():
                setattr(profile, key, value)
        write_audit(
            self.session,
            self.clock,
            user.id,
            "pd_update",
            "profile",
            user.id,
            "fields=full_name,address,phone,email",
        )
        self.session.flush()
        return profile

    def require_consent(self, user: User) -> None:
        if user.consent_at is None:
            raise PermissionDenied(
                "Без согласия на обработку персональных данных продолжить нельзя"
            )

    def require_role(self, user: User, *roles: str) -> None:
        if user.blocked or user.role not in roles:
            raise PermissionDenied("Недостаточно прав для этого действия")

    def find(self, max_user_id: int | None = None, username: str | None = None) -> User:
        user = None
        if max_user_id is not None:
            user = self.session.query(User).filter(User.max_user_id == max_user_id).one_or_none()
        elif username:
            user = (
                self.session.query(User)
                .filter(User.username == self._clean_username(username))
                .one_or_none()
            )
        if user is None:
            raise NotFound("Пользователь не найден")
        return user

    def set_role(self, actor: User, role: str, max_user_id: int | None = None, username: str | None = None) -> User:
        self.require_role(actor, ADMIN)
        if role not in ROLES:
            raise PermissionDenied("Неизвестная роль")
        target = self.find(max_user_id, username)
        self._guard_last_admin(target, removing=role != ADMIN)
        target.role = role
        target.role_assigned_at = self.clock.now()
        write_audit(
            self.session,
            self.clock,
            actor.id,
            "role_changed",
            "user",
            target.id,
            f"role={role}",
        )
        return target

    def set_blocked(
        self,
        actor: User,
        blocked: bool,
        max_user_id: int | None = None,
        username: str | None = None,
    ) -> User:
        self.require_role(actor, ADMIN)
        target = self.find(max_user_id, username)
        if target.id == actor.id and blocked:
            raise Conflict("Нельзя заблокировать самого себя")
        if blocked:
            self._guard_last_admin(target, removing=True)
        target.blocked = blocked
        write_audit(
            self.session,
            self.clock,
            actor.id,
            "user_blocked" if blocked else "user_unblocked",
            "user",
            target.id,
            "",
        )
        return target

    def list_users(self, actor: User, offset: int = 0, limit: int = 6) -> list[User]:
        self.require_role(actor, ADMIN)
        return (
            self.session.query(User)
            .order_by(User.id)
            .offset(max(offset, 0))
            .limit(min(limit, 6))
            .all()
        )

    def _guard_last_admin(self, target: User, removing: bool) -> None:
        if not removing or target.role != ADMIN or target.blocked:
            return
        others = (
            self.session.query(User)
            .filter(User.role == ADMIN, User.blocked.is_(False), User.id != target.id)
            .count()
        )
        if others < 1:
            raise Conflict("Нельзя оставить систему без администратора")

    def _claim_username(self, user: User, username: str | None) -> None:
        cleaned = self._clean_username(username)
        if not cleaned or cleaned == user.username:
            return
        query = self.session.query(User).filter(User.username == cleaned)
        if user.id is not None:
            query = query.filter(User.id != user.id)
        if query.one_or_none() is None:
            user.username = cleaned

    @staticmethod
    def _clean_username(username: str | None) -> str | None:
        if not username:
            return None
        return username.strip().lstrip("@").lower() or None
