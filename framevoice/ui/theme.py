"""帧语视觉系统：深林夜色 + 青柠薄荷高光。"""

from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QFontDatabase

# 给 QPainter 自绘组件使用的颜色
BG = "#09100F"
SURFACE = "#111B19"
CARD = "#131F1C"
BORDER = "#233630"
TEXT = "#F1F7F3"
TEXT_SOFT = "#CBD9D2"
MUTED = "#90A49B"
MUTED_DARK = "#667C73"
ACCENT = "#BDF475"
ACCENT_2 = "#6FE7C0"
ACCENT_DARK = "#0B1712"
WARN = "#F6C16B"
DANGER = "#FF9A94"
SUCCESS = "#84E8B8"
SKY = "#8FC7FF"


def qcolor(hex_color: str, alpha: int | None = None) -> QColor:
    color = QColor(hex_color)
    if alpha is not None:
        color.setAlpha(alpha)
    return color


def choose_font_family() -> str:
    families = set(QFontDatabase.families())
    for name in ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Noto Sans CJK SC"):
        if name in families:
            return name
    return QFont().defaultFamily()


def styled_font(
    family: str, *, size: int = 14, weight: QFont.Weight = QFont.Weight.Normal,
    letter_spacing: float | None = None,
) -> QFont:
    font = QFont(family)
    font.setPixelSize(size)
    font.setWeight(weight)
    if letter_spacing is not None:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, letter_spacing)
    return font


def apply_application_theme(app) -> None:
    """在 QApplication 创建后调用：Fusion 风格、字体与全局 QSS。"""
    app.setStyle("Fusion")
    app.setFont(QFont(choose_font_family(), 10))
    app.setStyleSheet(STYLESHEET)


