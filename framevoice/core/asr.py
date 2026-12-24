"""DeepSeek ASR 最小客户端：multipart 请求、响应校验、失败分类。

阶段 0 烟测先用这一层；它还没有流水线重试 / 检查点逻辑。
重试分类必须区分「确定没有受理」与「结果不确定」，见方案 5.5 / 5.8。
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shlex
import shutil
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.request
import uuid
import wave
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from ..common.security import redact_text

_log = logging.getLogger("framevoice.core.asr")

DEFAULT_ASR_ENDPOINT = "https://api.deepseek.com/v1/tools/asr"


def get_default_endpoint() -> str:
    """默认官方地址；FRAMEVOICE_ASR_ENDPOINT 仅供本地测试 / 代理使用。"""
    return os.environ.get("FRAMEVOICE_ASR_ENDPOINT", "").strip() or DEFAULT_ASR_ENDPOINT


@dataclass(frozen=True)
class ASRResult:
    text: str
    duration_ms: int
    request_id: str
    http_status: int = 200
    elapsed_ms: int = 0


class ASRFailure(Exception):
    """带分类的失败。

    uncertain=True 表示请求可能已被服务端处理 / 计费，恢复时不能静默重发。
    retryable=True 表示当前可以安全地做有限自动重试（尚未产生结果）。
    """

    def __init__(
        self,
        message: str,
        *,
        kind: str,
        status: int | None = None,
        detail: str = "",
        uncertain: bool = False,
        retryable: bool = False,
        error_code: str = "",
        top_level_keys: tuple[str, ...] = (),
        retry_after_s: float | None = None,
    ):
        super().__init__(message)
        self.message = message
        self.kind = kind
        self.status = status
        self.detail = detail
        self.uncertain = uncertain
        self.retryable = retryable
        self.error_code = error_code
        self.top_level_keys = tuple(top_level_keys)
        self.retry_after_s = retry_after_s

    def __str__(self) -> str:
        return self.message


def _safe_filename(filename: str) -> str:
    # 只允许通用文件名形态，不把原始视频名带进请求。
    name = Path(str(filename)).name
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    return name or "chunk.wav"


def build_multipart(
    audio_bytes: bytes,
    filename: str = "chunk_0001.wav",
    *,
    boundary: str | None = None,
    fields: dict[str, str] | None = None,
) -> tuple[bytes, str]:
    """构造 multipart/form-data；默认仅含 file 字段，传入 fields 时追加 model 等附加字段。"""
    if not audio_bytes:
        raise ValueError("音频数据不能为空")
    bom = boundary or ("----FrameVoiceBoundary" + secrets.token_hex(16))
    safe_name = _safe_filename(filename)
    chunk = (
        f"--{bom}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{safe_name}"\r\n'
        "Content-Type: audio/wav\r\n"
        "\r\n"
    ).encode("utf-8")
    parts = [chunk, audio_bytes]
    for key, value in (fields or {}).items():
        clean_key = re.sub(r"[^A-Za-z0-9_-]", "", str(key))
        clean_val = str(value).replace("\r", " ").replace("\n", " ")
        if clean_key:
            parts.append(
                f'--{bom}\r\nContent-Disposition: form-data; name="{clean_key}"\r\n\r\n{clean_val}\r\n'.encode("utf-8")
            )
    tail = f"\r\n--{bom}--\r\n".encode("utf-8")
    return b"".join(parts) + tail, bom


def _details_from_body(payload: object, raw: bytes) -> tuple[str, str, tuple[str, ...]]:
    top_keys: tuple[str, ...] = ()
    if isinstance(payload, dict):
        top_keys = tuple(str(k) for k in payload.keys())
        err = payload.get("error")
        if isinstance(err, dict):
            detail = str(err.get("message") or "")
            code = str(err.get("code") or err.get("type") or "")
        elif isinstance(err, str):
            detail, code = err, ""
        else:
            detail = str(payload.get("message") or payload.get("detail") or "")
            code = str(payload.get("code") or "")
    else:
        detail, code = raw[:200].decode("utf-8", "replace"), ""
    detail = redact_text(" ".join(detail.split()), limit=240)
    code = redact_text(code, limit=80)
    return detail, code, top_keys


def _http_failure(status: int, raw: bytes, headers=None) -> ASRFailure:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except Exception:
        payload = None
    detail, code, top_keys = _details_from_body(payload, raw)
    retry_after_s: float | None = None
    if headers is not None:
        try:
            value = headers.get("Retry-After")
            if value is not None:
                text_value = str(value).strip()
                try:
                    parsed = float(text_value)
                except ValueError:
                    # RFC 9110 也允许 HTTP-date 形式。
                    when = parsedate_to_datetime(text_value)
                    if when.tzinfo is None:
                        when = when.replace(tzinfo=timezone.utc)
                    parsed = (when - datetime.now(timezone.utc)).total_seconds()
                if parsed == parsed and parsed >= 0:  # 排除 NaN
                    retry_after_s = min(parsed, 60.0)
        except (TypeError, ValueError, OverflowError):
            retry_after_s = None
    common = dict(
        status=status, detail=detail, error_code=code, top_level_keys=top_keys,
        retry_after_s=retry_after_s,
    )
    if status == 400:
        return ASRFailure(
            "接口拒绝了这次请求：音频格式不受支持或请求字段有误。",
            kind="bad_request", **common,
        )
    if status == 401:
        return ASRFailure("API Key 无效或已失效，请到设置里检查。", kind="auth", **common)
    if status == 402:
        return ASRFailure("账户余额不足，请充值后重试。", kind="balance", **common)
    if status == 403:
        return ASRFailure("当前 API Key 没有调用该接口的权限。", kind="forbidden", **common)
    if status == 408:
        return ASRFailure(
            "上传超时，未形成识别结果；可以稍后重试。",
            kind="upload_timeout", retryable=True, **common,
        )
    if status == 413:
        return ASRFailure("音频片段超过接口大小限制。", kind="too_large", **common)
    if status == 422:
        return ASRFailure("请求参数不符合接口要求。", kind="invalid_request", **common)
    if status == 429:
        return ASRFailure(
            "账号并发达到上限，请稍后重试，或调低并发数。",
            kind="rate_limit", retryable=True, **common,
        )
    if status == 503:
        return ASRFailure(
            "服务繁忙，未形成识别结果，请稍后重试。",
            kind="server_busy", retryable=True, **common,
        )
    if status in {500, 502, 504}:
        return ASRFailure(
            "服务端故障或超时，本次结果不确定；不会自动重发，请确认后再重试。",
            kind="server_uncertain", uncertain=True, **common,
        )
    if status >= 500:
        return ASRFailure(
            "服务端返回了未预期的错误，本次结果不确定；不会自动重发。",
            kind="server_uncertain", uncertain=True, **common,
        )
    if status >= 400:
        return ASRFailure(
            "接口拒绝了这次请求，请检查音频与参数。",
            kind="rejected", **common,
        )
    return ASRFailure(
        "接口返回了非成功状态，本次结果不确定。",
        kind="unexpected_status", uncertain=True, **common,
    )


def request_asr(
    audio_bytes: bytes,
    *,
    api_key: str,
    endpoint: str | None = None,
    filename: str = "chunk_0001.wav",
    timeout: float = 120.0,
    model: str | None = None,
    allow_openai_shape: bool = False,
    fallback_duration_ms: int | None = None,
    api_key_required: bool = True,
    cancel_event: "object | None" = None,
) -> ASRResult:
    """发送一片 WAV 并返回校验后的结果。

    本函数只发送一次，不做自动重试；重试策略在流水线层实现。
    默认严格校验 DeepSeek 的 ``text / request_id / duration_ms``；设置 ``model`` 或
    ``allow_openai_shape=True`` 后兼容 OpenAI ``/v1/audio/transcriptions``（可缺省
    ``request_id`` 与 ``duration_ms``，时长用本地 WAV 时长回退）。
    ``api_key_required=False`` 用于本地免密 OpenAI 兼容服务（如 Speaches / faster-whisper-server）。
    """
    key = (api_key or "").strip()
    if api_key_required and not key:
        raise ValueError("API Key 不能为空")
    cancel_setter = getattr(cancel_event, "is_set", None)
    if callable(cancel_setter) and cancel_setter():
        raise ASRFailure("识别请求已取消", kind="cancelled", retryable=False)
    url = (endpoint or "").strip() or get_default_endpoint()
    model_name = (model or "").strip()
    fields = {"model": model_name} if model_name else None
    body, boundary = build_multipart(audio_bytes, filename=filename, fields=fields)
    headers = {
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Accept": "application/json",
        "User-Agent": "FrameVoice-ASR/0.2",
    }
    if key:
        headers["Authorization"] = f"Bearer {key}"
    _log.debug("asr request start: host=%s bytes=%d model=%s", url.split("/")[2] if "//" in url else "local", len(body), model_name)
    request = urllib.request.Request(url, data=body, method="POST", headers=headers)
    started = time.perf_counter()
    try:
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                status = int(getattr(response, "status", 200))
                raw = response.read()
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read()
            except Exception:
                raw = b""
            status = int(exc.code)
            try:
                exc.close()
            except Exception:
                pass
            raise _http_failure(status, raw, getattr(exc, "headers", None)) from None
    except urllib.error.URLError as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        reason = exc.reason
        if isinstance(reason, (socket.gaierror, ConnectionRefusedError, ssl.SSLError)):
            raise ASRFailure(
                "无法连接 DeepSeek：请检查网络、代理或 TLS 配置。",
                kind="network_not_sent", retryable=True,
                detail=redact_text(type(reason).__name__),
            ) from None
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise ASRFailure(
                "请求超时，本次结果不确定；不会自动重发，请确认后再重试。",
                kind="timeout_uncertain", uncertain=True,
                detail=f"after {elapsed_ms} ms",
            ) from None
        raise ASRFailure(
            "网络请求中断，本次结果不确定；不会自动重发，请确认后再重试。",
            kind="network_uncertain", uncertain=True,
            detail=redact_text(type(reason).__name__),
        ) from None
    except (TimeoutError, socket.timeout):
        raise ASRFailure(
            "请求超时，本次结果不确定；不会自动重发，请确认后再重试。",
            kind="timeout_uncertain", uncertain=True,
        ) from None
    except OSError as exc:
        raise ASRFailure(
            "网络请求中断，本次结果不确定；不会自动重发，请确认后再重试。",
            kind="network_uncertain", uncertain=True,
            detail=redact_text(type(exc).__name__),
        ) from None

    elapsed_ms = round((time.perf_counter() - started) * 1000)
    if not (200 <= status < 300):
        raise _http_failure(status, raw)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except Exception:
        raise ASRFailure(
            "接口返回了无法解析的内容，本次结果不确定；不会自动重发。",
            kind="invalid_response", status=status, uncertain=True,
            detail=redact_text(raw[:200].decode("utf-8", "replace"), limit=200),
        ) from None
    if not isinstance(payload, dict):
        raise ASRFailure(
            "接口返回结构不符合预期（不是 JSON 对象），本次结果不确定。",
            kind="invalid_response", status=status, uncertain=True,
        )
    top_keys = tuple(str(k) for k in payload.keys())
    text = payload.get("text")
    flexible = bool(allow_openai_shape or model_name)
    request_id = payload.get("request_id") or payload.get("id")
    duration_ms = payload.get("duration_ms")
    valid_text = isinstance(text, str)
    valid_rid = isinstance(request_id, str) and (bool(request_id) or flexible)
    valid_dur = (
        isinstance(duration_ms, int)
        and not isinstance(duration_ms, bool)
        and duration_ms >= 0
    )
    if flexible and not valid_dur and fallback_duration_ms is not None:
        duration_ms = int(fallback_duration_ms)
        valid_dur = duration_ms >= 0
    if flexible and not valid_rid:
        request_id = f"http-{status}-{uuid.uuid4().hex[:12]}"
        valid_rid = True
    valid = valid_text and valid_rid and valid_dur
    if not valid:
        raise ASRFailure(
            "接口返回结构不符合预期（缺少 text / request_id / duration_ms），本次结果不确定。",
            kind="invalid_response", status=status, uncertain=True,
            detail=f"keys={top_keys}",
            top_level_keys=top_keys,
        )
    _log.debug("asr request ok: request_id=%s chars=%d elapsed_ms=%d", str(request_id)[:24], len(text), elapsed_ms)
    return ASRResult(
        text=text,
        duration_ms=int(duration_ms),
        request_id=str(request_id),
        http_status=status,
        elapsed_ms=elapsed_ms,
    )


# ---------------------------------------------------------------------------
# 本地离线命令行 ASR 后端（whisper.cpp / faster-whisper / SenseVoice 等命令行工具）
# ---------------------------------------------------------------------------

def _wav_duration_ms(wav_path: Path) -> int:
    try:
        with wave.open(str(wav_path), "rb") as wf:
            rate = wf.getframerate() or 1
            return round(wf.getnframes() * 1000 / rate)
    except (OSError, wave.Error, EOFError):
        return 0


def _parse_command_tokens(template: str, wav_path: Path) -> list[str]:
    tokens = shlex.split(str(template), posix=(os.name != "nt"))
    clean: list[str] = []
    replaced = False
    wav_str = str(wav_path)
    for tok in tokens:
        t = tok
        if os.name == "nt" and len(t) >= 2 and t.startswith('"') and t.endswith('"'):
            t = t[1:-1]
        if "{wav}" in t:
            t = t.replace("{wav}", wav_str)
            replaced = True
        clean.append(t)
    if not clean:
        raise ValueError("本地 ASR 命令不能为空")
    if not replaced:
        clean.append(wav_str)
    return clean


def _parse_local_asr_output(stdout: bytes) -> str:
    text = (stdout or b"").decode("utf-8", "replace").strip()
    if not text:
        return ""
    # 兼容输出 JSON（{"text": "..."} 或 segments 列表）的本地识别工具
    first = text.lstrip()[:1]
    if first in ("{", "["):
        try:
            data = json.loads(text)
        except ValueError:
            return text
        if isinstance(data, dict) and isinstance(data.get("text"), str):
            return data["text"].strip()
        if isinstance(data, list):
            segs = [str(s.get("text", "")) for s in data if isinstance(s, dict) and s.get("text")]
            if segs:
                return "".join(segs).strip()
    return text


def request_local_asr(
    wav_path: str | os.PathLike,
    command: str,
    *,
    timeout: float = 600.0,
    cancel_event: "object | None" = None,
) -> ASRResult:
    """用本地命令行工具离线识别 WAV（不联网、不需要 API Key）。

    命令模板中的 ``{wav}`` 会替换为实际 WAV 路径；未写 ``{wav}`` 时自动在末尾追加路径。
    不使用 shell 解释执行，避免文件名注入。输出支持纯文本或含 text 字段的 JSON。
    取消时立即 terminate 子进程。
    """
    wav = Path(wav_path)
    if not wav.is_file():
        raise ASRFailure(f"本地识别找不到音频文件：{wav.name}", kind="local_missing", retryable=False)
    try:
        args = _parse_command_tokens(command, wav)
    except ValueError as exc:
        raise ASRFailure(f"本地 ASR 命令格式错误：{exc}", kind="local_command", retryable=False) from None
    exe_name = Path(args[0]).name
    if not Path(args[0]).is_file() and shutil.which(args[0]) is None:
        raise ASRFailure(f"找不到本地 ASR 可执行程序：{exe_name}", kind="local_command", retryable=False)

    started = time.perf_counter()
    _log.info("local asr start: exe=%s wav=%s duration_ms=%d", exe_name, wav.name, _wav_duration_ms(wav))
    flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    try:
        proc = subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=flags,
        )
    except OSError as exc:
        raise ASRFailure(f"启动本地 ASR 失败：{redact_text(str(exc), limit=200)}", kind="local_command", retryable=False) from None

    timed_out = False
    cancelled = False
    while True:
        try:
            stdout, stderr = proc.communicate(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
                cancelled = True
                break
            if time.perf_counter() - started > timeout:
                timed_out = True
                break

    if cancelled or timed_out:
        try:
            proc.terminate()
        except OSError:
            pass
        try:
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except OSError:
                pass
        if cancelled:
            _log.info("local asr cancelled")
            raise ASRFailure("本地离线识别已取消", kind="cancelled", retryable=False) from None
        _log.warning("local asr timed out after %.0fs", timeout)
        raise ASRFailure(f"本地离线识别超过 {int(timeout)} 秒超时上限", kind="local_timeout", retryable=False) from None

    elapsed_ms = round((time.perf_counter() - started) * 1000)
    if proc.returncode != 0:
        err_lines = [ln for ln in (stderr or b"").decode("utf-8", "replace").splitlines() if ln.strip()]
        detail = redact_text(err_lines[-1] if err_lines else f"exit={proc.returncode}", limit=220)
        _log.warning("local asr failed: returncode=%s detail=%s", proc.returncode, detail)
        raise ASRFailure(f"本地离线识别命令执行失败（{detail}）", kind="local_error", retryable=False)

    text = _parse_local_asr_output(stdout or b"")
    dur_ms = _wav_duration_ms(wav)
    _log.info("local asr done: chars=%d duration_ms=%d elapsed_ms=%d", len(text), dur_ms, elapsed_ms)
    return ASRResult(
        text=text,
        duration_ms=dur_ms,
        request_id=f"local-{uuid.uuid4().hex[:12]}",
        http_status=0,
        elapsed_ms=elapsed_ms,
    )
