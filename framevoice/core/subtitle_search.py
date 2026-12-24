"""字幕文本索引：C++ 倒排索引优先，纯 Python 倒排索引自动回退。

Unicode 归一化与 casefold 在 Python 侧完成，确保 C++ 与 Python 对同一个关键词
得到完全一致的匹配结果；原生实现负责倒排集合维护、候选行筛选和子串核验。
"""

from __future__ import annotations

import unicodedata
from typing import Iterable, Sequence

from .subtitles import Cue


def normalise_search_text(text: object, *, case_sensitive: bool = False) -> str:
    value = unicodedata.normalize("NFKC", str(text))
    return value if case_sensitive else value.casefold()


class _PythonSearchIndex:
    """无原生扩展时的倒排索引；按最稀有字符取候选，再核对完整子串。"""

    def __init__(self) -> None:
        self._texts: list[str] = []
        self._postings: dict[str, set[int]] = {}

    def set_texts(self, texts: Sequence[str]) -> None:
        self._texts = []
        self._postings = {}
        for row, text in enumerate(texts):
            self._texts.append(text)
            for ch in set(text):
                self._postings.setdefault(ch, set()).add(row)

    def update_text(self, index: int, text: str) -> None:
        if not (0 <= index < len(self._texts)):
            raise IndexError("search index row out of range")
        old = self._texts[index]
        for ch in set(old) - set(text):
            bucket = self._postings.get(ch)
            if bucket is not None:
                bucket.discard(index)
                if not bucket:
                    del self._postings[ch]
        for ch in set(text) - set(old):
            self._postings.setdefault(ch, set()).add(index)
        self._texts[index] = text

    def search(self, needle: str) -> list[int]:
        if not needle:
            return list(range(len(self._texts)))
        candidates: set[int] | None = None
        for ch in set(needle):
            bucket = self._postings.get(ch)
            if bucket is None:
                return []
            candidates = set(bucket) if candidates is None else candidates & bucket
            if not candidates:
                return []
        assert candidates is not None
        return sorted(row for row in candidates if needle in self._texts[row])


class SubtitleSearchIndex:
    """可增量更新的字幕搜索索引，供搜索框和状态筛选共同使用。"""

    def __init__(self, cues: Iterable[Cue] = (), *, case_sensitive: bool = False):
        self._case_sensitive = bool(case_sensitive)
        self._raw_texts: list[str] = []
        self._normalised_texts: list[str] = []
        self._python = _PythonSearchIndex()
        self._native = None
        self._backend = "python"
        self._init_native()
        initial = list(cues)
        if initial:
            self.rebuild(initial)

    def _init_native(self) -> None:
        try:
            from .media import _native as native_module

            factory = getattr(native_module, "SearchIndex", None)
            if factory is not None:
                candidate = factory()
                # 空查询立即验证对象可调用；旧版/损坏扩展会在这里回退。
                if list(candidate.search("")) == []:
                    self._native = candidate
                    self._backend = "cpp"
        except Exception:
            self._native = None
            self._backend = "python"

    @property
    def case_sensitive(self) -> bool:
        return self._case_sensitive

    @case_sensitive.setter
    def case_sensitive(self, value: bool) -> None:
        value = bool(value)
        if value == self._case_sensitive:
            return
        self._case_sensitive = value
        self._normalised_texts = [
            normalise_search_text(text, case_sensitive=value) for text in self._raw_texts
        ]
        self._rebuild_backend()

    @property
    def backend(self) -> str:
        return self._backend

    @property
    def count(self) -> int:
        return len(self._raw_texts)

    def _fall_back_to_python(self) -> None:
        self._native = None
        self._backend = "python"
        self._python.set_texts(self._normalised_texts)

    def _rebuild_backend(self) -> None:
        if self._native is not None:
            try:
                self._native.set_texts(self._normalised_texts)
                self._backend = "cpp"
                return
            except Exception:
                self._native = None
        self._backend = "python"
        self._python.set_texts(self._normalised_texts)

    def rebuild(self, cues: Iterable[Cue]) -> None:
        self._raw_texts = [str(cue.text) for cue in cues]
        self._normalised_texts = [
            normalise_search_text(text, case_sensitive=self._case_sensitive)
            for text in self._raw_texts
        ]
        self._rebuild_backend()

    def update_row(self, index: int, text: str) -> bool:
        """单行文本编辑的 O(1) 增量更新：不扫描整份字幕列表。"""
        if not (0 <= index < len(self._raw_texts)):
            return False
        raw = str(text)
        if self._raw_texts[index] == raw:
            return False
        normalised = normalise_search_text(raw, case_sensitive=self._case_sensitive)
        if self._native is not None:
            try:
                self._native.update_text(index, normalised)
            except Exception:
                self._raw_texts[index] = raw
                self._normalised_texts[index] = normalised
                self._fall_back_to_python()
                return True
        else:
            self._python.update_text(index, normalised)
        self._raw_texts[index] = raw
        self._normalised_texts[index] = normalised
        return True

    def update(self, cues: Iterable[Cue]) -> int:
        """行数不变时只更新变化行；插入/删除导致行号变化时自动重建。"""
        raw = [str(cue.text) for cue in cues]
        if len(raw) != len(self._raw_texts):
            self._raw_texts = raw
            self._normalised_texts = [
                normalise_search_text(text, case_sensitive=self._case_sensitive) for text in raw
            ]
            self._rebuild_backend()
            return len(raw)
        changed = [i for i, (old, new) in enumerate(zip(self._raw_texts, raw)) if old != new]
        if not changed:
            return 0
        normalised = {
            i: normalise_search_text(raw[i], case_sensitive=self._case_sensitive) for i in changed
        }
        if self._native is not None:
            try:
                for row in changed:
                    self._native.update_text(row, normalised[row])
            except Exception:
                self._raw_texts = raw
                self._normalised_texts = [
                    normalise_search_text(text, case_sensitive=self._case_sensitive) for text in raw
                ]
                self._fall_back_to_python()
                return len(changed)
        else:
            for row in changed:
                self._python.update_text(row, normalised[row])
        self._raw_texts = raw
        for row, text in normalised.items():
            self._normalised_texts[row] = text
        return len(changed)

    def search(self, query: str) -> list[int]:
        needle = normalise_search_text(query, case_sensitive=self._case_sensitive)
        if not needle:
            return list(range(len(self._raw_texts)))
        if self._native is not None:
            try:
                return [int(i) for i in self._native.search(needle)]
            except Exception:
                self._fall_back_to_python()
        return self._python.search(needle)
