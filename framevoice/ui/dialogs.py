"""设置、使用指南与统一的深色提示框。"""

from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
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

from .. import APP_NAME
from ..common import constants
from ..common.config import SettingsStore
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
        ok.setText("知道了")
    box.exec()


def show_warning(parent: QWidget | None, title: str, text: str) -> None:
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setText(text)
    box.setStandardButtons(QMessageBox.StandardButton.Ok)
    ok = box.button(QMessageBox.StandardButton.Ok)
    if ok is not None:
        ok.setText("知道了")
    box.exec()


def ask_confirm(
    parent: QWidget | None, title: str, text: str,
    *, confirm_text: str = "确定", cancel_text: str = "取消",
) -> bool:
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QMessageBox.Icon.Question)
    box.setText(text)
    confirm_button = box.addButton(confirm_text, QMessageBox.ButtonRole.AcceptRole)
    cancel_button = box.addButton(cancel_text, QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(cancel_button)
    box.exec()
    return box.clickedButton() is confirm_button


class SettingsDialog(QDialog):
    def __init__(self, parent: QWidget | None, store: SettingsStore):
        super().__init__(parent)
        self._store = store
        self.setWindowTitle(f"设置 · {APP_NAME}")
        self.setModal(True)
        self.setFixedWidth(600)
        existing_key, self._key_source = store.get_api_key()
        settings = store.load()

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 22)
        root.setSpacing(10)

        title = QLabel("连接 DeepSeek")
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        sub = QLabel("使用你自己的 DeepSeek API Key 调用语音识别。密钥只会保存在这台电脑上。")
        sub.setObjectName("dialogSub")
        sub.setWordWrap(True)
        root.addWidget(sub)
        root.addSpacing(4)

        key_row = QHBoxLayout()
        key_row.setSpacing(8)
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setClearButtonEnabled(False)
        self.key_edit.setAccessibleName("DeepSeek API Key")
        if self._key_source == "saved" and existing_key:
            self.key_edit.setText(existing_key)
            self.key_edit.setPlaceholderText("已保存本机密钥；清空后保存可移除")
        elif self._key_source == "environment":
            self.key_edit.setPlaceholderText("已从环境变量 DEEPSEEK_API_KEY 读取，这里可留空")
        else:
            self.key_edit.setPlaceholderText("粘贴 DeepSeek API Key（sk-…）")
        self.show_button = QPushButton("显示")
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
        self.get_key_button = QPushButton("去 DeepSeek 开放平台获取 API Key  ↗")
        self.get_key_button.setProperty("class", "link")
        self.get_key_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.get_key_button.clicked.connect(self._open_key_page)
        link_row.addWidget(self.get_key_button)
        link_row.addStretch(1)
        root.addLayout(link_row)
        root.addWidget(_divider())

        adv_title = QLabel("高级")
        adv_title.setObjectName("dialogBody")
        root.addWidget(adv_title)
        conc_row = QHBoxLayout()
        conc_row.setSpacing(10)
        conc_label_col = QVBoxLayout()
        conc_label_col.setSpacing(1)
        conc_label = QLabel("并发请求数")
        conc_label.setObjectName("dialogBody")
        conc_hint = QLabel(
            f"{constants.MIN_CONCURRENCY}–{constants.MAX_CONCURRENCY}，"
            f"默认 {constants.DEFAULT_CONCURRENCY}。"
            "只影响同时上传的片段数；修改后对之后新建的任务生效。"
        )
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

        endpoint = QLabel(f"接口地址（只读）：{constants.OFFICIAL_ASR_ENDPOINT}")
        endpoint.setObjectName("dialogMuted")
        endpoint.setWordWrap(True)
        endpoint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(endpoint)
        root.addWidget(_divider())

        note = QLabel(
            "密钥用 Windows DPAPI 加密后保存到 settings.json，不写明文、不进日志。"
            "但任何能使用你 Windows 会话的人或程序仍可能使用它，请勿把设置文件发给别人。"
        )
        note.setObjectName("dialogMuted")
        note.setWordWrap(True)
        root.addWidget(note)
        root.addSpacing(4)

        footer = QHBoxLayout()
        footer.setSpacing(6)
        self.clear_button = QPushButton("清除本机密钥")
        self.clear_button.setProperty("class", "ghost")
        self.clear_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_button.clicked.connect(self._clear_saved_key)
        footer.addWidget(self.clear_button)
        footer.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setProperty("class", "ghost")
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.clicked.connect(self.reject)
        self.save_button = QPushButton("保存设置")
        self.save_button.setProperty("class", "primarySmall")
        self.save_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_button.clicked.connect(self._save)
        footer.addWidget(cancel)
        footer.addWidget(self.save_button)
        root.addLayout(footer)

    def _toggle_echo(self, shown: bool) -> None:
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Normal if shown else QLineEdit.EchoMode.Password)
        self.show_button.setText("隐藏" if shown else "显示")

    def _open_key_page(self) -> None:
        QDesktopServices.openUrl(QUrl(constants.API_KEYS_URL))

    def _refresh_source_note(self, prefix: str = "") -> None:
        _key, source = self._store.get_api_key()
        if prefix:
            self.source_note.setText(prefix)
        elif source == "environment":
            self.source_note.setText("当前生效：环境变量 DEEPSEEK_API_KEY（优先级高于本机保存值）。")
        elif source == "saved":
            self.source_note.setText("当前生效：本机 Windows DPAPI 加密保存的密钥。")
        else:
            self.source_note.setText("尚未配置 API Key。也可以改用环境变量 DEEPSEEK_API_KEY。")

    def _clear_saved_key(self) -> None:
        try:
            self._store.clear_api_key()
        except Exception as exc:
            show_warning(self, "清除失败", f"无法清除本机保存的密钥：{exc}")
            return
        self.key_edit.clear()
        self._key_source = "none"
        if self.show_button.isChecked():
            self.show_button.setChecked(False)
        self._refresh_source_note("已清除本机保存的密钥。环境变量（若设置）仍然生效。")

    def _save(self) -> None:
        try:
            settings = self._store.load()
            settings.concurrency = self.concurrency_stepper.value()
            self._store.save(settings)
            key_text = self.key_edit.text().strip()
            if key_text:
                self._store.save_api_key(key_text)
            elif self._key_source == "saved":
                self._store.clear_api_key()
        except Exception as exc:
            show_warning(self, "保存失败", f"设置没有保存成功：{exc}")
            return
        self.accept()


