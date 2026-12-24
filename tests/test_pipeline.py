from __future__ import annotations

import array
import io
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import wave
from pathlib import Path

import pytest

from framevoice.core.checkpoints import CheckpointRepository
from framevoice.core.media import resolve_tools
from framevoice.core.pipeline import (
    JobRequest,
    PipelineEvent,
    TranscriptionPipeline,
    cleanup_orphan_workdirs,
)

ROOT = Path(__file__).resolve().parents[1]
_FIXTURE_DIR = ROOT / "var" / "tests" / "_fixtures"
_VIDEO_CACHE: Path | None = None
FAKE_KEY = "sk-test-pipeline-not-a-real-key"


def _write_tone_wav(path: Path, total_ms: int, segments, rate: int = 16000) -> None:
    samples = array.array("h")
    for i in range(int(rate * total_ms / 1000)):
        t = i * 1000 / rate
        v = 0.0
        for a, b, f in segments:
            if a <= t < b:
                v = 0.25 * math.sin(2 * math.pi * f * i / rate)
                break
        samples.append(int(v * 32767))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.tobytes())


def ensure_sample_video() -> Path:
    """生成并缓存 27 秒合成视频：声音 9s / 停 0.5s / 声音 10.5s / 停 1s / 声音 6s。"""
    global _VIDEO_CACHE
    if _VIDEO_CACHE is not None and _VIDEO_CACHE.is_file():
        return _VIDEO_CACHE
    _FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    video = _FIXTURE_DIR / "sample_27s.mp4"
    wav = _FIXTURE_DIR / "sample_27s.wav"
    if not video.is_file():
        _write_tone_wav(
            wav, 27_000,
            [(0, 9000, 440), (9500, 20000, 550), (21000, 27000, 660)],
        )
        tools = resolve_tools()
        proc = subprocess.run(
            [
                tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-f", "lavfi", "-i", "color=c=0x152a24:s=160x90:r=15:d=27",
                "-i", str(wav),
                "-c:v", "mpeg4", "-q:v", "9", "-c:a", "aac", "-b:a", "48k",
                "-movflags", "+faststart", str(video),
            ],
            capture_output=True, timeout=90,
        )
        assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")[-400:]
        try:
            wav.unlink(missing_ok=True)
        except OSError:
            pass
    _VIDEO_CACHE = video
    return video


def _wav_info_from_request(req: dict) -> dict:
    body = req["body"]
    start = body.index(b"RIFF")
    end = body.index(b"\r\n--", start)
    wav_bytes = body[start:end]
    with wave.open(io.BytesIO(wav_bytes), "rb") as w:
        frames = w.getnframes()
        rate = w.getframerate()
        info = {
            "channels": w.getnchannels(),
            "sample_width_bits": w.getsampwidth() * 8,
            "rate": rate,
            "frames": frames,
            "duration_ms": round(frames / rate * 1000),
            "bytes": len(wav_bytes),
        }
    return info


def _success_response(req: dict, text: str = "大家好，这里是帧语字幕测试。今天天气不错！"):
    info = _wav_info_from_request(req)
    return 200, {
        "request_id": "req-fake-pipeline",
        "text": text,
        "duration_ms": info["duration_ms"],
    }, {}


def make_pipeline(work_tmp, **kwargs) -> tuple[CheckpointRepository, TranscriptionPipeline]:
    repo = CheckpointRepository(work_tmp / "state" / "jobs.sqlite3")
    repo.ensure_schema()
    defaults = dict(
        work_root=work_tmp / "work",
        retry_base_delay=0.0,
        retry_max_delay=0.0,
        retry_jitter=False,
        sleep_fn=lambda s: None,
    )
    defaults.update(kwargs)
    pipeline = TranscriptionPipeline(repo, resolve_tools(), **defaults)
    return repo, pipeline


def _request(video: Path, out: Path, **overrides) -> JobRequest:
    data = dict(
        source_path=str(video), output_dir=str(out), max_line_chars=14,
        save_txt=True, concurrency=2,
    )
    data.update(overrides)
    return JobRequest(**data)


