"""Сводка для администратора и выгрузка CSV."""

from __future__ import annotations

import csv
import io
from collections import defaultdict

from maxbot.appeals import ESCALATION_STATUSES, IN_PROGRESS
from maxbot.clock import Clock, as_moscow
from maxbot.db import Appeal, Category, User
from maxbot.users import ADMIN, Users


def build_stats(session, actor, clock: Clock | None = None) -> dict:
    clock = clock or Clock()
    Users(session, clock).require_role(actor, ADMIN)
    now = clock.now()
    appeals = session.query(Appeal).order_by(Appeal.id).all()
    answered = [item for item in appeals if item.answered_at is not None]
    average_days = None
    if answered:
        total = sum((item.answered_at - item.created_at).total_seconds() for item in answered)
        average_days = total / len(answered) / 86400
    rated = [item for item in appeals if item.satisfaction in {"satisfied", "unsatisfied"}]
    satisfaction = None
    if rated:
        satisfaction = sum(1 for item in rated if item.satisfaction == "satisfied") / len(rated)

    by_category: dict[str, dict] = defaultdict(lambda: {"total": 0, "satisfied": 0, "rated": 0})
    by_executor: dict[str, dict] = defaultdict(lambda: {"in_progress": 0, "answered": 0, "seconds": 0})
    weeks: dict[str, int] = defaultdict(int)
    months: dict[str, int] = defaultdict(int)
    for item in appeals:
        category = session.get(Category, item.category_id)
        title = category.title if category else ""
        by_category[title]["total"] += 1
        if item.satisfaction in {"satisfied", "unsatisfied"}:
            by_category[title]["rated"] += 1
            if item.satisfaction == "satisfied":
                by_category[title]["satisfied"] += 1
        if item.executor_id:
            executor = session.get(User, item.executor_id)
            name = executor.username or str(executor.max_user_id)
            if item.status == IN_PROGRESS:
                by_executor[name]["in_progress"] += 1
            if item.answered_at is not None:
                by_executor[name]["answered"] += 1
                by_executor[name]["seconds"] += (item.answered_at - item.created_at).total_seconds()
        local = as_moscow(item.created_at)
        weeks[local.strftime("%G-W%V")] += 1
        months[local.strftime("%Y-%m")] += 1

    return {
        "total": len(appeals),
        "in_progress": sum(1 for item in appeals if item.status == IN_PROGRESS),
        "overdue": sum(1 for item in appeals if item.status in ESCALATION_STATUSES and item.due_at <= now),
        "closed": sum(1 for item in appeals if item.status == "закрыто"),
        "average_days": average_days,
        "satisfaction": satisfaction,
        "by_category": dict(by_category),
        "by_executor": dict(by_executor),
        "weeks": dict(weeks),
        "months": dict(months),
    }


def build_csv(session, actor, clock: Clock | None = None) -> str:
    clock = clock or Clock()
    Users(session, clock).require_role(actor, ADMIN)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["number", "status", "category", "created", "due", "executor", "satisfaction"])
    for item in session.query(Appeal).order_by(Appeal.id):
        category = session.get(Category, item.category_id)
        executor = session.get(User, item.executor_id) if item.executor_id else None
        writer.writerow(
            [
                item.number,
                item.status,
                category.title if category else "",
                item.created_at.isoformat(),
                item.due_at.isoformat(),
                executor.username if executor else "",
                item.satisfaction or "",
            ]
        )
    return "\ufeff" + buffer.getvalue()
