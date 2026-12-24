"""结构化运行日志：Rotating 文件日志 + 脱敏过滤 + 环境变量控制。

日志文件位于用户数据目录 `logs/framevoice.log`（默认最多 4 个文件 × 2MB，滚动覆盖），
与崩溃报告 `logs/error-*.log` 并存。所有消息经脱敏过滤，不会写入 API Key 或 Authorization 头。

环境变量：
  FRAMEVOICE_LOG_LEVEL   DEBUG / INFO / WARNING / ERROR（默认 INFO）
  FRAMEVOICE_LOG_DIR     自定义日志目录（默认 <数据目录>/logs）
  FRAMEVOICE_DISABLE_LOG 设为 1 时关闭文件日志
  FRAMEVOICE_LOG_CONSOLE 设为 1 时额外输出到 stderr
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys
import threading
from pathlib import Path

from .security import redact_text

_LOCK = threading.Lock()
_INITIALIZED = False
_LOG_FILE: Path | None = None

_LOG_FORMAT = "%(asctime)s.%(msecs)03d %(levelname)-7s [%(threadName)s] %(name)s: %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


class RedactingFormatter(logging.Formatter):
    """格式化后统一脱敏并截断超长文本；格式化异常绝不抛回业务代码。"""

    def format(self, record: logging.LogRecord) -> str:
        try:
            raw = super().format(record)
            return redact_text(raw, limit=2000)
        except Exception:
            try:
                return redact_text(f"{record.levelname} {record.name} (log format error)", limit=300)
            except Exception:
                return "framevoice log line"


def get_logger(name: str) -> logging.Logger:
    """获取 `framevoice.*` 命名空间下的 logger。"""
    clean = str(name or "").strip()
    if clean == "framevoice" or clean.startswith("framevoice."):
        return logging.getLogger(clean)
    return logging.getLogger(f"framevoice.{clean}")


def log_file_path() -> Path | None:
    return _LOG_FILE


def setup_logging(
    *,
    log_dir: str | os.PathLike | None = None,
    level: str | int | None = None,
    force: bool = False,
) -> Path | None:
    """初始化日志文件；幂等，目录不可写或被禁用时安全返回 None。"""
    global _INITIALIZED, _LOG_FILE
    with _LOCK:
        if _INITIALIZED and not force:
            return _LOG_FILE

        root_logger = logging.getLogger("framevoice")
        raw_level = level if level is not None else os.environ.get("FRAMEVOICE_LOG_LEVEL", "INFO")
        if isinstance(raw_level, str):
            resolved_level = getattr(logging, raw_level.strip().upper(), logging.INFO)
            if not isinstance(resolved_level, int):
                resolved_level = logging.INFO
        else:
            resolved_level = int(raw_level)
        root_logger.setLevel(resolved_level)

        # 清掉旧的文件 handler（force 重配置时避免重复写同一行）
        for h in list(root_logger.handlers):
            if isinstance(h, logging.handlers.RotatingFileHandler):
                try:
                    root_logger.removeHandler(h)
                    h.close()
                except Exception:
                    pass

        if os.environ.get("FRAMEVOICE_DISABLE_LOG", "").strip() != "1":
            path: Path | None = None
            try:
                if log_dir is not None:
                    base = Path(log_dir)
                elif os.environ.get("FRAMEVOICE_LOG_DIR", "").strip():
                    base = Path(os.environ["FRAMEVOICE_LOG_DIR"].strip())
                else:
                    from .config import get_data_dir

                    base = get_data_dir() / "logs"
                base.mkdir(parents=True, exist_ok=True)
                path = base / "framevoice.log"
                handler = logging.handlers.RotatingFileHandler(
                    str(path), maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
                )
                handler.setFormatter(
                    RedactingFormatter(_LOG_FORMAT, datefmt=_DATE_FORMAT)
                )
                root_logger.addHandler(handler)
            except (OSError, ValueError, RuntimeError, SystemExit):
                path = None

        if os.environ.get("FRAMEVOICE_LOG_CONSOLE", "").strip() == "1":
            has_console = any(
                isinstance(h, logging.StreamHandler)
                and not isinstance(h, logging.handlers.RotatingFileHandler)
                for h in root_logger.handlers
            )
            if not has_console and sys.stderr is not None:
                sh = logging.StreamHandler(sys.stderr)
                sh.setFormatter(RedactingFormatter(_LOG_FORMAT, datefmt=_DATE_FORMAT))
                root_logger.addHandler(sh)

        # 避免日志通过 root logger 重复打印
        root_logger.propagate = False
        _LOG_FILE = path
        _INITIALIZED = True
        root_logger.info("logging initialized (level=%s, file=%s)", logging.getLevelName(resolved_level), path)
        return _LOG_FILE
