"""字幕工作台的工具对话框：硬字幕烧录与批量文本翻译选项。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..core.subtitle_formats import STYLE_BY_ID, STYLE_TEMPLATES
from ..core.translation import TARGET_LANGUAGES, TRANSLATION_MODELS, get_translation_model
from ..common.i18n import tr


@dataclass(frozen=True)
class BurnOptions:
    output_path: Path
    style_id: str


class BurnSubtitleDialog(QDialog):
    """选择 ASS 样式与含硬字幕视频的保存位置。"""

    def __init__(self, parent: QWidget | None, source_path: Path, *, style_id: str = "classic"):
        super().__init__(parent)
        self.setWindowTitle(tr("烧录字幕到视频", "Burn subtitles into video"))
        self.setModal(True)
        self.setMinimumWidth(560)
        self.setObjectName("findReplaceDialog")
        self._source_path = Path(source_path)
        self._result: BurnOptions | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(11)
        title = QLabel(tr("把当前字幕烧录进视频画面", "Burn the current subtitles into the video picture"))
        title.setObjectName("dialogBody")
        root.addWidget(title)
        self.source_label = QLabel(tr("源视频：{name}", "Source video: {name}", name=self._source_path.name))
        self.source_label.setObjectName("editorHint")
        root.addWidget(self.source_label)
        form = QFormLayout()
        form.setSpacing(9)
        self.style_combo = QComboBox()
        self.style_combo.setObjectName("exportCombo")
        for style in STYLE_TEMPLATES:
            self.style_combo.addItem(tr(style.label), style.template_id)
        self.style_combo.setCurrentIndex(max(0, self.style_combo.findData(style_id)))
        form.addRow(tr("字幕样式", "Subtitle style"), self.style_combo)
        root.addLayout(form)
        self.style_desc = QLabel()
        self.style_desc.setObjectName("dialogMuted")
        self.style_desc.setWordWrap(True)
        root.addWidget(self.style_desc)
        root.addWidget(QLabel(tr("输出视频", "Output video")))
        path_row = QHBoxLayout()
        self.path_edit = QLineEdit(str(self._source_path.with_name(self._source_path.stem + "_burned.mp4")))
        self.browse_button = QPushButton(tr("浏览…", "Browse…"))
        self.browse_button.setProperty("class", "editorTool")
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(self.browse_button)
        root.addLayout(path_row)
        self.error_label = QLabel()
        self.error_label.setObjectName("editorIssueLabel")
        self.error_label.setProperty("tone", "danger")
        self.error_label.setWordWrap(True)
        root.addWidget(self.error_label)
        hint = QLabel(tr(
            "将使用 FFmpeg 重新编码视频为 H.264 / AAC，字幕会永久显示在画面中；原视频与工程字幕不会被修改。输出可能需要数分钟。",
            "FFmpeg will re-encode the video as H.264 / AAC and permanently render subtitles into the picture. The source video and project subtitles are not modified. Export may take several minutes.",
        ))
        hint.setObjectName("dialogMuted")
        hint.setWordWrap(True)
        root.addWidget(hint)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton(tr("取消", "Cancel"))
        cancel.setProperty("class", "ghost")
        self.burn_button = QPushButton(tr("开始烧录", "Start burning"))
        self.burn_button.setProperty("class", "primarySmall")
        buttons.addWidget(cancel)
        buttons.addWidget(self.burn_button)
        root.addLayout(buttons)
        cancel.clicked.connect(self.reject)
        self.burn_button.clicked.connect(self._confirm)
        self.browse_button.clicked.connect(self._browse)
        self.style_combo.currentIndexChanged.connect(self._update_style_desc)
        self._update_style_desc()

    def style_id(self) -> str:
        return str(self.style_combo.currentData())

    def _update_style_desc(self, *_args) -> None:
        style = STYLE_BY_ID.get(self.style_id())
        if style is None:
            self.style_desc.setText("")
        else:
            descriptions = {
                "classic": tr("白字 + 黑色描边与轻阴影，适合大多数视频与教程。", "White text with a black outline and subtle shadow; suits most videos and tutorials."),
                "short_video": tr("大号加粗黄字、粗描边与阴影，适合竖屏短视频。", "Large bold yellow text with a heavy outline and shadow; designed for vertical short videos."),
                "cinema": tr("偏暖白色、细描边无阴影，观感更克制。", "Warm white text with a fine outline and no shadow; understated and cinematic."),
                "minimal": tr("小字号细描边，适合信息密集或画面已经较亮的素材。", "Smaller text with a fine outline; suits information-dense or bright footage."),
            }
            self.style_desc.setText(descriptions.get(style.template_id, style.description))

    def _browse(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, tr("保存烧录后的视频", "Save burned video"), self.path_edit.text().strip(),
            tr("MP4 视频 (*.mp4);;所有文件 (*)", "MP4 video (*.mp4);;All files (*)"),
        )
        if path:
            if not Path(path).suffix:
                path += ".mp4"
            self.path_edit.setText(path)

    def _confirm(self) -> None:
        raw = self.path_edit.text().strip()
        if not raw:
            self.error_label.setText(tr("请选择输出视频路径。", "Choose an output video path."))
            return
        path = Path(raw).expanduser()
        if not path.suffix:
            path = path.with_suffix(".mp4")
        try:
            if path.resolve() == self._source_path.resolve():
                self.error_label.setText(tr("输出文件不能覆盖源视频，请选择新的文件名。", "The output cannot overwrite the source video. Choose a new filename."))
                return
        except OSError:
            pass
        self._result = BurnOptions(path, self.style_id())
        self.accept()

    def options(self) -> BurnOptions | None:
        return self._result


@dataclass(frozen=True)
class TranslateOptions:
    target_language: str
    mode: str
    selected_only: bool
    model: str = ""


class TranslateDialog(QDialog):
    """选择目标语言、范围和是否保留原文为双语字幕。"""

    def __init__(self, parent: QWidget | None, *, has_selection: bool = False):
        super().__init__(parent)
        self.setWindowTitle(tr("翻译字幕", "Translate subtitles"))
        self.setModal(True)
        self.setMinimumWidth(520)
        self.setObjectName("findReplaceDialog")
        self._result: TranslateOptions | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(11)
        title = QLabel(tr("使用已配置的 API 批量翻译字幕文本", "Batch-translate subtitle text with the configured API"))
        title.setObjectName("dialogBody")
        root.addWidget(title)
        form = QFormLayout()
        form.setSpacing(9)
        self.language_combo = QComboBox()
        self.language_combo.setObjectName("exportCombo")
        english_labels = {
            "en": "English", "zh-CN": "简体中文", "zh-TW": "繁體中文", "ja": "日本語", "ko": "한국어",
            "fr": "Français", "de": "Deutsch", "es": "Español", "ru": "Русский",
        }
        for key, label, _name in TARGET_LANGUAGES:
            self.language_combo.addItem(tr(label, english_labels.get(key, label)), key)
        form.addRow(tr("目标语言", "Target language"), self.language_combo)
        self.model_combo = QComboBox()
        self.model_combo.setObjectName("exportCombo")
        current_model = get_translation_model()
        for model_id, label in TRANSLATION_MODELS:
            display = tr(label, "deepseek-flash (default)") if model_id == "deepseek-flash" else label
            self.model_combo.addItem(display, model_id)
        if self.model_combo.findData(current_model) < 0:
            self.model_combo.addItem(
                tr("自定义：{model}", "Custom: {model}", model=current_model), current_model,
            )
        self.model_combo.setCurrentIndex(self.model_combo.findData(current_model))
        self.model_combo.setToolTip(tr(
            "deepseek-flash 适合快速、低成本翻译；deepseek-v4-pro 适合更复杂的文本。可用 FRAMEVOICE_TRANSLATION_MODEL 覆盖。",
            "deepseek-flash is suited to fast, lower-cost translation; deepseek-v4-pro handles more complex text. Override with FRAMEVOICE_TRANSLATION_MODEL.",
        ))
        form.addRow(tr("翻译模型", "Translation model"), self.model_combo)
        self.scope_combo = QComboBox()
        self.scope_combo.setObjectName("exportCombo")
        self.scope_combo.addItem(tr("全部字幕", "All subtitles"), False)
        if has_selection:
            self.scope_combo.addItem(tr("仅选中字幕", "Selected subtitles only"), True)
        form.addRow(tr("翻译范围", "Scope"), self.scope_combo)
        root.addLayout(form)
        self.bilingual_check = QCheckBox(tr(
            "保留原文，生成双语字幕（原文在上，译文在下）",
            "Keep original text and produce bilingual subtitles (original above, translation below)",
        ))
        self.bilingual_check.setChecked(False)
        root.addWidget(self.bilingual_check)
        note = QLabel(tr(
            "仅发送所选字幕的文字，不上传视频或音频；请求会使用设置中保存的 API Key，并消耗你的 API 额度。翻译只修改编辑器内容，可先用 Ctrl+Z 撤销；确认无误后再保存或烧录。失败时不会自动重试收费。",
            "Only the selected subtitle text is sent; videos and audio are never uploaded. Requests use the API Key saved in settings and consume your API quota. Translation changes only the editor contents and can be undone with Ctrl+Z; save or burn only after reviewing the result. Failed requests are never retried automatically because retries may be billed.",
        ))
        note.setObjectName("dialogMuted")
        note.setWordWrap(True)
        root.addWidget(note)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton(tr("取消", "Cancel"))
        cancel.setProperty("class", "ghost")
        self.translate_button = QPushButton(tr("开始翻译", "Start translation"))
        self.translate_button.setProperty("class", "primarySmall")
        buttons.addWidget(cancel)
        buttons.addWidget(self.translate_button)
        root.addLayout(buttons)
        cancel.clicked.connect(self.reject)
        self.translate_button.clicked.connect(self._confirm)

    def _confirm(self) -> None:
        self._result = TranslateOptions(
            target_language=str(self.language_combo.currentData()),
            mode="bilingual" if self.bilingual_check.isChecked() else "replace",
            selected_only=bool(self.scope_combo.currentData()),
            model=str(self.model_combo.currentData() or get_translation_model()),
        )
        self.accept()

    def options(self) -> TranslateOptions | None:
        return self._result
