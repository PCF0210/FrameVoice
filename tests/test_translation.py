from __future__ import annotations

import json
import threading

import pytest

from framevoice.core.subtitles import Cue
from framevoice.core.translation import (
    DEFAULT_TRANSLATION_ENDPOINT,
    DEFAULT_TRANSLATION_MODEL,
    TRANSLATION_MODELS,
    TranslationCache,
    TranslationCancelled,
    TranslationError,
    get_translation_model,
    request_translations,
    translate_cues,
)


def _reply_translations(request, *, prefix="[EN] "):
    data = json.loads(request["body"].decode("utf-8"))
    user_items = json.loads(data["messages"][1]["content"])
    translations = [{"id": item["id"], "text": prefix + item["text"]} for item in user_items]
    content = json.dumps({"translations": translations}, ensure_ascii=False)
    return 200, {"choices": [{"message": {"content": content}}]}, {}


def test_translate_cues_batches_and_preserves_timings(asr_server):
    asr_server["handler"] = _reply_translations
    cues = [Cue(0, 1000, "第一句"), Cue(1100, 2000, "Second"), Cue(2100, 3000, "第三句")]
    secret = "sk-translate-secret-123456789"
    translated = translate_cues(
        cues,
        target_language="en",
        api_key=secret,
        batch_size=2,
        endpoint=asr_server["url"],
        model="test-chat-model",
    )
    assert [c.text for c in translated] == ["[EN] 第一句", "[EN] Second", "[EN] 第三句"]
    assert [(c.start_ms, c.end_ms) for c in translated] == [(c.start_ms, c.end_ms) for c in cues]
    assert len(asr_server["requests"]) == 2
    for request in asr_server["requests"]:
        headers = {k.lower(): v for k, v in request["headers"].items()}
        assert headers["authorization"] == f"Bearer {secret}"
        body = json.loads(request["body"].decode("utf-8"))
        assert body["model"] == "test-chat-model"
        assert body["temperature"] == 0
        assert "English" in body["messages"][0]["content"]

    bilingual = translate_cues(
        cues[:2],
        target_language="en",
        api_key=secret,
        mode="bilingual",
        endpoint=asr_server["url"],
    )
    assert bilingual[0].text == "第一句\n[EN] 第一句"
    assert bilingual[1].text == "Second\n[EN] Second"
    assert [(c.start_ms, c.end_ms) for c in bilingual] == [(0, 1000), (1100, 2000)]


def test_translation_accepts_fenced_json_and_preserves_line_breaks(asr_server):
    def responder(_request):
        content = '```json\n{"translations":[{"id":0,"text":"Line one\\nLine two"}]}\n```'
        return 200, {"choices": [{"message": {"content": content}}]}, {}

    asr_server["handler"] = responder
    result = request_translations(
        ["第一行\n第二行"], target_language="English", api_key="sk-test-key-abcdef", endpoint=asr_server["url"],
    )
    assert result == ["Line one\nLine two"]


def test_translation_rejects_missing_or_duplicate_ids(asr_server):
    def bad_responder(_request):
        content = json.dumps({"translations": [{"id": 0, "text": "only one"}]})
        return 200, {"choices": [{"message": {"content": content}}]}, {}

    asr_server["handler"] = bad_responder
    with pytest.raises(TranslationError, match="编号"):
        request_translations(
            ["one", "two"], target_language="en", api_key="sk-test-key-abcdef", endpoint=asr_server["url"],
        )


def test_translation_http_error_redacts_api_key(asr_server):
    secret = "sk-very-secret-translation-key-987654"

    def error_responder(_request):
        return 401, {"error": {"message": f"invalid credential {secret} for Authorization: Bearer {secret}"}}, {}

    asr_server["handler"] = error_responder
    with pytest.raises(TranslationError) as caught:
        request_translations(
            ["hello"], target_language="en", api_key=secret, endpoint=asr_server["url"],
        )
    message = str(caught.value)
    assert secret not in message
    assert "HTTP 401" in message


def test_translation_validates_target_and_key_without_requests(asr_server):
    with pytest.raises(TranslationError, match="语言"):
        request_translations(["hello"], target_language="unknown", api_key="x", endpoint=asr_server["url"])
    with pytest.raises(TranslationError, match="API Key"):
        request_translations(["hello"], target_language="en", api_key="  ", endpoint=asr_server["url"])
    assert not asr_server["requests"]


def test_current_deepseek_models_and_defaults(monkeypatch):
    monkeypatch.delenv("FRAMEVOICE_TRANSLATION_MODEL", raising=False)
    assert DEFAULT_TRANSLATION_MODEL == "deepseek-flash"
    assert get_translation_model() == "deepseek-flash"
    assert DEFAULT_TRANSLATION_ENDPOINT == "https://api.deepseek.com/chat/completions"
    assert [model_id for model_id, _label in TRANSLATION_MODELS] == ["deepseek-flash", "deepseek-v4-pro"]
    monkeypatch.setenv("FRAMEVOICE_TRANSLATION_MODEL", "deepseek-v4-pro")
    assert get_translation_model() == "deepseek-v4-pro"


