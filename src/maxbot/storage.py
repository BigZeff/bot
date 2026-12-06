"""Файлы обращений: локальный каталог или S3-совместимое хранилище."""

from __future__ import annotations

import hashlib
import hmac
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from maxbot.errors import ValidationError


class LocalStorage:
    def __init__(self, root: str) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, data: bytes, filename: str, content_type: str) -> str:
        safe = _safe_name(filename)
        key = f"{uuid.uuid4().hex}-{safe}"
        target = self.root / key
        target.write_bytes(data)
        return key

    def read(self, key: str) -> bytes:
        safe = Path(key).name
        if safe != key or safe in {"", ".", ".."}:
            raise ValidationError("Некорректный ключ файла")
        path = self.root / safe
        if not path.is_file():
            raise ValidationError("Файл не найден")
        return path.read_bytes()


class S3Storage:
    """Загрузка по AWS Signature V4. Транспорт подменяется в тестах."""

    def __init__(self, endpoint: str, bucket: str, access_key: str, secret_key: str, region: str, transport) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.bucket = bucket
        self.access_key = access_key
        self.secret_key = secret_key
        self.region = region
        self.transport = transport

    def save(self, data: bytes, filename: str, content_type: str) -> str:
        key = f"{uuid.uuid4().hex}-{_safe_name(filename)}"
        url = f"{self.endpoint}/{quote(self.bucket)}/{quote(key)}"
        now = datetime.now(timezone.utc)
        headers = _signed_headers(
            "PUT",
            url,
            data,
            content_type or "application/octet-stream",
            self.access_key,
            self.secret_key,
            self.region,
            now,
        )
        status, _payload = self.transport("PUT", url, headers, data)
        if status >= 300:
            raise ValidationError("Хранилище не приняло файл")
        return key

    def read(self, key: str) -> bytes:
        if not key or "/" in key or ".." in key:
            raise ValidationError("Некорректный ключ файла")
        url = f"{self.endpoint}/{quote(self.bucket)}/{quote(key)}"
        now = datetime.now(timezone.utc)
        headers = _signed_headers("GET", url, b"", "application/octet-stream", self.access_key, self.secret_key, self.region, now)
        status, payload = self.transport("GET", url, headers, None)
        if status >= 300 or not isinstance(payload, (bytes, bytearray)):
            raise ValidationError("Не удалось прочитать файл")
        return bytes(payload)


def build_storage(settings, transport=None):
    if settings.s3_endpoint and settings.s3_bucket and settings.s3_access_key and settings.s3_secret_key:
        return S3Storage(
            settings.s3_endpoint,
            settings.s3_bucket,
            settings.s3_access_key,
            settings.s3_secret_key,
            settings.s3_region,
            transport,
        )
    return LocalStorage(settings.storage_dir)


def _safe_name(filename: str) -> str:
    cleaned = Path(filename or "file").name
    cleaned = "".join(char if char.isalnum() or char in "._-" else "_" for char in cleaned)
    return cleaned[:80] or "file"


def _signed_headers(method, url, body: bytes, content_type, access_key, secret_key, region, now: datetime) -> dict:
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(body).hexdigest()
    canonical_headers = (
        f"content-type:{content_type}\n"
        f"host:{parts.netloc}\n"
        f"x-amz-content-sha256:{payload_hash}\n"
        f"x-amz-date:{amz_date}\n"
    )
    signed = "content-type;host;x-amz-content-sha256;x-amz-date"
    canonical = "\n".join([method, parts.path or "/", "", canonical_headers, signed, payload_hash])
    scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()]
    )
    key = ("AWS4" + secret_key).encode()
    for part in (date_stamp, region, "s3", "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    signature = hmac.new(key, string_to_sign.encode(), hashlib.sha256).hexdigest()
    return {
        "Content-Type": content_type,
        "Host": parts.netloc,
        "X-Amz-Date": amz_date,
        "X-Amz-Content-Sha256": payload_hash,
        "Authorization": f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed}, Signature={signature}",
    }
