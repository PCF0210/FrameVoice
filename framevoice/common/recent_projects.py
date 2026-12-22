"""最近字幕项目持久化（保存在本机用户数据目录，不进入仓库）。"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path


@dataclass(frozen=True)
class RecentProject:
    name: str
    media_path: str
    srt_path: str
    txt_path: str = ""
    cue_count: int = 0
    updated_at: str = ""
    mode: str = "manual"  # manual | recognition


class RecentProjectStore:
    def __init__(self, path: str | os.PathLike, max_items: int = 12):
        self.path = Path(path)
        self.max_items = max(1, int(max_items))

    def list(self) -> list[RecentProject]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != 1:
                return []
            raw = data.get("projects", [])
            result: list[RecentProject] = []
            for item in raw:
                if not isinstance(item, dict):
                    continue
                result.append(RecentProject(
                    name=str(item.get("name", "")),
                    media_path=str(item.get("media_path", "")),
                    srt_path=str(item.get("srt_path", "")),
                    txt_path=str(item.get("txt_path", "")),
                    cue_count=int(item.get("cue_count", 0) or 0),
                    updated_at=str(item.get("updated_at", "")),
                    mode=str(item.get("mode", "manual")),
                ))
            return result[: self.max_items]
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
            return []

    def _write(self, items: list[RecentProject]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "projects": [asdict(p) for p in items[: self.max_items]]}
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, self.path)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def add(
        self, *, name: str, media_path: str, srt_path: str, txt_path: str = "",
        cue_count: int = 0, mode: str = "manual",
    ) -> RecentProject:
        key = os.path.normcase(os.path.abspath(str(srt_path)))
        project = RecentProject(
            name=str(name), media_path=str(media_path), srt_path=str(srt_path),
            txt_path=str(txt_path or ""), cue_count=int(cue_count),
            updated_at=datetime.now().astimezone().isoformat(timespec="seconds"),
            mode=str(mode),
        )
        items = [
            p for p in self.list()
            if os.path.normcase(os.path.abspath(p.srt_path)) != key
        ]
        items.insert(0, project)
        self._write(items)
        return project

    def remove(self, srt_path: str) -> None:
        key = os.path.normcase(os.path.abspath(str(srt_path)))
        items = [p for p in self.list() if os.path.normcase(os.path.abspath(p.srt_path)) != key]
        self._write(items)
