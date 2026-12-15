"""Клиент MAX Bot API. Токен уходит только в заголовке Authorization."""

from __future__ import annotations

import json
import ssl
import uuid
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from maxbot.errors import ConfigError, MaxApiError

# Корень НУЦ Минцифры. platform-api2.max.ru выпускает сертификат от этого УЦ,
# в стандартном наборе Mozilla его нет. Отпечаток SHA-256 сверяется тестом.
_EXTRA_CA = Path(__file__).resolve().parent / "certs" / "russian_trusted_root_ca.crt"


class MaxClient:
    def __init__(self, token: str, base_url: str, transport=None) -> None:
        cleaned = (token or "").strip()
        if not cleaned:
            raise ConfigError("MAX_BOT_TOKEN не задан")
        self._token = cleaned
        self.base_url = base_url.rstrip("/")
        self._transport = transport or urllib_transport

    def send_message(self, user_id: int, text: str, buttons=None) -> dict:
        body: dict = {"text": text[:4000]}
        if buttons:
            body["attachments"] = [{"type": "inline_keyboard", "payload": {"buttons": buttons}}]
        return self._json("POST", "/messages", {"user_id": user_id}, body)

    def answer_callback(
        self,
        callback_id: str,
        notification: str | None = None,
        text: str | None = None,
        buttons=None,
    ) -> dict:
        if text:
            message: dict = {"text": text[:4000]}
            if buttons:
                message["attachments"] = [{"type": "inline_keyboard", "payload": {"buttons": buttons}}]
            body: dict = {"message": message}
        else:
            body = {"notification": (notification or "")[:400]}
        return self._json("POST", "/answers", {"callback_id": callback_id}, body)

    def get_updates(self, marker: int | None = None, timeout: int = 30, types: list[str] | None = None) -> dict:
        query: dict = {"limit": 100, "timeout": timeout}
        if marker is not None:
            query["marker"] = marker
        if types:
            query["types"] = ",".join(types)
        return self._json("GET", "/updates", query, None)

    def send_images(self, user_id: int, text: str, images: list[tuple[str, bytes]]) -> dict:
        attachments = []
        for filename, data in images[:12]:
            endpoint = self._json("POST", "/uploads", {"type": "image"}, None)
            uploaded = self._upload(endpoint["url"], filename, data, self._token)
            token = image_token(uploaded)
            if not token:
                raise MaxApiError(200, "image token missing")
            attachments.append({"type": "image", "payload": {"token": token}})
        return self._json(
            "POST",
            "/messages",
            {"user_id": user_id},
            {"text": text[:4000], "attachments": attachments},
        )

    def send_file(self, user_id: int, filename: str, data: bytes, caption: str) -> bool:
        try:
            endpoint = self._json("POST", "/uploads", {"type": "file"}, None)
            upload_url = endpoint["url"]
            uploaded = self._upload(upload_url, filename, data)
            self._json(
                "POST",
                "/messages",
                {"user_id": user_id},
                {"text": caption[:4000], "attachments": [{"type": "file", "payload": uploaded}]},
            )
            return True
        except (MaxApiError, KeyError, TypeError):
            return False

    def _upload(self, upload_url: str, filename: str, data: bytes, token: str | None = None) -> dict:
        boundary = f"----maxbot{uuid.uuid4().hex}"
        safe = filename.replace('"', "").replace("\r", "").replace("\n", "")
        head = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="data"; filename="{safe}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n"
        ).encode()
        body = head + data + f"\r\n--{boundary}--\r\n".encode()
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
        if token:
            parsed = urllib.parse.urlparse(upload_url)
            if parsed.scheme != "https" or not parsed.hostname:
                raise MaxApiError(0, "upload url rejected")
            headers["Authorization"] = token
        status, payload = self._transport("POST", upload_url, headers, body)
        if status >= 300 or not isinstance(payload, dict):
            raise MaxApiError(status, "upload failed")
        return payload

    def _json(self, method: str, path: str, query: dict, body: dict | None) -> dict:
        url = self.base_url + path
        if query:
            url = url + "?" + urllib.parse.urlencode(query)
        raw = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        headers = {"Authorization": self._token}
        if raw is not None:
            headers["Content-Type"] = "application/json"
        status, payload = self._transport(method, url, headers, raw)
        if status >= 300:
            message = ""
            if isinstance(payload, dict):
                message = str(payload.get("message") or payload.get("error") or "")
            raise MaxApiError(status, message or "request failed")
        return payload if isinstance(payload, dict) else {}


def image_token(uploaded: dict) -> str | None:
    if not isinstance(uploaded, dict):
        return None
    direct = uploaded.get("token")
    if isinstance(direct, str) and direct:
        return direct
    photos = uploaded.get("photos")
    if isinstance(photos, dict):
        for item in photos.values():
            if isinstance(item, dict) and item.get("token"):
                return str(item["token"])
    return None


def socket_timeout_for(url: str) -> float:
    parsed = urllib.parse.urlparse(url)
    if parsed.path.rstrip("/").endswith("/updates"):
        raw = urllib.parse.parse_qs(parsed.query).get("timeout", ["30"])[0]
        try:
            return float(raw) + 15
        except ValueError:
            return 45
    return 40


_SSL_CONTEXT: ssl.SSLContext | None = None


def max_ssl_context() -> ssl.SSLContext:
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        context = ssl.create_default_context()
        if _EXTRA_CA.is_file():
            context.load_verify_locations(cafile=str(_EXTRA_CA))
        _SSL_CONTEXT = context
    return _SSL_CONTEXT


def urllib_transport(method: str, url: str, headers: dict, body: bytes | None):
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(
            request, timeout=socket_timeout_for(url), context=max_ssl_context()
        ) as response:
            return response.status, _decode(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, _decode(exc.read())


def _decode(raw: bytes):
    if not raw:
        return {}
    try:
        return json.loads(raw.decode())
    except json.JSONDecodeError:
        return raw
