import pytest

from maxbot.errors import MaxApiError
from maxbot.max_api import MaxClient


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


def test_send_file_falls_back_when_upload_is_unavailable():
    def transport(method, url, headers, body):
        return 500, {"message": "no uploads"}

    client = MaxClient("token", "https://platform-api2.max.ru", transport)
    assert client.send_file(10, "appeals.csv", b"a,b", "выгрузка") is False
