"""本机设置与 API Key 存取。"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .. import APP_SLUG
from . import constants
from .security import protect_secret, unprotect_secret


def get_data_dir() -> Path:
    """用户数据目录。

    顺序：显式 FRAMEVOICE_DATA_DIR → %APPDATA%\\FrameVoice →
    %LOCALAPPDATA%\\FrameVoice → 项目内 .userdata（便携兜底）。
    有些受限环境不允许创建 %APPDATA% 下的目录；此时自动回退到可写位置，
    避免配置保存直接 PermissionError。密文仍是 DPAPI，不受目录切换影响。
    """
    override = os.environ.get("FRAMEVOICE_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    candidates: list[Path] = []
    roaming = os.environ.get("APPDATA")
    candidates.append(Path(roaming) / APP_SLUG if roaming else Path.home() / "AppData" / "Roaming" / APP_SLUG)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / APP_SLUG)
    try:
        from .paths import bundle_root

        project_fallback = bundle_root() / ".userdata"
    except Exception:
        project_fallback = Path(__file__).resolve().parents[2] / ".userdata"
    candidates.append(project_fallback)
    seen: set[str] = set()
    unique: list[Path] = []
    for candidate in candidates:
        key = os.path.normcase(os.path.abspath(str(candidate)))
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    for candidate in unique:
        if _dir_is_writable(candidate):
            return candidate
    return unique[0]


def _dir_is_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / (".write-probe-" + uuid.uuid4().hex)
        probe.write_text("ok", encoding="utf-8")
    except (OSError, SystemExit):
        return False
    try:
        probe.unlink()
    except (OSError, SystemExit):
        # 探针写入成功已证明目录可写；删除受限时留个小探针文件不影响后续使用。
        pass
    return True


@dataclass
class AppSettings:
    output_mode: str = "source"  # source | custom
    output_dir: str = ""
    ui_language: str = "zh-CN"  # zh-CN | en
    max_line_chars: int = 16
    save_txt: bool = True
    concurrency: int = constants.DEFAULT_CONCURRENCY
    last_open_dir: str = ""
    # 仅存 DPAPI 密文，绝不存明文；repr 不显示。
    api_key_dpapi: str = field(default="", repr=False)

    def normalised(self) -> "AppSettings":
        out = AppSettings(**self.__dict__)
        mode = out.output_mode if isinstance(out.output_mode, str) else "source"
        out.output_mode = mode if mode in {"source", "custom"} else "source"
        language = out.ui_language if isinstance(out.ui_language, str) else "zh-CN"
        out.ui_language = language if language in {"zh-CN", "en"} else "zh-CN"
        try:
            out.max_line_chars = max(10, min(24, int(out.max_line_chars)))
        except (TypeError, ValueError):
            out.max_line_chars = 16
        try:
            out.concurrency = max(
                constants.MIN_CONCURRENCY,
                min(constants.MAX_CONCURRENCY, int(out.concurrency)),
            )
        except (TypeError, ValueError):
            out.concurrency = constants.DEFAULT_CONCURRENCY
        out.save_txt = bool(out.save_txt)
        out.output_dir = str(out.output_dir or "")
        out.last_open_dir = str(out.last_open_dir or "")
        out.api_key_dpapi = str(out.api_key_dpapi or "")
        return out


class SettingsStore:
    """JSON 配置读写；写入用临时文件 + os.replace。"""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path is not None else get_data_dir() / "settings.json"

    def load(self) -> AppSettings:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, ValueError, TypeError):
            return AppSettings()
        if not isinstance(data, dict):
            return AppSettings()
        known = {f.name for f in fields(AppSettings)}
        try:
            return AppSettings(**{k: v for k, v in data.items() if k in known}).normalised()
        except (TypeError, ValueError):
            # 损坏但仍是合法 JSON 的设置文件也不能让程序启动即崩溃。
            return AppSettings()

    def save(self, settings: AppSettings) -> None:
        clean = settings.normalised()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(asdict(clean), ensure_ascii=False, indent=2) + "\n"
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, self.path)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except (OSError, SystemExit):
                pass

    def save_api_key(self, api_key: str) -> None:
        key = api_key.strip()
        if not key:
            raise ValueError("API Key 不能为空")
        settings = self.load()
        settings.api_key_dpapi = protect_secret(key)
        self.save(settings)

    def clear_api_key(self) -> None:
        settings = self.load()
        settings.api_key_dpapi = ""
        self.save(settings)

    def get_api_key(self) -> tuple[str | None, str]:
        """返回 (key, source)；环境变量优先于本机保存的值。"""
        env = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if env:
            return env, "environment"
        token = self.load().api_key_dpapi
        if token:
            key = unprotect_secret(token)
            if key:
                return key, "saved"
        return None, "none"


def _print_status(store: SettingsStore) -> None:
    key, source = store.get_api_key()
    print(f"数据目录：{store.path.parent}")
    print(f"配置文件：{store.path}")
    print(f"环境变量 DEEPSEEK_API_KEY：{'已设置' if os.environ.get('DEEPSEEK_API_KEY', '').strip() else '未设置'}")
    token = store.load().api_key_dpapi
    if token:
        print("本机 DPAPI 保存：存在" + ("（可解密）" if unprotect_secret(token) else "（无法解密，视为未配置）"))
    else:
        print("本机 DPAPI 保存：无")
    label = {"environment": "环境变量", "saved": "本机 DPAPI 保存", "none": "未配置"}[source]
    print(f"当前生效来源：{label}；状态：{'已配置' if key else '未配置'}")


def cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m framevoice.common.config",
        description="管理帧语的本机 API Key（DPAPI 加密，不写明文）。",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--save-key", action="store_true", help="隐藏输入 API Key 并用 Windows DPAPI 加密保存")
    group.add_argument("--clear-key", action="store_true", help="清除本机保存的 API Key（不动环境变量）")
    group.add_argument("--status", action="store_true", help="只查看配置状态，不显示密钥")
    args = parser.parse_args(argv)
    store = SettingsStore()
    if args.save_key:
        if os.name != "nt":
            print("当前系统不支持 Windows DPAPI。请使用环境变量 DEEPSEEK_API_KEY。")
            return 2
        key = getpass.getpass("请粘贴 DeepSeek API Key（输入不显示）：").strip()
        if not key:
            print("没有输入，未保存。")
            return 2
        confirm = getpass.getpass("请再输入一次确认：").strip()
        if key != confirm:
            print("两次输入不一致，未保存。")
            return 2
        try:
            store.save_api_key(key)
        except Exception as exc:  # 只打印错误类型 / 路径说明，绝不打印 Key
            print(f"保存失败：{type(exc).__name__}: {exc}")
            return 1
        print(f"已使用 Windows DPAPI 加密保存到：{store.path}")
        print("没有写入明文。可用 python tools/asr_smoke.py 运行真实接口烟测。")
        return 0
    if args.clear_key:
        try:
            store.clear_api_key()
        except Exception as exc:
            print(f"清除失败：{type(exc).__name__}")
            return 1
        print("已清除本机保存的 API Key。环境变量（若设置）不受影响。")
        return 0
    _print_status(store)
    return 0


if __name__ == "__main__":
    raise SystemExit(cli_main())
