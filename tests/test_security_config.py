from __future__ import annotations

import base64
import json

from framevoice.common.config import AppSettings, SettingsStore, get_data_dir
from framevoice.common.security import mask_key, protect_secret, redact_text, unprotect_secret


def test_dpapi_roundtrip_and_tamper():
    secret = "sk-dpapi-roundtrip-CANARY-123456789"
    token = protect_secret(secret)
    assert token.startswith("dpapi:")
    assert secret not in token
    assert unprotect_secret(token) == secret

    raw = bytearray(base64.b64decode(token[len("dpapi:"):]))
    raw[len(raw) // 2] ^= 0x01
    tampered = "dpapi:" + base64.b64encode(bytes(raw)).decode("ascii")
    assert unprotect_secret(tampered) is None
    assert unprotect_secret("not-a-token") is None
    assert unprotect_secret("dpapi:not-base64!!!") is None
    assert unprotect_secret("dpapi:") is None


def test_settings_never_store_plaintext_and_env_precedence(work_tmp, monkeypatch):
    path = work_tmp / "settings.json"
    store = SettingsStore(path)
    secret = "sk-settings-CANARY-abcdefghijk"
    store.save_api_key(secret)
    raw = path.read_text(encoding="utf-8")
    assert secret not in raw
    data = json.loads(raw)
    assert data["api_key_dpapi"].startswith("dpapi:")
    assert store.get_api_key() == (secret, "saved")
    assert not (work_tmp / "settings.json.tmp").exists()

    settings = store.load()
    settings.max_line_chars = 18
    settings.save_txt = False
    settings.concurrency = 6
    settings.output_mode = "custom"
    settings.output_dir = str(work_tmp)
    store.save(settings)
    assert secret not in path.read_text(encoding="utf-8")
    assert secret not in repr(store.load())

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-CANARY-override-999")
    assert store.get_api_key() == ("sk-env-CANARY-override-999", "environment")
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    assert store.get_api_key() == (secret, "saved")

    store.clear_api_key()
    assert store.get_api_key() == (None, "none")
    assert secret not in path.read_text(encoding="utf-8")


def test_settings_invalid_json_falls_back_and_normalises(work_tmp):
    path = work_tmp / "settings.json"
    path.write_text("{ broken json", encoding="utf-8")
    store = SettingsStore(path)
    assert store.load() == AppSettings()
    store.save(AppSettings(max_line_chars=999, concurrency=0, output_mode="???", save_txt=1))
    loaded = store.load()
    assert loaded.max_line_chars == 24
    assert loaded.concurrency == 1
    assert loaded.output_mode == "source"
    assert loaded.save_txt is True


def test_settings_with_unhashable_values_do_not_crash_startup(work_tmp):
    path = work_tmp / "settings.json"
    path.write_text(
        json.dumps({
            "output_mode": ["custom"],
            "concurrency": "not-a-number",
            "max_line_chars": [],
            "api_key_dpapi": ["broken"],
        }),
        encoding="utf-8",
    )
    loaded = SettingsStore(path).load()
    assert loaded.output_mode == "source"
    assert loaded.concurrency == 4
    assert loaded.max_line_chars == 16
    assert isinstance(loaded.api_key_dpapi, str)
    # 直接构造对象也不能因不可哈希的 output_mode 崩溃
    assert AppSettings(output_mode={"bad": 1}).normalised().output_mode == "source"


def test_concurrency_upper_limit_is_20(work_tmp):
    store = SettingsStore(work_tmp / "settings.json")
    for value, expected in ((0, 1), (8, 8), (20, 20), (21, 20), (999, 20)):
        store.save(AppSettings(concurrency=value))
        assert store.load().concurrency == expected


def test_data_dir_override_and_default(monkeypatch, work_tmp):
    monkeypatch.setenv("FRAMEVOICE_DATA_DIR", str(work_tmp / "portable-data"))
    assert get_data_dir() == (work_tmp / "portable-data").resolve()
    monkeypatch.delenv("FRAMEVOICE_DATA_DIR")
    monkeypatch.setenv("APPDATA", str(work_tmp / "Roaming"))
    assert get_data_dir() == work_tmp / "Roaming" / "FrameVoice"


def test_data_dir_falls_back_when_appdata_is_not_writable(monkeypatch, work_tmp):
    import framevoice.common.paths

    blocked = work_tmp / "blocked_file"
    blocked.write_text("not a directory", encoding="utf-8")
    monkeypatch.delenv("FRAMEVOICE_DATA_DIR", raising=False)
    monkeypatch.setenv("APPDATA", str(blocked))
    monkeypatch.setenv("LOCALAPPDATA", str(blocked))
    monkeypatch.setattr(framevoice.common.paths, "bundle_root", lambda: work_tmp / "app_root")
    target = get_data_dir()
    assert target == work_tmp / "app_root" / ".userdata"
    assert target.is_dir()
    store = SettingsStore()
    assert store.path == target / "settings.json"
    store.save_api_key("sk-fallback-canary-123456")
    assert "sk-fallback-canary" not in store.path.read_text(encoding="utf-8")
    assert store.get_api_key() == ("sk-fallback-canary-123456", "saved")


def test_redact_and_mask():
    secret = "sk-CANARY-redact-1234567890"
    text = (
        f"Authorization: Bearer {secret}\n"
        f"DEEPSEEK_API_KEY={secret}\n"
        "proxy-authorization: Basic dXNlcjpwYXNz\n"
        f"server said: {secret}"
    )
    out = redact_text(text)
    assert "CANARY" not in out
    assert "dXNlcjpwYXNz" not in out
    assert "REDACTED" in out
    assert secret not in mask_key(secret)
    assert "CANARY" not in mask_key(secret)
    assert mask_key(None) == "未配置"
