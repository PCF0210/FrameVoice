from __future__ import annotations

import json
import os
import subprocess
import sys
import wave
from pathlib import Path

from tools import asr_smoke


def write_pcm_wav(path: Path, seconds: float = 0.25, rate: int = 16000) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))


def fake_smoke_handler(req):
    auth = next((v for k, v in req["headers"].items() if k.lower() == "authorization"), "")
    if auth == f"Bearer {asr_smoke.INVALID_KEY_SENTINEL}":
        return 401, {"error": {"message": "invalid api key", "type": "authentication_error", "code": "invalid_api_key"}}, {}
    if b'name="file"' not in req["body"]:
        return 400, {"error": {"message": "missing file field", "type": "invalid_request_error"}}, {}
    if b"this is not a wav file" in req["body"]:
        return 400, {"error": {"message": "invalid audio format", "type": "invalid_request_error"}}, {}
    return 200, {"request_id": "req-fake-smoke", "text": "hello from fake smoke", "duration_ms": 250}, {}


def test_smoke_real_path_logic_with_fake_server(work_tmp, asr_server):
    wav = work_tmp / "test.wav"
    write_pcm_wav(wav)
    asr_server["handler"] = fake_smoke_handler
    results, context, passed = asr_smoke.run_smoke(
        audio=wav, endpoint=asr_server["url"], api_key="sk-SMOKE-CANARY-test-value",
        quick=True, key_source="environment",
    )
    assert passed is True
    by_name = {r["name"]: r for r in results}
    assert by_name["success"]["status"] == "pass"
    assert by_name["success"]["details"]["text"] == "hello from fake smoke"
    assert by_name["auth_401"]["status"] == "pass"
    assert by_name["missing_file"]["status"] == "pass"
    assert by_name["wrong_format"]["status"] == "pass"
    assert by_name["concurrency_2"]["status"] == "skip"
    assert context["is_official_endpoint"] is False
    md = asr_smoke.render_markdown(results, context, passed)
    assert "非真实官方" in md or "不是真实官方接口烟测" in md
    assert "sk-SMOKE-CANARY-test-value" not in md
    assert json.dumps(results, ensure_ascii=False).find("sk-SMOKE-CANARY") == -1


def test_smoke_no_key_does_not_write_report(work_tmp):
    root = Path(__file__).resolve().parents[1]
    report_dir = work_tmp / "reports"
    env = dict(os.environ)
    env.pop("DEEPSEEK_API_KEY", None)
    env["FRAMEVOICE_DATA_DIR"] = str(work_tmp / "data")
    proc = subprocess.run(
        [
            sys.executable, str(root / "tools" / "asr_smoke.py"),
            "--quick", "--report-dir", str(report_dir),
            "--audio", str(root / "var" / "smoke" / "smoke_en.wav"),
        ],
        capture_output=True, text=True, env=env, timeout=30,
    )
    assert proc.returncode == 2
    assert "未发送任何请求" in proc.stderr + proc.stdout
    assert not report_dir.exists()
