"""单文件识别流水线：计划 → 并发识别 → 检查点 → 时间轴 → 原子落盘。

检查点规则（方案 5.8）：
- 发请求前把 pending 改成 in_flight 并写 attempts；
- 成功才写 done（同一事务写 text / request_id）；
- 结果不确定（uncertain）不会自动重发，必须有用户确认；
- SRT / TXT 各自记账，只有全部 required artifact 完成才算 done。
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import threading
import time
import uuid
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from ..common import constants
from ..common.security import redact_text
from .acoustic import (
    acoustic_cache_file,
    acoustic_features_from_pcm,
    analyze_acoustic_features,
    load_acoustic_cache,
    save_acoustic_cache,
)
from .asr import ASRFailure, request_asr, request_local_asr
from .checkpoints import (
    ArtifactRow,
    CheckpointError,
    CheckpointRepository,
    ChunkRow,
    JobRow,
)
from .media import (
    Chunk,
    MediaCancelled,
    MediaError,
    MediaTools,
    analyze_energy_envelope,
    decode_pcm,
    detect_silences,
    extract_chunk_wav,
    pauses_for_chunk,
    plan_chunks,
    probe_media,
    resolve_tools,
    silences_from_energy,
)
from .subtitles import Cue, build_plain_text, build_srt
from .timeline import TimelineError, get_aligner, polish_cues

_log = logging.getLogger("framevoice.core.pipeline")

PLAN_VERSION = "media-plan-v1"
DEFAULT_ALIGNER = "silence_aware"
MAX_AUTO_ATTEMPTS = 4
WORKDIR_PREFIX = "FrameVoice-"
WORKDIR_MARKER = ".framevoice-workdir"


class PipelineError(Exception):
    pass


class PipelineCancelled(PipelineError):
    pass


class _ChunkCancelled(Exception):
    pass


class _ChunkFailed(Exception):
    pass


class _ChunkUncertain(Exception):
    pass


@dataclass(frozen=True)
class PipelineEvent:
    stage: str
    message: str
    done: int = 0
    total: int = 0
    progress: float | None = None


@dataclass(frozen=True)
class JobRequest:
    source_path: str
    output_dir: str | None = None
    max_line_chars: int = 16
    save_txt: bool = True
    aligner_name: str = DEFAULT_ALIGNER
    target_ms: int = 12_000
    max_ms: int = 24_000
    min_ms: int = 1_000
    concurrency: int = constants.DEFAULT_CONCURRENCY
    noise_db: float = -35.0
    min_silence_s: float = 0.28
    # ASR 供应商配置：默认 http（DeepSeek 严格格式）；OpenAI 兼容接口通过 asr_model 或环境变量开启；
    # asr_backend="command" 时使用本地命令行工具离线识别（asr_command 含 {wav} 占位符）。
    asr_backend: str = "http"
    asr_model: str = ""
    asr_command: str = ""


@dataclass(frozen=True)
class PipelineOutcome:
    job_id: str
    status: str  # done | partial | failed | paused | needs_confirmation
    srt_path: str | None = None
    txt_path: str | None = None
    cue_count: int = 0
    chunk_count: int = 0
    total_chunks: int = 0
    audio_duration_ms: int = 0
    completed_chunks: int = 0
    error: str = ""
    uncertain_chunks: tuple[int, ...] = ()


EventCallback = Callable[[PipelineEvent], None] | None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _path_key(path: Path) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(str(path))))


def _allocate_output_paths(
    output_dir: Path, stem: str, save_txt: bool, *, reserved: set[str] | None = None
) -> dict[str, Path]:
    reserved_keys = {_path_key(Path(p)) for p in (reserved or ()) if str(p).strip()}

    def taken(path: Path) -> bool:
        return path.exists() or path.is_symlink() or _path_key(path) in reserved_keys

    for n in range(1, 10_000):
        base = stem if n == 1 else f"{stem} ({n})"
        srt = output_dir / f"{base}.srt"
        txt = output_dir / f"{base}.txt"
        if not taken(srt) and (not save_txt or not taken(txt)):
            return {"srt": srt, "txt": txt}
    raise PipelineError("输出目录中同名文件过多，无法分配输出路径。")


def _atomic_write(path: Path, payload: bytes) -> None:
    """写临时文件后原子落盘；目标在落盘瞬间已存在时失败，绝不覆盖别人的文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:10]}.tmp")
    try:
        tmp.write_bytes(payload)
        if os.name == "nt":
            # Windows 的 os.rename 在目标存在时抛 FileExistsError，不会覆盖。
            os.rename(tmp, path)
        else:
            # POSIX 的 rename 会覆盖目标；用硬链接实现原子的“仅当不存在时创建”。
            os.link(tmp, path)
            tmp.unlink(missing_ok=True)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except (Exception, SystemExit):
            pass


def _file_matches(path: Path, expected: bytes) -> bool:
    try:
        return path.is_file() and not path.is_symlink() and path.read_bytes() == expected
    except OSError:
        return False


