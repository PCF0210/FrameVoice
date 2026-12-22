from __future__ import annotations

SUPPORTED_VIDEO_EXTENSIONS = {
    ".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".flv", ".wmv",
    ".ts", ".mts", ".m2ts", ".mpg", ".mpeg", ".3gp",
}
SUPPORTED_AUDIO_EXTENSIONS = {
    ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma",
}
SUPPORTED_EXTENSIONS = SUPPORTED_VIDEO_EXTENSIONS | SUPPORTED_AUDIO_EXTENSIONS

FILE_DIALOG_FILTER = (
    "视频 / 音频 ("
    + " ".join("*" + e for e in sorted(SUPPORTED_EXTENSIONS))
    + ");;所有文件 (*)"
)

# DeepSeek 官方文档（2026-12-22 查阅）的语音识别刊例价。仅作估算，不作账单依据。
PRICE_PER_HOUR_YUAN = 0.78
PRICE_NOTE = "按 DeepSeek 官方文档刊例价 ¥0.78/小时估算；限时折扣与最终账单以平台为准。"
OFFICIAL_ASR_ENDPOINT = "https://api.deepseek.com/v1/tools/asr"
API_KEYS_URL = "https://platform.deepseek.com/api_keys"

# 并发请求数：平台限速为每账号最多 50 个同时请求，这里在设置与调度两端共用同一上限。
MIN_CONCURRENCY = 1
MAX_CONCURRENCY = 20
DEFAULT_CONCURRENCY = 4
