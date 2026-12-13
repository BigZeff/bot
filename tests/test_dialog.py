from datetime import datetime, timezone

import pytest

from maxbot.clock import FrozenClock
from maxbot.db import Database, seed
from maxbot.dialog import Dialog
from maxbot.users import EXECUTOR, MODERATOR


class MemoryMessenger:
    def __init__(self, fail_files=False):
        self.outgoing = []
        self.callbacks = []
        self.callback_replies = []
        self.files = []
        self.fail_files = fail_files

    def send(self, user_id, text, buttons=None):
        self.outgoing.append({"user_id": user_id, "text": text, "buttons": buttons or []})

    def answer_callback(self, callback_id, notification=None, text=None, buttons=None):
        self.callbacks.append(callback_id)
        self.callback_replies.append(text)
        if text:
            self.outgoing.append({"user_id": None, "text": text, "buttons": buttons or []})

    def send_file(self, user_id, filename, data, caption):
        if self.fail_files:
            return False
        self.files.append(filename)
        return True


class MemoryStorage:
    def __init__(self):
        self.files = {}

    def save(self, data, filename, content_type):
        key = f"{len(self.files) + 1}-{filename}"
        self.files[key] = data
        return key

    def read(self, key):
        return self.files[key]


def started(user_id=10, name="Анна", username="anna"):
    return {
        "update_type": "bot_started",
        "timestamp": 1,
        "chat_id": user_id,
        "user": {"user_id": user_id, "name": name, "username": username},
    }


def pressed(user_id, payload, name="Анна", username="anna"):
    return {
        "update_type": "message_callback",
        "timestamp": 1,
        "callback": {
            "callback_id": "cb-" + payload,
            "payload": payload,
            "user": {"user_id": user_id, "name": name, "username": username},
        },
    }


def typed(user_id, text, name="Анна", username="anna", attachments=None):
    return {
        "update_type": "message_created",
        "timestamp": 1,
        "message": {
            "sender": {"user_id": user_id, "name": name, "username": username},
            "recipient": {"chat_id": user_id, "user_id": user_id},
            "body": {"text": text, "attachments": attachments or []},
        },
    }


def _buttons(message):
    return sum(len(row) for row in message["buttons"])


@pytest.fixture
def bot():
    database = Database("sqlite://")
    database.create_schema()
    session = database.session()
    seed(session)
    clock = FrozenClock(datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc))
    messenger = MemoryMessenger()
    dialog = Dialog(session, messenger, clock=clock, storage=MemoryStorage())
    return session, dialog, messenger


def test_reply_is_sent_when_callback_ack_fails(bot):
    session, dialog, messenger = bot

    def broken(callback_id, notification=None, text=None, buttons=None):
        raise RuntimeError("api")

    messenger.answer_callback = broken
    dialog.handle(started())
    dialog.handle(pressed(10, "consent:no"))
    assert any("не может принять" in item["text"] for item in messenger.outgoing)


def test_chat_reply_survives_notification_failure(bot):
    session, dialog, messenger = bot

    def broken(callback_id, notification=None, text=None, buttons=None):
        raise RuntimeError("api")

    def boom():
        raise RuntimeError("deliver")

    messenger.answer_callback = broken
    dialog.handle(started())
    dialog._deliver = boom
    with pytest.raises(RuntimeError, match="deliver"):
        dialog.handle(pressed(10, "consent:no"))
    assert any("не может принять" in item["text"] for item in messenger.outgoing)


def test_callback_reply_is_delivered_once(bot):
    session, dialog, messenger = bot
    dialog.handle(started())
    dialog.handle(pressed(10, "consent:no"))
    replies = [text for text in messenger.callback_replies if text and "не может принять" in text]
    shown = [item["text"] for item in messenger.outgoing if "не может принять" in item["text"]]
    assert replies == ["Без согласия на обработку персональных данных бот не может принять обращение."]
    assert shown == replies


def test_refusing_consent_blocks_profile(bot):
    session, dialog, messenger = bot
    dialog.handle(started())
    dialog.handle(pressed(10, "consent:no"))
    dialog.handle(typed(10, "Иванова Анна"))
    texts = " ".join(item["text"] for item in messenger.outgoing)
    assert "согласие" in texts.lower() or "согласия" in texts.lower()
    from maxbot.db import Profile

    assert session.query(Profile).count() == 0
    assert all(_buttons(item) <= 8 for item in messenger.outgoing)


def test_citizen_submits_appeal_with_buttons(bot):
    session, dialog, messenger = bot
    dialog.handle(started())
    dialog.handle(pressed(10, "consent:yes"))
    dialog.handle(typed(10, "Иванова Анна Сергеевна"))
    dialog.handle(typed(10, "г. Кострома, ул. Ленина, 1"))
    dialog.handle(typed(10, "+7 900 111-22-33"))
    dialog.handle(typed(10, "anna@example.com"))
    dialog.handle(pressed(10, "menu:new"))
    from maxbot.db import Category, Subcategory

    roads = session.query(Category).filter_by(title="Дороги и транспорт").one()
    sub = session.query(Subcategory).filter_by(category_id=roads.id).first()
    dialog.handle(pressed(10, f"cat:{roads.id}"))
    dialog.handle(pressed(10, f"sub:{sub.id}"))
    dialog.handle(typed(10, "Яма у остановки"))
    dialog.handle(pressed(10, "files:next"))
    dialog.handle(pressed(10, "addr:profile"))
    dialog.handle(pressed(10, "time:skip"))
    dialog.handle(pressed(10, "appeal:send"))
    texts = [item["text"] for item in messenger.outgoing]
    assert any("2026-0001" in text for text in texts)
    assert any("Срок ответа" in text for text in texts)
    assert all(_buttons(item) <= 8 for item in messenger.outgoing)
    dialog.handle(typed(10, "/status"))
    labels = []
    for item in messenger.outgoing:
        labels.append(item["text"])
        for row in item["buttons"]:
            for button in row:
                labels.append(button.get("text", ""))
    assert any("2026-0001" in text and "новое" in text for text in labels)


def test_moderator_approves_from_queue(bot):
    session, dialog, messenger = bot
    from maxbot.users import Users

    users = Users(session, dialog.clock)
    citizen = users.upsert(10, 10, "Анна", "anna")
    users.give_consent(citizen)
    users.save_profile(citizen, "Иванова Анна", "г. Кострома, ул. Ленина, 1", "+79001112233", "anna@example.com")
    moderator = users.upsert(20, 20, "Модест", "mod")
    moderator.role = MODERATOR
    users.give_consent(moderator)
    executor = users.upsert(30, 30, "Илья", "ilya")
    executor.role = EXECUTOR
    from maxbot.appeals import Appeals

    appeals = Appeals(session, dialog.clock)
    roads = appeals.find_category("Дороги и транспорт")
    sub = appeals.subcategories(roads.id)[0]
    admin = users.upsert(40, 40, "Админ", "boss")
    admin.role = "admin"
    appeals.set_route(admin, sub.id, executor.id, True)
    appeal = appeals.create(citizen, roads.id, sub.id, "Яма у остановки", "г. Кострома, ул. Советская, 5", None, [])
    session.commit()
    dialog.handle(pressed(20, f"open:{appeal.id}", name="Модест", username="mod"))
    assert any("Иванова Анна" in item["text"] for item in messenger.outgoing)
    dialog.handle(pressed(20, f"mod:approve:{appeal.id}", name="Модест", username="mod"))
    session.refresh(appeal)
    assert appeal.status == "в работе"
    assert appeal.executor_id == executor.id
    assert all(_buttons(item) <= 8 for item in messenger.outgoing)