def _path_has_foreign_file(path: Path, expected: bytes) -> bool:
    """目标位置是否被非本任务预期内容的文件占用；目录留给写入阶段报错。"""
    try:
        if path.is_symlink():
            return not _file_matches(path, expected)
        return path.is_file() and not _file_matches(path, expected)
    except OSError:
        return False


def cleanup_orphan_workdirs(work_base: str | os.PathLike | None = None) -> int:
    """启动时清理崩溃遗留的本应用临时音频目录（只动本应用标记的目录）。

    调用方必须确保此时没有别的实例在跑任务（应用用单实例锁保证）。
    """
    base = Path(work_base) if work_base is not None else Path(tempfile.gettempdir())
    try:
        if not base.is_dir():
            return 0
        entries = list(base.iterdir())
    except OSError:
        return 0
    cleaned = 0
    for child in entries:
        try:
            if not child.name.startswith(WORKDIR_PREFIX):
                continue
            if child.is_symlink() or not child.is_dir():
                continue
            if not (child / WORKDIR_MARKER).is_file():
                continue
            shutil.rmtree(child)
            if not child.exists():
                cleaned += 1
        except (OSError, SystemExit):
            # 外部安全删除钩子（如系统回收站限制）可能抛 SystemExit，孤儿目录留待下次清理。
            continue
    return cleaned


