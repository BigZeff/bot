import pytest

from maxbot.config import load_settings
from maxbot.errors import ValidationError
from maxbot.storage import LocalStorage, S3Storage, build_storage


def test_local_storage_roundtrip_and_rejects_parent_path(tmp_path):
    storage = LocalStorage(tmp_path)
    key = storage.save(b"photo", "yard.jpg", "image/jpeg")
    assert storage.read(key) == b"photo"
    with pytest.raises(ValidationError):
        storage.read("../secret.txt")


def test_s3_storage_puts_object_without_leaking_secret():
    calls = []

    def transport(method, url, headers, body):
        calls.append((method, url, headers, body))
        return 200, {}

    storage = S3Storage(
        "https://s3.example",
        "appeals",
        "access",
        "super-secret-key",
        "us-east-1",
        transport,
    )
    key = storage.save(b"photo", "yard.jpg", "image/jpeg")
    method, url, headers, body = calls[0]
    assert method == "PUT"
    assert url.startswith("https://s3.example/appeals/")
    assert key in url
    assert body == b"photo"
    assert headers["Authorization"].startswith("AWS4-HMAC-SHA256")
    assert "super-secret-key" not in headers["Authorization"]
    settings = load_settings(
        {
            "S3_ENDPOINT": "https://s3.example",
            "S3_BUCKET": "appeals",
            "S3_ACCESS_KEY": "access",
            "S3_SECRET_KEY": "super-secret-key",
        }
    )
    assert isinstance(build_storage(settings, transport), S3Storage)
