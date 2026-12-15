import json
import sys

import pytest

from maxbot.notify_text import deliver_outbox, render_notification
from maxbot.site_client import SiteClient
from maxbot.site_dialog import SiteDialog
from maxbot.dialog_store import DialogStore
from tests.test_dialog import MemoryMessenger, pressed, started, typed


class FakeSite:
    def __init__(self):
        self.users = {}
        self.appeals = []
        self.notifications = []
        self.calls = []
        self.files = {}
        self.public_url = "http://localhost:3000"

    def call(self, service, method, *args):
        self.calls.append((service, method, args))
        if service == "userDirectory" and method == "findOrCreateByMaxId":
            max_id, opts = args
            user = self.users.get(str(max_id))
            if user is None:
                user = {
                    "id": len(self.users) + 1,
                    "max_id": str(max_id),
                    "role": "citizen",
                    "is_blocked": False,
                    "consent_at": None,
                    "full_name": None,
                    "address": None,
                    "phone": None,
                    "email": None,
                    "name": opts.get("name"),
                    "max_username": opts.get("username"),
                }
                self.users[str(max_id)] = user
            return {"ok": True, "user": user}
        if service == "consent" and method == "accept":
            user = self._by_id(args[0])
            user["consent_at"] = "2026-06-01T00:00:00Z"
            return {"ok": True, "user": user}
        if service == "consent" and method == "decline":
            return {"ok": True, "user": self._by_id(args[0])}
        if service == "profile" and method == "update":
            actor, data = args
            user = self._by_id(actor["id"])
            if not user.get("consent_at"):
                return {"ok": False, "error": "consent_required"}
            user["full_name"] = data.get("full_name")
            user["address"] = data.get("address") or None
            user["phone"] = data.get("phone") or None
            user["email"] = data.get("email") or None
            return {"ok": True, "profile": user}
        if service == "appeals" and method == "create":
            actor, data = args
            user = self._by_id(actor["id"])
            if not user.get("consent_at"):
                return {"ok": False, "error": "consent_required"}
            appeal = {
                "id": len(self.appeals) + 1,
                "reg_number": f"2026-{len(self.appeals) + 1:04d}",
                "status": "new",
                "citizen_id": user["id"],
                "description": data.get("description"),
            }
            self.appeals.append(appeal)
            self.notifications.append({
                "id": len(self.notifications) + 1,
                "max_id": user["max_id"],
                "kind": "registered",
                "appeal_id": appeal["id"],
                "payload": {"reg_number": appeal["reg_number"], "status": "new"},
                "deadline_at": "2026-07-01T00:00:00Z",
                "attempts": 0,
                "sent_at": None,
            })
            return {"ok": True, "appeal": appeal}
        if service == "appeals" and method == "supplement":
            return {"ok": True, "appeal": {"status": "new"}}
        if service == "ratings" and method == "submit":
            return {"ok": True, "appeal": {"status": "closed"}}
        raise AssertionError((service, method))

    def catalog(self):
        return {
            "categories": [{"id": 1, "name": "Дороги и транспорт"}],
            "subcategories": [{"id": 10, "category_id": 1, "name": "Ямы и покрытие"}],
        }

    def mine(self, user_id):
        return [item for item in self.appeals if item["citizen_id"] == user_id]

    def meta(self):
        return {"publicUrl": self.public_url}

    def read_photo(self, name):
        return self.files.get(name)

    def claim_notifications(self):
        return [item for item in self.notifications if not item.get("sent_at") and item["attempts"] < 5]

    def mark_notification(self, notification_id, error=None):
        for item in self.notifications:
            if item["id"] == notification_id:
                if error:
                    item["attempts"] += 1
                    item["last_error"] = error
                else:
                    item["sent_at"] = "sent"

    def _by_id(self, user_id):
        for user in self.users.values():
            if user["id"] == user_id:
                return user
        raise KeyError(user_id)


def _bot():
    site = FakeSite()
    messenger = MemoryMessenger()
    dialog = SiteDialog(site, DialogStore(":memory:"), messenger)
    return site, dialog, messenger


def _texts(messenger):
    return "\n".join(item["text"] for item in messenger.outgoing)


def test_refusing_consent_does_not_save_profile():
    site, dialog, messenger = _bot()
    dialog.handle(started())
    dialog.handle(pressed(10, "consent:no"))
    dialog.handle(typed(10, "Иванова Анна Сергеевна"))
    assert not any(call[0] == "profile" for call in site.calls)
    assert "соглас" in _texts(messenger).lower()