class GuideDialog(QDialog):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(f"使用指南 · {APP_NAME}")
        self.setModal(True)
        self.setFixedWidth(640)
        root = QVBoxLayout(self)
        root.setContentsMargins(26, 22, 26, 20)
        root.setSpacing(10)
        title = QLabel("使用指南")
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        sub = QLabel("几件开始前值得知道的事。")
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
                "①  三步开始",
                "把视频（或音频）拖进来，点击「开始识别」，完成后打开生成的 SRT 字幕。"
                "可以一次添加多个文件，队列会依次处理；同一目录下已有同名字幕不会被覆盖，会自动使用「(2)」后缀。",
            ),
            (
                "②  时间轴是近似的，不是逐字对齐",
                f"DeepSeek 语音识别只返回整段文字，不返回时间戳。{APP_NAME}用停顿位置、文本长度权重和排版规则估算每条字幕的时间。"
                "它适合快速得到可用的 SRT；如果对时间精度要求很高，请先用真实样本评测，必要时做强制对齐。",
            ),
            (
                "③  费用怎么算",
                "只有调用 DeepSeek 语音识别时按音频时长计费；界面上的金额是按官方文档刊例价 ¥0.78/小时做的估算，"
                "实际折扣与账单以 DeepSeek 平台为准。自动重试或确认后的再次请求可能产生额外费用。",
            ),
            (
                "④  停下来，进度也会保留",
                "每个成功片段会立即写入本机 SQLite 检查点。暂停、单文件失败或意外退出后，继续时只补未完成的片段，"
                "已经成功的片段不会重新请求。如果上次请求结果未知，软件会先让你确认——重试可能再次计费，未确认前不会重发。",
            ),
            (
                "⑤  隐私、临时文件与卸载",
                "视频画面和完整视频不会上传，只有切出的音频片段会发送给 DeepSeek 识别。临时 WAV 在结束、失败或取消后清理；"
                "设置、密钥密文和未完成任务记录优先保存在 %APPDATA%\\FrameVoice\\；若该位置不可写，"
                "会回退到 %LOCALAPPDATA%\\FrameVoice\\ 或项目内 .userdata（两个启动脚本使用它）。"
                "删除 / 卸载程序默认不会删除这些用户数据，可以按需自行清理。",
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
            t = QLabel(text)
            t.setObjectName("guideText")
            t.setWordWrap(True)
            lay.addWidget(h)
            lay.addWidget(t)
            col.addWidget(frame)
        col.addStretch(1)
        scroll.setWidget(inner)
        scroll.setMinimumHeight(380)
        root.addWidget(scroll, 1)
        footer = QHBoxLayout()
        footer.addStretch(1)
        close_button = QPushButton("我知道了")
        close_button.setProperty("class", "primarySmall")
        close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        close_button.clicked.connect(self.accept)
        footer.addWidget(close_button)
        root.addLayout(footer)
