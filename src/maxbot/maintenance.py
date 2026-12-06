"""Сроки: предупреждение, первая реакция, эскалация и закрытие без оценки."""

from __future__ import annotations

from datetime import timedelta

from maxbot.appeals import (
    ANSWERED,
    CLOSED,
    ESCALATION_STATUSES,
    IN_PROGRESS,
    Appeals,
)
from maxbot.clock import Clock
from maxbot.db import Appeal, RuntimeSettings


def run_maintenance(session, clock: Clock | None = None) -> dict:
    clock = clock or Clock()
    appeals = Appeals(session, clock)
    now = clock.now()
    settings = session.get(RuntimeSettings, 1)
    warned = _warn(appeals, now)
    escalated = _escalate(appeals, now)
    nudged = _nudge_first_reaction(appeals, now)
    closed = _close_unrated(appeals, now, settings.rating_wait_days if settings else 7)
    return {"warned": warned, "escalated": escalated, "nudged": nudged, "closed": closed}


def _warn(appeals: Appeals, now) -> int:
    soon = now + timedelta(days=3)
    rows = (
        appeals.session.query(Appeal)
        .filter(
            Appeal.status.in_(ESCALATION_STATUSES),
            Appeal.due_at <= soon,
            Appeal.due_at > now,
            Appeal.deadline_warning_at.is_(None),
            Appeal.executor_id.is_not(None),
        )
        .all()
    )
    for appeal in rows:
        appeals._notify(
            appeal.executor_id,
            appeal.id,
            f"По обращению {appeal.number} приближается срок ответа.",
        )
        appeal.deadline_warning_at = now
    return len(rows)


def _escalate(appeals: Appeals, now) -> int:
    rows = (
        appeals.session.query(Appeal)
        .filter(
            Appeal.status.in_(ESCALATION_STATUSES),
            Appeal.due_at <= now,
            Appeal.escalated_at.is_(None),
        )
        .all()
    )
    for appeal in rows:
        if appeal.executor_id:
            appeals._notify(
                appeal.executor_id,
                appeal.id,
                f"Срок ответа по обращению {appeal.number} истёк.",
            )
        appeals._notify_admins(
            appeal,
            f"Эскалация: обращение {appeal.number} просрочено.",
        )
        appeal.escalated_at = now
        from maxbot.users import write_audit

        write_audit(
            appeals.session,
            appeals.clock,
            None,
            "escalated",
            "appeal",
            appeal.id,
            f"number={appeal.number}",
        )
    return len(rows)


def _nudge_first_reaction(appeals: Appeals, now) -> int:
    rows = (
        appeals.session.query(Appeal)
        .filter(
            Appeal.status == IN_PROGRESS,
            Appeal.accepted_at.is_(None),
            Appeal.first_reaction_due_at.is_not(None),
            Appeal.first_reaction_due_at <= now,
            Appeal.first_reaction_notified_at.is_(None),
            Appeal.executor_id.is_not(None),
        )
        .all()
    )
    for appeal in rows:
        appeals._notify(
            appeal.executor_id,
            appeal.id,
            f"По обращению {appeal.number} нет первой реакции.",
        )
        appeal.first_reaction_notified_at = now
    return len(rows)


def _close_unrated(appeals: Appeals, now, wait_days: int) -> int:
    border = now - timedelta(days=wait_days)
    rows = (
        appeals.session.query(Appeal)
        .filter(
            Appeal.status == ANSWERED,
            Appeal.answered_at.is_not(None),
            Appeal.answered_at <= border,
        )
        .all()
    )
    for appeal in rows:
        appeals._change_status(appeal, CLOSED, None, "rating_timeout")
        appeal.closed_at = now
        appeals._notify(
            appeal.citizen_id,
            appeal.id,
            f"Обращение {appeal.number} закрыто: срок оценки истёк.",
        )
    return len(rows)