class TranscriptionPipeline:
    def __init__(
        self,
        repository: CheckpointRepository,
        tools: MediaTools | None = None,
        *,
        work_root: str | os.PathLike | None = None,
        max_attempts: int = MAX_AUTO_ATTEMPTS,
        retry_base_delay: float = 0.6,
        retry_max_delay: float = 6.0,
        retry_jitter: bool = True,
        sleep_fn: Callable[[float], None] = time.sleep,
    ):
        self.repo = repository
        self.tools = tools or resolve_tools()
        self.work_root = Path(work_root) if work_root is not None else None
        self.max_attempts = max(1, int(max_attempts))
        self.retry_base_delay = max(0.0, float(retry_base_delay))
        self.retry_max_delay = max(0.0, float(retry_max_delay))
        self.retry_jitter = bool(retry_jitter)
        self._sleep_fn = sleep_fn
        # 声学特征 / PCM 会话内缓存：prepare_job 与 _finalize 共享一次全片解码结果。
        self._session_acoustic: dict[tuple[str, int, int], object] = {}

    def _ac_cache_dir(self) -> Path:
        # 放在系统临时缓存目录而不是任务 work 目录：既保证 work 在结束后清空、不留下孤儿文件，
        # 又能跨进程 / 跨任务恢复共享声学特征缓存。
        return Path(tempfile.gettempdir()) / "framevoice_acoustic_cache"

    def _ac_cache_path(self, source: Path, size: int, mtime_ns: int) -> Path:
        return acoustic_cache_file(
            self._ac_cache_dir(), source, size=size, mtime_ns=mtime_ns, sample_rate=8000
        )

    def _get_or_build_acoustic(
        self, source: Path, size: int, mtime_ns: int, duration_ms: int, cancel: threading.Event
    ):
        """优先内存缓存 → 磁盘 .fvac 缓存 → 一次 FFmpeg 解码并写回缓存。"""
        key = (str(source), int(size), int(mtime_ns))
        if key in self._session_acoustic:
            return self._session_acoustic[key]
        cache_path = self._ac_cache_path(source, size, mtime_ns)
        cached = load_acoustic_cache(cache_path)
        if cached is not None:
            self._session_acoustic[key] = cached
            return cached
        pcm = decode_pcm(
            source, self.tools, sample_rate=8000,
            timeout=max(120.0, float(duration_ms) / 1000.0 * 2.0), cancel_event=cancel,
        )
        feats = acoustic_features_from_pcm(pcm, sample_rate=8000)
        if feats is not None:
            self._session_acoustic[key] = feats
            try:
                save_acoustic_cache(cache_path, feats)
            except (Exception, SystemExit):
                pass
        return feats

    @staticmethod
    def _emit(callback: EventCallback, event: PipelineEvent) -> None:
        if callback is not None:
            callback(event)

    def prepare_job(
        self,
        request: JobRequest,
        *,
        on_event: EventCallback = None,
        cancel_event: threading.Event | None = None,
    ) -> str:
        """探测、找停顿、规划并写入检查点；此时还没有发任何 API 请求。"""
        source = Path(request.source_path).expanduser()
        if not source.is_file():
            raise PipelineError(f"找不到视频 / 音频文件：{source}")
        source = source.resolve()
        if not (4 <= int(request.max_line_chars) <= 40):
            raise PipelineError("每行字数设置超出范围。")
        if not (constants.MIN_CONCURRENCY <= int(request.concurrency) <= constants.MAX_CONCURRENCY):
            raise PipelineError("并发数设置超出范围。")
        try:
            aligner = get_aligner(request.aligner_name)
        except TimelineError as exc:
            raise PipelineError(str(exc)) from exc
        cancel = cancel_event or threading.Event()
        if cancel.is_set():
            raise PipelineCancelled("已取消")
        self._emit(on_event, PipelineEvent("analyzing", "正在读取媒体信息…", progress=0.02))
        try:
            info = probe_media(source, self.tools)
        except MediaError as exc:
            raise PipelineError(str(exc)) from exc
        if cancel.is_set():
            raise PipelineCancelled("已取消")
        self._emit(on_event, PipelineEvent("analyzing", "正在寻找停顿，智能分片…", progress=0.05))
        pauses = None
        if aligner.name == "silence_aware":
            try:
                src_stat = source.stat()
                feats = self._get_or_build_acoustic(
                    source, src_stat.st_size, src_stat.st_mtime_ns, info.duration_ms, cancel
                )
                if feats is not None:
                    energy = feats.energy_envelope()
                    pauses = silences_from_energy(
                        energy, info.duration_ms,
                        noise_db=float(request.noise_db), min_silence_s=float(request.min_silence_s),
                    )
            except MediaCancelled as exc:
                raise PipelineCancelled("已取消") from exc
            except Exception:
                pauses = None
        if pauses is None:
            try:
                pauses = detect_silences(
                    source, info.duration_ms, self.tools,
                    noise_db=float(request.noise_db), min_silence_s=float(request.min_silence_s),
                    cancel_event=cancel,
                )
            except MediaCancelled as exc:
                raise PipelineCancelled("已取消") from exc
            except MediaError as exc:
                raise PipelineError(str(exc)) from exc
        if cancel.is_set():
            raise PipelineCancelled("已取消")
        self._emit(on_event, PipelineEvent("analyzing", "正在规划识别片段…", progress=0.09))
        try:
            chunks = plan_chunks(
                info.duration_ms, pauses,
                target_ms=int(request.target_ms), max_ms=int(request.max_ms), min_ms=int(request.min_ms),
            )
        except ValueError as exc:
            raise PipelineError(f"分片参数不合法：{exc}") from exc
        out_dir = Path(request.output_dir).expanduser() if request.output_dir else source.parent
        out_dir = out_dir.resolve()
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise PipelineError(f"无法创建输出目录：{exc}") from exc
        save_txt = bool(request.save_txt)
        try:
            reserved_paths = self.repo.reserved_output_paths()
        except CheckpointError as exc:
            raise PipelineError(f"无法读取未完成任务已占用的输出路径：{exc}") from exc
        paths = _allocate_output_paths(out_dir, source.stem, save_txt, reserved=reserved_paths)
        now = _utc_now()
        job_id = str(uuid.uuid4())
        config = {
            "output_dir": str(out_dir),
            "max_line_chars": int(request.max_line_chars),
            "save_txt": save_txt,
            "aligner_name": aligner.name,
            "aligner_version": int(aligner.version),
            "target_ms": int(request.target_ms),
            "max_ms": int(request.max_ms),
            "min_ms": int(request.min_ms),
            "noise_db": float(request.noise_db),
            "min_silence_s": float(request.min_silence_s),
            "concurrency": int(request.concurrency),
            "asr_backend": str(request.asr_backend or "http"),
            "asr_model": str(request.asr_model or ""),
            "asr_command": str(request.asr_command or ""),
        }
        job = JobRow(
            id=job_id, source_path=str(source), source_size=source.stat().st_size,
            source_mtime_ns=source.stat().st_mtime_ns, audio_duration_ms=info.duration_ms,
            video_duration_ms=info.video_duration_ms, status="waiting", pause_reason="",
            last_error="", config=config, plan_version=PLAN_VERSION,
            aligner_name=aligner.name, aligner_version=int(aligner.version),
            created_at=now, updated_at=now,
        )
        chunk_rows = [
            ChunkRow(
                job_id=job_id, idx=c.index, start_ms=c.start_ms, end_ms=c.end_ms,
                effective_end_ms=None,
                pauses=tuple(pauses_for_chunk(pauses, c.start_ms, c.end_ms)),
                status="pending", text=None, duration_ms=None, request_id=None,
                error="", attempt_count=0,
            )
            for c in chunks
        ]
        artifacts = [
            ArtifactRow(
                job_id=job_id, kind="srt", required=True, state="pending",
                planned_path=str(paths["srt"]), error="", updated_at=now,
            ),
            ArtifactRow(
                job_id=job_id, kind="txt", required=save_txt,
                state="pending" if save_txt else "not_required",
                planned_path=str(paths["txt"]) if save_txt else "", error="", updated_at=now,
            ),
        ]
        try:
            self.repo.create_job(job, chunk_rows, artifacts)
        except CheckpointError as exc:
            raise PipelineError(f"无法写入任务检查点：{exc}") from exc
        _log.info(
            "job prepared: id=%s chunks=%d duration_ms=%d pauses=%d aligner=%s",
            job_id[:8], len(chunks), int(info.duration_ms), len(pauses), aligner.name,
        )
        self._emit(on_event, PipelineEvent("queued", f"已规划 {len(chunks)} 个识别片段", 0, len(chunks), 0.1))
        return job_id

    def process(
        self,
        job_id: str,
        *,
        api_key: str,
        endpoint: str | None = None,
        on_event: EventCallback = None,
        cancel_event: threading.Event | None = None,
    ) -> PipelineOutcome:
        """继续一个任务：只发送 pending 片段；不确定片段必须另行确认。"""
        cancel = cancel_event or threading.Event()
        job = self.repo.get_job(job_id)
        if job is None:
            raise PipelineError("任务不存在或已完成。")
        backend = self._job_asr_backend(job)
        if backend != "command" and not (api_key or "").strip() and not self._job_allow_no_key(job):
            raise PipelineError("尚未配置 DeepSeek API Key。")

        # 源文件指纹 / 版本失效保护
        try:
            st = os.stat(job.source_path)
        except OSError:
            err = "源文件不存在或已移动，无法继续识别。"
            self.repo.set_job_state(job_id, "failed", pause_reason="source_missing", error=err)
            return self._outcome(job_id, "failed", err)
        if st.st_size != job.source_size or st.st_mtime_ns != job.source_mtime_ns:
            err = "源文件在创建任务后已发生变化，旧的分片与识别结果已失效。请移除本任务并重新添加当前文件。"
            self.repo.set_job_state(job_id, "failed", pause_reason="source_changed", error=err)
            return self._outcome(job_id, "failed", err)
        try:
            aligner = get_aligner(job.aligner_name)
        except TimelineError as exc:
            self.repo.set_job_state(job_id, "failed", pause_reason="aligner_missing", error=str(exc))
            return self._outcome(job_id, "failed", str(exc))
        if job.plan_version != PLAN_VERSION or int(job.aligner_version) != int(aligner.version):
            err = "任务由不同版本的分片 / 对齐策略创建，检查点已失效。请移除本任务并重新添加文件。"
            self.repo.set_job_state(job_id, "failed", pause_reason="version_changed", error=err)
            return self._outcome(job_id, "failed", err)

        chunks = self.repo.load_chunks(job_id)
        if not chunks:
            err = "任务没有可用的分片检查点。"
            self.repo.set_job_state(job_id, "failed", pause_reason="empty_plan", error=err)
            return self._outcome(job_id, "failed", err)
        # uncertain 必须先由用户确认，绝不能偷偷重发。
        if job.status == "needs_confirmation" or any(c.status == "uncertain" for c in chunks):
            err = "有片段结果不确定，需要你明确确认是否重试；重试可能再次计费。"
            if job.status != "needs_confirmation":
                self.repo.set_job_state(job_id, "needs_confirmation", pause_reason="uncertain", error=err)
            return self._outcome(job_id, "needs_confirmation", err)
        if cancel.is_set():
            self.repo.set_job_state(job_id, "paused", pause_reason="user_cancelled")
            return self._outcome(job_id, "paused")

        _log.info(
            "job process start: id=%s chunks=%d done=%d status=%s",
            job_id[:8], len(chunks), sum(1 for c in chunks if c.status == "done"), job.status,
        )
        self.repo.set_job_state(job_id, "running", pause_reason="", error="")
        if all(c.status == "done" for c in chunks):
            return self._finalize(job, chunks, on_event=on_event, cancel=cancel)

        total = len(chunks)
        done_count = sum(1 for c in chunks if c.status == "done")
        self._emit(on_event, PipelineEvent(
            "transcribing", f"识别中 {done_count}/{total}", done_count, total,
            done_count / total if total else 0.0,
        ))
        work_base = self.work_root if self.work_root is not None else Path(tempfile.gettempdir())
        try:
            work_base.mkdir(parents=True, exist_ok=True)
            # 不用 tempfile.mkdtemp：它在 Windows 上会生成 0700 风格的受限 ACL，
            # 在部分受限运行环境里子进程 ffmpeg 会无法写文件。普通 mkdir 继承目录权限。
            workdir = work_base / f"{WORKDIR_PREFIX}{job.id[:8]}-{uuid.uuid4().hex[:8]}"
            workdir.mkdir(mode=0o755, parents=False, exist_ok=False)
            (workdir / WORKDIR_MARKER).write_text(job.id, encoding="utf-8")
        except OSError as exc:
            err = f"无法创建临时音频目录：{exc}"
            self.repo.set_job_state(job_id, "failed", pause_reason="temp_dir_error", error=err)
            return self._outcome(job_id, "failed", err)

        first_error = ""
        uncertain_any = False
        aborted = False
        pending = deque(c for c in chunks if c.status == "pending")
        worker_count = max(
            1,
            min(
                int(job.config.get("concurrency", constants.DEFAULT_CONCURRENCY)),
                len(pending),
                constants.MAX_CONCURRENCY,
            ),
        )
        running: dict = {}
        try:
            with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="framevoice-asr") as executor:
                while pending or running:
                    if cancel.is_set():
                        aborted = True
                    while pending and not aborted and len(running) < worker_count:
                        chunk = pending.popleft()
                        fut = executor.submit(
                            self._transcribe_one, job, chunk, api_key, endpoint, cancel, workdir
                        )
                        running[fut] = chunk.idx
                    if not running:
                        break
                    done_set, _ = wait(running.keys(), timeout=0.1, return_when=FIRST_COMPLETED)
                    if not done_set:
                        continue
                    for fut in done_set:
                        idx = running.pop(fut)
                        try:
                            fut.result()
                            done_count += 1
                            self._emit(on_event, PipelineEvent(
                                "transcribing", f"识别中 {done_count}/{total}", done_count, total,
                                done_count / total if total else 0.0,
                            ))
                        except _ChunkUncertain as exc:
                            aborted = True
                            uncertain_any = True
                            first_error = first_error or str(exc)
                        except _ChunkFailed as exc:
                            aborted = True
                            first_error = first_error or str(exc)
                        except _ChunkCancelled:
                            aborted = True
                        except Exception as exc:  # 未预期错误：不要把错误伪装成成功
                            aborted = True
                            first_error = first_error or f"意外错误（{type(exc).__name__}）：{redact_text(exc, limit=220)}"
                    if aborted:
                        # 还没开始执行的 Future 取消；已经开始的请求必须等它落地并记账。
                        for fut in list(running):
                            if fut.cancel():
                                running.pop(fut)
        finally:
            try:
                shutil.rmtree(workdir, ignore_errors=True)
            except (Exception, SystemExit):
                # 临时目录清理绝不能反过来杀死已完成的识别任务；残留目录由下次启动清理。
                pass

        chunks = self.repo.load_chunks(job_id)
        counts = {s: sum(1 for c in chunks if c.status == s) for s in ("pending", "in_flight", "done", "uncertain")}
        all_done = counts["done"] == len(chunks) and counts["pending"] == 0 and counts["in_flight"] == 0 and counts["uncertain"] == 0
        if all_done:
            return self._finalize(job, chunks, on_event=on_event, cancel=cancel)
        if counts["uncertain"] > 0 or uncertain_any:
            err = first_error or "有片段结果不确定，需要你确认是否重试；重试可能再次计费。"
            self.repo.set_job_state(job_id, "needs_confirmation", pause_reason="uncertain", error=err)
            return self._outcome(job_id, "needs_confirmation", err)
        if cancel.is_set():
            self.repo.set_job_state(job_id, "paused", pause_reason="user_cancelled")
            return self._outcome(job_id, "paused")
        if first_error:
            self.repo.set_job_state(job_id, "failed", pause_reason="identify_failed", error=first_error)
            return self._outcome(job_id, "failed", first_error)
        err = "任务未全部完成，但未记录到明确错误。"
        self.repo.set_job_state(job_id, "failed", pause_reason="incomplete", error=err)
        return self._outcome(job_id, "failed", err)

    def _sleep_with_cancel(self, delay: float, cancel_event: threading.Event) -> bool:
        """睡 delay 秒；返回 True 表示收到取消。测试可注入无耗时 sleep_fn。"""
        if delay <= 0:
            return cancel_event.is_set()
        if self._sleep_fn is not time.sleep:
            self._sleep_fn(delay)
            return cancel_event.is_set()
        stop_at = time.monotonic() + delay
        while True:
            if cancel_event.is_set():
                return True
            remaining = stop_at - time.monotonic()
            if remaining <= 0:
                return False
            self._sleep_fn(min(remaining, 0.05))

    def _retry_delay(self, attempts_done: int, retry_after_s: float | None) -> float:
        delay = min(self.retry_max_delay, self.retry_base_delay * (2 ** max(0, attempts_done - 1)))
        if retry_after_s is not None:
            delay = min(60.0, max(delay, float(retry_after_s)))
        if self.retry_jitter and delay > 0:
            import random
            delay += random.uniform(0.0, min(0.3, delay * 0.25))
        return min(60.0, delay)

    @staticmethod
    def _job_asr_backend(job: JobRow) -> str:
        cfg = job.config or {}
        return str(cfg.get("asr_backend") or os.environ.get("FRAMEVOICE_ASR_BACKEND") or "http").strip().lower()

    @staticmethod
    def _job_allow_no_key(job: JobRow) -> bool:
        return os.environ.get("FRAMEVOICE_ASR_ALLOW_NO_KEY", "").strip() == "1"

    def _transcribe_one(
        self,
        job: JobRow,
        chunk_row: ChunkRow,
        api_key: str,
        endpoint: str | None,
        cancel_event: threading.Event,
        workdir: Path,
    ) -> None:
        try:
            self._transcribe_one_impl(job, chunk_row, api_key, endpoint, cancel_event, workdir)
        finally:
            try:
                (workdir / f"chunk_{int(chunk_row.idx) + 1:04d}.wav").unlink(missing_ok=True)
            except (Exception, SystemExit):
                pass

    def _transcribe_one_impl(
        self,
        job: JobRow,
        chunk_row: ChunkRow,
        api_key: str,
        endpoint: str | None,
        cancel_event: threading.Event,
        workdir: Path,
    ) -> None:
        if cancel_event.is_set():
            raise _ChunkCancelled()
        idx = chunk_row.idx
        wav_path = workdir / f"chunk_{idx + 1:04d}.wav"
        try:
            extracted = extract_chunk_wav(
                job.source_path, Chunk(idx, chunk_row.start_ms, chunk_row.end_ms),
                wav_path, self.tools, total_duration_ms=job.audio_duration_ms,
                cancel_event=cancel_event,
            )
        except MediaCancelled as exc:
            raise _ChunkCancelled() from exc
        except MediaError as exc:
            raise _ChunkFailed(f"第 {idx + 1} 段音频处理失败：{exc}") from exc
        if cancel_event.is_set():
            raise _ChunkCancelled()

        cfg = job.config or {}
        backend = self._job_asr_backend(job)
        model_name = str(cfg.get("asr_model") or os.environ.get("FRAMEVOICE_ASR_MODEL") or "").strip()
        openai_compat = os.environ.get("FRAMEVOICE_ASR_OPENAI_COMPAT", "").strip() == "1" or bool(model_name)
        api_key_required = not self._job_allow_no_key(job)
        command_tpl = str(cfg.get("asr_command") or os.environ.get("FRAMEVOICE_LOCAL_ASR_COMMAND") or "").strip()
        wav_bytes = b""
        if backend != "command":
            try:
                wav_bytes = wav_path.read_bytes()
            except OSError as exc:
                raise _ChunkFailed(f"第 {idx + 1} 段音频读取失败：{exc}") from exc

        attempts_done = 0
        while True:
            attempts_done += 1
            if cancel_event.is_set():
                raise _ChunkCancelled()
            attempt_id = self.repo.mark_chunk_in_flight(job.id, idx)
            try:
                if backend == "command":
                    result = request_local_asr(
                        wav_path, command_tpl, timeout=600.0, cancel_event=cancel_event,
                    )
                else:
                    result = request_asr(
                        wav_bytes, api_key=api_key, endpoint=endpoint,
                        filename=f"chunk_{idx + 1:04d}.wav", timeout=120.0,
                        model=model_name or None, allow_openai_shape=openai_compat,
                        fallback_duration_ms=int(extracted.wav.duration_ms),
                        api_key_required=api_key_required, cancel_event=cancel_event,
                    )
            except ASRFailure as exc:
                if exc.kind == "cancelled" or cancel_event.is_set():
                    try:
                        self.repo.mark_attempt_definite_failure(
                            job.id, idx, attempt_id, http_status=None,
                            error_kind="cancelled", error_message="cancelled",
                        )
                    except Exception:
                        pass
                    raise _ChunkCancelled() from None
                if exc.uncertain:
                    _log.warning(
                        "chunk uncertain: id=%s idx=%d attempt=%d kind=%s status=%s",
                        job.id[:8], idx, attempts_done, exc.kind, exc.status,
                    )
                    self.repo.mark_chunk_uncertain(
                        job.id, idx, attempt_id, http_status=exc.status,
                        error_kind=exc.kind, error_message=str(exc),
                    )
                    raise _ChunkUncertain(str(exc)) from None
                if exc.retryable and attempts_done < self.max_attempts:
                    self.repo.mark_attempt_definite_failure(
                        job.id, idx, attempt_id, http_status=exc.status,
                        error_kind=exc.kind, error_message=str(exc),
                    )
                    delay = self._retry_delay(attempts_done, exc.retry_after_s)
                    _log.info(
                        "chunk retry scheduled: id=%s idx=%d attempt=%d kind=%s status=%s delay_s=%.2f",
                        job.id[:8], idx, attempts_done, exc.kind, exc.status, delay,
                    )
                    if self._sleep_with_cancel(delay, cancel_event):
                        raise _ChunkCancelled()
                    continue
                self.repo.mark_attempt_definite_failure(
                    job.id, idx, attempt_id, http_status=exc.status,
                    error_kind=exc.kind, error_message=str(exc),
                )
                raise _ChunkFailed(f"第 {idx + 1} 段识别失败：{exc}") from None
            except Exception as exc:
                # 已经发出过请求后的未知异常：保守归为结果不确定，不能静默重发。
                msg = f"请求异常（{type(exc).__name__}）：{redact_text(exc, limit=200)}"
                try:
                    self.repo.mark_chunk_uncertain(
                        job.id, idx, attempt_id, http_status=None,
                        error_kind="unexpected_exception", error_message=msg,
                    )
                except Exception:
                    pass
                raise _ChunkUncertain(msg) from None
            else:
                self.repo.mark_chunk_success(
                    job.id, idx, attempt_id, text=result.text,
                    duration_ms=result.duration_ms, request_id=result.request_id,
                    effective_end_ms=extracted.effective_end_ms,
                )
                return

    @staticmethod
    def _artifact_is_ok(path: Path, cue_count: int) -> bool:
        try:
            return path.is_file() and (cue_count == 0 or path.stat().st_size > 0)
        except OSError:
            return False

    @classmethod
    def _artifact_needs_write(cls, artifact: ArtifactRow, path: Path, cue_count: int) -> bool:
        if not artifact.required or artifact.state == "not_required":
            return False
        return not (artifact.state == "done" and cls._artifact_is_ok(path, cue_count))

    def _resolve_output_conflicts(
        self,
        job: JobRow,
        artifacts: list[ArtifactRow],
        contents: dict[str, bytes],
        cue_count: int,
    ) -> list[ArtifactRow]:
        """为被外部文件抢占的待写产物重新分配 (2)/(3) 路径，并把新路径写回检查点。

        同一输出目录内多个任务的占位已在 prepare_job 时避开；这里处理 prepare 之后
        才出现的外部文件（例如另一程序同时写入同名 SRT），保证最终落盘也不覆盖。
        """
        by_kind = {a.kind: a for a in artifacts}
        srt = by_kind.get("srt")
        txt = by_kind.get("txt")
        if srt is None:
            return artifacts
        srt_path = Path(srt.planned_path)
        txt_required = txt is not None and txt.required and txt.state != "not_required"
        txt_path = Path(txt.planned_path) if txt_required and txt is not None else None
        srt_needs = self._artifact_needs_write(srt, srt_path, cue_count)
        txt_needs = bool(
            txt is not None and txt_path is not None and self._artifact_needs_write(txt, txt_path, cue_count)
        )
        if not srt_needs and not txt_needs:
            return artifacts
        srt_conflict = srt_needs and _path_has_foreign_file(srt_path, contents["srt"])
        txt_conflict = bool(
            txt_needs and txt_path is not None and _path_has_foreign_file(txt_path, contents["txt"])
        )
        if not srt_conflict and not txt_conflict:
            return artifacts

        out_dir = Path(str(job.config.get("output_dir") or Path(job.source_path).parent))
        stem = Path(job.source_path).stem
        updates: dict[str, Path] = {}
        if srt_needs and txt_needs:
            # SRT / TXT 都还没写：整对换到下一个可用编号，保持同名成对。
            try:
                reserved = self.repo.reserved_output_paths(exclude_job_id=job.id)
            except CheckpointError as exc:
                raise PipelineError(f"无法读取输出路径占用情况：{exc}") from exc
            fresh = _allocate_output_paths(out_dir, stem, True, reserved=reserved)
            updates["srt"] = fresh["srt"]
            updates["txt"] = fresh["txt"]
        elif srt_needs and not txt_required:
            # 不需要 TXT：只给 SRT 换路径。
            try:
                reserved = self.repo.reserved_output_paths(exclude_job_id=job.id)
            except CheckpointError as exc:
                raise PipelineError(f"无法读取输出路径占用情况：{exc}") from exc
            fresh = _allocate_output_paths(out_dir, stem, False, reserved=reserved)
            updates["srt"] = fresh["srt"]
        else:
            # 已有一份合法产物（例如部分完成时 SRT 已写好）或成对关系已被占用：
            # 不擅自改名单个文件；落盘时的“不覆盖”写入会失败并如实报告，由用户决定。
            return artifacts

        for kind, path in updates.items():
            self.repo.update_artifact_planned_path(job.id, kind, str(path))
        return self.repo.load_artifacts(job.id)

    def _finalize(
        self,
        job: JobRow,
        chunks: list[ChunkRow],
        *,
        on_event: EventCallback,
        cancel: threading.Event,
    ) -> PipelineOutcome:
        job_id = job.id
        total = len(chunks)
        self._emit(on_event, PipelineEvent(
            "finalizing", "正在生成字幕文件…", total, total, 0.97,
        ))
        config = job.config
        try:
            aligner = get_aligner(job.aligner_name)
            energy = None
            acoustic = None
            if job.aligner_name == "silence_aware":
                # 优先复用 prepare_job 阶段已解码的特征或磁盘缓存，避免再次全片 FFmpeg 解码。
                try:
                    feats = self._get_or_build_acoustic(
                        Path(job.source_path), int(job.source_size), int(job.source_mtime_ns),
                        int(job.audio_duration_ms), cancel,
                    )
                except Exception:
                    feats = None
                if feats is None:
                    try:
                        acoustic = analyze_acoustic_features(
                            job.source_path,
                            self.tools,
                            timeout=max(120.0, job.audio_duration_ms / 1000.0 * 2.0),
                            cancel_event=cancel,
                        )
                    except Exception:
                        acoustic = None
                else:
                    acoustic = feats
                if acoustic is not None:
                    energy = acoustic.energy_envelope()
                else:
                    try:
                        energy = analyze_energy_envelope(
                            job.source_path,
                            self.tools,
                            timeout=max(120.0, job.audio_duration_ms / 1000.0 * 2.0),
                            cancel_event=cancel,
                        )
                    except Exception:
                        # 轻量增强失败时退回原有停顿 + 权重对齐，不影响成稿。
                        energy = None
            cues: list[Cue] = []
            for c in chunks:
                if c.status != "done":
                    raise PipelineError("还有片段未完成，不能生成字幕。")
                text = c.text or ""
                if not text.strip():
                    continue
                end_ms = c.effective_end_ms if c.effective_end_ms is not None else c.end_ms
                cues.extend(aligner.align(
                    text, chunk_start_ms=c.start_ms, chunk_end_ms=end_ms,
                    pauses=c.pauses, max_line_chars=int(config.get("max_line_chars", 16)),
                    energy=energy, acoustic=acoustic,
                ))
            # 跨分片全局阅读节奏整形：消除分片接缝处贴死 / 重叠，控制最小停留与阅读速度。
            cues = polish_cues(
                cues, duration_ms=int(job.audio_duration_ms),
                min_gap_ms=20, min_duration_ms=300, max_cps=22.0,
            )
            srt_text = build_srt(cues)
            txt_text = build_plain_text([c.text or "" for c in chunks])
            cue_count = len(cues)
        except Exception as exc:
            err = f"生成字幕失败：{redact_text(exc, limit=220)}"
            self.repo.set_job_state(job_id, "failed", pause_reason="render_error", error=err)
            return self._outcome(job_id, "failed", err)

        artifacts = self.repo.load_artifacts(job_id)
        contents = {"srt": srt_text.encode("utf-8"), "txt": txt_text.encode("utf-8")}
        try:
            artifacts = self._resolve_output_conflicts(job, artifacts, contents, cue_count)
        except Exception as exc:
            err = f"生成字幕失败：{redact_text(exc, limit=220)}"
            self.repo.set_job_state(job_id, "failed", pause_reason="artifact_failed", error=err)
            return self._outcome(job_id, "failed", err)
        for artifact in artifacts:
            if not artifact.required or artifact.state == "not_required":
                continue
            kind = artifact.kind
            path = Path(artifact.planned_path)
            expected = contents[kind]
            if artifact.state == "done" and self._artifact_is_ok(path, cue_count):
                continue
            try:
                if _file_matches(path, expected):
                    # 上次可能在文件已原子落盘、但检查点还没记为 done 时中断；内容一致就直接认领。
                    self.repo.mark_artifact_done(job_id, kind)
                    if self._artifact_is_ok(path, cue_count):
                        continue
                self.repo.mark_artifact_writing(job_id, kind)
                _atomic_write(path, expected)
                if not self._artifact_is_ok(path, cue_count):
                    raise OSError("写入后文件不存在或为空")
                self.repo.mark_artifact_done(job_id, kind)
            except Exception as exc:
                msg = f"{'字幕' if kind == 'srt' else '纯文本稿'}写入失败：{redact_text(exc, limit=180)}"
                try:
                    self.repo.mark_artifact_failed(job_id, kind, msg)
                except Exception:
                    pass
                if kind == "srt":
                    break

        artifacts = self.repo.load_artifacts(job_id)
        by_kind = {a.kind: a for a in artifacts}
        srt = by_kind.get("srt")
        txt = by_kind.get("txt")
        if srt is None or srt.state != "done":
            err = (srt.error if srt and srt.error else "字幕写入失败。")
            self.repo.set_job_state(job_id, "failed", pause_reason="artifact_failed", error=err)
            return self._outcome(job_id, "failed", err)
        if txt is not None and txt.required and txt.state != "done":
            err = "字幕已保存，但" + (txt.error or "纯文本稿写入失败。")
            self.repo.set_job_state(job_id, "partial", pause_reason="txt_failed", error=err)
            return self._outcome(job_id, "partial", err, cue_count=cue_count)

        outcome = self._outcome(job_id, "done", cue_count=cue_count)
        try:
            self.repo.delete_job(job_id)
        except Exception:
            # 输出已经成功落盘，保持 done 数据库状态作为记录；下次启动可人工移除。
            try:
                self.repo.set_job_state(job_id, "done")
            except Exception:
                pass
        self._emit(on_event, PipelineEvent("finished", "字幕已生成", total, total, 1.0))
        return outcome

    def _outcome(
        self, job_id: str, status: str, error: str = "", *, cue_count: int = 0
    ) -> PipelineOutcome:
        job = self.repo.get_job(job_id)
        if job is None:
            return PipelineOutcome(job_id=job_id, status=status)
        if status == "done":
            _log.info("job outcome done: id=%s cues=%d", job_id[:8], cue_count)
        elif status in {"failed", "needs_confirmation"}:
            _log.warning("job outcome %s: id=%s error=%s", status, job_id[:8], redact_text(error, limit=300))
        else:
            _log.info("job outcome %s: id=%s", status, job_id[:8])
        chunks = self.repo.load_chunks(job_id)
        artifacts = self.repo.load_artifacts(job_id)
        srt = next((a for a in artifacts if a.kind == "srt"), None)
        txt = next((a for a in artifacts if a.kind == "txt"), None)
        return PipelineOutcome(
            job_id=job_id,
            status=status,
            srt_path=srt.planned_path if srt is not None and srt.state == "done" else None,
            txt_path=txt.planned_path if txt is not None and txt.required and txt.state == "done" else None,
            cue_count=cue_count,
            chunk_count=len(chunks),
            total_chunks=len(chunks),
            audio_duration_ms=job.audio_duration_ms,
            completed_chunks=sum(1 for c in chunks if c.status == "done"),
            error=redact_text(error, limit=600) if error else "",
            uncertain_chunks=tuple(c.idx for c in chunks if c.status == "uncertain"),
        )
