import hashlib
import io
import json
from dataclasses import replace
from unittest.mock import Mock
from urllib.error import HTTPError

import pytest

from config import Config, committed_setting
from core.api_client import (
    ApiClient, ApiError, AuthorizationError, Choice, LocalAnswerBank, Question,
    account_hash, answer_client, check_for_update, newer_version, verify_test_mode,
)
from core.bing_search import search_url
from core.exam_worker import ExamWorker, Mode
from core.selectors import parse_question
from core.signer import sign


class Response(io.BytesIO):
    status = 200

    def __init__(self, payload):
        super().__init__(json.dumps(payload, ensure_ascii=False).encode())


@pytest.mark.parametrize("setting,text,previous,expected", [
    ("delay", "11451", 0.8, (10.0, False)),
    ("delay", "114514", 0.8, (0.8, True)),
    ("delay", "-4", 0.8, (0.1, False)),
    ("delay", "10.01", 0.8, (10.0, False)),
    ("skip_delay", "114514", 3.0, (10.0, False)),
    ("skip_delay", "0.01", 3.0, (0.1, False)),
    ("skip_delay", "Infinity", 3.0, (3.0, False)),
    ("submit_minutes", "0", 3, (1, False)),
    ("submit_minutes", "151", 3, (150, False)),
    ("submit_minutes", "unknown", 45, (45, False)),
])
def test_confirmed_settings(setting, text, previous, expected):
    assert committed_setting(setting, text, previous) == expected


def test_test_mode_requires_literal_authorization_and_signs_request(tmp_path, monkeypatch):
    opener = Mock()
    base = "https://example.test"
    opener.open.return_value = Response({"authorized": "true"})
    assert verify_test_mode(base, "fresh-code", "device", opener=opener, key=b"key") is None
    opener.open.return_value = Response({"authorized": True, "token": "session-key"})
    grant = verify_test_mode(base, "fresh-code", "device", opener=opener, key=b"key",
                             clock=lambda: 111)
    request = opener.open.call_args.args[0]
    headers = {key.lower(): val for key, val in request.header_items()}
    assert request.full_url == base + "/api/admin/verify-test-mode"
    assert json.loads(request.data) == {"code": "fresh-code"}
    assert headers["x-device-id"] == "device"
    assert headers["x-sign"] == sign("111", "device", "fresh-code", b"key")
    from core import api_client
    monkeypatch.setattr(api_client, "signing_key", lambda: b"key")
    assert isinstance(answer_client(Config("license", base), "device"), ApiClient)
    assert isinstance(answer_client(Config(), "device", session=grant,
                                    bank_path=tmp_path / "not-found"), LocalAnswerBank)
    assert "session-key" not in repr(grant)
    opener.open.return_value = Response({"success": True})
    assert grant._post("/api/admin/bank/reload", {}, opener=opener) == {"success": True}
    reload_request = opener.open.call_args.args[0]
    assert reload_request.get_header("Authorization") == "Bearer session-key"
    assert json.loads(reload_request.data) == {}


def test_http_status_must_be_200_to_authorize():
    opener = Mock()
    result = Response({"authorized": True})
    result.status = 201
    opener.open.return_value = result
    with pytest.raises(ApiError, match="201"):
        verify_test_mode("https://example.test", "code", "device", opener=opener, key=b"key")


def test_exam_account_is_hashed_and_only_hash_sent_in_header():
    exam = parse_question(json.dumps({
        "key": "page", "text": "题干", "kind": "single", "selected": [], "account": "唯一账号",
        "choices": [{"id": "A", "text": "甲"}, {"id": "B", "text": "乙"}],
    }))
    assert exam.account_id == hashlib.sha256("唯一账号".encode()).hexdigest() == account_hash("唯一账号")
    opener = Mock()
    opener.open.return_value = Response({"answer": "A"})
    client = ApiClient("https://example.test", "license", "device", b"key",
                       opener=opener)
    assert client.ask(exam) == ("A",)
    request = opener.open.call_args.args[0]
    assert {key.lower(): val for key, val in request.header_items()}["x-account-id"] == exam.account_id
    assert "唯一账号" not in request.data.decode()
    with pytest.raises(ApiError, match="未识别"):
        client.ask(replace(exam, account_id=""))
    opener.open.assert_called_once()


def test_403_account_binding_pauses_worker_and_allows_new_attempt():
    question = Question("page", "题干", "single", (Choice("A", "甲"), Choice("B", "乙")),
                        account_id=account_hash("current"))
    opener = Mock()
    client = ApiClient("https://example.test", "license", "device", b"key", opener=opener)
    opener.open.side_effect = HTTPError(
        client.url, 403, "Forbidden", {},
        Response({"detail": "该卡密已绑定其他考试账号"}),
    )
    with pytest.raises(AuthorizationError, match="原绑定账号") as error:
        client.ask(question)
    worker = ExamWorker()
    worker.start()
    pending = worker.scanned(worker.tick(), question)
    assert worker.replied(pending, error.value).kind == "authorization"
    assert worker.mode is Mode.IDLE
    worker.reset_credentials()
    worker.start()
    assert worker.scanned(worker.tick(), replace(question, account_id=account_hash("original"))).kind == "ask"


@pytest.mark.parametrize("remote,local,expected", [
    ("1.10.0", "1.9.0", True),
    ("v1.1.0", "1.1.0-rc.2", True),
    ("1.1.0-rc.10", "1.1.0-rc.2", True),
    ("1.1.0-rc.1", "1.1.0", False),
    ("1.1.0+build.3", "1.1.0+build.1", False),
    ("invalid", "1.1.0", False),
])
def test_version_comparison(remote, local, expected):
    assert newer_version(remote, local) is expected


def test_version_endpoint_and_optional_selection_search():
    opener = Mock()
    opener.open.return_value = Response({
        "version": "v1.2.0", "changelog": ["第一项", "第二项"],
        "download_url": "https://example.test/installer.exe?signature=value",
    })
    info = check_for_update("https://example.test", "1.1.0", opener=opener)
    assert info.version == "v1.2.0"
    assert info.changelog == "第一项\n第二项"
    request = opener.open.call_args.args[0]
    assert request.get_method() == "GET"
    assert request.full_url == "https://example.test/api/version"
    question = Question("page", "Full question", "single", (), search_text="selected fragment")
    assert search_url(question).endswith("q=selected+fragment")


def test_tagged_build_embeds_runtime_version_and_brand(tmp_path, monkeypatch):
    import config

    monkeypatch.setenv("GITHUB_REF_TYPE", "tag")
    monkeypatch.setenv("GITHUB_REF_NAME", "v1.2.3-rc.2")
    monkeypatch.setattr(config, "ASSETS", tmp_path)
    stamp = tmp_path / "app-version.txt"

    def invoke(args):
        assert stamp.read_text() == "1.2.3-rc.2"
        assert config.installed_version() == "1.2.3-rc.2"
        assert "--product-name=" + config.APP_NAME in args
        assert "--file-version=1.2.3" in args
        return 0

    monkeypatch.setattr(config.subprocess, "call", invoke)
    assert config.compile_windows(["main.py"]) == 0
    assert not stamp.exists()
