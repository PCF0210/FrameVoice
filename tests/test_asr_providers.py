from __future__ import annotations

import math
import sys
import threading
import time
import uuid
import wave
from array import array
from pathlib import Path

import pytest

from framevoice.core.asr import ASRFailure, request_asr, request_local_asr
from framevoice.core.checkpoints import CheckpointRepository
from framevoice.core.media import resolve_tools
from framevoice.core.pipeline import JobRequest, TranscriptionPipeline


def _nondeleting_dir(tag: str) -> Path:
    """放在项目 var/ 下，不在测试内删除，避免触发外部单轮批量删除限制。"""
    p = Path(__file__).resolve().parents[1] / "var" / "asr_provider_tests" / f"{tag}-{uuid.uuid4().hex[:8]}"
    p.mkdir(parents=True, exist_ok=False)
    return p


def test_openai_compatible_shape_and_no_key(asr_server):
    asr_server["handler"] = lambda req: (200, {"text": "你好，世界"}, {})
    pcm = b"\x00\x00" * 1600
    with pytest.raises(ASRFailure) as info:
        request_asr(pcm, api_key="sk-test-key-123456", endpoint=asr_server["url"])
    assert info.value.kind == "invalid_response"

    res = request_asr(
        pcm, api_key="", endpoint=asr_server["url"], model="whisper-1",
        allow_openai_shape=True, fallback_duration_ms=200, api_key_required=False,
    )
    assert res.text == "你好，世界" and res.duration_ms == 200 and res.request_id
    req = asr_server["requests"][-1]
    headers = {k.lower(): v for k, v in req["headers"].items()}
    assert "authorization" not in headers
    assert b'name="model"' in req["body"] and b"whisper-1" in req["body"]


def test_local_command_asr_handles_unicode_path_and_cancel():
    d = _nondeleting_dir("unicode")
    wav_path = d / "测试 片段 01.wav"
    samples = array("h", (int(8000 * math.sin(2 * math.pi * 220 * i / 16000)) for i in range(16000)))
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(samples.tobytes())

    cli = d / "fake_whisper.py"
    cli_lines = [
        "import json, sys, wave",
        "w = wave.open(sys.argv[1], 'rb')",
        "ms = round(w.getnframes() * 1000 / w.getframerate())",
        "w.close()",
        "print(json.dumps({'text': f'离线结果 {ms}ms'}, ensure_ascii=False))",
    ]
    cli.write_text(chr(10).join(cli_lines) + chr(10), encoding="utf-8")
    cmd = f'"{sys.executable}" "{cli}" {{wav}}'
    res = request_local_asr(wav_path, cmd, timeout=20)
    assert res.text == "离线结果 1000ms" and res.duration_ms == 1000 and res.request_id.startswith("local-")

    slow_cli = d / "slow.py"
    slow_cli.write_text("import time; time.sleep(10)\n", encoding="utf-8")
    cancel = threading.Event()
    t = threading.Timer(0.4, cancel.set)
    t.start()
    t0 = time.monotonic()
    try:
        with pytest.raises(ASRFailure) as info:
            request_local_asr(wav_path, f'"{sys.executable}" "{slow_cli}"', timeout=30, cancel_event=cancel)
        assert info.value.kind == "cancelled"
    finally:
        t.cancel()
    assert time.monotonic() - t0 < 5.0


def test_pipeline_offline_command_backend_end_to_end(asr_server):
    d = _nondeleting_dir("pipeline_e2e")
    wav_path = d / "offline input.wav"
    rate = 16000
    buf = []
    for dur_ms, on in ((1200, True), (500, False), (1200, True), (400, False)):
        for i in range(int(rate * dur_ms / 1000)):
            buf.append(int(9000 * math.sin(2 * math.pi * 200 * i / rate)) if on else 0)
    samples = array("h", buf)
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(samples.tobytes())

    cli = d / "asr_cli.py"
    cli.write_text("print('这是一段完全离线的识别结果。')" + chr(10), encoding="utf-8")
    cmd = f'"{sys.executable}" "{cli}"'

    repo = CheckpointRepository(d / "state.sqlite3")
    repo.ensure_schema()
    pipe = TranscriptionPipeline(repo, resolve_tools(), work_root=d / "work")
    req = JobRequest(
        source_path=str(wav_path), output_dir=str(d / "out"), max_line_chars=16, save_txt=True,
        asr_backend="command", asr_command=cmd,
    )
    jid = pipe.prepare_job(req)
    outcome = pipe.process(jid, api_key="", endpoint=asr_server["url"])
    assert outcome.status == "done", outcome.error
    assert outcome.srt_path and Path(outcome.srt_path).is_file()
    srt = Path(outcome.srt_path).read_text(encoding="utf-8")
    assert "完全离线的识别结果" in srt
    assert len(asr_server["requests"]) == 0