def test_citizen_appeal_is_created_in_site_service():
    site, dialog, messenger = _bot()
    dialog.handle(started())
    dialog.handle(pressed(10, "consent:yes"))
    dialog.handle(typed(10, "Иванова Анна Сергеевна"))
    dialog.handle(pressed(10, "address:skip"))
    dialog.handle(pressed(10, "phone:skip"))
    dialog.handle(pressed(10, "email:skip"))
    dialog.handle(pressed(10, "menu:new"))
    dialog.handle(pressed(10, "cat:1"))
    dialog.handle(pressed(10, "sub:10"))
    dialog.handle(typed(10, "Яма у остановки"))
    dialog.handle(pressed(10, "files:next"))
    dialog.handle(typed(10, "г. Кострома, ул. Ленина, 1"))
    dialog.handle(pressed(10, "time:skip"))
    dialog.handle(pressed(10, "appeal:send"))
    assert site.appeals[0]["reg_number"] == "2026-0001"
    assert "2026-0001" in _texts(messenger)
    assert "Срок ответа" in _texts(messenger)
    assert all(sum(len(row) for row in item["buttons"]) <= 8 for item in messenger.outgoing)
    create = [call for call in site.calls if call[0] == "appeals" and call[1] == "create"]
    assert create[0][2][1]["subcategory_id"] == 10


def test_rating_and_supplement_call_site_services():
    site, dialog, messenger = _bot()
    dialog.handle(started())
    dialog.handle(pressed(10, "consent:yes"))
    user = site.users["10"]
    user["full_name"] = "Иванова Анна"
    user["consent_at"] = "2026-06-01T00:00:00Z"
    site.appeals.append({"id": 7, "reg_number": "2026-0007", "status": "info_requested", "citizen_id": user["id"]})
    dialog.handle(pressed(10, "sup:7"))
    dialog.handle(typed(10, "Добавил фото места"))
    dialog.handle(pressed(10, "rate:satisfied:7"))
    assert any(call[1] == "supplement" for call in site.calls)
    assert any(call[1] == "submit" and call[2][1]["value"] == "satisfied" for call in site.calls)
    assert "оценка сохранена" in _texts(messenger).lower()


def test_staff_gets_panel_link_instead_of_citizen_form():
    site, dialog, messenger = _bot()
    site.users["20"] = {
        "id": 2,
        "max_id": "20",
        "role": "moderator",
        "is_blocked": False,
        "name": "Модест",
        "full_name": None,
        "consent_at": None,
    }
    dialog.handle(pressed(20, "menu:new", name="Модест", username="mod"))
    text = _texts(messenger)
    assert "localhost:3000" in text
    assert "Согласен" not in text


def test_notification_does_not_copy_personal_fields():
    text, buttons = render_notification({
        "kind": "status_changed",
        "appeal_id": 4,
        "payload": {
            "status": "info_requested",
            "question": "Когда это было?",
            "full_name": "Иванова Анна",
            "description": "секретная яма",
            "reg_number": "2026-0004",
        },
    })
    assert "Иванова" not in text
    assert "секретная" not in text
    assert "Когда это было?" in text
    assert buttons[0][0]["payload"] == "sup:4"


def test_answer_ready_sends_text_and_photo_to_the_citizen():
    site = FakeSite()
    site.files["a" * 32 + ".jpg"] = b"\xff\xd8\xff\xe0"
    site.notifications.append({
        "id": 3,
        "max_id": "20609540",
        "kind": "answer_ready",
        "appeal_id": 32,
        "payload": {"reg_number": "2026-0032", "full_name": "Анна", "description": "секрет"},
        "answer_text": "Работы выполнены.",
        "photos": [{"name": "a" * 32 + ".jpg", "mime": "image/jpeg"}],
        "attempts": 0,
        "sent_at": None,
    })

    class PhotoMessenger:
        def __init__(self):
            self.images = []

        def send(self, user_id, text, buttons=None):
            raise AssertionError("текст без фото")

        def send_images(self, user_id, text, images):
            self.images.append((user_id, text, images))

    messenger = PhotoMessenger()
    assert deliver_outbox(site, messenger) == 1
    user_id, text, images = messenger.images[0]
    assert user_id == 20609540
    assert "Работы выполнены" in text
    assert "Анна" not in text
    assert "секрет" not in text
    assert images[0][0] == "photo.jpg"
    assert images[0][1].startswith(b"\xff\xd8")
    assert site.notifications[0]["sent_at"] == "sent"


