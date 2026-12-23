"""设置、使用指南与统一的深色提示框（支持中文 / English）。"""

from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..common import constants
from ..common.config import SettingsStore
from ..common.i18n import tr
from .widgets import Stepper


def _divider() -> QFrame:
    line = QFrame()
    line.setObjectName("dialogDivider")
    line.setFixedHeight(1)
    return line


def show_info(parent: QWidget | None, title: str, text: str) -> None:
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QMessageBox.Icon.Information)
    box.setText(text)
    box.setStandardButtons(QMessageBox.StandardButton.Ok)
    ok = box.button(QMessageBox.StandardButton.Ok)
    if ok is not None:
        ok.setText(tr("知道了", "Got it"))
    box.exec()


def show_warning(parent: QWidget | None, title: str, text: str) -> None:
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setText(text)
    box.setStandardButtons(QMessageBox.StandardButton.Ok)
    ok = box.button(QMessageBox.StandardButton.Ok)
    if ok is not None:
        ok.setText(tr("知道了", "Got it"))
    box.exec()


def ask_confirm(
    parent: QWidget | None, title: str, text: str,
    *, confirm_text: str | None = None, cancel_text: str | None = None,
) -> bool:
    confirm_label = confirm_text if confirm_text is not None else tr("确定", "Confirm")
    cancel_label = cancel_text if cancel_text is not None else tr("取消", "Cancel")
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QMessageBox.Icon.Question)
    box.setText(text)
    confirm_button = box.addButton(confirm_label, QMessageBox.ButtonRole.AcceptRole)
    cancel_button = box.addButton(cancel_label, QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(cancel_button)
    box.exec()
    return box.clickedButton() is confirm_button


class SettingsDialog(QDialog):
    def __init__(self, parent: QWidget | None, store: SettingsStore):
        super().__init__(parent)
        self._store = store
        self.setWindowTitle(tr("设置 · 帧语", "Settings · FrameVoice"))
        self.setModal(True)
        self.setFixedWidth(620)
        existing_key, self._key_source = store.get_api_key()
        settings = store.load()

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 22)
        root.setSpacing(10)

        title = QLabel(tr("连接 DeepSeek", "Connect DeepSeek"))
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        sub = QLabel(tr(
            "使用你自己的 DeepSeek API Key 调用语音识别。密钥只会保存在这台电脑上。",
            "Use your own DeepSeek API Key for speech recognition. The key stays on this computer.",
        ))
        sub.setObjectName("dialogSub")
        sub.setWordWrap(True)
        root.addWidget(sub)
        root.addSpacing(4)

        language_row = QHBoxLayout()
        language_row.setSpacing(10)
        language_label = QLabel(tr("界面语言", "Interface language"))
        language_label.setObjectName("dialogBody")
        language_row.addWidget(language_label)
        language_row.addStretch(1)
        self.language_combo = QComboBox()
        self.language_combo.setObjectName("exportCombo")
        self.language_combo.addItem("简体中文", "zh-CN")
        self.language_combo.addItem("English", "en")
        self.language_combo.setCurrentIndex(max(0, self.language_combo.findData(settings.ui_language)))
        self.language_combo.setToolTip(tr(
            "保存后主界面会立即切换语言，无需重启",
            "The main window switches language immediately after saving; no restart needed",
        ))
        language_row.addWidget(self.language_combo)
        root.addLayout(language_row)
        root.addWidget(_divider())

        key_row = QHBoxLayout()
        key_row.setSpacing(8)
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setClearButtonEnabled(False)
        self.key_edit.setAccessibleName("DeepSeek API Key")
        if self._key_source == "saved" and existing_key:
            self.key_edit.setText(existing_key)
            self.key_edit.setPlaceholderText(tr(
                "已保存本机密钥；清空后保存可移除",
                "A local key is saved; clear this field and save to remove it",
            ))
        elif self._key_source == "environment":
            self.key_edit.setPlaceholderText(tr(
                "已从环境变量 DEEPSEEK_API_KEY 读取，这里可留空",
                "Loaded from DEEPSEEK_API_KEY; you can leave this blank",
            ))
        else:
            self.key_edit.setPlaceholderText(tr(
                "粘贴 DeepSeek API Key（sk-…）",
                "Paste your DeepSeek API Key (sk-…)",
            ))
        self.show_button = QPushButton(tr("显示", "Show"))
        self.show_button.setObjectName("eyeButton")
        self.show_button.setCheckable(True)
        self.show_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.show_button.toggled.connect(self._toggle_echo)
        key_row.addWidget(self.key_edit, 1)
        key_row.addWidget(self.show_button)
        root.addLayout(key_row)

        self.source_note = QLabel()
        self.source_note.setObjectName("dialogMuted")
        self.source_note.setWordWrap(True)
        root.addWidget(self.source_note)
        self._refresh_source_note()

        link_row = QHBoxLayout()
        self.get_key_button = QPushButton(tr(
            "去 DeepSeek 开放平台获取 API Key  ↗",
            "Get an API Key from DeepSeek Open Platform  ↗",
        ))
        self.get_key_button.setProperty("class", "link")
        self.get_key_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.get_key_button.clicked.connect(self._open_key_page)
        link_row.addWidget(self.get_key_button)
        link_row.addStretch(1)
        root.addLayout(link_row)
        root.addWidget(_divider())

        adv_title = QLabel(tr("高级", "Advanced"))
        adv_title.setObjectName("dialogBody")
        root.addWidget(adv_title)
        conc_row = QHBoxLayout()
        conc_row.setSpacing(10)
        conc_label_col = QVBoxLayout()
        conc_label_col.setSpacing(1)
        conc_label = QLabel(tr("并发请求数", "Concurrent requests"))
        conc_label.setObjectName("dialogBody")
        conc_hint = QLabel(tr(
            "{minimum}–{maximum}，默认 {default}。只影响同时上传的片段数；修改后对之后新建的任务生效。",
            "{minimum}–{maximum}, default {default}. Controls how many chunks upload at once; changes apply to newly started jobs.",
            minimum=constants.MIN_CONCURRENCY,
            maximum=constants.MAX_CONCURRENCY,
            default=constants.DEFAULT_CONCURRENCY,
        ))
        conc_hint.setObjectName("dialogMuted")
        conc_hint.setWordWrap(True)
        conc_label_col.addWidget(conc_label)
        conc_label_col.addWidget(conc_hint)
        conc_row.addLayout(conc_label_col, 1)
        self.concurrency_stepper = Stepper(
            settings.concurrency, constants.MIN_CONCURRENCY, constants.MAX_CONCURRENCY
        )
        conc_row.addWidget(self.concurrency_stepper, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(conc_row)

        endpoint = QLabel(tr(
            "接口地址（只读）：{endpoint}", "Endpoint (read-only): {endpoint}",
            endpoint=constants.OFFICIAL_ASR_ENDPOINT,
        ))
        endpoint.setObjectName("dialogMuted")
        endpoint.setWordWrap(True)
        endpoint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(endpoint)
        root.addWidget(_divider())

        note = QLabel(tr(
            "密钥用 Windows DPAPI 加密后保存到 settings.json，不写明文、不进日志。但任何能使用你 Windows 会话的人或程序仍可能使用它，请勿把设置文件发给别人。",
            "The key is encrypted with Windows DPAPI before being stored in settings.json; it is never written in plain text or logged. Anyone or any program using your Windows session may still use it, so do not share the settings file.",
        ))
        note.setObjectName("dialogMuted")
        note.setWordWrap(True)
        root.addWidget(note)
        root.addSpacing(4)

        footer = QHBoxLayout()
        footer.setSpacing(6)
        self.clear_button = QPushButton(tr("清除本机密钥", "Clear local key"))
        self.clear_button.setProperty("class", "ghost")
        self.clear_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_button.clicked.connect(self._clear_saved_key)
        footer.addWidget(self.clear_button)
        footer.addStretch(1)
        cancel = QPushButton(tr("取消", "Cancel"))
        cancel.setProperty("class", "ghost")
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.clicked.connect(self.reject)
        self.save_button = QPushButton(tr("保存设置", "Save settings"))
        self.save_button.setProperty("class", "primarySmall")
        self.save_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_button.clicked.connect(self._save)
        footer.addWidget(cancel)
        footer.addWidget(self.save_button)
        root.addLayout(footer)

    def _toggle_echo(self, shown: bool) -> None:
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Normal if shown else QLineEdit.EchoMode.Password)
        self.show_button.setText(tr("隐藏", "Hide") if shown else tr("显示", "Show"))

    def _open_key_page(self) -> None:
        QDesktopServices.openUrl(QUrl(constants.API_KEYS_URL))

    def _refresh_source_note(self, prefix: str = "") -> None:
        _key, source = self._store.get_api_key()
        if prefix:
            self.source_note.setText(prefix)
        elif source == "environment":
            self.source_note.setText(tr(
                "当前生效：环境变量 DEEPSEEK_API_KEY（优先级高于本机保存值）。",
                "Active key: environment variable DEEPSEEK_API_KEY (takes priority over the locally saved key).",
            ))
        elif source == "saved":
            self.source_note.setText(tr(
                "当前生效：本机 Windows DPAPI 加密保存的密钥。",
                "Active key: locally saved and encrypted with Windows DPAPI.",
            ))
        else:
            self.source_note.setText(tr(
                "尚未配置 API Key。也可以改用环境变量 DEEPSEEK_API_KEY。",
                "No API Key configured yet. You can also use the DEEPSEEK_API_KEY environment variable.",
            ))

    def _clear_saved_key(self) -> None:
        try:
            self._store.clear_api_key()
        except Exception as exc:
            show_warning(
                self,
                tr("清除失败", "Could not clear key"),
                tr("无法清除本机保存的密钥：{error}", "Could not clear the locally saved key: {error}", error=exc),
            )
            return
        self.key_edit.clear()
        self._key_source = "none"
        if self.show_button.isChecked():
            self.show_button.setChecked(False)
        self._refresh_source_note(tr(
            "已清除本机保存的密钥。环境变量（若设置）仍然生效。",
            "The locally saved key was cleared. An environment variable, if set, remains active.",
        ))

    def _save(self) -> None:
        try:
            settings = self._store.load()
            settings.concurrency = self.concurrency_stepper.value()
            settings.ui_language = str(self.language_combo.currentData() or "zh-CN")
            self._store.save(settings)
            key_text = self.key_edit.text().strip()
            if key_text:
                self._store.save_api_key(key_text)
            elif self._key_source == "saved":
                self._store.clear_api_key()
        except Exception as exc:
            show_warning(
                self,
                tr("保存失败", "Could not save"),
                tr("设置没有保存成功：{error}", "Settings were not saved: {error}", error=exc),
            )
            return
        self.accept()


