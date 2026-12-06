import json
import threading
from http.client import HTTPConnection

from maxbot.config import load_settings
from maxbot.db import Database
from maxbot.webhook import build_server, secrets_match


def test_missing_or_wrong_secret_is_rejected():
    assert secrets_match("same", "same")
    assert not secrets_match("same", "other")
    assert not secrets_match("same", None)
    assert not secrets_match("", "same")
    assert not secrets_match("ab", "a")


def test_webhook_http_checks_secret_header():
    settings = load_settings(
        {
            "DATABASE_URL": "sqlite://",
            "MAX_WEBHOOK_SECRET": "hook-secret",
            "WEBHOOK_HOST": "127.0.0.1",
        }
    )
    database = Database(settings.database_url)
    database.create_schema()

    class Silent:
        def send(self, *args, **kwargs):
            return None

        def answer_callback(self, *args, **kwargs):
            return None

        def send_file(self, *args, **kwargs):
            return False

    server = build_server(settings, database, Silent(), port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    body = json.dumps({"update_type": "unknown"}).encode()
    try:
        denied = HTTPConnection("127.0.0.1", port, timeout=5)
        denied.request("POST", "/webhook", body=body, headers={"Content-Length": str(len(body))})
        assert denied.getresponse().status == 403
        allowed = HTTPConnection("127.0.0.1", port, timeout=5)
        allowed.request(
            "POST",
            "/webhook",
            body=body,
            headers={
                "Content-Length": str(len(body)),
                "X-Max-Bot-Api-Secret": "hook-secret",
            },
        )
        assert allowed.getresponse().status == 200
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_one_bad_update_does_not_drop_the_next(monkeypatch):
    seen = []

    def fake(session, messenger, update, storage=None, initial_admin_max_id=None, clock=None):
        seen.append(update["update_type"])
        if update["update_type"] == "bad":
            raise RuntimeError("boom")

    monkeypatch.setattr("maxbot.webhook.process_update", fake)
    from maxbot.webhook import apply_updates

    class Session:
        def rollback(self):
            seen.append("rollback")

    done = apply_updates(Session(), None, [{"update_type": "bad"}, {"update_type": "bot_started"}])
    assert done == 1
    assert seen == ["bad", "rollback", "bot_started"]