STYLESHEET = r"""
* { outline: none; }
QWidget { color: #EAF4EF; }
QLabel { background: transparent; }
QToolTip {
    background-color: #172521; color: #E8F5EF; border: 1px solid #355046;
    border-radius: 6px; padding: 5px 8px; font-size: 12px;
}

QPushButton {
    border: none; background: transparent; color: #EAF4EF;
    padding: 7px 12px; border-radius: 10px; font-size: 13px;
}
QPushButton:hover { background-color: rgba(255, 255, 255, 10); }
QPushButton:pressed { background-color: rgba(255, 255, 255, 16); }
QPushButton:disabled { color: #52655E; background-color: transparent; }

QPushButton[class="primary"] {
    color: #0A1610; font-size: 14px; font-weight: 700;
    padding: 0 24px; min-height: 44px; border-radius: 13px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #C9F887, stop:1 #70E7C0);
}
QPushButton[class="primary"]:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #D6FF9E, stop:1 #86F0CE);
}
QPushButton[class="primary"]:pressed {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #B3E972, stop:1 #5BD6AE);
}
QPushButton[class="primary"]:disabled {
    color: #52665D; background: #182520; font-weight: 600;
}
QPushButton[class="primary"][mode="stop"] {
    color: #FFD6C9; background: #22302B; border: 1px solid #584039; padding: 0 22px;
}
QPushButton[class="primary"][mode="stop"]:hover { background: #2B3A34; border-color: #835448; }

QPushButton[class="primarySmall"] {
    color: #0A1610; font-size: 13px; font-weight: 700;
    padding: 0 18px; min-height: 36px; border-radius: 11px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #C9F887, stop:1 #70E7C0);
}
QPushButton[class="primarySmall"]:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #D6FF9E, stop:1 #86F0CE);
}
QPushButton[class="primarySmall"]:disabled { color: #52665D; background: #182520; }

QPushButton[class="ghost"] { color: #92A79E; padding: 6px 10px; font-size: 12px; }
QPushButton[class="ghost"]:hover { color: #EAF4EF; background-color: rgba(255, 255, 255, 11); }
QPushButton[class="headerGhost"] { color: #B3C5BD; padding: 7px 12px; font-size: 13px; border-radius: 10px; }
QPushButton[class="headerGhost"]:hover { color: #F2FBF6; background-color: rgba(255, 255, 255, 12); }

QPushButton[class="outline"] {
    color: #C9F690; font-size: 12px; font-weight: 600; padding: 5px 12px;
    border: 1px solid #325243; border-radius: 9px; background-color: rgba(189, 244, 117, 8);
}
QPushButton[class="outline"]:hover { background-color: rgba(189, 244, 117, 20); border-color: #597D53; }
QPushButton[class="warnOutline"] {
    color: #F8CC82; font-size: 12px; font-weight: 600; padding: 5px 12px;
    border: 1px solid #594A32; border-radius: 9px; background-color: rgba(246, 193, 107, 8);
}
QPushButton[class="warnOutline"]:hover { background-color: rgba(246, 193, 107, 20); border-color: #79613F; }
QPushButton[class="dangerGhost"] { color: #E1A19A; padding: 5px 9px; font-size: 12px; }
QPushButton[class="dangerGhost"]:hover { color: #FFD2CB; background-color: rgba(255, 140, 140, 12); }
QPushButton[class="link"] {
    color: #BDF475; padding: 4px 0; text-align: left; font-size: 12px; font-weight: 600;
}
QPushButton[class="link"]:hover { color: #DBFFB1; background: transparent; }
QPushButton[class="link"]:pressed { color: #9DD95A; background: transparent; }

QPushButton#apiPill {
    border-radius: 16px; padding: 6px 13px; font-size: 12px; font-weight: 600;
}
QPushButton#apiPill[tone="ok"] {
    color: #A7EECF; background-color: rgba(124, 227, 176, 11);
    border: 1px solid #274A3C;
}
QPushButton#apiPill[tone="ok"]:hover { background-color: rgba(124, 227, 176, 19); }
QPushButton#apiPill[tone="warn"] {
    color: #F1C67F; background-color: rgba(246, 193, 107, 10);
    border: 1px solid #4D4130;
}
QPushButton#apiPill[tone="warn"]:hover { background-color: rgba(246, 193, 107, 19); }

QFrame#dropZone {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #12201C, stop:0.55 #101B18, stop:1 #0E1816);
    border: 1px dashed #30493F; border-radius: 22px;
}
QFrame#dropZone[dragActive="true"] {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #1A2E25, stop:1 #142720);
    border: 1px solid #BDF475;
}
QFrame#dropZone:disabled { border-color: #20312B; background: #0D1715; }
QLabel#dropTitle { font-size: 20px; font-weight: 700; color: #F4FAF6; }
QLabel#dropSub { font-size: 13px; color: #95AAA0; }
QLabel#dropHint { font-size: 11px; color: #6F847B; }
QLabel#formatChip {
    background-color: rgba(255, 255, 255, 9); border: 1px solid #24362F; color: #98AFA5;
    border-radius: 7px; padding: 3px 8px; font-size: 10px; font-weight: 600;
}

QFrame#optionsCard {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #14221E, stop:1 #0F1916);
    border: 1px solid #22362F; border-radius: 22px;
}
QLabel#cardLabel { font-size: 14px; font-weight: 700; color: #EAF4EF; }
QLabel#fieldLabel { font-size: 12px; color: #99AEA4; }
QLabel#fieldHint { font-size: 11px; color: #6E837A; }
QLabel#sectionTitle { font-size: 16px; font-weight: 700; color: #F0F7F3; }
QLabel#dropEyebrow { color: #BDF475; font-size: 11px; font-weight: 700; }
QLabel#brandTitle { font-size: 21px; font-weight: 700; color: #F4FAF6; }
QLabel#brandCaption { color: #8CA298; }
QLabel#brandTag { color: #B3C7BC; font-size: 12px; }
QLabel#makerCredit {
    color: #BDF475; font-size: 11px; font-weight: 600;
    background-color: rgba(189, 244, 117, 9);
    border: 1px solid #2B4438; border-radius: 9px; padding: 3px 9px;
}
QLabel#heroEyebrow { color: #BDF475; font-size: 11px; font-weight: 700; }
QLabel#heroTitle { color: #F5FAF7; font-size: 32px; font-weight: 700; }
QLabel#heroSub { color: #90A69B; font-size: 13px; }
QFrame#softDivider { background-color: #20322C; min-height: 1px; max-height: 1px; border: none; }

QFrame#segmented { background-color: #0B1412; border: 1px solid #21332D; border-radius: 11px; }
QPushButton#segmentBtn {
    background: transparent; border: none; color: #80958C; padding: 6px 8px;
    border-radius: 8px; font-size: 12px; min-height: 22px;
}
QPushButton#segmentBtn:hover { color: #D4E4DC; background: rgba(255, 255, 255, 6); }
QPushButton#segmentBtn:checked { background-color: #263B33; color: #E5F8EF; font-weight: 700; }
QPushButton#segmentBtn:disabled { color: #51645C; }

QPushButton#stepBtn {
    min-width: 26px; max-width: 26px; min-height: 26px; max-height: 26px;
    padding: 0; background-color: #16251F; border: 1px solid #2A3E36;
    border-radius: 8px; color: #D8EAE1; font-size: 16px; font-weight: 600;
}
QPushButton#stepBtn:hover { background-color: #21362D; border-color: #426350; color: #D8FFAE; }
QPushButton#stepBtn:disabled { background: #111C18; color: #4F635A; border-color: #1C2B26; }
QLabel#stepValue { font-size: 13px; font-weight: 700; color: #EAF4EF; }
QLabel#privacyLine { font-size: 11px; color: #80968C; }
QLabel#privacyDot { color: #BDF475; font-size: 11px; }

QFrame#queuePanel {
    background-color: rgba(13, 23, 21, 190); border: 1px solid #1D2E29; border-radius: 22px;
}
QLabel#countBadge {
    background-color: #1B2D26; color: #B6CBBF; border-radius: 9px;
    padding: 2px 8px; font-size: 11px; font-weight: 700;
}
QFrame#featureCard {
    background-color: rgba(255, 255, 255, 9); border: 1px solid #1E302A; border-radius: 15px;
}
QLabel#featureIndex { color: #BDF475; font-size: 10px; font-weight: 700; }
QLabel#featureTitle { color: #E7F1EB; font-size: 13px; font-weight: 700; }
QLabel#featureDesc { color: #869C92; font-size: 11px; }

QFrame#fileCard {
    background-color: #111D19; border: 1px solid #21332D; border-radius: 16px;
}
QFrame#fileCard:hover { border-color: #2C463C; background-color: #13201C; }
QFrame#fileCard[state="failed"] { border-color: #4A302C; }
QFrame#fileCard[state="partial"] { border-color: #4A3D2A; }
QFrame#fileCard[state="needs_confirmation"] { border-color: #4A3D2A; }
QFrame#fileCard[state="done"] { border-color: #254439; }
QLabel#fileName { font-size: 14px; font-weight: 600; color: #EEF7F2; }
QLabel#metaLabel { font-size: 11px; color: #7F958B; }
QLabel#detailLabel { font-size: 12px; color: #8EDDBA; }
QLabel#detailLabel[tone="danger"] { color: #F3ACA2; }
QLabel#detailLabel[tone="warn"] { color: #EAC58B; }
QLabel#detailLabel[tone="muted"] { color: #8AA096; }
QLabel#statusLabel { font-size: 12px; font-weight: 700; }
QLabel#statusLabel[tone="muted"] { color: #849B90; }
QLabel#statusLabel[tone="accent"] { color: #C9F58F; }
QLabel#statusLabel[tone="success"] { color: #94EDC2; }
QLabel#statusLabel[tone="warn"] { color: #F2C77F; }
QLabel#statusLabel[tone="danger"] { color: #FFA59C; }
QLabel#mediaBadge {
    border-radius: 12px; font-size: 10px; font-weight: 800;
}
QLabel#mediaBadge[mediaKind="video"] {
    background-color: #1A3028; color: #BDF475; border: 1px solid #2B4B3C;
}
QLabel#mediaBadge[mediaKind="audio"] {
    background-color: #1A2B35; color: #9CD5FF; border: 1px solid #294552;
}
QProgressBar#taskProgress {
    border: none; background-color: #20322B; border-radius: 2px; max-height: 4px; min-height: 4px;
    text-align: center;
}
QProgressBar#taskProgress::chunk {
    border-radius: 2px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #BDF475, stop:1 #6FE7C0);
}
QLabel#summaryLabel { font-size: 12px; color: #91A79D; }
QLabel#emptyQueueLabel { font-size: 13px; color: #81978D; }

QScrollArea { border: none; background: transparent; }
QScrollArea > QWidget > QWidget { background: transparent; }
QScrollBar:vertical { background: transparent; width: 7px; margin: 2px 0 2px 2px; }
QScrollBar::handle:vertical { background-color: #2C4239; border-radius: 3px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background-color: #426152; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { height: 0; }
QScrollBar#timelineScroll:horizontal {
    height: 12px; background-color: #0A1411; border: 1px solid #1C322A;
    border-radius: 6px; margin: 0 8px 2px 8px;
}
QScrollBar#timelineScroll::handle:horizontal {
    background-color: #2F6655; border-radius: 4px; min-width: 32px; margin: 2px;
}
QScrollBar#timelineScroll::handle:horizontal:hover { background-color: #4C8D78; }
QScrollBar#timelineScroll::add-line:horizontal, QScrollBar#timelineScroll::sub-line:horizontal { width: 0; }
QScrollBar#timelineScroll::add-page:horizontal, QScrollBar#timelineScroll::sub-page:horizontal { background: transparent; }

QDialog { background-color: #0D1715; }
QLabel#dialogTitle { font-size: 21px; font-weight: 700; color: #F3FAF6; }
QLabel#dialogSub { font-size: 12px; color: #91A69C; }
QLabel#dialogBody { font-size: 13px; color: #C8D9D0; }
QLabel#dialogMuted { font-size: 12px; color: #81968D; }
QFrame#dialogDivider { background-color: #1E302A; max-height: 1px; min-height: 1px; }
QLineEdit {
    background-color: #0A1311; color: #EAF4EF; border: 1px solid #263C34;
    border-radius: 10px; padding: 9px 12px; font-size: 13px; min-height: 22px;
    selection-background-color: #365A49; selection-color: #F5FFF9;
}
QLineEdit:focus { border-color: #6C936A; background-color: #0B1512; }
QLineEdit:disabled { color: #657A71; }
QPushButton#eyeButton {
    background-color: #15231F; border: 1px solid #293D35; color: #B3C9BE;
    padding: 8px 11px; border-radius: 9px; font-size: 12px; min-width: 44px;
}
QPushButton#eyeButton:hover { background-color: #1D3029; border-color: #405C4E; color: #E7F8EF; }
QFrame#guideSection { background-color: #111D19; border: 1px solid #1F312B; border-radius: 13px; }
QLabel#guideHeading { font-size: 13px; font-weight: 700; color: #EAF4EF; }
QLabel#guideText { font-size: 12px; color: #9DB1A7; }
QDialog#subtitleEditor, QDialog#findReplaceDialog { background-color: #0A1210; }
QLabel#editorFileLabel {
    color: #A9C0B5; font-size: 12px; background-color: #14231E;
    border: 1px solid #294038; border-radius: 8px; padding: 3px 9px;
}
QLabel#editorCountLabel { color: #BDF475; font-size: 12px; font-weight: 700; }
QLabel#editorSectionLabel { color: #E5F1EB; font-size: 13px; font-weight: 700; }
QLabel#editorGroupLabel { color: #8FAEA0; font-size: 11px; font-weight: 700; }
QLabel#editorHint { color: #789087; font-size: 11px; }
QLabel#editorCountPill {
    color: #A8C4B8; background-color: #13231E; border: 1px solid #263D35;
    border-radius: 8px; padding: 3px 7px; font-size: 11px;
}
QLabel#editorMediaHint { color: #819B90; font-size: 11px; }
QLabel#editorTimeLabel { color: #D8E9E1; font-size: 12px; font-family: Consolas, "Cascadia Mono", monospace; }
QLabel#editorStatus { color: #8DA69A; font-size: 12px; }
QLabel#editorStatus[tone="success"] { color: #94EDC2; }
QLabel#editorStatus[tone="warn"] { color: #F2C77F; }
QLabel#editorStatus[tone="danger"] { color: #FFA59C; }
QLabel#editorQualityLabel { color: #91A79D; font-size: 12px; font-weight: 700; }
QLabel#editorQualityLabel[tone="success"] { color: #94EDC2; }
QLabel#editorQualityLabel[tone="warn"] { color: #F2C77F; }
QLabel#editorQualityLabel[tone="danger"] { color: #FFA59C; }
QLabel#editorIssueLabel { color: #8FA99D; font-size: 11px; }
QLabel#editorIssueLabel[tone="danger"] { color: #FFA59C; }
QLabel#editorIssueLabel[tone="warn"] { color: #F2C77F; }
QLabel#editorIssueLabel[tone="ok"] { color: #84E8B8; }
QFrame#videoPanel {
    background-color: #050A09; border: 1px solid #21352E; border-radius: 15px;
}
QFrame#editorCommandCard, QFrame#editorEditPanel {
    background-color: #0D1915; border: 1px solid #20362E; border-radius: 13px;
}
QFrame#editorBatchBar {
    background-color: #10241D; border: 1px solid #2A5142; border-radius: 11px;
}
QFrame#editorTransportBar, QFrame#editorDetailCard {
    background-color: #0B1512; border: 1px solid #1D322A; border-radius: 11px;
}
QFrame#editorToolbarSep { background-color: #294238; border: none; margin: 2px 1px; }
QFrame#taskProgressPanel {
    background-color: #10211B; border: 1px solid #294B3E; border-radius: 10px;
}
QVideoWidget#videoPreview { background-color: #030605; border-radius: 14px; }
QLabel#videoPlaceholder { color: #6F887E; font-size: 14px; line-height: 150%; }
QPushButton[class="editorHeaderTool"] {
    color: #9EB8AC; background-color: transparent; border: 1px solid #294038;
    border-radius: 8px; padding: 4px 8px; font-size: 11px; font-weight: 600;
}
QPushButton[class="editorHeaderTool"]:hover { color: #E9FFF5; background-color: #162820; border-color: #426452; }
QPushButton[class="editorHeaderTool"]:disabled { color: #4F655C; border-color: #1B2C26; }
QPushButton[class="editorTool"] {
    color: #C9DAD1; background-color: #14231E; border: 1px solid #263E35;
    border-radius: 8px; padding: 5px 9px; font-size: 12px; font-weight: 600;
}
QPushButton[class="editorTool"]:hover { color: #F1FFF8; background-color: #1C3129; border-color: #436251; }
QPushButton[class="editorTool"]:disabled { color: #52665D; background-color: #101A17; border-color: #1A2B25; }
QPushButton[class="editorTool"][role="danger"]:hover {
    color: #FFD4CF; background-color: #3A211F; border-color: #99574E;
}
QPushButton#editorPlayButton {
    color: #07130F; font-size: 12px; font-weight: 700; padding: 6px 12px;
    border-radius: 9px; background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #C9F887, stop:1 #70E7C0);
}
QPushButton#editorPlayButton:hover { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #D7FFA2, stop:1 #8BF0D1); }
QSlider#editorSlider::groove:horizontal, QSlider#zoomSlider::groove:horizontal { height: 5px; background: #1E312B; border-radius: 2px; }
QSlider#editorSlider::sub-page:horizontal, QSlider#zoomSlider::sub-page:horizontal { background: #6FE7C0; border-radius: 2px; }
QSlider#editorSlider::handle:horizontal, QSlider#zoomSlider::handle:horizontal {
    width: 13px; height: 13px; margin: -4px 0; border-radius: 6px; background: #DFFFC1;
}
QProgressBar#editorTaskProgress {
    background-color: #0A1411; border: 1px solid #29463A; border-radius: 6px;
    color: #DDF5EA; font-size: 10px; text-align: center; min-height: 12px; max-height: 14px;
}
QProgressBar#editorTaskProgress::chunk { background-color: #6FE7C0; border-radius: 5px; }
QTableView#subtitleTable {
    background-color: #0D1815; alternate-background-color: #101D19;
    color: #DCEBE4; border: 1px solid #21352E; border-radius: 12px;
    gridline-color: #1B2D27; selection-background-color: #244A3D; selection-color: #F4FFF9;
    font-size: 12px; outline: none;
}
QTableView#subtitleTable::item { padding: 4px 6px; }
QTableView#subtitleTable QHeaderView::section {
    background-color: #14241F; color: #9BB2A7; border: none; border-bottom: 1px solid #263D35;
    padding: 6px 6px; font-size: 11px; font-weight: 700;
}
QPlainTextEdit#cueTextEdit {
    background-color: #0A1311; color: #EAF4EF; border: 1px solid #294038;
    border-radius: 10px; padding: 8px 10px; font-size: 13px; selection-background-color: #365A49;
}
QPlainTextEdit#cueTextEdit:focus { border-color: #6C936A; background-color: #0B1512; }
QPlainTextEdit#cueTextEdit:disabled { color: #5E736A; background-color: #0C1412; }
QCheckBox { color: #9CB2A7; font-size: 12px; spacing: 6px; }
QComboBox#playbackSpeed, QComboBox#exportCombo, QComboBox#subtitleFilter {
    background-color: #14231E; color: #DCEBE4; border: 1px solid #294038;
    border-radius: 8px; padding: 4px 6px; font-size: 12px; min-height: 18px;
}
QComboBox#playbackSpeed:hover, QComboBox#exportCombo:hover, QComboBox#subtitleFilter:hover { border-color: #4D7563; background-color: #1B3028; }
QComboBox#playbackSpeed::drop-down, QComboBox#exportCombo::drop-down, QComboBox#subtitleFilter::drop-down { border: none; width: 16px; }
QComboBox#playbackSpeed QAbstractItemView, QComboBox#exportCombo QAbstractItemView, QComboBox#subtitleFilter QAbstractItemView {
    background-color: #13211D; color: #DCEBE4; border: 1px solid #2C493F;
    selection-background-color: #2E6B58; selection-color: #F4FFF9; outline: none;
}
QSplitter::handle { background-color: #172A24; width: 4px; border-radius: 2px; }
QSplitter#editorDetailSplitter::handle:vertical { height: 5px; background-color: #172A24; border-radius: 2px; margin: 0px 86px; }
QLabel#toast {
    background-color: #1A2B25; color: #E7F6EE; border: 1px solid #355348;
    border-radius: 12px; padding: 9px 16px; font-size: 12px;
}
QMessageBox { background-color: #0F1A17; }
QMessageBox QLabel { color: #E7F2ED; font-size: 13px; }
QMessageBox QPushButton {
    min-width: 76px; min-height: 30px; background-color: #1A2B25; color: #DCEDE4;
    border: 1px solid #314B40; border-radius: 9px; padding: 4px 10px; font-size: 12px;
}
QMessageBox QPushButton:hover { background-color: #243B31; border-color: #53745F; }
"""