def test_end_to_end_success_srt_txt_validation_and_cleanup(work_tmp, asr_server):
    video = ensure_sample_video()
    repo, pipeline = make_pipeline(work_tmp)
    asr_server["handler"] = _success_response
    out = work_tmp / "out"
    events: list[PipelineEvent] = []
    job_id = pipeline.prepare_job(_request(video, out), on_event=events.append)
    job = repo.get_job(job_id)
    assert job is not None and job.status == "waiting"
    chunks = repo.load_chunks(job_id)
    assert len(chunks) >= 2
    assert all(c.status == "pending" for c in chunks)
    assert all(0 < c.end_ms - c.start_ms <= 24000 for c in chunks)
    assert chunks[0].start_ms == 0 and chunks[-1].end_ms == job.audio_duration_ms

    outcome = pipeline.process(
        job_id, api_key=FAKE_KEY, endpoint=asr_server["url"], on_event=events.append
    )
    assert outcome.status == "done", outcome.error
    assert outcome.cue_count > 0
    assert outcome.total_chunks == len(chunks) == outcome.completed_chunks
    srt_path = Path(outcome.srt_path)
    txt_path = Path(outcome.txt_path)
    assert srt_path.is_file() and txt_path.is_file()
    assert srt_path.parent == out and txt_path.parent == out
    srt = srt_path.read_text(encoding="utf-8")
    assert srt.count(" --> ") == outcome.cue_count
    assert srt.startswith("1\n00:00:")
    assert "大家好，这里是帧语字幕测试。" in srt
    assert "\n\n2\n" in srt
    assert "帧语字幕测试" in txt_path.read_text(encoding="utf-8")
    # 每条 time 在音频范围内
    for m in re.finditer(r"(\d\d):(\d\d):(\d\d),(\d{3}) --> (\d\d):(\d\d):(\d\d),(\d{3})", srt):
        vals = [int(x) for x in m.groups()]
        start_ms = ((vals[0] * 60 + vals[1]) * 60 + vals[2]) * 1000 + vals[3]
        end_ms = ((vals[4] * 60 + vals[5]) * 60 + vals[6]) * 1000 + vals[7]
        assert 0 <= start_ms < end_ms <= job.audio_duration_ms + 2

    # 上传的是真实的 16k 单声道 16-bit WAV，且大小 / 时长符合约束
    assert len(asr_server["requests"]) == len(chunks)
    for req in asr_server["requests"]:
        info = _wav_info_from_request(req)
        assert info["channels"] == 1 and info["sample_width_bits"] == 16 and info["rate"] == 16000
        assert 0 < info["duration_ms"] <= 24000
        assert info["bytes"] <= 8 * 1024 * 1024

    # 成功任务删除检查点；临时 WAV 清理
    assert repo.list_jobs() == []
    assert list((work_tmp / "work").iterdir()) == []
    stages = [e.stage for e in events]
    assert stages.count("transcribing") >= len(chunks)
    assert "finalizing" in stages and stages[-1] == "finished"
    terminal = [e for e in events if e.stage == "transcribing"][-1]
    assert terminal.done == terminal.total == len(chunks)
    assert terminal.progress == 1.0


def test_existing_outputs_are_not_overwritten(work_tmp, asr_server):
    video = ensure_sample_video()
    repo, pipeline = make_pipeline(work_tmp)
    asr_server["handler"] = _success_response
    out = work_tmp / "out"
    id1 = pipeline.prepare_job(_request(video, out))
    first = pipeline.process(id1, api_key=FAKE_KEY, endpoint=asr_server["url"])
    assert first.status == "done"
    original = Path(first.srt_path).read_text(encoding="utf-8")

    id2 = pipeline.prepare_job(_request(video, out))
    second = pipeline.process(id2, api_key=FAKE_KEY, endpoint=asr_server["url"])
    assert second.status == "done"
    assert Path(second.srt_path).name == "sample_27s (2).srt"
    assert Path(second.txt_path).name == "sample_27s (2).txt"
    assert Path(first.srt_path).read_text(encoding="utf-8") == original
    assert Path(second.srt_path).read_text(encoding="utf-8") == original

    # 不要 txt 时只生成 SRT；已有 SRT 仍应避让
    id3 = pipeline.prepare_job(_request(video, out, save_txt=False))
    third = pipeline.process(id3, api_key=FAKE_KEY, endpoint=asr_server["url"])
    assert third.status == "done" and third.txt_path is None
    assert Path(third.srt_path).name == "sample_27s (3).srt"
    assert not (out / "sample_27s (3).txt").exists()


