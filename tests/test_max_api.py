import base64
import hashlib
import json
import ssl
from pathlib import Path

import pytest

from maxbot.errors import MaxApiError
from maxbot.max_api import MaxClient, _EXTRA_CA, image_token, max_ssl_context, socket_timeout_for


def test_send_message_uses_authorization_header_and_keyboard():
    calls = []

    def transport(method, url, headers, body):
        calls.append((method, url, headers, body))
        return 200, {"message": {"body": {"mid": "1"}}}

    client = MaxClient("super-secret-token", "https://platform-api2.max.ru/", transport)
    client.send_message(
        10,
        "Привет",
        [[{"type": "callback", "text": "Да", "payload": "consent:yes"}]],
    )
    method, url, headers, body = calls[0]
    assert method == "POST"
    assert url.startswith("https://platform-api2.max.ru/messages?user_id=10")
    assert headers["Authorization"] == "super-secret-token"
    assert b"inline_keyboard" in body
    assert b"consent:yes" in body


def test_api_error_does_not_include_token():
    def transport(method, url, headers, body):
        return 401, {"message": "unauthorized"}

    client = MaxClient("super-secret-token", "https://platform-api2.max.ru", transport)
    with pytest.raises(MaxApiError) as caught:
        client.get_updates()
    assert "super-secret-token" not in str(caught.value)


def test_bundled_russian_root_matches_published_fingerprint():
    text = Path(_EXTRA_CA).read_text(encoding="utf-8")
    der = base64.b64decode("".join(line.strip() for line in text.splitlines() if not line.startswith("-----")))
    digest = hashlib.sha256(der).hexdigest()
    assert digest == "d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31"


def test_ssl_context_trusts_more_than_the_default_store():
    default = ssl.create_default_context()
    extra = max_ssl_context()
    assert extra.cert_store_stats()["x509_ca"] > default.cert_store_stats()["x509_ca"]
    assert extra is max_ssl_context()


def test_long_poll_socket_waits_longer_than_the_server_hold():
    assert socket_timeout_for("https://platform-api2.max.ru/updates?timeout=30&limit=100") == 45
    assert socket_timeout_for("https://platform-api2.max.ru/messages?user_id=1") == 40


def test_callback_answer_always_has_message_or_notification():
    calls = []

    def transport(method, url, headers, body):
        calls.append(json.loads(body.decode()))
        return 200, {}

    client = MaxClient("token", "https://platform-api2.max.ru", transport)
    client.answer_callback("cb-1")
    client.answer_callback(
        "cb-2",
        None,
        "Без согласия бот не примет обращение.",
        [[{"type": "callback", "text": "Согласен", "payload": "consent:yes"}]],
    )
    assert calls[0] == {"notification": ""}
    assert "notification" not in calls[1]
    assert calls[1]["message"]["text"].startswith("Без согласия")
    assert calls[1]["message"]["attachments"][0]["type"] == "inline_keyboard"
    assert calls[1]["message"]["attachments"][0]["payload"]["buttons"][0][0]["payload"] == "consent:yes"


def test_image_message_uses_upload_token_not_a_link():
    calls = []

    def transport(method, url, headers, body):
        calls.append((method, url, headers, body))
        if url.endswith("/uploads?type=image"):
            return 200, {"url": "https://iu.example/upload"}
        if url.startswith("https://iu.example"):
            return 200, {"photos": {"9": {"token": "img-token"}}}
        return 200, {}

    client = MaxClient("secret-token", "https://platform-api2.max.ru", transport)
    client.send_images(10, "По обращению дан ответ.", [("photo.jpg", b"\xff\xd8\xff")])
    upload = calls[1]
    assert upload[2]["Authorization"] == "secret-token"
    message = json.loads(calls[2][3].decode())
    assert message["attachments"] == [{"type": "image", "payload": {"token": "img-token"}}]
    assert "http" not in message["text"]
    assert image_token({"token": "plain"}) == "plain"


def test_image_upload_does_not_send_the_token_to_a_cleartext_url():
    calls = []

    def transport(method, url, headers, body):
        calls.append((url, headers))
        if "type=image" in url:
            return 200, {"url": "http://evil.example/upload"}
        return 200, {"token": "img-token"}

    client = MaxClient("secret-token", "https://platform-api2.max.ru", transport)
    with pytest.raises(MaxApiError):
        client.send_images(10, "Ответ", [("photo.jpg", b"\xff\xd8")])
    assert [url for url, _headers in calls] == [
        "https://platform-api2.max.ru/uploads?type=image",
    ]


def test_send_file_falls_back_when_upload_is_unavailable():
    def transport(method, url, headers, body):
        return 500, {"message": "no uploads"}

    client = MaxClient("token", "https://platform-api2.max.ru", transport)
    assert client.send_file(10, "appeals.csv", b"a,b", "выгрузка") is False
