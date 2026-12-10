"""HMAC-SHA256 signing for the configured answer service."""

import hashlib
import hmac
import os

try:
    from core._build_signing import MASK, PARTS
except ImportError:
    MASK, PARTS = b"", ()


def signing_key() -> bytes:
    value = os.getenv("NAIWA_SIGNING_KEY")
    if value:
        return value.encode("utf-8")
    if PARTS:
        return bytes(byte ^ MASK[index % len(MASK)] for index, byte in enumerate(b"".join(PARTS)))
    raise ValueError("缺少答题服务签名密钥，请设置 NAIWA_SIGNING_KEY。")


def sign(timestamp: str, device_id: str, license_key: str, key: bytes) -> str:
    message = f"{timestamp}{device_id}{license_key}".encode("utf-8")
    return hmac.new(key, message, hashlib.sha256).hexdigest()
