from __future__ import annotations

import json
import re
import shutil
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest


@pytest.fixture
def work_tmp(request):
    """工作区内的临时目录。

    pytest 自带的 tmp_path 在部分受限 Windows 环境会生成只有特殊主体的
    访问控制项，导致后续无法列目录 / 清理。这里直接用普通 mkdir（继承
    工作区权限），测试结束后自行清理。
    """
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", request.node.name)[:80]
    root = Path(__file__).resolve().parents[1] / "var" / "tests" / f"{safe}-{uuid.uuid4().hex[:6]}"
    root.mkdir(parents=True, exist_ok=False)
    try:
        yield root
    finally:
        try:
            shutil.rmtree(root, ignore_errors=True)
        except (Exception, SystemExit):
            # 外部安全删除钩子可能在阈值触发时抛 SystemExit（属于 BaseException），
            # 确保测试清理失败不会中断 fixture teardown 并级联污染后续用例。
            pass


@pytest.fixture
def asr_server():
    """本地可编程假 ASR 服务，只用于离线测试。"""
    state = {
        "requests": [],
        "handler": None,
        "lock": threading.Lock(),
    }

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = self.rfile.read(length)
            request = {
                "path": self.path,
                "headers": {k: v for k, v in self.headers.items()},
                "body": body,
            }
            with state["lock"]:
                state["requests"].append(request)
                responder = state["handler"]
            try:
                if responder:
                    status, payload, extra = responder(request)
                else:
                    status, payload, extra = 200, {
                        "request_id": "req-fake-default",
                        "text": "hello from local fake server",
                        "duration_ms": 300,
                    }, {}
            except Exception as exc:  # 测试服务不把异常伪装成成功
                state.setdefault("handler_errors", []).append(repr(exc))
                status, payload, extra = 500, {"error": {"message": "fake handler crashed"}}, {}
            raw = payload if isinstance(payload, (bytes, bytearray)) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", (extra or {}).get("content_type", "application/json"))
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "close")
            for key, value in ((extra or {}).get("headers") or {}).items():
                self.send_header(key, value)
            self.end_headers()
            try:
                self.wfile.write(raw)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        def log_message(self, fmt, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state["url"] = f"http://127.0.0.1:{server.server_address[1]}/v1/tools/asr"
    state["server"] = server
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def header(request: dict, name: str) -> str | None:
    for key, value in request["headers"].items():
        if key.lower() == name.lower():
            return value
    return None
