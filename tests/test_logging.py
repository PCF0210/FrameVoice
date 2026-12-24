from __future__ import annotations

import logging
import uuid
from pathlib import Path

from framevoice.common.logging_setup import log_file_path, setup_logging


def test_rotating_log_setup_and_secret_redaction():
    # 写入专属测试目录但不主动删除文件，避免外部安全删除限制触发。
    log_dir = Path(__file__).resolve().parents[1] / "var" / "test_logs" / uuid.uuid4().hex[:8]
    path = setup_logging(log_dir=log_dir, force=True, level="INFO")
    assert path is not None and path == log_dir / "framevoice.log"
    assert log_file_path() == path

    log = logging.getLogger("framevoice.test")
    secret = "sk-log-canary-super-secret-1234567890"
    log.info("service connected with key %s", secret)
    log.info("identification finished: chunks=%d cues=%d", 4, 12)
    for h in logging.getLogger("framevoice").handlers:
        h.flush()

    content = path.read_text(encoding="utf-8")
    assert secret not in content
    assert "identification finished: chunks=4 cues=12" in content
    assert "framevoice.test" in content

    # 清理测试 handler，避免影响后续测试
    root = logging.getLogger("framevoice")
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()
