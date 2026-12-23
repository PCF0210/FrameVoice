"""FrameVoice `.fvproj` 项目文件：单文件 SQLite，持久化字幕、样式、译文缓存与对齐结果。"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .subtitles import Cue

SCHEMA_VERSION = 1


class SubtitleProjectError(Exception):
    """项目文件无法创建、读取或保存。"""


@dataclass(frozen=True)
class ProjectSnapshot:
    cues: tuple[Cue, ...]
    title: str = ""
    style_id: str = "classic"
    preview_style_id: str = "classic"
    translation_cache: tuple[dict[str, Any], ...] = ()
    word_alignment: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    updated_at: str = ""


class SubtitleProject:
    """SQLite 项目文档；事务写入保证崩溃时仍保留上一次完整快照。"""

    def __init__(self, path: str | os.PathLike, *, create: bool = True):
        self.path = Path(path).expanduser().resolve()
        existed = self.path.is_file()
        original_size = self.path.stat().st_size if existed else 0
        if not existed and not create:
            raise SubtitleProjectError(f"项目文件不存在：{self.path}")
        try:
            if create:
                self.path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(self.path), timeout=15.0)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=DELETE")
            version = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
            if version == 0 and original_size == 0:
                self._create_schema()
            elif version != SCHEMA_VERSION:
                self._conn.close()
                raise SubtitleProjectError(f"不支持的项目文件版本：{version}")
            else:
                self._verify_schema()
        except SubtitleProjectError:
            raise
        except (OSError, sqlite3.Error) as exc:
            try:
                self._conn.close()
            except Exception:
                pass
            raise SubtitleProjectError(f"无法打开项目文件：{exc}") from exc

    def _create_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cues (
                    position INTEGER PRIMARY KEY,
                    start_ms INTEGER NOT NULL,
                    end_ms INTEGER NOT NULL,
                    text TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS translation_cache (
                    cache_key TEXT PRIMARY KEY,
                    source_text TEXT NOT NULL,
                    translated_text TEXT NOT NULL,
                    target_language TEXT NOT NULL,
                    model TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                PRAGMA user_version = 1;
                """
            )

    def _verify_schema(self) -> None:
        tables = {row[0] for row in self._conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"meta", "cues", "translation_cache"}.issubset(tables):
            self._conn.close()
            raise SubtitleProjectError("不是有效的 FrameVoice 项目文件")

    def close(self) -> None:
        conn = getattr(self, "_conn", None)
        if conn is not None:
            conn.close()
            self._conn = None

    def __enter__(self) -> "SubtitleProject":
        return self

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        self.close()

    def save_snapshot(self, snapshot: ProjectSnapshot) -> None:
        updated_at = snapshot.updated_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
        meta = {
            "title": snapshot.title,
            "style_id": snapshot.style_id,
            "preview_style_id": snapshot.preview_style_id,
            "metadata": snapshot.metadata,
            "word_alignment": snapshot.word_alignment,
            "updated_at": updated_at,
        }
        try:
            with self._conn:
                self._conn.execute("DELETE FROM cues")
                self._conn.executemany(
                    "INSERT INTO cues(position, start_ms, end_ms, text) VALUES (?, ?, ?, ?)",
                    [(i, int(c.start_ms), int(c.end_ms), str(c.text)) for i, c in enumerate(snapshot.cues)],
                )
                self._conn.execute("DELETE FROM translation_cache")
                rows = []
                for entry in snapshot.translation_cache:
                    try:
                        rows.append((
                            str(entry["cache_key"]), str(entry["source_text"]), str(entry["translated_text"]),
                            str(entry["target_language"]), str(entry["model"]), float(entry.get("updated_at") or 0.0),
                        ))
                    except (KeyError, TypeError, ValueError):
                        continue
                self._conn.executemany(
                    """INSERT OR REPLACE INTO translation_cache
                       (cache_key, source_text, translated_text, target_language, model, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    rows,
                )
                for key, value in meta.items():
                    self._conn.execute(
                        "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, json.dumps(value, ensure_ascii=False)),
                    )
        except (sqlite3.Error, TypeError, ValueError) as exc:
            raise SubtitleProjectError(f"保存项目失败：{exc}") from exc

    def load_snapshot(self) -> ProjectSnapshot:
        try:
            meta: dict[str, Any] = {}
            for row in self._conn.execute("SELECT key, value FROM meta"):
                try:
                    meta[str(row["key"])] = json.loads(row["value"])
                except (TypeError, ValueError, json.JSONDecodeError):
                    meta[str(row["key"])] = row["value"]
            cues = tuple(
                Cue(int(row["start_ms"]), int(row["end_ms"]), str(row["text"]))
                for row in self._conn.execute("SELECT start_ms, end_ms, text FROM cues ORDER BY position")
            )
            cache = tuple(
                {
                    "cache_key": str(row["cache_key"]),
                    "source_text": str(row["source_text"]),
                    "translated_text": str(row["translated_text"]),
                    "target_language": str(row["target_language"]),
                    "model": str(row["model"]),
                    "updated_at": float(row["updated_at"]),
                }
                for row in self._conn.execute(
                    "SELECT cache_key, source_text, translated_text, target_language, model, updated_at FROM translation_cache ORDER BY updated_at"
                )
            )
            alignment = meta.get("word_alignment")
            metadata = meta.get("metadata")
            return ProjectSnapshot(
                cues=cues,
                title=str(meta.get("title") or self.path.stem),
                style_id=str(meta.get("style_id") or "classic"),
                preview_style_id=str(meta.get("preview_style_id") or "classic"),
                translation_cache=cache,
                word_alignment=alignment if isinstance(alignment, dict) else None,
                metadata=metadata if isinstance(metadata, dict) else {},
                updated_at=str(meta.get("updated_at") or ""),
            )
        except (sqlite3.Error, TypeError, ValueError) as exc:
            raise SubtitleProjectError(f"读取项目失败：{exc}") from exc


def load_project_snapshot(path: str | os.PathLike) -> ProjectSnapshot:
    with SubtitleProject(path, create=False) as project:
        return project.load_snapshot()


def save_project_snapshot(path: str | os.PathLike, snapshot: ProjectSnapshot) -> Path:
    target = Path(path).expanduser().resolve()
    with SubtitleProject(target, create=True) as project:
        project.save_snapshot(snapshot)
    return target
