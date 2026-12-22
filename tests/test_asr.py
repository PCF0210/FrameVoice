from __future__ import annotations

import json
import socket
import time
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest

from framevoice.core.asr import (
    ASRFailure,
    ASRResult,
    _http_failure,
    build_multipart,
    request_asr,
)
from tests.conftest import header

TEST_KEY = "sk-test-key-not-a-real-secret"
FAKE_WAV = b"RIFF\x00\x00\x00\x00WAVEfmt fake-wav-payload"


def test_build_multipart_fields_and_bytes():
    body, boundary = build_multipart(FAKE_WAV, filename="C:\\secret\\原始视频 01.wav", boundary="BOUNDARY-X")
    assert boundary == "BOUNDARY-X"
    assert body.startswith(b"--BOUNDARY-X\r\n")
    assert body.endswith(b"\r\n--BOUNDARY-X--\r\n")
    assert b'name="file"' in body
    filename_part = body.split(b'filename="', 1)[1].split(b'"', 1)[0]
    assert filename_part.isascii()
    assert filename_part.endswith(b".wav")
    # 原始路径 / 中文文件名不能进请求
    assert "secret".encode() not in body
    assert "原始".encode() not in body
    assert FAKE_WAV in body
    assert b"Content-Type: audio/wav" in body


def test_request_success_headers_path_and_validation(asr_server):
    def responder(req):
        return 200, {
            "request_id": "req-123",
            "text": "你好，世界。",
            "duration_ms": 1234,
            "extra_field": "tolerated",
        }, {}

    asr_server["handler"] = responder
    result = request_asr(FAKE_WAV, api_key=TEST_KEY, endpoint=asr_server["url"], timeout=5)
    assert isinstance(result, ASRResult)
    assert (result.text, result.duration_ms, result.request_id) == ("你好，世界。", 1234, "req-123")
    assert result.http_status == 200
    assert result.elapsed_ms >= 0

    req = asr_server["requests"][0]
    assert req["path"] == "/v1/tools/asr"
    assert header(req, "Authorization") == f"Bearer {TEST_KEY}"
    content_type = header(req, "Content-Type")
    assert content_type.startswith("multipart/form-data; boundary=")
    assert b'name="file"' in req["body"]
    assert FAKE_WAV in req["body"]
    assert header(req, "User-Agent").startswith("FrameVoice-ASR/")


@pytest.mark.parametrize(
    "status,kind,uncertain,retryable",
    [
        (400, "bad_request", False, False),
        (401, "auth", False, False),
        (402, "balance", False, False),
        (403, "forbidden", False, False),
        (408, "upload_timeout", False, True),
        (413, "too_large", False, False),
        (422, "invalid_request", False, False),
        (429, "rate_limit", False, True),
        (503, "server_busy", False, True),
        (500, "server_uncertain", True, False),
        (502, "server_uncertain", True, False),
        (504, "server_uncertain", True, False),
    ],
)
def test_http_error_classification_and_canary_redaction(asr_server, status, kind, uncertain, retryable):
    def responder(req):
        return status, {
            "error": {
                "message": "server detail sk-CANARY-ERROR-123456 Authorization: Bearer shouldnotleak",
                "type": "fake_error",
                "code": f"code-{status}",
            }
        }, {}

    asr_server["handler"] = responder
    with pytest.raises(ASRFailure) as info:
        request_asr(FAKE_WAV, api_key=TEST_KEY, endpoint=asr_server["url"], timeout=5)
    exc = info.value
    assert exc.status == status
    assert exc.kind == kind
    assert exc.uncertain is uncertain
    assert exc.retryable is retryable
    assert "error" in exc.top_level_keys
    assert "CANARY" not in str(exc)
    assert "shouldnotleak" not in (exc.detail or "")
    assert len(exc.detail) <= 240
    assert exc.error_code == f"code-{status}"


@pytest.mark.parametrize(
    "payload",
    [
        b"not json at all",
        json.dumps(["a", "list"]).encode(),
        json.dumps({"text": "missing id", "duration_ms": 1}).encode(),
        json.dumps({"text": 12, "request_id": "id", "duration_ms": 1}).encode(),
        json.dumps({"text": "ok", "request_id": "id", "duration_ms": True}).encode(),
        json.dumps({"text": "ok", "request_id": "id", "duration_ms": -1}).encode(),
    ],
)
def test_success_200_with_invalid_shape_is_uncertain(asr_server, payload):
    asr_server["handler"] = lambda req: (200, payload, {})
    with pytest.raises(ASRFailure) as info:
        request_asr(FAKE_WAV, api_key=TEST_KEY, endpoint=asr_server["url"], timeout=5)
    exc = info.value
    assert exc.status == 200
    assert exc.kind == "invalid_response"
    assert exc.uncertain is True
    assert exc.retryable is False


def test_read_timeout_is_uncertain(asr_server):
    def slow(req):
        time.sleep(0.35)
        return 200, {"request_id": "too-late", "text": "late", "duration_ms": 1}, {}

    asr_server["handler"] = slow
    started = time.perf_counter()
    with pytest.raises(ASRFailure) as info:
        request_asr(FAKE_WAV, api_key=TEST_KEY, endpoint=asr_server["url"], timeout=0.05)
    assert info.value.uncertain is True
    assert info.value.kind in {"timeout_uncertain", "network_uncertain"}
    assert time.perf_counter() - started < 2


def test_connection_refused_is_not_treated_as_success():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    with pytest.raises(ASRFailure) as info:
        request_asr(
            FAKE_WAV, api_key=TEST_KEY,
            endpoint=f"http://127.0.0.1:{port}/v1/tools/asr", timeout=0.5,
        )
    exc = info.value
    assert exc.kind in {"network_not_sent", "network_uncertain", "timeout_uncertain"}
    assert "sk-test-key" not in str(exc)


def test_connection_refused_before_send_is_retryable_not_uncertain(monkeypatch):
    import urllib.error

    import framevoice.core.asr as asr_module

    def boom(*args, **kwargs):
        raise urllib.error.URLError(ConnectionRefusedError("refused by test"))

    monkeypatch.setattr(asr_module.urllib.request, "urlopen", boom)
    with pytest.raises(ASRFailure) as info:
        request_asr(FAKE_WAV, api_key=TEST_KEY, endpoint="https://example.invalid/asr", timeout=1)
    assert info.value.kind == "network_not_sent"
    assert info.value.retryable is True
    assert info.value.uncertain is False


def test_retry_after_accepts_seconds_and_http_date():
    seconds = _http_failure(429, b"{}", {"Retry-After": "2.5"})
    assert seconds.retryable is True and seconds.retry_after_s == 2.5
    capped = _http_failure(503, b"{}", {"Retry-After": "600"})
    assert capped.retry_after_s == 60.0
    future = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=30), usegmt=True)
    dated = _http_failure(429, b"{}", {"Retry-After": future})
    assert dated.retry_after_s is not None and 20 <= dated.retry_after_s <= 31
    invalid = _http_failure(429, b"{}", {"Retry-After": "not a date"})
    assert invalid.retry_after_s is None