def test_srt_done_txt_failed_is_partial_and_retry_only_writes_txt(work_tmp, asr_server):
    video = ensure_sample_video()
    repo, pipeline = make_pipeline(work_tmp)
    asr_server["handler"] = _success_response
    out = work_tmp / "out"
    job_id = pipeline.prepare_job(_request(video, out))
    chunks = repo.load_chunks(job_id)
    artifacts = {a.kind: a for a in repo.load_artifacts(job_id)}
    blocked_txt = Path(artifacts["txt"].planned_path)
    blocked_txt.mkdir(parents=True)  # 让 os.replace(临时文件, txt_path) 失败

    outcome = pipeline.process(job_id, api_key=FAKE_KEY, endpoint=asr_server["url"])
    assert outcome.status == "partial", outcome
    assert Path(outcome.srt_path).is_file()
    assert outcome.txt_path is None
    assert "字幕已保存" in outcome.error and "文本稿" in outcome.error
    assert repo.get_job(job_id).status == "partial"
    states = {a.kind: a.state for a in repo.load_artifacts(job_id)}
    assert states == {"srt": "done", "txt": "failed"}
    calls_after_first = len(asr_server["requests"])
    assert calls_after_first == len(chunks)

    blocked_txt.rmdir()
    outcome2 = pipeline.process(job_id, api_key=FAKE_KEY, endpoint=asr_server["url"])
    assert outcome2.status == "done", outcome2.error
    assert Path(outcome2.txt_path).is_file() and outcome2.srt_path == outcome.srt_path
    # 不重新识别、不再计费
    assert len(asr_server["requests"]) == calls_after_first
    assert repo.get_job(job_id) is None


def test_jobs_prepared_together_get_distinct_outputs_and_never_overwrite(work_tmp, asr_server):
    video = ensure_sample_video()
    repo, pipeline = make_pipeline(work_tmp)
    out = work_tmp / "out"
    id1 = pipeline.prepare_job(_request(video, out, save_txt=True))
    id2 = pipeline.prepare_job(_request(video, out, save_txt=True))
    a1 = {a.kind: a for a in repo.load_artifacts(id1)}
    a2 = {a.kind: a for a in repo.load_artifacts(id2)}
    assert a1["srt"].planned_path != a2["srt"].planned_path
    assert a1["txt"].planned_path != a2["txt"].planned_path
    assert Path(a2["srt"].planned_path).name == "sample_27s (2).srt"
    assert Path(a2["txt"].planned_path).name == "sample_27s (2).txt"

    asr_server["handler"] = lambda req: _success_response(req, text="第一份字幕内容。")
    first = pipeline.process(id1, api_key=FAKE_KEY, endpoint=asr_server["url"])
    assert first.status == "done", first.error
    asr_server["handler"] = lambda req: _success_response(req, text="第二份字幕内容。")
    second = pipeline.process(id2, api_key=FAKE_KEY, endpoint=asr_server["url"])
    assert second.status == "done", second.error
    assert first.srt_path != second.srt_path and first.txt_path != second.txt_path
    srt1 = Path(first.srt_path).read_text(encoding="utf-8")
    srt2 = Path(second.srt_path).read_text(encoding="utf-8")
    assert "第一份字幕内容" in srt1 and "第二份字幕内容" not in srt1
    assert "第二份字幕内容" in srt2 and "第一份字幕内容" not in srt2
    assert "第一份字幕内容" in Path(first.txt_path).read_text(encoding="utf-8")
    assert "第二份字幕内容" in Path(second.txt_path).read_text(encoding="utf-8")


