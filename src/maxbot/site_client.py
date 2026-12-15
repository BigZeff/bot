"""Вызов сервисов сайта. Бизнес-правила остаются в kostroma-appeals."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import threading
from pathlib import Path

from maxbot.errors import ConfigError

BRIDGE = Path(__file__).resolve().parents[2] / "bridge" / "site-bridge.mjs"


class SiteError(ConfigError):
    pass


class SiteClient:
    def __init__(self, appeals_root: str, command: list[str] | None = None) -> None:
        root = (appeals_root or "").strip()
        if not root:
            raise ConfigError("APPEALS_ROOT не задан")
        env = os.environ.copy()
        env["APPEALS_ROOT"] = root
        launched = command or ["node", str(BRIDGE)]
        self._process = subprocess.Popen(
            launched,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env=env,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self._lock = threading.Lock()
        self._next = 0
        ready = self._read()
        if not ready.get("ready"):
            raise SiteError("Мост к сайту не запустился")

    def close(self) -> None:
        if self._process.stdin:
            self._process.stdin.close()
        self._process.terminate()

    def call(self, service: str, method: str, *args):
        return self._request({"op": "call", "service": service, "method": method, "args": list(args)})

    def catalog(self) -> dict:
        return self._request({"op": "catalog"})

    def mine(self, user_id: int) -> list:
        return self._request({"op": "mine", "userId": user_id})

    def meta(self) -> dict:
        return self._request({"op": "meta"})

    def claim_notifications(self) -> list:
        return self._request({"op": "claim"})

    def read_photo(self, name: str) -> bytes:
        result = self._request({"op": "photo", "name": name}) or {}
        return base64.b64decode(result.get("data") or "")

    def mark_notification(self, notification_id: int, error: str | None = None) -> None:
        self._request({
            "op": "mark",
            "notificationId": notification_id,
            "sent": error is None,
            "error": error or "",
        })

    def _request(self, payload: dict):
        with self._lock:
            self._next += 1
            payload = {**payload, "id": self._next}
            if self._process.stdin is None:
                raise SiteError("Мост к сайту закрыт")
            self._process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self._process.stdin.flush()
            message = self._read()
            if message.get("id") != self._next or not message.get("ok"):
                raise SiteError(str(message.get("error") or "site_error"))
            return message.get("result")

    def _read(self) -> dict:
        if self._process.stdout is None:
            raise SiteError("Мост к сайту закрыт")
        line = self._process.stdout.readline()
        if not line:
            raise SiteError("Мост к сайту закрыт")
        return json.loads(line)