class GuideDialog(QDialog):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(tr("使用指南 · 帧语", "User Guide · FrameVoice"))
        self.setModal(True)
        self.setFixedWidth(670)
        root = QVBoxLayout(self)
        root.setContentsMargins(26, 22, 26, 20)
        root.setSpacing(10)
        title = QLabel(tr("使用指南", "User Guide"))
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        sub = QLabel(tr("几件开始前值得知道的事。", "A few things worth knowing before you start."))
        sub.setObjectName("dialogSub")
        root.addWidget(sub)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        col = QVBoxLayout(inner)
        col.setContentsMargins(0, 2, 6, 2)
        col.setSpacing(8)
        sections = [
            (
                tr("①  三步开始", "1. Start in three steps"),
                tr(
                    "把视频（或音频）拖进来，点击「开始识别」，完成后打开生成的 SRT 字幕。可以一次添加多个文件，队列会依次处理；同一目录下已有同名字幕不会被覆盖，会自动使用「(2)」后缀。",
                    "Drag in a video (or audio file), click Start recognition, and open the generated SRT subtitle when it finishes. You can add several files at once; the queue processes them in order. Existing subtitles with the same name are never overwritten—a (2) suffix is used automatically.",
                ),
            ),
            (
                tr("②  时间轴是近似的，不是逐字对齐", "2. Timings are approximate, not forced word alignment"),
                tr(
                    "DeepSeek 语音识别只返回整段文字，不返回时间戳。{app}用停顿位置、文本长度权重和排版规则估算每条字幕的时间。它适合快速得到可用的 SRT；如果对时间精度要求很高，请先用真实样本评测，必要时做强制对齐。",
                    "DeepSeek speech recognition returns text for a whole chunk without timestamps. {app} estimates subtitle timings from pauses, spoken-length weights and layout rules. This is suitable for quickly producing usable SRT subtitles; for timing-critical work, evaluate with real samples and use forced alignment when needed.",
                    app=tr("帧语", "FrameVoice"),
                ),
            ),
            (
                tr("③  费用怎么算", "3. How billing works"),
                tr(
                    "只有调用 DeepSeek 语音识别时按音频时长计费；界面上的金额是按官方文档刊例价 ¥0.78/小时做的估算，实际折扣与账单以 DeepSeek 平台为准。自动重试或确认后的再次请求可能产生额外费用。",
                    "Charges apply only to DeepSeek speech-recognition calls and are based on audio duration. The amount shown in the app is an estimate using the official list price of ¥0.78 per hour; discounts and the final bill are determined by DeepSeek. Automatic retries or confirmed resubmissions may incur additional charges.",
                ),
            ),
            (
                tr("④  停下来，进度也会保留", "4. Progress survives interruptions"),
                tr(
                    "每个成功片段会立即写入本机 SQLite 检查点。暂停、单文件失败或意外退出后，继续时只补未完成的片段，已经成功的片段不会重新请求。如果上次请求结果未知，软件会先让你确认——重试可能再次计费，未确认前不会重发。",
                    "Every successful chunk is written immediately to a local SQLite checkpoint. After pausing, a single-file failure or an unexpected exit, continuing only processes unfinished chunks; successful chunks are never requested again. If a previous request has an unknown result, the app asks for your confirmation first—retrying may incur another charge, and nothing is resent without confirmation.",
                ),
            ),
            (
                tr("⑤  隐私、临时文件与卸载", "5. Privacy, temporary files and uninstall"),
                tr(
                    "视频画面和完整视频不会上传，只有切出的音频片段会发送给 DeepSeek 识别。临时 WAV 在结束、失败或取消后清理；设置、密钥密文和未完成任务记录优先保存在 %APPDATA%\\FrameVoice\\；若该位置不可写，会回退到 %LOCALAPPDATA%\\FrameVoice\\ 或项目内 .userdata（两个启动脚本使用它）。删除 / 卸载程序默认不会删除这些用户数据，可以按需自行清理。",
                    "Video frames and full videos are never uploaded; only extracted audio chunks are sent to DeepSeek for recognition. Temporary WAV files are removed after completion, failure or cancellation. Settings, the encrypted key and unfinished-job records are stored first in %APPDATA%\\FrameVoice\\; if that location is not writable, the app falls back to %LOCALAPPDATA%\\FrameVoice\\ or .userdata in the project folder (used by the launcher scripts). Removing or uninstalling the app does not delete this user data by default; you can clean it up yourself when needed.",
                ),
            ),
        ]
        for heading, text in sections:
            frame = QFrame()
            frame.setObjectName("guideSection")
            lay = QVBoxLayout(frame)
            lay.setContentsMargins(14, 10, 14, 11)
            lay.setSpacing(4)
            h = QLabel(heading)
            h.setObjectName("guideHeading")
            label = QLabel(text)
            label.setObjectName("guideText")
            label.setWordWrap(True)
            lay.addWidget(h)
            lay.addWidget(label)
            col.addWidget(frame)
        col.addStretch(1)
        scroll.setWidget(inner)
        scroll.setMinimumHeight(410)
        root.addWidget(scroll, 1)
        footer = QHBoxLayout()
        footer.addStretch(1)
        close_button = QPushButton(tr("我知道了", "Got it"))
        close_button.setProperty("class", "primarySmall")
        close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        close_button.clicked.connect(self.accept)
        footer.addWidget(close_button)
        root.addLayout(footer)
