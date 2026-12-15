"""Приём событий MAX: вебхук для боя и long polling для разработки."""

from __future__ import annotations

import hmac
import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from maxbot.clock import Clock
from maxbot.dialog import Dialog
from maxbot.maintenance import run_maintenance
from maxbot.max_api import MaxClient

logger = logging.getLogger("maxbot")
UPDATE_TYPES = ["message_created", "message_callback", "bot_started"]


class MaxMessenger:
    def __init__(self, client: MaxClient) -> None:
        self.client = client

    def send(self, user_id: int, text: str, buttons=None) -> None:
        self.client.send_message(user_id, text, buttons)

    def answer_callback(
        self,
        callback_id: str,
        notification: str | None = None,
        text: str | None = None,
        buttons=None,
    ) -> None:
        self.client.answer_callback(callback_id, notification, text, buttons)

    def send_file(self, user_id: int, filename: str, data: bytes, caption: str) -> bool:
        return self.client.send_file(user_id, filename, data, caption)

    def send_images(self, user_id: int, text: str, images: list[tuple[str, bytes]]) -> None:
        self.client.send_images(user_id, text, images)


def process_update(session, messenger, update: dict, storage=None, initial_admin_max_id: int | None = None, clock: Clock | None = None) -> None:
    dialog = Dialog(
        session,
        messenger,
        clock=clock,
        storage=storage,
        initial_admin_max_id=initial_admin_max_id,
    )
    dialog.handle(update)
    run_maintenance(session, clock or dialog.clock)
    session.commit()


def secrets_match(provided: str, expected: str | None) -> bool:
    if not expected:
        return False
    return hmac.compare_digest(provided or "", expected)


def serve_webhook(settings, database, client: MaxClient) -> None:
    server = build_server(settings, database, MaxMessenger(client), settings.webhook_port)
    logger.info("webhook on port %s", settings.webhook_port)
    server.serve_forever()


def build_server(settings, database, messenger, port: int | None = None):
    from maxbot.storage import build_storage

    storage = build_storage(settings)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path.split("?", 1)[0] != "/webhook":
                self._reply(404, b"not found")
                return
            provided = self.headers.get("X-Max-Bot-Api-Secret", "")
            if not secrets_match(provided, settings.webhook_secret):
                self._reply(403, b"forbidden")
                return
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length)
            try:
                update = json.loads(raw.decode() or "{}")
            except json.JSONDecodeError:
                self._reply(400, b"bad json")
                return
            session = database.session()
            try:
                process_update(session, messenger, update, storage, settings.initial_admin_max_id)
            except Exception:
                session.rollback()
                logger.exception("webhook update failed")
                self._reply(500, b"error")
                return
            finally:
                session.close()
            self._reply(200, b"ok")

        def log_message(self, fmt: str, *args) -> None:
            logger.info("webhook %s", args[0] if args else "")

        def _reply(self, status: int, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    bind_port = settings.webhook_port if port is None else port
    return ThreadingHTTPServer((settings.webhook_host, bind_port), Handler)


def apply_updates(session, messenger, updates, storage=None, initial_admin_max_id: int | None = None, clock: Clock | None = None) -> int:
    done = 0
    for update in updates:
        try:
            process_update(session, messenger, update, storage, initial_admin_max_id, clock)
            done += 1
        except Exception:
            session.rollback()
            logger.exception("update failed")
    return done


def poll(settings, database, client: MaxClient) -> None:
    storage = _storage(settings)
    messenger = MaxMessenger(client)
    marker = None
    while True:
        page = client.get_updates(marker=marker, timeout=30, types=UPDATE_TYPES)
        marker = page.get("marker", marker)
        session = database.session()
        try:
            apply_updates(session, messenger, page.get("updates") or [], storage, settings.initial_admin_max_id)
            if not page.get("updates"):
                run_maintenance(session)
                session.commit()
        finally:
            session.close()


def _storage(settings):
    from maxbot.storage import build_storage

    return build_storage(settings)
