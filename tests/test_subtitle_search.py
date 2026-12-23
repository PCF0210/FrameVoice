from __future__ import annotations

import sys

import pytest

from framevoice.core.subtitles import Cue
from framevoice.core.subtitle_search import SubtitleSearchIndex


def test_native_and_python_search_indexes_match_and_update_incrementally(monkeypatch):
    import framevoice.core.media as media_module

    cues = [
        Cue(0, 1000, "Straße ＡＢＣ"),
        Cue(1100, 2000, "Hello 世界"),
        Cue(2100, 3000, "world HELLO"),
        Cue(3100, 4000, "café e\u0301"),
    ]
    native_index = SubtitleSearchIndex(cues)
    monkeypatch.setattr(media_module, "_native", None)
    python_index = SubtitleSearchIndex(cues)
    assert python_index.backend == "python"
    # native_index 在 monkeypatch 前构造；有原生扩展时必须真正走 C++。
    if native_index.backend != "cpp":
        pytest.skip("C++ native extension not built")

    for query in ("", "STRASSE", "abc", "hello", "世界", "CAFÉ", "e\u0301", "不存在"):
        assert native_index.search(query) == python_index.search(query), query
    assert native_index.search("STRASSE") == [0]
    assert native_index.search("abc") == [0]  # NFKC 将全角 ABC 归一化
    assert native_index.search("hello") == [1, 2]

    changed = list(cues)
    changed[1] = Cue(1100, 2000, "世界 FrameVoice")
    changed[3] = Cue(3100, 4000, "new value")
    assert native_index.update(changed) == 2
    assert python_index.update(changed) == 2
    for query in ("hello", "framevoice", "CAFÉ", "new", "世界"):
        assert native_index.search(query) == python_index.search(query), query
    assert native_index.search("hello") == [2]

    replaced = changed[:2]
    native_index.update(replaced)
    python_index.update(replaced)
    assert native_index.search("world") == python_index.search("world") == []


def test_search_index_case_sensitive_and_nfkc_mode_switch():
    index = SubtitleSearchIndex([Cue(0, 1000, "Hello ｆrame"), Cue(1100, 2000, "HELLO")])
    assert index.search("hello") == [0, 1]
    assert index.search("frame") == [0]
    index.case_sensitive = True
    assert index.search("Hello") == [0]
    assert index.search("hello") == []
    assert index.search("HELLO") == [1]
    assert index.search("frame") == [0]


def test_native_extension_abi_and_version_match_current_python():
    import framevoice.core.media as media_module

    if media_module._native is None:
        pytest.skip("C++ native extension not built for this Python ABI")
    assert str(media_module._native.native_version()) == media_module.EXPECTED_NATIVE_VERSION
    assert int(media_module._native.native_abi()) == int(sys.hexversion)
    assert media_module.EXPECTED_NATIVE_VERSION == "1.3.0"
