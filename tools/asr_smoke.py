#!/usr/bin/env python3
"""阶段 0：DeepSeek ASR 真实接口最小烟测。

用法：
    python -m framevoice.common.config --save-key     # 先在本机用 DPAPI 保存 Key（推荐）
    python tools/asr_smoke.py               # 运行真实烟测并写脱敏报告

没有可用 API Key 时不会发送任何请求，也不会生成“通过”的报告。
FRAMEVOICE_ASR_ENDPOINT 可指向本地测试服务；报告会明确标注为非真实烟测。
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import wave
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from framevoice import __version__
from framevoice.core.asr import (  # noqa: E402
    ASRFailure,
    ASRResult,
    DEFAULT_ASR_ENDPOINT,
    get_default_endpoint,
    request_asr,
)
from framevoice.common.config import SettingsStore  # noqa: E402
from framevoice.common.security import redact_text  # noqa: E402

SMOKE_VERSION = "0.1.0"
DEFAULT_AUDIO = ROOT / "var" / "smoke" / "smoke_en.wav"
DEFAULT_REPORT_DIR = ROOT / "docs"
SUPPORTED_WAV_RATES = {8000, 16000, 22050, 24000, 32000, 44100, 48000}
MAX_AUDIO_BYTES = 8 * 1024 * 1024
MAX_AUDIO_SECONDS = 120.0
INVALID_KEY_SENTINEL = "sk-invalid-smoke-test-only-please-ignore-000000"


class SmokeInputError(Exception):
    pass


def inspect_wav(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise SmokeInputError(
            f"找不到测试音频：{path}\n"
            "先运行 python tools/make_tts_sample.py 生成，或用 --audio 指定一个 16-bit PCM WAV。"
        )
    data = path.read_bytes()
    if not data:
        raise SmokeInputError("测试音频是空文件")
    try:
        with wave.open(str(path), "rb") as w:
            channels = w.getnchannels()
            sample_width = w.getsampwidth()
            rate = w.getframerate()
            frames = w.getnframes()
            compression = w.getcomptype()
    except (wave.Error, EOFError) as exc:
        raise SmokeInputError(f"不是可读取的 PCM WAV：{exc}") from None
    reasons: list[str] = []
    if compression != "NONE":
        reasons.append("不是未压缩 PCM")
    if sample_width != 2:
        reasons.append("不是 16-bit")
    if channels not in (1, 2):
        reasons.append("不是单声道 / 双声道")
    if rate not in SUPPORTED_WAV_RATES:
        reasons.append("采样率不在官方列出的范围")
    if len(data) > MAX_AUDIO_BYTES:
        reasons.append("超过 8 MiB")
    duration = frames / float(rate) if rate else 0.0
    if frames <= 0:
        reasons.append("没有音频帧")
    if duration > MAX_AUDIO_SECONDS:
        reasons.append("超过 120 秒")
    if reasons:
        raise SmokeInputError("测试音频不符合官方输入约束：" + "；".join(reasons))
    return {
        "path": str(path.resolve()),
        "bytes": len(data),
        "channels": channels,
        "sample_width_bits": sample_width * 8,
        "sample_rate": rate,
        "frames": frames,
        "duration_seconds": round(duration, 3),
        "duration_ms": round(duration * 1000),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _shape_of(raw: bytes) -> dict[str, Any]:
    """只保留错误 / 成功响应中的安全结构，不落原始响应体。"""
    try:
        payload = json.loads(raw.decode("utf-8"))
    except Exception:
        return {"json": False, "raw_excerpt": redact_text(raw[:240].decode("utf-8", "replace"), limit=240)}
    if not isinstance(payload, dict):
        return {"json": True, "type": type(payload).__name__}
    out: dict[str, Any] = {"json": True, "top_level_keys": sorted(str(k) for k in payload.keys())}
    err = payload.get("error")
    if isinstance(err, dict):
        out["error_keys"] = sorted(str(k) for k in err.keys())
        out["error"] = {
            k: redact_text(err[k], limit=240)
            for k in ("type", "code", "message", "param")
            if k in err and isinstance(err[k], (str, int, float, bool, type(None)))
        }
    elif isinstance(err, str):
        out["error"] = redact_text(err, limit=240)
    elif "message" in payload:
        out["error"] = redact_text(payload["message"], limit=240)
    return out


def _raw_post(
    endpoint: str,
    api_key: str,
    body: bytes,
    content_type: str,
    *,
    timeout: float = 30.0,
) -> tuple[int, bytes, int]:
    """烟测专用：完整观察非 2xx 的响应结构（不保存鉴权头）。"""
    req = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": content_type,
            "Accept": "application/json",
            "User-Agent": "FrameVoice-ASR-Smoke/0.1",
        },
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        try:
            raw = exc.read()
        except Exception:
            raw = b""
        finally:
            try:
                exc.close()
            except Exception:
                pass
    elapsed_ms = round((time.perf_counter() - started) * 1000)
    return status, raw, elapsed_ms


def _result(
    name: str,
    label: str,
    status: str,
    *,
    required: bool = True,
    http_status: int | None = None,
    elapsed_ms: int | None = None,
    note: str = "",
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "name": name,
        "label": label,
        "status": status,  # pass | fail | info | skip
        "required": required,
        "http_status": http_status,
        "elapsed_ms": elapsed_ms,
        "note": redact_text(note) if note else "",
        "details": details or {},
    }


def _missing_file_request(endpoint: str, api_key: str) -> tuple[int, bytes, int]:
    boundary = "----FrameVoiceSmokeNoFile" + hashlib.sha256(os.urandom(16)).hexdigest()[:16]
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="purpose"\r\n\r\n'
        "smoke\r\n"
        f"--{boundary}--\r\n"
    ).encode("utf-8")
    return _raw_post(endpoint, api_key, body, f"multipart/form-data; boundary={boundary}")


def run_smoke(
    *,
    audio: Path,
    endpoint: str,
    api_key: str,
    quick: bool = False,
    key_source: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], bool]:
    info = inspect_wav(audio)
    data = audio.read_bytes()
    results: list[dict[str, Any]] = []

    # 1) 真实语音请求
    was_real_official = endpoint.rstrip("/") == DEFAULT_ASR_ENDPOINT.rstrip("/")
    try:
        result: ASRResult = request_asr(
            data, api_key=api_key, endpoint=endpoint, filename="smoke.wav", timeout=120.0
        )
        nonempty = bool(result.text.strip())
        delta_ms = result.duration_ms - info["duration_ms"]
        detail = {
            "http_status": result.http_status,
            "elapsed_ms": result.elapsed_ms,
            "request_id": result.request_id,
            "duration_ms": result.duration_ms,
            "wav_duration_ms": info["duration_ms"],
            "duration_delta_ms": delta_ms,
            "text": redact_text(result.text, limit=1000),
            "text_length": len(result.text),
        }
        results.append(
            _result(
                "success", "真实语音请求", "pass" if nonempty else "fail",
                http_status=result.http_status, elapsed_ms=result.elapsed_ms,
                note=(
                    f"HTTP {result.http_status}；识别文本 {len(result.text)} 字符；"
                    f"duration_ms={result.duration_ms}；客户端耗时 {result.elapsed_ms} ms。"
                    + ("" if nonempty else "返回文本为空，请检查音频或接口。")
                ),
                details=detail,
            )
        )
    except ASRFailure as exc:
        results.append(
            _result(
                "success", "真实语音请求", "fail",
                http_status=exc.status,
                note=f"请求失败：{exc}（kind={exc.kind}）",
                details={
                    "kind": exc.kind, "http_status": exc.status, "detail": exc.detail,
                    "error_code": exc.error_code, "uncertain": exc.uncertain,
                    "top_level_keys": list(exc.top_level_keys),
                },
            )
        )

    # 2) 无效 Key → 期望 401
    try:
        request_asr(
            data, api_key=INVALID_KEY_SENTINEL, endpoint=endpoint,
            filename="smoke.wav", timeout=30.0,
        )
        results.append(
            _result("auth_401", "无效 Key 鉴权错误", "fail", note="无效 Key 意外成功，危险，请立即检查。")
        )
    except ASRFailure as exc:
        ok = exc.status == 401
        results.append(
            _result(
                "auth_401", "无效 Key 鉴权错误", "pass" if ok else "fail",
                http_status=exc.status, note=f"实际 HTTP {exc.status}；{exc}",
                details={
                    "kind": exc.kind, "http_status": exc.status,
                    "error_code": exc.error_code, "detail": exc.detail,
                    "top_level_keys": list(exc.top_level_keys), "uncertain": exc.uncertain,
                },
            )
        )

    # 3) 缺少 file 字段 → 期望 400
    try:
        status, raw, elapsed = _missing_file_request(endpoint, api_key)
        results.append(
            _result(
                "missing_file", "缺少 file 字段", "pass" if status == 400 else "fail",
                http_status=status, elapsed_ms=elapsed,
                note=f"实际 HTTP {status}（文档期望 400）。",
                details={"response_shape": _shape_of(raw)},
            )
        )
    except Exception as exc:
        results.append(
            _result("missing_file", "缺少 file 字段", "fail", note=f"请求异常：{type(exc).__name__}: {redact_text(exc, limit=200)}")
        )

    # 4) 格式错误 → 期望 400
    try:
        request_asr(
            b"this is not a wav file", api_key=api_key, endpoint=endpoint,
            filename="not_audio.txt", timeout=30.0,
        )
        results.append(
            _result("wrong_format", "错误音频格式", "fail", note="非音频内容被接口接受，与文档不符。")
        )
    except ASRFailure as exc:
        ok = exc.status == 400 and not exc.uncertain
        results.append(
            _result(
                "wrong_format", "错误音频格式", "pass" if ok else "fail",
                http_status=exc.status, note=f"实际 HTTP {exc.status}；{exc}",
                details={
                    "kind": exc.kind, "http_status": exc.status,
                    "error_code": exc.error_code, "detail": exc.detail,
                    "top_level_keys": list(exc.top_level_keys), "uncertain": exc.uncertain,
                },
            )
        )

    # 5) 小并发（默认；--quick 跳过）
    if quick:
        results.append(_result("concurrency_2", "2 路小并发", "skip", required=False, note="--quick 跳过"))
        results.append(_result("timeout_probe", "客户端超时探针", "skip", required=False, note="--quick 跳过"))
    else:
        started = time.perf_counter()
        concurrency_results: list[dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(
                    request_asr, data, api_key=api_key, endpoint=endpoint,
                    filename="smoke.wav", timeout=120.0,
                )
                for _ in range(2)
            ]
            for idx, fut in enumerate(futures, start=1):
                try:
                    res = fut.result()
                    concurrency_results.append(
                        {
                            "request": idx, "ok": bool(res.text.strip()),
                            "http_status": res.http_status, "elapsed_ms": res.elapsed_ms,
                            "duration_ms": res.duration_ms, "request_id": res.request_id,
                            "text_length": len(res.text),
                        }
                    )
                except Exception as exc:
                    if isinstance(exc, ASRFailure):
                        concurrency_results.append(
                            {"request": idx, "ok": False, "http_status": exc.status,
                             "kind": exc.kind, "uncertain": exc.uncertain, "detail": exc.detail}
                        )
                    else:
                        concurrency_results.append(
                            {"request": idx, "ok": False, "error": f"{type(exc).__name__}: {redact_text(exc, limit=200)}"}
                        )
        wall_ms = round((time.perf_counter() - started) * 1000)
        both_ok = all(item.get("ok") for item in concurrency_results)
        results.append(
            _result(
                "concurrency_2", "2 路小并发", "pass" if both_ok else "fail",
                elapsed_ms=wall_ms,
                note=("两路并发均成功。" if both_ok else "至少一路并发请求失败。") + "仅验证小并发可用，不代表 50 路上限。",
                details={"responses": concurrency_results, "wall_ms": wall_ms},
            )
        )

        # 6) 超时探针：仅记录客户端超时分类；超时的那次请求可能已被远端处理。
        try:
            unexpected = request_asr(
                data, api_key=api_key, endpoint=endpoint,
                filename="smoke.wav", timeout=0.05,
            )
            results.append(
                _result(
                    "timeout_probe", "客户端超时探针", "info", required=False,
                    http_status=unexpected.http_status, elapsed_ms=unexpected.elapsed_ms,
                    note="50 ms 超时探针仍返回成功（只记录，不计失败）。",
                )
            )
        except ASRFailure as exc:
            ok = exc.uncertain
            results.append(
                _result(
                    "timeout_probe", "客户端超时探针", "pass" if ok else "info", required=False,
                    http_status=exc.status,
                    note=(
                        f"50 ms 超时得到 kind={exc.kind}、uncertain={exc.uncertain}。"
                        "此探针验证客户端会保守视为结果不确定；无法据此知道服务端是否已处理或计费。"
                    ),
                    details={"kind": exc.kind, "uncertain": exc.uncertain, "detail": exc.detail},
                )
            )
        except Exception as exc:
            results.append(
                _result("timeout_probe", "客户端超时探针", "info", required=False,
                        note=f"探针异常：{type(exc).__name__}: {redact_text(exc, limit=200)}")
            )

    required = [item for item in results if item["required"]]
    passed = bool(required) and all(item["status"] == "pass" for item in required)
    context = {
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "endpoint": endpoint,
        "is_official_endpoint": was_real_official,
        "smoke_version": SMOKE_VERSION,
        "app_version": __version__,
        "python": sys.version.split()[0],
        "os": platform.platform(),
        "audio": info,
        "key_source": key_source if key_source is not None else SettingsStore().get_api_key()[1],
        "quick": quick,
        "required_passed": passed,
    }
    return results, context, passed


def _ffmpeg_version() -> str:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return "未找到"
    try:
        proc = subprocess.run([ffmpeg, "-version"], capture_output=True, timeout=10)
        first = (proc.stdout or b"").decode("utf-8", "replace").splitlines()
        return first[0].strip() if first else "未知"
    except Exception:
        return "读取失败"


def render_markdown(
    results: list[dict[str, Any]], context: dict[str, Any], passed: bool, *, overall_override: str | None = None
) -> str:
    if overall_override:
        overall = overall_override
    elif not context["is_official_endpoint"]:
        overall = "仅本地测试（自定义接口地址，不是真实官方接口烟测）"
    else:
        overall = "通过" if passed else "不通过"
    label = {"pass": "通过", "fail": "失败", "info": "记录", "skip": "跳过"}
    a = context["audio"]
    lines: list[str] = [
        "# DeepSeek ASR 真实接口烟测报告",
        "",
        f"- **状态：{overall}**",
        f"- 运行时间：{context['timestamp']}",
        f"- 接口地址：`{context['endpoint']}`" + ("（官方地址）" if context["is_official_endpoint"] else "（自定义 / 本地测试地址，非真实官方烟测）"),
        f"- 环境：Windows / Python {context['python']} / {context['os']}",
        f"- FFmpeg：{_ffmpeg_version()}",
        f"- 工具版本：烟测 `{context['smoke_version']}`，帧语 `{context['app_version']}`",
        f"- API Key 来源：{ {'saved': '本机 DPAPI 保存', 'environment': '环境变量', 'none': '无'}.get(context['key_source'], context['key_source']) }（不记录密钥值）",
        f"- 测试音频：`{a['path']}` · {a['sample_rate']} Hz · {a['channels']} 声道 · {a['sample_width_bits']}-bit · {a['duration_seconds']} 秒 · {a['bytes']} 字节",
        f"- 音频 SHA-256：`{a['sha256']}`",
        "- 音频来源：FFmpeg `flite` 英文合成语音（仅工程烟测；真人标注样本另做时间轴验收）",
        "- 密钥脱敏：本报告不包含 API Key 或完整鉴权头；错误细节经过打码与截断。",
        "",
        "## 结果总览",
        "",
        "| 检查项 | 必需 | 结果 | HTTP | 耗时 ms | 摘要 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for item in results:
        summary = item["note"].replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| {item['label']} | {'是' if item['required'] else '否'} | {label.get(item['status'], item['status'])} | "
            f"{item['http_status'] if item['http_status'] is not None else '—'} | "
            f"{item['elapsed_ms'] if item['elapsed_ms'] is not None else '—'} | {summary} |"
        )
    lines.extend(["", "## 逐项记录", ""])
    for item in results:
        lines += [f"### {item['label']}（`{item['name']}`）", "", f"- 结果：{label.get(item['status'], item['status'])}；必需：{'是' if item['required'] else '否'}", f"- 说明：{item['note'] or '—'}"]
        if item["details"]:
            lines += ["", "```json", json.dumps(item["details"], ensure_ascii=False, indent=2), "```"]
        lines.append("")
    lines += [
        "## 结论与仍未验证的事项",
        "",
        "- 本报告由 `tools/asr_smoke.py` 对真实 / 当前配置的接口地址发起请求后生成；不是单元测试或假服务结果。",
        "- 已观察：成功响应字段与类型、错误状态与错误 JSON 形状、小并发与超时探针的实际表现（以本报告结果为准）。",
        "- 未能由本工具确认：账号余额、官方账单明细、50 并发上限、幂等键（文档未提供）；超时探针那次请求服务端是否已受理 / 计费未知，因此客户端将其归为 `uncertain`，不会自动重发。",
        (
            "- 本次 `--quick` 仅含 1 次语音请求（另加被拒绝的格式探针）；实际金额以 DeepSeek 账号账单为准。"
            if context.get("quick")
            else "- 本次需付费的语音请求约 4 次（1 次成功 + 2 路并发 + 1 次超时探针，另加被拒绝的格式探针）；实际金额以 DeepSeek 账号账单为准。可用 `--quick` 跳过并发与超时探针。"
        ),
        "- 通过标准：所有标记为「必需」的检查项均为「通过」，且接口地址是官方地址。若状态为「不通过」，先据实修正代码 / 文档后重测，不得手工改状态。",
        "",
    ]
    return redact_text("\n".join(lines)) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--audio", default=str(DEFAULT_AUDIO), help="符合官方约束的 16-bit PCM WAV")
    parser.add_argument("--report-dir", default=str(DEFAULT_REPORT_DIR), help="报告输出目录")
    parser.add_argument("--quick", action="store_true", help="只跑成功 / 鉴权 / 格式检查，跳过并发与超时探针（更省）")
    args = parser.parse_args(argv)

    store = SettingsStore()
    api_key, key_source = store.get_api_key()
    if not api_key:
        print(
            "没有找到可用的 DeepSeek API Key。\n"
            "  推荐：python -m framevoice.common.config --save-key  （隐藏输入，Windows DPAPI 加密保存）\n"
            "  或：在当前环境设置 DEEPSEEK_API_KEY。\n"
            "未发送任何请求，未生成烟测报告。",
            file=sys.stderr,
        )
        return 2

    endpoint = get_default_endpoint()
    audio = Path(args.audio).expanduser().resolve()
    try:
        results, context, passed = run_smoke(
            audio=audio, endpoint=endpoint, api_key=api_key, quick=args.quick, key_source=key_source
        )
    except SmokeInputError as exc:
        print(f"烟测未执行：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"烟测异常：{type(exc).__name__}: {redact_text(exc, limit=300)}", file=sys.stderr)
        return 1

    report_dir = Path(args.report_dir).expanduser().resolve()
    report_dir.mkdir(parents=True, exist_ok=True)
    markdown = render_markdown(results, context, passed)
    json_text = redact_text(
        json.dumps({"context": context, "results": results, "passed": passed}, ensure_ascii=False, indent=2)
    ) + "\n"
    (report_dir / "烟测报告.md").write_text(markdown, encoding="utf-8", newline="\n")
    (report_dir / "烟测结果.json").write_text(json_text, encoding="utf-8", newline="\n")
    print(f"报告已写入：{report_dir / '烟测报告.md'}")
    for item in results:
        print(f"[{item['status']:4}] {item['label']}：{item['note']}")
    if not context["is_official_endpoint"]:
        print("注意：这是自定义 / 本地接口地址的结果，不能当作真实 DeepSeek 官方接口烟测。")
    overall = passed and context["is_official_endpoint"]
    print("结论：通过" if overall else "结论：未通过或不是官方接口测试")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
