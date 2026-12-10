"""Synchronous /ask transport. The GUI calls it on a background thread."""

import hashlib
import http.client
import json
import re
import sys
import unicodedata
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from config import APP_VERSION, Config, app_dir
from core.signer import sign, signing_key


class ApiError(Exception):
    pass


class AuthorizationError(ApiError):
    def __init__(self, code: str = ""):
        self.code = code
        super().__init__({
            "INVALID_LICENSE": "卡密无效。",
            "LICENSE_EXPIRED": "卡密已过期。",
            "DEVICE_LIMIT": "卡密已达到设备数上限。",
            "ACCOUNT_MISMATCH": "该卡密已绑定其他考试账号。请切回原绑定账号，再点击开始答题。",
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
    locked: bool = False
    all_answered: bool = False
    exam_key: str = ""
    remaining_seconds: int | None = None
    account_id: str = ""
    search_text: str = ""


def account_hash(value: str) -> str:
    return hashlib.sha256(value.strip().encode("utf-8")).hexdigest() if value.strip() else ""


@dataclass(frozen=True)
class AnswerMatch:
    ids: tuple[str, ...]
    exact: bool


def normalize_loose(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().strip()
    text = re.sub(r"^(?:[【\[(](?:单选题|多选题|判断题)[】\])]\s*)", "", text)
    number = r"[0-9一二三四五六七八九十百]+"
    prefix = rf"第\s*{number}\s*题|(?:[a-h]|{number})(?:[、:)]|\.(?![0-9]))|\((?:[a-h]|{number})\)"
    text = re.sub(rf"^(?:{prefix})[\s.、:)]*", "", text)
    return "".join(char for char in text if char.isalnum())


def judgment(value: str) -> str:
    normalized = normalize_loose(value)
    if normalized in {"对", "正确", "是", "true"} or value.strip() == "√":
        return "对"
    if normalized in {"错", "错误", "否", "false"} or value.strip() == "×":
        return "错"
    return ""


def match_answer(question: Question, answer: tuple[str | Choice, ...]) -> AnswerMatch | None:
    if not answer or (question.kind not in ("multi", "multiple") and len(answer) != 1):
        return None
    ids = []
    exact = True
    for item in answer:
        label = item.text if isinstance(item, Choice) else item
        fallback = item.id if isinstance(item, Choice) else item
        normalized = normalize_loose(label)
        matches = [choice.id for choice in question.choices
                   if normalized and normalize_loose(choice.text) == normalized]
        if len(matches) > 1:
            return None
        if not matches:
            exact = False
            letter = unicodedata.normalize("NFKC", fallback).strip().upper()
            if question.kind in ("judge", "judgment") and judgment(fallback):
                matches = [choice.id for choice in question.choices
                           if judgment(choice.text) == judgment(fallback)]
            else:
                letter_match = re.match(r"^([A-H])(?:$|[.、:)])", letter)
                if letter_match:
                    matches = [choice.id for choice in question.choices
                               if choice.id.upper() == letter_match[1]]
        if len(matches) != 1 or matches[0] in ids:
            return None
        ids.append(matches[0])
    return AnswerMatch(tuple(ids), exact)


def _read_answer(value) -> tuple[str | Choice, ...]:
    if isinstance(value, (str, dict)):
        value = [value]
    if not isinstance(value, list):
        raise ValueError("Invalid answer")
    answer = []
    for item in value:
        if isinstance(item, str) and item.strip():
            answer.append(item.strip())
        elif isinstance(item, dict):
            text, choice_id = item.get("text", ""), item.get("id", "")
            if not isinstance(text, str) or not isinstance(choice_id, str) or not (text or choice_id):
                raise ValueError("Invalid answer option")
            answer.append(Choice(choice_id, text))
        else:
            raise ValueError("Invalid answer option")
    return tuple(answer)


class LocalAnswerBank:
    def __init__(self, path: Path | None = None):
        if path is None:
            roots = (app_dir(), Path(sys.argv[0]).resolve().parent, Path(__file__).resolve().parents[1])
            path = next((root / "tests" / "sample_bank.json" for root in roots
                         if (root / "tests" / "sample_bank.json").is_file()), None)
        self.answers = {}
        if path is not None:
            try:
                raw = json.loads(path.read_text(encoding="utf-8-sig"))
                if isinstance(raw, list):
                    raw = {row["question"]: row["answer"] for row in raw
                           if isinstance(row, dict) and isinstance(row.get("question"), str)
                           and "answer" in row}
                if isinstance(raw, dict):
                    self.answers = self._valid_entries(raw)
            except (OSError, ValueError):
                self.answers = {}

    @staticmethod
    def _valid_entries(raw: dict) -> dict:
        answers = {}
        ambiguous = set()
        for text, value in raw.items():
            key = normalize_loose(text)
            try:
                answer = _read_answer(value)
            except ValueError:
                continue
            if key and answer:
                if key in answers and answer != answers[key]:
                    ambiguous.add(key)
                answers[key] = answer
        return {key: answer for key, answer in answers.items() if key not in ambiguous}

    def ask(self, question: Question) -> tuple[str | Choice, ...]:
        return self.answers.get(normalize_loose(question.text), ())


def answer_client(config: Config, device: str, *, session: "TestSession | None" = None,
                  bank_path: Path | None = None):
    if session is not None:
        return LocalAnswerBank(bank_path)
    return ApiClient(config.api_base_url, config.license_key, device, signing_key())


def service_url(base_url: str, endpoint: str = "") -> str:
    url = urlsplit(base_url)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.password is not None or url.query or url.fragment
            or any(char.isspace() for char in base_url)):
        raise ValueError("请输入有效的 HTTPS 答题服务地址。")
    return base_url.rstrip("/") + endpoint


def ask_url(base_url: str) -> str:
    return service_url(base_url, "/ask")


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

    def ask(self, question: Question) -> tuple[str | Choice, ...]:
        if not question.account_id:
            raise ApiError("未识别到当前考试账号，请确认已登录后重试。")
        timestamp = str(int(self.clock()))
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-License-Key": self.license_key,
            "X-Device-Id": self.device,
            "X-Account-Id": question.account_id,
            "X-Timestamp": timestamp,
            "X-Sign": sign(timestamp, self.device, self.license_key, self.key),
        }
        request = Request(self.url, method="POST", headers=headers, data=json.dumps({
            "question": question.text,
            "type": {"multi": "multiple", "judge": "judgment"}.get(question.kind, question.kind),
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
                        code = _authorization_code(_read_json(error))
                    except (ApiError, OSError, http.client.HTTPException):
                        code = ""
                    raise AuthorizationError(code if isinstance(code, str) else "") from None
                if error.code == 429:
                    retry_after = error.headers.get("Retry-After") if error.headers else None
                    raise RateLimitError(_retry_after(retry_after)) from None
                raise ApiError(f"答题服务返回 HTTP {error.code}。") from None
        except (URLError, OSError, http.client.HTTPException):
            raise ApiError("无法连接答题服务或请求超时。") from None

        if payload.get("found") is False or ("answer" in payload and payload["answer"] in (None, "")):
            return ()
        try:
            answer = _read_answer(payload.get("answer"))
        except ValueError:
            raise ApiError("答题服务返回的选项无效。") from None
        if answer and match_answer(question, answer) is None:
            raise ApiError("答题服务返回的选项无效。")
        return answer



def _authorization_code(payload: dict) -> str:
    detail = payload.get("detail")
    data = detail if isinstance(detail, dict) else payload
    code = data.get("code", payload.get("code", ""))
    if code in ("ACCOUNT_MISMATCH", "ACCOUNT_BOUND", "ACCOUNT_ALREADY_BOUND",
                "LICENSE_ACCOUNT_MISMATCH", "ACCOUNT_BINDING_MISMATCH"):
        return "ACCOUNT_MISMATCH"
    if any(isinstance(message, str) and "绑定" in message and "账号" in message
           for message in (detail, data.get("message"), payload.get("message"))):
        return "ACCOUNT_MISMATCH"
    return code if isinstance(code, str) else ""


def _service_json(url: str, *, body: dict | None = None, headers=None,
                  opener=None, timeout: float = 12, allow_other_success: bool = False) -> dict:
    request_headers = {"Accept": "application/json", **(headers or {})}
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    request = Request(url, headers=request_headers,
                      data=None if body is None else json.dumps(body, ensure_ascii=False).encode())
    try:
        with (opener or build_opener(_RejectRedirects())).open(request, timeout=timeout) as response:
            if allow_other_success and response.status == 204:
                return {}
            if response.status != 200 and not (allow_other_success and 200 <= response.status < 300):
                raise ApiError(f"服务返回 HTTP {response.status}。")
            return _read_json(response)
    except HTTPError as error:
        with error:
            raise ApiError(f"服务返回 HTTP {error.code}。") from None
    except (URLError, OSError, http.client.HTTPException):
        raise ApiError("无法连接服务或请求超时。") from None


def _admin_headers(device: str, credential: str, key: bytes, clock) -> dict:
    timestamp = str(int(clock()))
    return {"X-Device-Id": device, "X-Timestamp": timestamp,
            "X-Sign": sign(timestamp, device, credential, key)}


@dataclass(frozen=True)
class TestSession:
    base_url: str
    device: str
    token: str = field(repr=False)
    code: str = field(repr=False)
    key: bytes = field(repr=False)

    def _post(self, route: str, payload: dict, opener=None) -> dict:
        body = dict(payload)
        headers = _admin_headers(self.device, self.token or self.code, self.key, time.time)
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        else:
            body["code"] = self.code
        result = _service_json(service_url(self.base_url, route), body=body,
                               headers=headers, opener=opener, allow_other_success=True)
        if result.get("success") is False or result.get("authorized") is False:
            raise ApiError("后端拒绝此维护操作。")
        return result

    def reload_bank(self) -> dict:
        return self._post("/api/admin/bank/reload", {})

    def sync_bank(self, questions: list[dict]) -> dict:
        return self._post("/api/admin/bank/sync", {"questions": questions})


def verify_test_mode(base_url: str, code: str, device: str, *, opener=None,
                     key: bytes | None = None, clock=time.time) -> TestSession | None:
    if not code.strip():
        return None
    base_url = service_url(base_url)
    key = signing_key() if key is None else key
    result = _service_json(service_url(base_url, "/api/admin/verify-test-mode"),
                           body={"code": code}, headers=_admin_headers(device, code, key, clock),
                           opener=opener)
    if result.get("authorized") is not True:
        return None
    token = result.get("token", result.get("session_token", ""))
    if not isinstance(token, str) or not token.isascii() or (token and not token.isprintable()):
        raise ApiError("后端返回的授权凭据无效。")
    return TestSession(base_url, device, token, "" if token else code, key)


@dataclass(frozen=True)
class UpdateInfo:
    version: str
    download_url: str
    changelog: str


def _version_key(value: str):
    match = re.fullmatch(
        r"v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
        r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?",
        value.strip(),
    )
    if match is None:
        return None
    major, minor, patch, suffix = match.groups()
    identifiers = tuple((0, int(part)) if part.isdigit() else (1, part)
                        for part in suffix.split(".")) if suffix else ()
    return int(major), int(minor), int(patch), suffix is None, identifiers


def newer_version(remote: str, local: str) -> bool:
    try:
        candidate, installed = _version_key(remote), _version_key(local)
    except (ValueError, AttributeError):
        return False
    return candidate is not None and installed is not None and candidate > installed


def check_for_update(base_url: str, current_version: str = APP_VERSION, *, opener=None) -> UpdateInfo | None:
    payload = _service_json(service_url(base_url, "/api/version"), opener=opener)
    version = payload.get("version", payload.get("latest_version"))
    download = payload.get("download_url")
    if not isinstance(version, str) or not newer_version(version, current_version):
        return None
    if not isinstance(download, str):
        raise ApiError("版本服务未提供下载地址。")
    parsed = urlsplit(download)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or any(char.isspace() for char in download)):
        raise ApiError("更新下载地址无效。")
    changelog = payload.get("changelog", "")
    if isinstance(changelog, list):
        changelog = "\n".join(item for item in changelog if isinstance(item, str))
    return UpdateInfo(version, download, changelog if isinstance(changelog, str) else "")