def test_file_created_after_prepare_is_not_overwritten(work_tmp, asr_server):
    video = ensure_sample_video()
    repo, pipeline = make_pipeline(work_tmp)
    asr_server["handler"] = _success_response
    out = work_tmp / "out"
    job_id = pipeline.prepare_job(_request(video, out, save_txt=True))
    planned = {a.kind: Path(a.planned_path) for a in repo.load_artifacts(job_id)}
    planned["srt"].write_text("别人刚写好的同名文件\n", encoding="utf-8")

    outcome = pipeline.process(job_id, api_key=FAKE_KEY, endpoint=asr_server["url"])
    assert outcome.status == "done", outcome.error
    assert planned["srt"].read_text(encoding="utf-8") == "别人刚写好的同名文件\n"
    assert Path(outcome.srt_path) != planned["srt"]
    assert Path(outcome.txt_path) != planned["txt"]
    assert Path(outcome.srt_path).is_file() and Path(outcome.txt_path).is_file()
    assert Path(outcome.srt_path).name == "sample_27s (2).srt"
    assert Path(outcome.txt_path).name == "sample_27s (2).txt"
    assert "帧语字幕测试" in Path(outcome.srt_path).read_text(encoding="utf-8")


def test_cancel_after_first_chunk_preserves_checkpoint_and_resumes_pending_only(work_tmp, asr_server):
    video = ensure_sample_video()
    repo, pipeline = make_pipeline(work_tmp)
    asr_server["handler"] = _success_response
    out = work_tmp / "out"
    job_id = pipeline.prepare_job(_request(video, out, concurrency=1))
    total = len(repo.load_chunks(job_id))
    assert total >= 2
    cancel_event = threading.Event()
    fired = {"done": False}
    events: list[PipelineEvent] = []

    def on_event(ev: PipelineEvent):
        events.append(ev)
        if ev.stage == "transcribing" and ev.done == 1 and not fired["done"]:
            fired["done"] = True
            cancel_event.set()

    outcome = pipeline.process(
        job_id, api_key=FAKE_KEY, endpoint=asr_server["url"],
        on_event=on_event, cancel_event=cancel_event,
    )
    assert outcome.status == "paused", outcome
    assert outcome.completed_chunks == 1 and outcome.total_chunks == total
    assert outcome.srt_path is None
    assert not (out / "sample_27s.srt").exists()
    assert len(asr_server["requests"]) == 1
    counts = repo.count_chunk_states(job_id)
    assert counts["done"] == 1 and counts["pending"] == total - 1 and counts["uncertain"] == 0
    job = repo.get_job(job_id)
    assert job.status == "paused" and job.pause_reason == "user_cancelled"
    assert list((work_tmp / "work").iterdir()) == []

    outcome2 = pipeline.process(job_id, api_key=FAKE_KEY, endpoint=asr_server["url"])
    assert outcome2.status == "done", outcome2.error
    assert len(asr_server["requests"]) == total  # 只为剩余片段发请求
    assert outcome2.completed_chunks == total
    assert Path(outcome2.srt_path).is_file()


