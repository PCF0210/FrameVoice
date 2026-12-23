from __future__ import annotations

import json

import pytest

from framevoice.core.subtitles import Cue
from framevoice.core.translation import (
    TranslationError,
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
