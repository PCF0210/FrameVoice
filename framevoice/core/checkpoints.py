"""SQLite 任务检查点：片段级进度、attempts 审计、artifacts 分别记账与恢复。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

from ..common.config import get_data_dir
from ..common.security import redact_text
from .media import Pause

SCHEMA_VERSION = 1
JOB_STATUSES = (
    "waiting", "running", "needs_confirmation", "paused", "failed", "partial", "done",
)
CHUNK_STATUSES = ("pending", "in_flight", "done", "uncertain")
ATTEMPT_STATES = ("in_flight", "success", "definite_failure", "uncertain")
ARTIFACT_STATES = ("pending", "writing", "done", "failed", "not_required")
ARTIFACT_KINDS = ("srt", "txt")


class CheckpointError(Exception):
    pass


class CheckpointStateError(CheckpointError):
    pass


class CheckpointDatabaseError(CheckpointError):
    pass


_SQLITE_CORRUPT = 11
_SQLITE_NOTADB = 26


def _is_corruption_error(exc: sqlite3.DatabaseError) -> bool:
    """只把确实像损坏 / 非数据库的错误当作可隔离；锁库、只读、磁盘错误不隔离。"""
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int):
        return (code & 0xFF) in {_SQLITE_CORRUPT, _SQLITE_NOTADB}
    message = str(exc).lower()
    return "malformed" in message or "not a database" in message


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class JobRow:
    id: str
    source_path: str
    source_size: int
    source_mtime_ns: int
    audio_duration_ms: int
    video_duration_ms: int | None
    status: str
    pause_reason: str
    last_error: str
    config: dict[str, Any]
    plan_version: str
    aligner_name: str
    aligner_version: int
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class ChunkRow:
    job_id: str
    idx: int
    start_ms: int
    end_ms: int
    effective_end_ms: int | None
    pauses: tuple[Pause, ...]
    status: str
    text: str | None
    duration_ms: int | None
    request_id: str | None
    error: str
    attempt_count: int


@dataclass(frozen=True)
class ArtifactRow:
    job_id: str
    kind: str
    required: bool
    state: str
    planned_path: str
    error: str
    updated_at: str


@dataclass(frozen=True)
class AttemptRow:
    id: str
    job_id: str
    chunk_idx: int
    attempt_no: int
    state: str
    started_at: str
    finished_at: str | None
    http_status: int | None
    request_id: str | None
    error_kind: str
    error_message: str


_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    source_path TEXT NOT NULL,
    source_size INTEGER NOT NULL,
    source_mtime_ns INTEGER NOT NULL,
    audio_duration_ms INTEGER NOT NULL,
    video_duration_ms INTEGER,
    status TEXT NOT NULL,
    pause_reason TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    config_json TEXT NOT NULL,
    plan_version TEXT NOT NULL,
    aligner_name TEXT NOT NULL,
    aligner_version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    start_ms INTEGER NOT NULL,
    end_ms INTEGER NOT NULL,
    effective_end_ms INTEGER,
    pauses_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    text TEXT,
    duration_ms INTEGER,
    request_id TEXT,
    error TEXT NOT NULL DEFAULT '',
    attempt_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (job_id, idx)
);
CREATE TABLE IF NOT EXISTS attempts (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    chunk_idx INTEGER NOT NULL,
    attempt_no INTEGER NOT NULL,
    state TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    http_status INTEGER,
    request_id TEXT,
    error_kind TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (job_id, chunk_idx) REFERENCES chunks(job_id, idx) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS artifacts (
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    required INTEGER NOT NULL,
    state TEXT NOT NULL,
    planned_path TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (job_id, kind)
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_chunks_job_status ON chunks(job_id, status);
CREATE INDEX IF NOT EXISTS idx_attempts_job_chunk ON attempts(job_id, chunk_idx);
"""