def test_504_is_uncertain_requires_confirm_and_never_auto_resends(work_tmp, asr_server):
    video = ensure_sample_video()
    repo, pipeline = make_pipeline(work_tmp)
    out = work_tmp / "out"
    job_id = pipeline.prepare_job(_request(video, out, concurrency=1))
    total = len(repo.load_chunks(job_id))
    assert total >= 2

    def timeout_responder(req):
        return 504, {"error": {"message": "fake gateway timeout", "type": "server_error"}}, {}

    asr_server["handler"] = timeout_responder
    outcome = pipeline.process(job_id, api_key=FAKE_KEY, endpoint=asr_server["url"])
    assert outcome.status == "needs_confirmation", outcome
    assert outcome.uncertain_chunks == (0,)
    assert outcome.srt_path is None
    assert len(asr_server["requests"]) == 1
    assert repo.get_job(job_id).status == "needs_confirmation"
    assert repo.load_chunks(job_id)[0].status == "uncertain"
    attempts = repo.list_attempts(job_id, 0)
    assert len(attempts) == 1 and attempts[0].state == "uncertain"
    blocked_attempts = len(attempts)

    # 再次 process 不能绕过确认静默重试
    outcome_again = pipeline.process(job_id, api_key=FAKE_KEY, endpoint=asr_server["url"])
    assert outcome_again.status == "needs_confirmation"
    assert len(asr_server["requests"]) == 1
    assert len(repo.list_attempts(job_id, 0)) == blocked_attempts

    # 只有显式确认后才恢复 pending
    assert repo.confirm_uncertain_retry(job_id) == 1
    assert repo.get_job(job_id).status == "paused"
    assert repo.load_chunks(job_id)[0].status == "pending"
    asr_server["handler"] = _success_response
    outcome3 = pipeline.process(job_id, api_key=FAKE_KEY, endpoint=asr_server["url"])
    assert outcome3.status == "done", outcome3.error
    # 1 次不确定 + 全部 pending（包括已确认的 0 号片）
    assert len(asr_server["requests"]) == 1 + total
    assert repo.get_job(job_id) is None


def test_retryable_503_is_retried_then_succeeds(work_tmp, asr_server):
    video = ensure_sample_video()
    repo, pipeline = make_pipeline(work_tmp)
    out = work_tmp / "out"
    job_id = pipeline.prepare_job(_request(video, out, concurrency=1))
    total = len(repo.load_chunks(job_id))
    state = {"n": 0}
    lock = threading.Lock()

    def flaky(req):
        with lock:
            state["n"] += 1
            n = state["n"]
        if n <= 2:
            return 503, {"error": {"message": "busy", "type": "server_error"}}, {}
        return _success_response(req)

    asr_server["handler"] = flaky
    outcome = pipeline.process(job_id, api_key=FAKE_KEY, endpoint=asr_server["url"])
    assert outcome.status == "done", outcome.error
    assert state["n"] == total + 2


def test_non_retryable_400_fails_without_retry_and_keeps_pending_checkpoint(work_tmp, asr_server):
    video = ensure_sample_video()
    repo, pipeline = make_pipeline(work_tmp)
    out = work_tmp / "out"
    job_id = pipeline.prepare_job(_request(video, out, concurrency=1))
    asr_server["handler"] = lambda req: (
        400, {"error": {"message": "fake bad audio", "type": "invalid_request_error"}}, {}
    )
    outcome = pipeline.process(job_id, api_key=FAKE_KEY, endpoint=asr_server["url"])
    assert outcome.status == "failed" and "第 1 段识别失败" in outcome.error
    assert len(asr_server["requests"]) == 1  # 不重试，也不再发后续片段
    assert repo.get_job(job_id).status == "failed"
    assert repo.load_chunks(job_id)[0].status == "pending"
    assert repo.list_attempts(job_id, 0)[0].state == "definite_failure"
    assert outcome.srt_path is None


def test_empty_text_writes_empty_srt_and_reports_zero_cues(work_tmp, asr_server):
    video = ensure_sample_video()
    repo, pipeline = make_pipeline(work_tmp)
    asr_server["handler"] = lambda req: (_success_response(req, text=""))[0:2] + ({},)
    # 上面 lambda 返回 (200, payload, {})，text 为空
    out = work_tmp / "out"
    job_id = pipeline.prepare_job(_request(video, out))
    outcome = pipeline.process(job_id, api_key=FAKE_KEY, endpoint=asr_server["url"])
    assert outcome.status == "done", outcome.error
    assert outcome.cue_count == 0
    assert Path(outcome.srt_path).is_file() and Path(outcome.srt_path).stat().st_size == 0
    assert Path(outcome.txt_path).is_file() and Path(outcome.txt_path).read_text(encoding="utf-8") == ""
    assert repo.list_jobs() == []


