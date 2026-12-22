"""本机密钥保护（Windows DPAPI）与日志脱敏。"""

from __future__ import annotations

import base64
import ctypes
import os
import re
from ctypes import wintypes
from functools import lru_cache

_TOKEN_PREFIX = "dpapi:"
_ENTROPY = b"framevoice-subtitle-studio:v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _make_blob(data: bytes) -> tuple[_DataBlob, ctypes.Array]:
    if not data:
        raise ValueError("DPAPI blob 不能为空")
    # create_string_buffer 会额外准备 NUL；cbData 只计真实数据长度。
    buf = ctypes.create_string_buffer(data, len(data))
    blob = _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    return blob, buf


@lru_cache(maxsize=1)
def _win_apis():
    if os.name != "nt":
        raise RuntimeError("DPAPI 仅在 Windows 上可用")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,  # ppszDataDescr；传 NULL 即可
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    return crypt32, kernel32


def _protect_bytes(data: bytes) -> bytes:
    crypt32, kernel32 = _win_apis()
    in_blob, _in_buf = _make_blob(data)
    entropy_blob, _entropy_buf = _make_blob(_ENTROPY)
    out_blob = _DataBlob()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "FrameVoice subtitle API key",
        ctypes.byref(entropy_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(ctypes.get_last_error(), "Windows DPAPI 加密失败")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))


def _unprotect_bytes(data: bytes) -> bytes:
    crypt32, kernel32 = _win_apis()
    in_blob, _in_buf = _make_blob(data)
    entropy_blob, _entropy_buf = _make_blob(_ENTROPY)
    out_blob = _DataBlob()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(entropy_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(ctypes.get_last_error(), "Windows DPAPI 解密失败")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))


def protect_secret(secret: str) -> str:
    """用当前 Windows 用户的 DPAPI 加密文本，返回可写入 JSON 的令牌。"""
    if not isinstance(secret, str) or not secret:
        raise ValueError("要保护的密钥不能为空")
    encrypted = _protect_bytes(secret.encode("utf-8"))
    return _TOKEN_PREFIX + base64.b64encode(encrypted).decode("ascii")


def unprotect_secret(token: str) -> str | None:
    """解密令牌；损坏、截断或换了 Windows 用户时返回 None，不抛异常。"""
    if not isinstance(token, str) or not token.startswith(_TOKEN_PREFIX):
        return None
    try:
        raw = base64.b64decode(token[len(_TOKEN_PREFIX) :], validate=True)
        if not raw:
            return None
        return _unprotect_bytes(raw).decode("utf-8")
    except Exception:
        return None


_BEARER_RE = re.compile(
    r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=\-]{4,}"
)
_API_KEY_VALUE_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{6,}\b")
_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(DEEPSEEK_API_KEY|api[_-]?key|authorization|proxy[_-]?authorization|access[_-]?token)"
    r"\s*([:=])\s*(?!\[?REDACTED\]?)['\"]?[^\s'\",;]{3,}"
)


def redact_text(text: object, *, limit: int | None = None) -> str:
    """把日志 / 提示里的密钥、鉴权头形态统一打码。"""
    s = str(text)
    s = _BEARER_RE.sub(lambda m: f"{m.group(1)} [REDACTED]", s)
    s = _API_KEY_VALUE_RE.sub("[REDACTED]", s)
    s = _ASSIGNMENT_RE.sub(lambda m: f"{m.group(1)}{m.group(2)} [REDACTED]", s)
    if limit is not None and len(s) > limit:
        s = s[: max(0, limit - 1)] + "…"
    return s


def mask_key(secret: str | None) -> str:
    """用于状态提示的极端保守遮罩（不展示可被利用的片段）。"""
    if not secret:
        return "未配置"
    return f"已配置（{len(secret)} 字符）"
