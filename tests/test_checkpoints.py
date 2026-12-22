from __future__ import annotations

import sqlite3

import pytest

from framevoice.core.checkpoints import (
    ArtifactRow,
    CheckpointDatabaseError,
    CheckpointRepository,
    CheckpointStateError,
    ChunkRow,
    JobRow,
    open_checkpoints,
)
from framevoice.core.media import Pause
from framevoice.core.pipeline import PLAN_VERSION

NOW = "2026-12-22T00:00:00.000+00:00"


def make_repo(work_tmp) -> CheckpointRepository:
    repo = CheckpointRepository(work_tmp / "jobs.sqlite3")
    repo.ensure_schema()
    return repo


def make_job(
    work_tmp,
    jid: str = "job-1",
    n_chunks: int = 2,
    *,
    status: str = "waiting",
    save_txt: bool = True,
    with_pauses: bool = False,
) -> tuple[JobRow, list[ChunkRow], list[ArtifactRow]]:
    cfg = {
        "output_dir": str(work_tmp), "max_line_chars": 16, "save_txt": save_txt,
        "aligner_name": "silence_aware", "aligner_version": 1,
        "target_ms": 12000, "max_ms": 24000, "min_ms": 1000,
        "noise_db": -35.0, "min_silence_s": 0.28, "concurrency": 2,
    }
    job = JobRow(
        id=jid, source_path=str(work_tmp / "video.mp4"), source_size=1234,
        source_mtime_ns=456, audio_duration_ms=n_chunks * 12000,
        video_duration_ms=n_chunks * 12000, status=status, pause_reason="",
        last_error="", config=cfg, plan_version=PLAN_VERSION,
        aligner_name="silence_aware", aligner_version=1, created_at=NOW, updated_at=NOW,
    )
    chunks = [
        ChunkRow(
            job_id=jid, idx=i, start_ms=i * 12000, end_ms=(i + 1) * 12000,
            effective_end_ms=None,
            pauses=(Pause(1000, 1300),) if with_pauses else (),
            status="pending", text=None, duration_ms=None, request_id=None, error="",
            attempt_count=0,
        )
        for i in range(n_chunks)
    ]
    artifacts = [
        ArtifactRow(jid, "srt", True, "pending", str(work_tmp / f"{jid}.srt"), "", NOW),
        ArtifactRow(
            jid, "txt", save_txt, "pending" if save_txt else "not_required",
            str(work_tmp / f"{jid}.txt") if save_txt else "", "", NOW,
        ),
    ]
    return job, chunks, artifacts


def test_create_load_mark_success_and_attempt_history(work_tmp):
    repo = make_repo(work_tmp)
    job, chunks, artifacts = make_job(work_tmp, with_pauses=True)
    repo.create_job(job, chunks, artifacts)
    loaded = repo.get_job("job-1")
    assert loaded is not None and loaded.config["max_line_chars"] == 16
    loaded_chunks = repo.load_chunks("job-1")
    assert len(loaded_chunks) == 2
    assert loaded_chunks[0].pauses == (Pause(1000, 1300),)
    assert repo.count_chunk_states("job-1") == {"pending": 2, "in_flight": 0, "done": 0, "uncertain": 0}

    attempt1 = repo.mark_chunk_in_flight("job-1", 0)
    assert repo.get_job("job-1").status == "running"
    assert repo.count_chunk_states("job-1")["in_flight"] == 1
    assert repo.list_attempts("job-1", 0)[0].state == "in_flight"
    assert repo.list_attempts("job-1", 0)[0].attempt_no == 1

    repo.mark_chunk_success(
        "job-1", 0, attempt1, text="第一段文字。", duration_ms=12000,
        request_id="req-1", effective_end_ms=11950,
    )
    chunks_after = repo.load_chunks("job-1")
    assert chunks_after[0].status == "done"
    assert chunks_after[0].text == "第一段文字。"
    assert chunks_after[0].effective_end_ms == 11950
    attempts = repo.list_attempts("job-1", 0)
    assert attempts[0].state == "success" and attempts[0].request_id == "req-1"
    assert attempts[0].http_status == 200 and attempts[0].finished_at
    assert repo.count_chunk_states("job-1") == {"pending": 1, "in_flight": 0, "done": 1, "uncertain": 0}

    # 只能从 pending 发；done 不能再次发
    with pytest.raises(CheckpointStateError):
        repo.mark_chunk_in_flight("job-1", 0)