def test_resume_rejects_changed_source_before_sending(work_tmp, asr_server):
    video = ensure_sample_video()
    copy = work_tmp / "copy.mp4"
    shutil.copyfile(video, copy)
    repo, pipeline = make_pipeline(work_tmp)
    asr_server["handler"] = _success_response
    job_id = pipeline.prepare_job(_request(copy, work_tmp / "out"))
    with open(copy, "ab") as f:
        f.write(b"\0")
    outcome = pipeline.process(job_id, api_key=FAKE_KEY, endpoint=asr_server["url"])
    assert outcome.status == "failed" and "源文件" in outcome.error and "变化" in outcome.error
    assert len(asr_server["requests"]) == 0
    assert repo.get_job(job_id).pause_reason == "source_changed"


def test_retry_after_failed_400_resumes_pending(work_tmp, asr_server):
    video = ensure_sample_video()
    repo, pipeline = make_pipeline(work_tmp)
    out = work_tmp / "out"
    job_id = pipeline.prepare_job(_request(video, out, concurrency=1))
    total = len(repo.load_chunks(job_id))
    asr_server["handler"] = lambda req: (
        400, {"error": {"message": "fake bad audio", "type": "invalid_request_error"}}, {}
    )
    first = pipeline.process(job_id, api_key=FAKE_KEY, endpoint=asr_server["url"])
    assert first.status == "failed"
    assert len(asr_server["requests"]) == 1
    # 单文件重试：复用 pending 检查点，从同一任务继续；成功片段不会被重发
    asr_server["handler"] = _success_response
    second = pipeline.process(job_id, api_key=FAKE_KEY, endpoint=asr_server["url"])
    assert second.status == "done", second.error
    assert second.completed_chunks == total
    assert len(asr_server["requests"]) == 1 + total
    assert repo.get_job(job_id) is None


def test_real_subprocess_kill_recovery_uncertain_confirm_and_orphan_cleanup(work_tmp, asr_server):
    """真实子进程硬杀：
    1) 第 1 片已记账 done；第 2 片请求进行中被 kill；
    2) 恢复后第 1 片不再请求，第 2 片 in_flight→uncertain 且不自动重发；
    3) 用户确认后才重发第 2 片并完成；
    4) 崩溃遗留的临时目录由启动清理函数清掉。
    """
    video = ensure_sample_video()
    repo = CheckpointRepository(work_tmp / "state" / "jobs.sqlite3")
    repo.ensure_schema()
    pipeline = TranscriptionPipeline(
        repo, resolve_tools(), work_root=work_tmp / "work",
        retry_base_delay=0.0, retry_jitter=False, sleep_fn=lambda _: None,
    )
    out = work_tmp / "out"
    job_id = pipeline.prepare_job(_request(video, out, concurrency=1))
    total = len(repo.load_chunks(job_id))
    assert total >= 2

    state = {"n": 0}
    lock = threading.Lock()
    second_seen = threading.Event()
    release_second = threading.Event()

    def blocking_handler(req):
        with lock:
            state["n"] += 1
            n = state["n"]
        if n == 1:
            return _success_response(req)
        second_seen.set()
        release_second.wait(timeout=20)
        return _success_response(req)

    asr_server["handler"] = blocking_handler
    child_script = Path(__file__).resolve().parent / "helpers" / "pipeline_child.py"
    cmd = [
        sys.executable, str(child_script),
        "--db", str(work_tmp / "state" / "jobs.sqlite3"),
        "--job-id", job_id,
        "--work-root", str(work_tmp / "work"),
        "--endpoint", asr_server["url"],
    ]
    env = dict(os.environ)
    env.pop("DEEPSEEK_API_KEY", None)
    child = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    assert second_seen.wait(timeout=20), "child never reached second request"
    assert repo.count_chunk_states(job_id)["done"] == 1
    assert repo.count_chunk_states(job_id)["in_flight"] == 1
    child.kill()
    child.communicate(timeout=10)
    release_second.set()

    # 硬杀后：第 2 片仍 in_flight；模拟下次启动恢复
    assert repo.load_chunks(job_id)[1].status == "in_flight"
    assert any((work_tmp / "work").iterdir()), "crashed process should leave its temp workdir"
    touched = repo.recover_on_startup()
    assert job_id in touched
    counts = repo.count_chunk_states(job_id)
    assert counts["done"] == 1 and counts["uncertain"] == 1 and counts["pending"] == total - 2
    assert repo.get_job(job_id).status == "needs_confirmation"
    attempts = repo.list_attempts(job_id, 1)
    assert len(attempts) == 1 and attempts[0].state == "uncertain"
    assert len(asr_server["requests"]) == 2

    # 未确认前重启：不发新请求
    asr_server["handler"] = _success_response
    no_confirm = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=30)
    assert no_confirm.returncode == 0, no_confirm.stderr[-300:]
    assert "needs_confirmation" in no_confirm.stdout
    assert len(asr_server["requests"]) == 2
    assert repo.count_chunk_states(job_id)["uncertain"] == 1

    # 用户明确确认后：只补 uncertain 和本来 pending 的片段；第 1 片不重发
    assert repo.confirm_uncertain_retry(job_id) == 1
    done_child = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60)
    assert done_child.returncode == 0, done_child.stderr[-500:]
    assert "done" in done_child.stdout
    # 首次发出 2 次（1 成功 + 1 被硬杀的不确定），确认后只补 remaining（总片段数 - 1）
    assert len(asr_server["requests"]) == 2 + (total - 1)
    assert repo.get_job(job_id) is None
    assert (out / "sample_27s.srt").is_file()
    # 启动清理：崩溃遗留的本应用临时目录删除（只清理带 marker 的本应用目录）
    assert cleanup_orphan_workdirs(work_tmp / "work") >= 1
    assert list((work_tmp / "work").iterdir()) == []