def _row_to_job(row: sqlite3.Row) -> JobRow:
    try:
        config = json.loads(row["config_json"])
    except (TypeError, ValueError) as exc:
        raise CheckpointDatabaseError("任务配置 JSON 损坏") from exc
    return JobRow(
        id=row["id"], source_path=row["source_path"], source_size=int(row["source_size"]),
        source_mtime_ns=int(row["source_mtime_ns"]), audio_duration_ms=int(row["audio_duration_ms"]),
        video_duration_ms=row["video_duration_ms"], status=row["status"],
        pause_reason=row["pause_reason"], last_error=row["last_error"], config=config,
        plan_version=row["plan_version"], aligner_name=row["aligner_name"],
        aligner_version=int(row["aligner_version"]), created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_chunk(row: sqlite3.Row) -> ChunkRow:
    try:
        raw_pauses = json.loads(row["pauses_json"])
        pauses = tuple(Pause(int(p[0]), int(p[1])) for p in raw_pauses)
    except (TypeError, ValueError, IndexError) as exc:
        raise CheckpointDatabaseError("片段停顿 JSON 损坏") from exc
    return ChunkRow(
        job_id=row["job_id"], idx=int(row["idx"]), start_ms=int(row["start_ms"]),
        end_ms=int(row["end_ms"]), effective_end_ms=row["effective_end_ms"], pauses=pauses,
        status=row["status"], text=row["text"], duration_ms=row["duration_ms"],
        request_id=row["request_id"], error=row["error"], attempt_count=int(row["attempt_count"]),
    )


def _row_to_artifact(row: sqlite3.Row) -> ArtifactRow:
    return ArtifactRow(
        job_id=row["job_id"], kind=row["kind"], required=bool(row["required"]),
        state=row["state"], planned_path=row["planned_path"], error=row["error"],
        updated_at=row["updated_at"],
    )


def _row_to_attempt(row: sqlite3.Row) -> AttemptRow:
    return AttemptRow(
        id=row["id"], job_id=row["job_id"], chunk_idx=int(row["chunk_idx"]),
        attempt_no=int(row["attempt_no"]), state=row["state"], started_at=row["started_at"],
        finished_at=row["finished_at"], http_status=row["http_status"], request_id=row["request_id"],
        error_kind=row["error_kind"], error_message=row["error_message"],
    )


class CheckpointRepository:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path is not None else get_data_dir() / "jobs.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _connect(self) -> sqlite3.Connection:
        try:
            conn = sqlite3.connect(str(self.path), timeout=10.0)
        except sqlite3.Error as exc:
            raise CheckpointDatabaseError(str(exc)) from exc
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA secure_delete = ON")
        return conn

    def ensure_schema(self) -> None:
        conn = self._connect()
        try:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if version > SCHEMA_VERSION:
                raise CheckpointDatabaseError("任务库由更新版本的软件创建，请升级软件后再打开。")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(_SCHEMA)
            if version == 0:
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.commit()
        finally:
            conn.close()

    # ---------- 读取 ----------
    def get_job(self, job_id: str) -> JobRow | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return _row_to_job(row) if row is not None else None
        finally:
            conn.close()

    def list_unfinished_jobs(self) -> list[JobRow]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE status != 'done' ORDER BY created_at, id"
            ).fetchall()
            return [_row_to_job(r) for r in rows]
        finally:
            conn.close()

    def list_jobs(self) -> list[JobRow]:
        conn = self._connect()
        try:
            return [_row_to_job(r) for r in conn.execute("SELECT * FROM jobs ORDER BY created_at, id").fetchall()]
        finally:
            conn.close()

    def find_unfinished_by_source(self, source_path: str) -> list[JobRow]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE status != 'done' AND lower(source_path) = lower(?) ORDER BY created_at DESC",
                (str(source_path),),
            ).fetchall()
            return [_row_to_job(r) for r in rows]
        finally:
            conn.close()

    def load_chunks(self, job_id: str) -> list[ChunkRow]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM chunks WHERE job_id = ? ORDER BY idx", (job_id,)
            ).fetchall()
            return [_row_to_chunk(r) for r in rows]
        finally:
            conn.close()

    def load_artifacts(self, job_id: str) -> list[ArtifactRow]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM artifacts WHERE job_id = ? ORDER BY CASE kind WHEN 'srt' THEN 0 ELSE 1 END",
                (job_id,),
            ).fetchall()
            return [_row_to_artifact(r) for r in rows]
        finally:
            conn.close()

    def list_attempts(self, job_id: str, chunk_idx: int | None = None) -> list[AttemptRow]:
        conn = self._connect()
        try:
            if chunk_idx is None:
                rows = conn.execute(
                    "SELECT * FROM attempts WHERE job_id = ? ORDER BY started_at, attempt_no", (job_id,)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM attempts WHERE job_id = ? AND chunk_idx = ? ORDER BY attempt_no",
                    (job_id, chunk_idx),
                ).fetchall()
            return [_row_to_attempt(r) for r in rows]
        finally:
            conn.close()

    def count_chunk_states(self, job_id: str) -> dict[str, int]:
        counts = {s: 0 for s in CHUNK_STATUSES}
        conn = self._connect()
        try:
            for row in conn.execute(
                "SELECT status, COUNT(*) AS n FROM chunks WHERE job_id = ? GROUP BY status", (job_id,)
            ):
                counts[row["status"]] = int(row["n"])
            return counts
        finally:
            conn.close()

    def reserved_output_paths(self, *, exclude_job_id: str | None = None) -> set[str]:
        """未完成任务已经占用的产物路径，防止并发 / 待重试任务分配到同一个文件名。"""
        conn = self._connect()
        try:
            rows = conn.execute(
                """SELECT a.planned_path FROM artifacts a
                   JOIN jobs j ON j.id = a.job_id
                   WHERE j.status != 'done' AND a.planned_path != ''"""
            ).fetchall()
            paths = {str(row["planned_path"]) for row in rows}
            if exclude_job_id is None:
                return paths
            # 不能简单从 paths 里减去本任务自己的路径：旧版本可能让两个任务占用了同一路径，
            # 那些属于其他任务的占位仍要保留。
            others = conn.execute(
                """SELECT DISTINCT a.planned_path FROM artifacts a
                   JOIN jobs j ON j.id = a.job_id
                   WHERE j.status != 'done' AND j.id != ? AND a.planned_path != ''""",
                (exclude_job_id,),
            ).fetchall()
            return {str(row["planned_path"]) for row in others}
        except sqlite3.Error as exc:
            raise CheckpointDatabaseError(str(exc)) from exc
        finally:
            conn.close()

    # ---------- 写入 ----------
    def create_job(
        self,
        job: JobRow,
        chunks: Sequence[ChunkRow],
        artifacts: Sequence[ArtifactRow],
    ) -> None:
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    """INSERT INTO jobs
                    (id, source_path, source_size, source_mtime_ns, audio_duration_ms, video_duration_ms,
                     status, pause_reason, last_error, config_json, plan_version, aligner_name,
                     aligner_version, created_at, updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        job.id, job.source_path, job.source_size, job.source_mtime_ns, job.audio_duration_ms,
                        job.video_duration_ms, job.status, job.pause_reason, job.last_error,
                        json.dumps(job.config, ensure_ascii=False), job.plan_version, job.aligner_name,
                        job.aligner_version, job.created_at, job.updated_at,
                    ),
                )
                for c in chunks:
                    conn.execute(
                        """INSERT INTO chunks
                        (job_id, idx, start_ms, end_ms, effective_end_ms, pauses_json, status, text,
                         duration_ms, request_id, error, attempt_count)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            c.job_id, c.idx, c.start_ms, c.end_ms, c.effective_end_ms,
                            json.dumps([[p.start_ms, p.end_ms] for p in c.pauses]),
                            c.status, c.text, c.duration_ms, c.request_id, c.error, c.attempt_count,
                        ),
                    )
                for a in artifacts:
                    conn.execute(
                        "INSERT INTO artifacts(job_id, kind, required, state, planned_path, error, updated_at) VALUES (?,?,?,?,?,?,?)",
                        (a.job_id, a.kind, int(a.required), a.state, a.planned_path, a.error, a.updated_at),
                    )
        except sqlite3.IntegrityError as exc:
            raise CheckpointStateError(f"任务记录冲突：{exc}") from exc
        except sqlite3.Error as exc:
            raise CheckpointDatabaseError(str(exc)) from exc
        finally:
            conn.close()

    def set_job_state(
        self, job_id: str, status: str, *, pause_reason: str | None = None,
        error: str | None = None, updated_at: str | None = None,
    ) -> None:
        if status not in JOB_STATUSES:
            raise ValueError(f"未知任务状态：{status}")
        conn = self._connect()
        try:
            with conn:
                sets = ["status = ?", "updated_at = ?"]
                vals: list[Any] = [status, updated_at or _now()]
                if pause_reason is not None:
                    sets.append("pause_reason = ?")
                    vals.append(pause_reason)
                if error is not None:
                    sets.append("last_error = ?")
                    vals.append(redact_text(error, limit=600))
                vals.append(job_id)
                cur = conn.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id = ?", vals)
                if cur.rowcount != 1:
                    raise CheckpointStateError("任务不存在")
        except sqlite3.Error as exc:
            raise CheckpointDatabaseError(str(exc)) from exc
        finally:
            conn.close()

    def mark_chunk_in_flight(self, job_id: str, idx: int) -> str:
        conn = self._connect()
        try:
            with conn:
                row = conn.execute(
                    "SELECT status, attempt_count FROM chunks WHERE job_id = ? AND idx = ?", (job_id, idx)
                ).fetchone()
                if row is None:
                    raise CheckpointStateError("片段不存在")
                if row["status"] != "pending":
                    raise CheckpointStateError(f"片段 {idx} 状态为 {row['status']}，不能发送")
                attempt_no = int(row["attempt_count"]) + 1
                attempt_id = str(uuid.uuid4())
                now = _now()
                cur = conn.execute(
                    "UPDATE chunks SET status = 'in_flight', attempt_count = ?, error = '' WHERE job_id = ? AND idx = ? AND status = 'pending'",
                    (attempt_no, job_id, idx),
                )
                if cur.rowcount != 1:
                    raise CheckpointStateError("片段状态已变化")
                conn.execute(
                    "INSERT INTO attempts(id, job_id, chunk_idx, attempt_no, state, started_at) VALUES (?,?,?,?,?,?)",
                    (attempt_id, job_id, idx, attempt_no, "in_flight", now),
                )
                conn.execute(
                    "UPDATE jobs SET status = 'running', pause_reason = '', updated_at = ? WHERE id = ?",
                    (now, job_id),
                )
                return attempt_id
        except sqlite3.Error as exc:
            raise CheckpointDatabaseError(str(exc)) from exc
        finally:
            conn.close()

    def mark_attempt_definite_failure(
        self, job_id: str, idx: int, attempt_id: str, *, http_status: int | None,
        error_kind: str, error_message: str,
    ) -> None:
        now = _now()
        msg = redact_text(error_message, limit=400)
        conn = self._connect()
        try:
            with conn:
                cur = conn.execute(
                    """UPDATE attempts SET state = 'definite_failure', finished_at = ?, http_status = ?,
                       error_kind = ?, error_message = ? WHERE id = ? AND job_id = ? AND chunk_idx = ? AND state = 'in_flight'""",
                    (now, http_status, error_kind[:60], msg, attempt_id, job_id, idx),
                )
                if cur.rowcount != 1:
                    raise CheckpointStateError("attempt 不存在或状态不符")
                conn.execute(
                    "UPDATE chunks SET status = 'pending', error = ? WHERE job_id = ? AND idx = ? AND status = 'in_flight'",
                    (msg, job_id, idx),
                )
                conn.execute("UPDATE jobs SET updated_at = ? WHERE id = ?", (now, job_id))
        except sqlite3.Error as exc:
            raise CheckpointDatabaseError(str(exc)) from exc
        finally:
            conn.close()

    def mark_chunk_success(
        self, job_id: str, idx: int, attempt_id: str, *, text: str, duration_ms: int,
        request_id: str, effective_end_ms: int | None = None,
    ) -> None:
        now = _now()
        conn = self._connect()
        try:
            with conn:
                cur = conn.execute(
                    """UPDATE attempts SET state = 'success', finished_at = ?, http_status = 200,
                       request_id = ?, error_kind = '', error_message = '' WHERE id = ? AND job_id = ? AND chunk_idx = ? AND state = 'in_flight'""",
                    (now, request_id, attempt_id, job_id, idx),
                )
                if cur.rowcount != 1:
                    raise CheckpointStateError("attempt 不存在或状态不符")
                cur = conn.execute(
                    """UPDATE chunks SET status = 'done', text = ?, duration_ms = ?, request_id = ?,
                       effective_end_ms = COALESCE(?, effective_end_ms), error = ''
                       WHERE job_id = ? AND idx = ? AND status = 'in_flight'""",
                    (text, duration_ms, request_id, effective_end_ms, job_id, idx),
                )
                if cur.rowcount != 1:
                    raise CheckpointStateError("片段状态不是 in_flight，不能记为成功")
                conn.execute("UPDATE jobs SET updated_at = ? WHERE id = ?", (now, job_id))
        except sqlite3.Error as exc:
            raise CheckpointDatabaseError(str(exc)) from exc
        finally:
            conn.close()

    def mark_chunk_uncertain(
        self, job_id: str, idx: int, attempt_id: str, *, http_status: int | None,
        error_kind: str, error_message: str,
    ) -> None:
        now = _now()
        msg = redact_text(error_message, limit=400)
        conn = self._connect()
        try:
            with conn:
                cur = conn.execute(
                    """UPDATE attempts SET state = 'uncertain', finished_at = ?, http_status = ?,
                       error_kind = ?, error_message = ? WHERE id = ? AND job_id = ? AND chunk_idx = ? AND state = 'in_flight'""",
                    (now, http_status, error_kind[:60], msg, attempt_id, job_id, idx),
                )
                if cur.rowcount != 1:
                    raise CheckpointStateError("attempt 不存在或状态不符")
                cur = conn.execute(
                    "UPDATE chunks SET status = 'uncertain', error = ? WHERE job_id = ? AND idx = ? AND status = 'in_flight'",
                    (msg, job_id, idx),
                )
                if cur.rowcount != 1:
                    raise CheckpointStateError("片段状态不是 in_flight，不能记为不确定")
                conn.execute(
                    """UPDATE jobs SET status = 'needs_confirmation', pause_reason = 'uncertain',
                       last_error = ?, updated_at = ? WHERE id = ?""",
                    (msg or "有片段结果不确定，需要确认后再重试。", now, job_id),
                )
        except sqlite3.Error as exc:
            raise CheckpointDatabaseError(str(exc)) from exc
        finally:
            conn.close()

    def confirm_uncertain_retry(self, job_id: str) -> int:
        """用户明确确认后的动作：只把 uncertain→pending，保留 attempts 历史。"""
        now = _now()
        conn = self._connect()
        try:
            with conn:
                cur = conn.execute(
                    "UPDATE chunks SET status = 'pending', error = '' WHERE job_id = ? AND status = 'uncertain'",
                    (job_id,),
                )
                n = int(cur.rowcount)
                conn.execute(
                    "UPDATE jobs SET status = 'paused', pause_reason = 'confirmed_retry_pending', last_error = '', updated_at = ? WHERE id = ?",
                    (now, job_id),
                )
                return n
        except sqlite3.Error as exc:
            raise CheckpointDatabaseError(str(exc)) from exc
        finally:
            conn.close()

    def mark_artifact_writing(self, job_id: str, kind: str) -> None:
        self._update_artifact(job_id, kind, "writing", "")

    def mark_artifact_done(self, job_id: str, kind: str) -> None:
        self._update_artifact(job_id, kind, "done", "")

    def mark_artifact_failed(self, job_id: str, kind: str, error: str) -> None:
        self._update_artifact(job_id, kind, "failed", error)

    def update_artifact_planned_path(self, job_id: str, kind: str, planned_path: str) -> None:
        if kind not in ARTIFACT_KINDS:
            raise ValueError("无效 artifact 类型")
        conn = self._connect()
        try:
            with conn:
                cur = conn.execute(
                    "UPDATE artifacts SET planned_path = ?, updated_at = ? WHERE job_id = ? AND kind = ? AND state != 'not_required'",
                    (str(planned_path), _now(), job_id, kind),
                )
                if cur.rowcount != 1:
                    raise CheckpointStateError("artifact 不存在或不需要导出")
                conn.execute("UPDATE jobs SET updated_at = ? WHERE id = ?", (_now(), job_id))
        except sqlite3.Error as exc:
            raise CheckpointDatabaseError(str(exc)) from exc
        finally:
            conn.close()

    def _update_artifact(self, job_id: str, kind: str, state: str, error: str) -> None:
        if kind not in ARTIFACT_KINDS or state not in ARTIFACT_STATES:
            raise ValueError("无效 artifact 状态")
        conn = self._connect()
        try:
            with conn:
                cur = conn.execute(
                    "UPDATE artifacts SET state = ?, error = ?, updated_at = ? WHERE job_id = ? AND kind = ? AND state != 'not_required'",
                    (state, redact_text(error, limit=400), _now(), job_id, kind),
                )
                if cur.rowcount != 1:
                    raise CheckpointStateError("artifact 不存在或不需要导出")
                conn.execute("UPDATE jobs SET updated_at = ? WHERE id = ?", (_now(), job_id))
        except sqlite3.Error as exc:
            raise CheckpointDatabaseError(str(exc)) from exc
        finally:
            conn.close()

    def delete_job(self, job_id: str) -> None:
        conn = self._connect()
        try:
            with conn:
                conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
        except sqlite3.Error as exc:
            raise CheckpointDatabaseError(str(exc)) from exc
        finally:
            conn.close()

    def recover_on_startup(self) -> list[str]:
        """把上次异常退出遗留的 in_flight / running 转成保守、可确认的状态。"""
        now = _now()
        conn = self._connect()
        touched: list[str] = []
        try:
            with conn:
                conn.execute(
                    """UPDATE attempts SET state = 'uncertain', finished_at = ?,
                       error_kind = 'interrupted', error_message = '上次运行中断，无法确认这次请求的结果'
                       WHERE state = 'in_flight'""",
                    (now,),
                )
                conn.execute(
                    """UPDATE chunks SET status = 'uncertain', error = '上次运行中断，结果不确定，需要确认后再重试'
                       WHERE status = 'in_flight'"""
                )
                running = conn.execute("SELECT id FROM jobs WHERE status = 'running'").fetchall()
                for row in running:
                    job_id = row["id"]
                    uncertain = int(conn.execute(
                        "SELECT COUNT(*) AS n FROM chunks WHERE job_id = ? AND status = 'uncertain'", (job_id,)
                    ).fetchone()["n"])
                    if uncertain:
                        conn.execute(
                            """UPDATE jobs SET status = 'needs_confirmation', pause_reason = 'uncertain',
                               last_error = ?, updated_at = ? WHERE id = ?""",
                            (f"上次运行中断，有 {uncertain} 个片段结果不确定；重试可能再次计费，需要你确认。", now, job_id),
                        )
                    else:
                        conn.execute(
                            "UPDATE jobs SET status = 'paused', pause_reason = 'interrupted', updated_at = ? WHERE id = ?",
                            (now, job_id),
                        )
                    touched.append(job_id)
        except sqlite3.Error as exc:
            raise CheckpointDatabaseError(str(exc)) from exc
        finally:
            conn.close()
        return touched


def open_checkpoints(path: str | Path | None = None) -> tuple[CheckpointRepository, str | None]:
    """打开任务库；若确认 SQLite 文件损坏则改名隔离并重建空库。

    返回 (repo, warning)。权限 / 磁盘错误不在这里吞掉。
    """
    db_path = Path(path) if path is not None else get_data_dir() / "jobs.sqlite3"
    repo = CheckpointRepository(db_path)
    try:
        repo.ensure_schema()
        return repo, None
    except sqlite3.DatabaseError as exc:
        if not _is_corruption_error(exc) or not db_path.exists():
            raise CheckpointDatabaseError(str(exc)) from exc
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        quarantined = db_path.with_name(db_path.name + f".corrupt-{stamp}")
        db_path.replace(quarantined)
        for suffix in ("-wal", "-shm"):
            side = db_path.with_name(db_path.name + suffix)
            if side.exists():
                try:
                    side.replace(side.with_name(side.name + f".corrupt-{stamp}"))
                except OSError:
                    pass
        fresh = CheckpointRepository(db_path)
        fresh.ensure_schema()
        return fresh, f"任务记录损坏，已隔离为 {quarantined.name} 并新建空库；旧任务无法恢复。"