def test_definite_failure_returns_to_pending_and_next_attempt_increments(work_tmp):
    repo = make_repo(work_tmp)
    job, chunks, artifacts = make_job(work_tmp)
    repo.create_job(job, chunks, artifacts)
    attempt1 = repo.mark_chunk_in_flight("job-1", 1)
    repo.mark_attempt_definite_failure(
        "job-1", 1, attempt1, http_status=503, error_kind="server_busy",
        error_message="服务繁忙 sk-CANARY-not-in-log",
    )
    row = repo.load_chunks("job-1")[1]
    assert row.status == "pending" and row.attempt_count == 1
    assert "CANARY" not in row.error
    attempt2 = repo.mark_chunk_in_flight("job-1", 1)
    assert attempt2 != attempt1
    attempts = repo.list_attempts("job-1", 1)
    assert [a.attempt_no for a in attempts] == [1, 2]
    assert [a.state for a in attempts] == ["definite_failure", "in_flight"]
    repo.mark_chunk_success("job-1", 1, attempt2, text="ok", duration_ms=1, request_id="r2")
    assert [a.state for a in repo.list_attempts("job-1", 1)] == ["definite_failure", "success"]


def test_uncertain_never_auto_retries_without_confirm_and_history_preserved(work_tmp):
    repo = make_repo(work_tmp)
    job, chunks, artifacts = make_job(work_tmp)
    repo.create_job(job, chunks, artifacts)
    attempt1 = repo.mark_chunk_in_flight("job-1", 0)
    repo.mark_chunk_uncertain(
        "job-1", 0, attempt1, http_status=504, error_kind="server_uncertain",
        error_message="服务端超时，结果不确定",
    )
    assert repo.get_job("job-1").status == "needs_confirmation"
    assert repo.get_job("job-1").pause_reason == "uncertain"
    assert repo.load_chunks("job-1")[0].status == "uncertain"
    assert repo.count_chunk_states("job-1")["uncertain"] == 1
    assert repo.list_attempts("job-1", 0)[0].state == "uncertain"
    with pytest.raises(CheckpointStateError):
        repo.mark_chunk_in_flight("job-1", 0)  # uncertain 不允许直接发送

    n = repo.confirm_uncertain_retry("job-1")
    assert n == 1
    assert repo.get_job("job-1").status == "paused"
    assert repo.load_chunks("job-1")[0].status == "pending"
    assert repo.list_attempts("job-1", 0)[0].state == "uncertain"  # 历史保留

    attempt2 = repo.mark_chunk_in_flight("job-1", 0)
    repo.mark_chunk_success("job-1", 0, attempt2, text="第二次成功", duration_ms=10, request_id="r2")
    attempts = repo.list_attempts("job-1", 0)
    assert [a.attempt_no for a in attempts] == [1, 2]
    assert [a.state for a in attempts] == ["uncertain", "success"]


def test_recover_on_startup_converts_inflight_to_uncertain_not_pending(work_tmp):
    repo = make_repo(work_tmp)
    job, chunks, artifacts = make_job(work_tmp, jid="job-A")
    repo.create_job(job, chunks, artifacts)
    a1 = repo.mark_chunk_in_flight("job-A", 0)
    repo.mark_chunk_success("job-A", 0, a1, text="已记账", duration_ms=10, request_id="r1")
    a2 = repo.mark_chunk_in_flight("job-A", 1)
    # 模拟在请求期间硬崩溃：数据库仍为 running + in_flight

    job_b, chunks_b, artifacts_b = make_job(work_tmp, jid="job-B")
    repo.create_job(job_b, chunks_b, artifacts_b)
    repo.set_job_state("job-B", "running")

    job_c, chunks_c, artifacts_c = make_job(work_tmp, jid="job-C", status="waiting")
    repo.create_job(job_c, chunks_c, artifacts_c)

    touched = repo.recover_on_startup()
    assert set(touched) == {"job-A", "job-B"}
    rows_a = repo.load_chunks("job-A")
    assert rows_a[0].status == "done"
    assert rows_a[1].status == "uncertain"
    assert repo.get_job("job-A").status == "needs_confirmation"
    att_a2 = [a for a in repo.list_attempts("job-A", 1) if a.id == a2][0]
    assert att_a2.state == "uncertain"
    assert att_a2.error_kind == "interrupted"
    assert repo.get_job("job-B").status == "paused"
    assert repo.get_job("job-B").pause_reason == "interrupted"
    assert repo.get_job("job-C").status == "waiting"  # 没开始的任务不受影响
    # 恢复后 job-A 仍不能发（uncertain），需要确认
    with pytest.raises(CheckpointStateError):
        repo.mark_chunk_in_flight("job-A", 1)