def test_acoustic_cache_prevents_second_full_decode(work_tmp, monkeypatch):
    import framevoice.core.pipeline as pipeline_module
    from framevoice.core.acoustic import AcousticFeatures

    feats = AcousticFeatures(
        frame_ms=10,
        db=tuple(-20.0 for _ in range(50)),
        onset=tuple(0.1 for _ in range(50)),
        active=tuple(True for _ in range(50)),
        nuclei_times_ms=(100, 200),
        nuclei_strengths=(5.0, 6.0),
        flatness=tuple(0.05 for _ in range(50)),
        band_db=tuple(-30.0 for _ in range(50)),
    )
    decode_calls = []
    monkeypatch.setattr(
        pipeline_module, "decode_pcm",
        lambda *a, **kw: (decode_calls.append(1) or (b"\0\1" * 4000)),
    )
    monkeypatch.setattr(pipeline_module, "acoustic_features_from_pcm", lambda pcm, **kw: feats)

    _repo, p1 = make_pipeline(work_tmp / "inst1")
    monkeypatch.setattr(p1, "_ac_cache_dir", lambda: work_tmp / "shared_ac")
    fake_source = Path(work_tmp / "video.mp4").resolve()
    got1 = p1._get_or_build_acoustic(fake_source, 1000, 12345, 60000, threading.Event())
    assert got1 is not None and len(decode_calls) == 1
    assert list(work_tmp.glob("shared_ac/*.fvac"))

    # 全新实例（无内存缓存）命中磁盘缓存，不应再触发全片解码
    _repo2, p2 = make_pipeline(work_tmp / "inst2")
    monkeypatch.setattr(p2, "_ac_cache_dir", lambda: work_tmp / "shared_ac")
    got2 = p2._get_or_build_acoustic(fake_source, 1000, 12345, 60000, threading.Event())
    assert got2 is not None
    assert len(decode_calls) == 1  # 仍为 1 次
    assert list(got2.db) == list(feats.db)
    assert got2.nuclei_times_ms == (100, 200)

    # 文件大小变化（不同媒体）则缓存失效、重新解码
    got3 = p2._get_or_build_acoustic(fake_source, 2000, 12345, 60000, threading.Event())
    assert got3 is not None and len(decode_calls) == 2