def test_webp_does_not_block_the_answer_text():
    site = FakeSite()
    site.files["c" * 32 + ".webp"] = b"RIFF"
    site.notifications.append({
        "id": 5,
        "max_id": "10",
        "kind": "answer_ready",
        "appeal_id": 1,
        "payload": {"reg_number": "2026-0008"},
        "answer_text": "Работы выполнены.",
        "photos": [{"name": "c" * 32 + ".webp", "mime": "image/webp"}],
        "attempts": 0,
        "sent_at": None,
    })

    class TextOnly:
        def __init__(self):
            self.sent = []

        def send(self, user_id, text, buttons=None):
            self.sent.append(text)

        def send_images(self, user_id, text, images):
            raise AssertionError("webp не отправляется картинкой")

    messenger = TextOnly()
    assert deliver_outbox(site, messenger) == 1
    assert messenger.sent == ["По обращению 2026-0008 дан ответ.\n\nРаботы выполнены."]
    assert site.notifications[0]["sent_at"] == "sent"


def test_missing_photo_is_not_marked_sent():
    site = FakeSite()
    site.notifications.append({
        "id": 4,
        "max_id": "10",
        "kind": "answer_ready",
        "appeal_id": 1,
        "payload": {"reg_number": "2026-0001"},
        "answer_text": "Ответ",
        "photos": [{"name": "b" * 32 + ".jpg", "mime": "image/jpeg"}],
        "attempts": 0,
        "sent_at": None,
    })

    class Silent:
        def send(self, user_id, text, buttons=None):
            return None

        def send_images(self, user_id, text, images):
            return None

    deliver_outbox(site, Silent())
    assert site.notifications[0]["sent_at"] is None
    assert site.notifications[0]["last_error"] == "send_failed"


def test_outbox_skips_missing_max_id_and_keeps_failed_send():
    site = FakeSite()
    site.notifications.append({
        "id": 1, "max_id": None, "kind": "escalation", "appeal_id": None,
        "payload": {}, "attempts": 0, "sent_at": None,
    })
    site.notifications.append({
        "id": 2, "max_id": "30", "kind": "assigned", "appeal_id": 5,
        "payload": {"reg_number": "2026-0005"}, "attempts": 0, "sent_at": None,
    })

    class Broken:
        def send(self, user_id, text, buttons=None):
            raise RuntimeError("down")

    deliver_outbox(site, Broken())
    assert site.notifications[0]["last_error"] == "no_max_id"
    assert site.notifications[1]["last_error"] == "send_failed"
    assert site.notifications[1]["sent_at"] is None

    class Ok:
        def __init__(self):
            self.sent = []

        def send(self, user_id, text, buttons=None):
            self.sent.append(text)

    messenger = Ok()
    deliver_outbox(site, messenger)
    assert site.notifications[1]["sent_at"] == "sent"
    assert any("2026-0005" in text for text in messenger.sent)


def test_site_client_reads_bridge_protocol(tmp_path):
    script = tmp_path / "fake_bridge.py"
    script.write_text(
        "import json, sys\n"
        "print(json.dumps({'ready': True}), flush=True)\n"
        "for line in sys.stdin:\n"
        "    req = json.loads(line)\n"
        "    print(json.dumps({'id': req['id'], 'ok': True, 'result': {'op': req['op']}}), flush=True)\n",
        encoding="utf-8",
    )
    client = SiteClient(str(tmp_path), command=[sys.executable, "-u", str(script)])
    try:
        assert client.meta() == {"op": "meta"}
    finally:
        client.close()


def test_updates_failure_waits_before_retry(monkeypatch):
    from maxbot.site_runner import run_site_bot

    class Client:
        def get_updates(self, **kwargs):
            raise RuntimeError("network")

    class Site:
        def close(self):
            return None

    monkeypatch.setattr("maxbot.site_runner.MaxClient", lambda *args, **kwargs: Client())
    monkeypatch.setattr("maxbot.site_runner.SiteClient", lambda root: Site())
    monkeypatch.setattr("maxbot.site_runner.SiteDialog", lambda *args, **kwargs: None)
    monkeypatch.setattr("maxbot.site_runner.DialogStore", lambda path: None)
    monkeypatch.setattr("maxbot.site_runner.MaxMessenger", lambda client: None)

    def stop(seconds):
        assert seconds == 2
        raise SystemExit

    monkeypatch.setattr("maxbot.site_runner.time.sleep", stop)
    settings = type("S", (), {"max_bot_token": "t", "max_api_base": "https://example", "appeals_root": "x"})()
    with pytest.raises(SystemExit):
        run_site_bot(settings)


def test_bridge_does_not_print_secrets():
    text = (sys.modules["maxbot.site_client"].__file__)
    assert text
    source = open(text, encoding="utf-8").read()
    assert "print(" not in source
    bridge = open("bridge/site-bridge.mjs", encoding="utf-8").read()
    assert "console.log" not in bridge
    assert "password" not in bridge.lower()
    assert "payload->>'answer_id'" in bridge
    assert "jpg|png|gif" in bridge
