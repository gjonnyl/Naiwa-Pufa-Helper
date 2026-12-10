import io
import json
from unittest.mock import Mock
from urllib.error import HTTPError

import pytest

from core.api_client import ApiClient, ApiError, AuthorizationError, Choice, Question, RateLimitError, account_hash
from core.signer import sign


QUESTION = Question("page#1", "题目", "multiple", (Choice("A", "甲"), Choice("B", "乙")),
                    account_id=account_hash("exam-account"))


class Response(io.BytesIO):
    status = 200


@pytest.fixture
def transport():
    opener = Mock()
    client = ApiClient("https://api.example.test/v1/", "license", "device", b"key",
                       opener=opener, clock=lambda: 1700000000, timeout=5)
    return client, opener


def test_http_200_request_and_response(transport):
    client, opener = transport
    opener.open.return_value = Response(b'{"answer":["A","B"]}')
    assert client.ask(QUESTION) == ("A", "B")
    request = opener.open.call_args.args[0]
    assert request.full_url == "https://api.example.test/v1/ask"
    assert request.method == "POST"
    assert opener.open.call_args.kwargs == {"timeout": 5}
    assert {key.lower(): value for key, value in request.header_items()} == {
        "content-type": "application/json", "accept": "application/json",
        "x-license-key": "license", "x-device-id": "device", "x-timestamp": "1700000000",
        "x-account-id": QUESTION.account_id,
        "x-sign": sign("1700000000", "device", "license", b"key"),
    }
    assert json.loads(request.data) == {
        "question": "题目", "type": "multiple",
        "options": [{"id": "A", "text": "甲"}, {"id": "B", "text": "乙"}],
    }


@pytest.mark.parametrize("code,reason", [
    ("INVALID_LICENSE", "无效"), ("LICENSE_EXPIRED", "过期"), ("DEVICE_LIMIT", "设备数"),
])
def test_http_403_returns_authorization_reason(transport, code, reason):
    client, opener = transport
    opener.open.side_effect = HTTPError(
        client.url, 403, "Forbidden", {}, io.BytesIO(json.dumps({"code": code}).encode())
    )
    with pytest.raises(AuthorizationError, match=reason) as error:
        client.ask(QUESTION)
    assert error.value.code == code


def test_http_403_handles_non_json(transport):
    client, opener = transport
    opener.open.side_effect = HTTPError(client.url, 403, "Forbidden", {}, io.BytesIO(b"HTML"))
    with pytest.raises(AuthorizationError, match="鉴权失败"):
        client.ask(QUESTION)


@pytest.mark.parametrize("headers,expected", [({}, 0), ({"Retry-After": "14"}, 14)])
def test_http_429_returns_retry_delay(transport, headers, expected):
    client, opener = transport
    opener.open.side_effect = HTTPError(
        client.url, 429, "Too Many Requests", headers, io.BytesIO()
    )
    with pytest.raises(RateLimitError) as error:
        client.ask(QUESTION)
    assert error.value.retry_after == expected


@pytest.mark.parametrize("body", [b'{"answer":["A","A"]}', b'{"answer":"C"}', b"bad json"])
def test_invalid_success_payload(transport, body):
    client, opener = transport
    opener.open.return_value = Response(body)
    with pytest.raises(ApiError):
        client.ask(QUESTION)


@pytest.mark.parametrize("body", [b'{"found":false}', b'{"answer":null}', b'{"answer":[]}'])
def test_http_200_explicit_bank_miss(transport, body):
    client, opener = transport
    opener.open.return_value = Response(body)
    assert client.ask(QUESTION) == ()