def test_translation_cache_deduplicates_and_only_requests_missing_text(asr_server):
    asr_server["handler"] = _reply_translations
    secret = "sk-cache-test-key-123456789"
    cache = TranslationCache()
    cues = [Cue(0, 1000, "same"), Cue(1000, 2000, "same"), Cue(2000, 3000, "unique")]
    first = translate_cues(
        cues, target_language="en", api_key=secret, batch_size=1,
        endpoint=asr_server["url"], model="cache-model", cache=cache,
    )
    assert [c.text for c in first] == ["[EN] same", "[EN] same", "[EN] unique"]
    assert len(cache) == 2
    assert len(asr_server["requests"]) == 2  # 重复的 same 只请求一次

    asr_server["requests"].clear()
    second = translate_cues(
        cues, target_language="en", api_key=secret, batch_size=1,
        endpoint=asr_server["url"], model="cache-model", cache=cache,
    )
    assert [c.text for c in second] == [c.text for c in first]
    assert asr_server["requests"] == []

    extended = cues + [Cue(3000, 4000, "only new")]
    third = translate_cues(
        extended, target_language="en", api_key=secret,
        endpoint=asr_server["url"], model="cache-model", cache=cache,
    )
    assert len(asr_server["requests"]) == 1
    payload = json.loads(asr_server["requests"][0]["body"].decode("utf-8"))
    assert [item["text"] for item in json.loads(payload["messages"][1]["content"])] == ["only new"]
    assert third[-1].text == "[EN] only new"


def test_translation_cancel_and_failure_keep_completed_batches_cached(asr_server):
    secret = "sk-partial-cache-key-123456"
    cancel_event = threading.Event()
    cache = TranslationCache()

    def progress(done, _total):
        if done == 1:
            cancel_event.set()

    asr_server["handler"] = _reply_translations
    with pytest.raises(TranslationCancelled):
        translate_cues(
            [Cue(0, 1000, "one"), Cue(1000, 2000, "two")], target_language="en",
            api_key=secret, batch_size=1, endpoint=asr_server["url"], model="cancel-model",
            cache=cache, progress=progress, cancel_event=cancel_event,
        )
    assert len(cache) == 1 and len(asr_server["requests"]) == 1

    # 模拟第二批失败：首批仍在缓存，恢复后只请求第二批。
    cache2 = TranslationCache()
    asr_server["requests"].clear()
    calls = {"count": 0}

    def flaky(request):
        calls["count"] += 1
        if calls["count"] == 2:
            return 503, {"error": {"message": "busy"}}, {}
        return _reply_translations(request)

    asr_server["handler"] = flaky
    with pytest.raises(TranslationError):
        translate_cues(
            [Cue(0, 1000, "alpha"), Cue(1000, 2000, "beta")], target_language="en",
            api_key=secret, batch_size=1, endpoint=asr_server["url"], model="partial-model", cache=cache2,
            max_retries=0,
        )
    assert len(cache2) == 1
    asr_server["requests"].clear()
    asr_server["handler"] = _reply_translations
    resumed = translate_cues(
        [Cue(0, 1000, "alpha"), Cue(1000, 2000, "beta")], target_language="en",
        api_key=secret, batch_size=1, endpoint=asr_server["url"], model="partial-model", cache=cache2,
    )
    assert [c.text for c in resumed] == ["[EN] alpha", "[EN] beta"]
    assert len(asr_server["requests"]) == 1
    payload = json.loads(asr_server["requests"][0]["body"].decode("utf-8"))
    assert [item["text"] for item in json.loads(payload["messages"][1]["content"])] == ["beta"]


def test_translation_auto_retry_recovers_503_and_429_and_skips_401(asr_server):
    secret = "sk-retry-test-key-123456"
    # 1) 第一次 503 后恢复成功（translate_cues 默认 max_retries=2）
    calls = {"n": 0}

    def once_503(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return 503, {"error": {"message": "busy"}}, {}
        return _reply_translations(req)

    asr_server["handler"] = once_503
    cues = [Cue(0, 1000, "hello world")]
    out = translate_cues(cues, target_language="en", api_key=secret, endpoint=asr_server["url"], retry_base_delay=0)
    assert out[0].text == "[EN] hello world"
    assert len(asr_server["requests"]) == 2

    # 2) 429 + Retry-After=0 自动重试成功
    asr_server["requests"].clear()
    calls["n"] = 0

    def once_429(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return 429, {"error": {"message": "rate limit"}}, {"Retry-After": "0"}
        return _reply_translations(req)

    asr_server["handler"] = once_429
    out = translate_cues(cues, target_language="en", api_key=secret, endpoint=asr_server["url"])
    assert out[0].text == "[EN] hello world"
    assert len(asr_server["requests"]) == 2

    # 3) 401 / 400 属确定拒绝，绝不自动重发
    for code in (401, 400):
        asr_server["requests"].clear()
        asr_server["handler"] = lambda req, c=code: (c, {"error": {"message": "nope"}}, {})
        with pytest.raises(TranslationError):
            translate_cues(cues, target_language="en", api_key=secret, endpoint=asr_server["url"])
        assert len(asr_server["requests"]) == 1


def test_translation_cancel_interrupts_inflight_http(asr_server):
    import time

    def slow(req):
        time.sleep(2.0)
        return _reply_translations(req)

    asr_server["handler"] = slow
    cancel = threading.Event()
    timer = threading.Timer(0.15, cancel.set)
    t0 = time.monotonic()
    timer.start()
    try:
        with pytest.raises(TranslationCancelled):
            translate_cues(
                [Cue(0, 1000, "wait for me")], target_language="en", api_key="sk-test-key-abcdef",
                endpoint=asr_server["url"], cancel_event=cancel, max_retries=0, timeout=10.0,
            )
    finally:
        timer.cancel()
    assert time.monotonic() - t0 < 1.2, "cancel should interrupt caller promptly, not wait for full HTTP response"