def test_artifacts_have_independent_states_and_missing_kind_errors(work_tmp):
    repo = make_repo(work_tmp)
    job, chunks, artifacts = make_job(work_tmp, save_txt=False)
    repo.create_job(job, chunks, artifacts)
    arts = {a.kind: a for a in repo.load_artifacts("job-1")}
    assert arts["srt"].state == "pending" and arts["srt"].required is True
    assert arts["txt"].state == "not_required" and arts["txt"].required is False
    repo.mark_artifact_writing("job-1", "srt")
    repo.mark_artifact_done("job-1", "srt")
    assert {a.kind: a.state for a in repo.load_artifacts("job-1")} == {"srt": "done", "txt": "not_required"}
    with pytest.raises(CheckpointStateError):
        repo.mark_artifact_writing("job-1", "txt")
    with pytest.raises(ValueError):
        repo.mark_artifact_writing("job-1", "ass")

    job2, chunks2, artifacts2 = make_job(work_tmp, jid="job-2")
    repo.create_job(job2, chunks2, artifacts2)
    repo.mark_artifact_writing("job-2", "srt")
    repo.mark_artifact_done("job-2", "srt")
    repo.mark_artifact_writing("job-2", "txt")
    repo.mark_artifact_failed("job-2", "txt", "磁盘满")
    repo.set_job_state("job-2", "partial", pause_reason="txt_failed", error="文本稿失败")
    states = {a.kind: a.state for a in repo.load_artifacts("job-2")}
    assert states == {"srt": "done", "txt": "failed"}
    assert repo.get_job("job-2").status == "partial"


def test_delete_job_cascades_and_removes_finished_text_from_db_bytes(work_tmp):
    repo = make_repo(work_tmp)
    job, chunks, artifacts = make_job(work_tmp, n_chunks=1)
    repo.create_job(job, chunks, artifacts)
    canary = "CANARY-UNIQUE-TRANSCRIPT-TEXT-123456"
    a = repo.mark_chunk_in_flight("job-1", 0)
    repo.mark_chunk_success("job-1", 0, a, text=canary, duration_ms=100, request_id="req-x")
    assert repo.get_job("job-1") is not None
    repo.delete_job("job-1")
    assert repo.get_job("job-1") is None
    assert repo.load_chunks("job-1") == [] and repo.load_artifacts("job-1") == [] and repo.list_attempts("job-1") == []
    # secure_delete=ON + 删除后 WAL checkpoint(TRUNCATE)
    for path in work_tmp.glob("jobs.sqlite3*"):
        assert canary.encode("utf-8") not in path.read_bytes()


def test_open_checkpoints_quarantines_corrupt_db(work_tmp):
    path = work_tmp / "jobs.sqlite3"
    path.write_bytes(b"this is not a sqlite database, just garbage data")
    repo, warning = open_checkpoints(path)
    assert warning and "损坏" in warning
    assert repo.get_job("none") is None
    quarantined = list(work_tmp.glob("jobs.sqlite3.corrupt-*"))
    assert len(quarantined) == 1
    job, chunks, artifacts = make_job(work_tmp)
    repo.create_job(job, chunks, artifacts)
    assert repo.get_job("job-1") is not None


def test_newer_schema_is_not_quarantined(work_tmp):
    path = work_tmp / "jobs.sqlite3"
    repo = CheckpointRepository(path)
    repo.ensure_schema()
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA user_version = 99")
    conn.commit()
    conn.close()
    with pytest.raises(CheckpointDatabaseError):
        open_checkpoints(path)
    assert not list(work_tmp.glob("jobs.sqlite3.corrupt-*"))


def test_open_checkpoints_does_not_quarantine_on_locked_database(work_tmp, monkeypatch):
    path = work_tmp / "jobs.sqlite3"
    CheckpointRepository(path).ensure_schema()

    def locked(self):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(CheckpointRepository, "ensure_schema", locked)
    with pytest.raises(CheckpointDatabaseError):
        open_checkpoints(path)
    assert path.is_file()
    assert not list(work_tmp.glob("jobs.sqlite3.corrupt-*"))
