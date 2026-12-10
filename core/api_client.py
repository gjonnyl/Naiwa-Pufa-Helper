"""Synchronous /ask transport. The GUI calls it on a background thread."""

import http.client
import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from core.signer import sign


class ApiError(Exception):
    pass


class AuthorizationError(ApiError):
    def __init__(self, code: str = ""):
        self.code = code
        super().__init__({
            "INVALID_LICENSE": "卡密无效。",
            "LICENSE_EXPIRED": "卡密已过期。",
            "DEVICE_LIMIT": "卡密已达到设备数上限。",
        }.get(code, "鉴权失败，请检查卡密有效期和绑定设备。"))


class RateLimitError(ApiError):
    def __init__(self, retry_after: float = 0):
        self.retry_after = retry_after
        super().__init__("答题服务限流。")


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class Choice:
    id: str
    text: str


@dataclass(frozen=True)
class Question:
    page_key: str
    text: str
    kind: str
    choices: tuple[Choice, ...]
    selected: tuple[str, ...] = ()


def ask_url(base_url: str) -> str:
    url = urlsplit(base_url)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.password is not None or url.query or url.fragment
            or any(char.isspace() for char in base_url)):
        raise ValueError("请输入有效的 HTTPS 答题服务地址。")
    return base_url.rstrip("/") + "/ask"


def _retry_after(value: str | None) -> float:
    if value is None:
        return 0
    try:
        return max(0.0, float(int(value)))
    except (ValueError, OverflowError):
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                return 0
            return max(0, (retry_at - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return 0


def _read_json(response) -> dict:
    data = response.read(65537)
    if len(data) > 65536:
        raise ApiError("答题服务响应过大。")
    try:
        value = json.loads(data)
    except (UnicodeError, ValueError):
        raise ApiError("答题服务返回了无效的 JSON。") from None
    if not isinstance(value, dict):
        raise ApiError("答题服务响应格式无效。")
    return value


class ApiClient:
    def __init__(self, base_url: str, license_key: str, device: str, key: bytes,
                 *, opener=None, clock=time.time, timeout: float = 12):
        if not license_key or not license_key.isascii() or not license_key.isprintable():
            raise ValueError("卡密须为可打印 ASCII 字符。")
        self.url = ask_url(base_url)
        self.license_key = license_key
        self.device = device
        self.key = key
        self.opener = opener if opener is not None else build_opener(_RejectRedirects())
        self.clock = clock
        self.timeout = timeout

    def ask(self, question: Question) -> tuple[str, ...]:
        timestamp = str(int(self.clock()))
        request = Request(self.url, method="POST", headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-License-Key": self.license_key,
            "X-Device-Id": self.device,
            "X-Timestamp": timestamp,
            "X-Sign": sign(timestamp, self.device, self.license_key, self.key),
        }, data=json.dumps({
            "question": question.text,
            "type": question.kind,
            "options": [{"id": choice.id, "text": choice.text} for choice in question.choices],
        }, ensure_ascii=False).encode("utf-8"))
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                if response.status != 200:
                    raise ApiError(f"答题服务返回 HTTP {response.status}。")
                payload = _read_json(response)
        except HTTPError as error:
            with error:
                if error.code == 403:
                    try:
                        code = _read_json(error).get("code", "")
                    except (ApiError, OSError, http.client.HTTPException):
                        code = ""
                    raise AuthorizationError(code if isinstance(code, str) else "") from None
                if error.code == 429:
                    retry_after = error.headers.get("Retry-After") if error.headers else None
                    raise RateLimitError(_retry_after(retry_after)) from None
                raise ApiError(f"答题服务返回 HTTP {error.code}。") from None
        except (URLError, OSError, http.client.HTTPException):
            raise ApiError("无法连接答题服务或请求超时。") from None

        answer = payload.get("answer")
        if isinstance(answer, str):
            answer = [answer]
        valid = {choice.id for choice in question.choices}
        if (not isinstance(answer, list) or not answer
                or any(not isinstance(item, str) or item not in valid for item in answer)
                or len(set(answer)) != len(answer)
                or (question.kind != "multiple" and len(answer) != 1)):
            raise ApiError("答题服务返回的选项无效。")
        return tuple(answer)
