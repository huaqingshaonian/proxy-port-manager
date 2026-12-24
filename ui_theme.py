"""代理管理工具的 Qt 颜色、字体、图标与弹窗外观。由 app.py 导入。"""

import json
import sys
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QImage, QPainter, QPainterPath, QPixmap, QRegion
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QListView,
    QProgressBar, QPushButton, QSizePolicy, QStyle, QStyledItemDelegate, QTabWidget, QToolTip, QVBoxLayout, QWidget,
)

_ASSETS = (Path(getattr(sys, '_MEIPASS', Path(__file__).parent)) / 'assets')
_PATHS = json.loads((_ASSETS / 'icons' / 'paths.json').read_text(encoding='utf-8'))
INK = '#142746'
MUTED = '#506584'
BLUE = '#0865d9'
COLORS = {
    'ink': '#26476f', 'blue': '#0873e7', 'muted': '#647e9d', 'white': '#ffffff',
    'red': '#bd3143', 'green': '#147642', 'amber': '#895213',
}
PALETTES = {
    'neutral': ('#526987', '#edf3fa'), 'green': ('#147642', '#e5f6eb'),
    'red': ('#bd3143', '#fdebf0'), 'amber': ('#895213', '#fff2dc'), 'blue': ('#0861c4', '#e5f1ff'),
}
STATUS = {
    '在线': 'green', '超时': 'red', '连接失败': 'red',
    '未检测': 'neutral', '已停用': 'neutral', '正在检测': 'blue',
}

STYLE = """
QWidget {font-family:"Segoe UI","Microsoft YaHei UI";font-size:14px;color:#142746;}
QMainWindow {background:#e9f2ff;}
QWidget#workspace {
    background:qlineargradient(x1:0,y1:.4,x2:1,y2:0,stop:0 #eaf2ff,stop:.63 #dce9fa,stop:1 #bfd8fb);
    border:1px solid #cbdcf5;border-radius:14px;
}
QWidget#workspace[maximized="true"] {border-radius:0;}
QDialog#designDialog {background:#fbfdff;border:1px solid #cbdcf5;}
QFrame#panel,QFrame#details {
    background:#fbfdff;border:1px solid #dce9fb;border-radius:10px;
}
QFrame#detailTile {background:#eff6ff;border:1px solid #dce8fa;border-radius:8px;}
QFrame#dialogHead {
    background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #edf5ff,stop:.58 #e5f0ff,stop:1 #eaf3ff);
    border-bottom:1px solid #dce9f9;
}
QFrame#dialogFoot {background:#f3f8ff;border-top:1px solid #e1ebfa;}
QFrame#divider {background:#e0ebf9;max-height:1px;min-height:1px;border:none;}
QLabel#title {font-size:18px;font-weight:700;}
QLabel#appTitle,QLabel#sectionTitle {font-size:16px;font-weight:700;}
QLabel#muted,QLabel#formLabel {font-size:13px;color:#506584;}
QLabel#formLabel {font-weight:650;color:#142746;}
QLabel#small {font-size:13px;}
QLabel#footerText {font-size:12px;color:#36547d;}
QLabel#detailValue {font-weight:700;background:transparent;}
QLabel#detailHeading {font-size:13px;color:#506584;background:transparent;}
QLabel#tile {
    border:1px solid #cfe2ff;border-radius:9px;
    background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #f3f8ff,stop:1 #d8eaff);
}
QLabel#tile[tone="red"] {background:#fff0f3;border-color:#f3d4da;}
QLabel#tile[tone="amber"] {background:#fff4e2;border-color:#f5dfbb;}
QFrame#callout {background:#edf5ff;border:1px solid #dbe9fc;border-radius:7px;}
QFrame#callout[tone="amber"] {background:#fff5e4;border-color:#f2debb;}
QFrame#callout[tone="red"] {background:#fff0f3;border-color:#f3d1d9;}
QFrame#callout[tone="green"] {background:#edf8f2;border-color:#cde9d9;}
QFrame#empty {background:#f8fbff;border:1px dashed #ccdef6;border-radius:8px;}
QPushButton {
    background:#f4f9ff;border:1px solid #cbdffb;border-radius:8px;
    padding:0 9px;min-height:27px;color:#21538d;font-size:13px;font-weight:650;
}
QPushButton:hover {background:#e7f1ff;border-color:#accdf6;}
QPushButton:pressed {background:#dcecff;}
QPushButton:focus {border-color:#69a8fc;}
QPushButton:disabled {color:#8ca1be;background:#eff5fc;border-color:#dbe8f9;}
QPushButton#primary {
    background:qlineargradient(x1:0,y1:0,x2:.8,y2:1,stop:0 #228fff,stop:.82 #0766dd);
    color:white;border-color:#0e70e3;
}
QPushButton#primary:hover {background:#086bdc;}
QPushButton#primary:disabled {background:#e9f2fd;color:#849eba;border-color:#d7e6f9;}
QPushButton#danger {background:#bb3043;color:white;border-color:#b3293a;}
QPushButton#danger:hover {background:#a92537;}
QPushButton#destructive {background:#fff8f9;color:#bd3143;border-color:#f0d0d7;}
QPushButton#destructive:hover {background:#fdebf0;}
QPushButton#action {padding:0;min-height:0;border-radius:6px;}
QPushButton#action[active="true"] {background:#dcecff;color:#075dc6;border-color:#b7d6ff;}
QPushButton#chrome {padding:0;min-height:0;border-color:transparent;background:transparent;border-radius:6px;}
QPushButton#chrome:hover {background:#e1eeff;border-color:#d5e6fc;}
QPushButton#chrome[close="true"]:hover {background:#fdebf0;border-color:#f3d4da;}
QPushButton#link {background:transparent;border:0;padding:0;min-height:0;color:#21538d;font-size:12px;}
QPushButton#link:hover {color:#0865d9;}
QLineEdit,QSpinBox,QComboBox,QPlainTextEdit {
    background:#fff;border:1px solid #cfdff4;border-radius:7px;padding:4px 9px;
    selection-background-color:#dbeaff;selection-color:#142746;
}
QLineEdit,QSpinBox,QComboBox {min-height:20px;}
QLineEdit:focus,QSpinBox:focus,QComboBox:focus,QPlainTextEdit:focus {border-color:#69a8fc;}
QComboBox:hover {background:#f6faff;border-color:#accdf6;}
QComboBox[popupOpen="true"] {background:#eef6ff;border-color:#69a8fc;}
QLineEdit[invalid="true"],QSpinBox[invalid="true"] {background:#fff9fa;border-color:#e07c89;}
QLineEdit:disabled,QSpinBox:disabled,QComboBox:disabled {background:#f2f7ff;color:#7084a1;}
QLineEdit#search,QComboBox#filter {background:#f2f7ff;font-size:13px;min-height:21px;}
QComboBox {padding-right:25px;}
QComboBox::drop-down {subcontrol-origin:padding;subcontrol-position:top right;width:24px;border:0;}
QComboBox::down-arrow {image:url(ASSET/icons/down.svg);width:14px;height:14px;}
QListView#comboOptions {background:transparent;border:0;outline:0;}
QListView#comboOptions::item {border:0;}
QSpinBox {padding-right:28px;}
QSpinBox::up-button,QSpinBox::down-button {subcontrol-origin:border;width:23px;height:15px;margin-right:3px;border:0;}
QSpinBox::up-button {subcontrol-position:top right;margin-top:1px;}
QSpinBox::down-button {subcontrol-position:bottom right;margin-bottom:1px;}
QSpinBox::up-button:hover,QSpinBox::down-button:hover {background:#dcecff;border-radius:4px;}
QSpinBox::up-arrow {image:url(ASSET/icons/up.svg);width:13px;height:13px;}
QSpinBox::down-arrow {image:url(ASSET/icons/down.svg);width:13px;height:13px;}
QMenu {background:#fbfdff;border:1px solid #cedef4;border-radius:9px;padding:5px;}
QMenu::item {padding:6px 24px 6px 23px;margin:1px 0;border-radius:6px;font-size:13px;}
QMenu::item:selected {background:#e5f1ff;color:#075fc2;}
QMenu::item:disabled {color:#60738e;}
QMenu::separator {height:1px;background:#e2ebf7;margin:3px 5px;}
QToolTip {background:#f3f8ff;color:#294c77;border:1px solid #b8d3f6;padding:1px 4px;font-size:12px;}
QTableWidget {
    background:#fbfdff;border:1px solid #dce7f6;border-radius:9px;outline:0;
    gridline-color:#e6edf8;alternate-background-color:#f5f9fe;selection-background-color:#dcecff;selection-color:#142746;
}
QTableWidget::item {border:0;border-bottom:1px solid #e7eef8;padding:3px 6px;font-size:13px;}
QTableWidget::item:hover:!selected {background:#edf5ff;}
QTableWidget::item:selected {background:#dcecff;color:#142746;}
QHeaderView {background:#eaf3ff;}
QHeaderView::section {
    background:#eaf3ff;color:#29476e;border:0;border-bottom:1px solid #e6edf8;
    padding:5px 6px;font-size:13px;font-weight:700;
}
QTableWidget QComboBox {min-height:19px;padding-top:0;padding-bottom:0;padding-left:7px;font-size:13px;margin:2px 4px;}
QCheckBox,QRadioButton {spacing:6px;font-size:13px;}
QCheckBox::indicator,QTableWidget::indicator {
    width:14px;height:14px;border:1px solid #b6cbe8;border-radius:4px;background:#fcfeff;
}
QCheckBox::indicator:checked,QTableWidget::indicator:checked {
    image:url(ASSET/icons/check.svg);background:#1174ea;border-color:#1174ea;
}
QRadioButton::indicator {width:14px;height:14px;border:1px solid #b6cbe8;border-radius:8px;background:white;}
QRadioButton::indicator:checked {border:5px solid #1174ea;width:6px;height:6px;}
QCheckBox#switch::indicator {width:34px;height:19px;border:0;background:transparent;image:url(ASSET/icons/switch-off.svg);}
QCheckBox#switch::indicator:checked {image:url(ASSET/icons/switch-on.svg);}
QScrollBar:vertical {background:#f1f6fd;width:8px;margin:0;border-radius:4px;}
QScrollBar:horizontal {background:#f1f6fd;height:8px;margin:0;border-radius:4px;}
QScrollBar::handle {background:#9bbef0;border-radius:4px;min-width:31px;min-height:30px;}
QScrollBar::handle:hover {background:#77a9e9;}
QScrollBar::add-line,QScrollBar::sub-line {width:0;height:0;}
QScrollBar::add-page,QScrollBar::sub-page {background:transparent;}
QTabWidget::pane {border:0;}
QTabBar {background:#edf4fe;border:1px solid #dce9f9;border-radius:8px;}
QTabBar#fullTabBar {background:transparent;border:1px solid transparent;}
QTabBar::tab {
    padding:5px 10px;margin:3px 3px;color:#496181;font-size:13px;font-weight:650;
    border:1px solid transparent;border-radius:6px;
}
QTabBar::tab:selected {background:#fff;border-color:#cfe2fd;color:#075dbd;}
QProgressBar {
    border:0;border-radius:6px;background:#eaf3ff;text-align:center;color:#1559a7;
    font-size:13px;font-weight:700;
}
QProgressBar::chunk {background:#d6e7fc;border-radius:6px;}
""".replace('ASSET', _ASSETS.as_posix())


@lru_cache(maxsize=192)
def icon(name: str, tone: str = 'ink') -> QIcon:
    """返回必填图标名和可选色调对应的 Qt 图标，色调默认 ink。

    名称来自资源 paths.json。尺寸由控件指定；未知标识抛 KeyError。
    在 Qt GUI 线程调用，首次调用创建各 DPI 所需的像素图。
    """
    color = COLORS[tone]
    if name == 'app':
        return QIcon(str(_ASSETS / 'app-icon.ico'))
    path = _PATHS[name]
    fill = color if name == 'pinon' else 'none'
    width = {'more': 3.6, 'pause': 2.5}.get(name, 1.85)
    extra = ''
    if name in ('radioOn', 'toggle', 'toggleOn'):
        cx = {'radioOn': 12, 'toggle': 8, 'toggleOn': 16}[name]
        radius = 3 if name == 'radioOn' else 2
        extra = f'<circle cx="{cx}" cy="12" r="{radius}" fill="{color}"/>'
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">
      <path d="{path}" fill="{fill}" stroke="{color}" stroke-width="{width}"
       stroke-linecap="round" stroke-linejoin="round"/>{extra}</svg>"""
    renderer = QSvgRenderer(QByteArray(svg.encode()))
    result = QIcon()
    for size in (16, 18, 20, 24, 32):
        for dpr in (1, 2, 3):
            image = QImage(size * dpr, size * dpr, QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(Qt.GlobalColor.transparent)
            painter = QPainter(image)
            renderer.render(painter)
            painter.end()
            pixmap = QPixmap.fromImage(image)
            pixmap.setDevicePixelRatio(dpr)
            result.addPixmap(pixmap)
    return result


def configure_application(app: QApplication) -> None:
    """给必填 QApplication 应用字体、Fusion 样式、图标和悬停提示，无返回值。"""
    font = QFont()
    font.setFamilies(['Segoe UI', 'Microsoft YaHei UI'])
    font.setPixelSize(14)
    app.setFont(font)
    app.setStyle('Fusion')
    app.setStyleSheet(STYLE)
    app.setWindowIcon(icon('app'))
    if not hasattr(app, '_hover_hints'):
        app._hover_hints = _HoverHints(app)
        app.installEventFilter(app._hover_hints)
        app.aboutToQuit.connect(app._hover_hints._hide)


class _HintBubble(QWidget):
    def __init__(self):
        super().__init__(None, Qt.ToolTip | Qt.FramelessWindowHint |
                         Qt.NoDropShadowWindowHint | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 4, 10, 6)
        self.caption = QLabel(self)
        self.caption.setTextFormat(Qt.PlainText)
        self.caption.setWordWrap(True)
        self.caption.setMaximumWidth(300)
        self.caption.setStyleSheet('color:#294c77;background:transparent;font-size:12px;font-weight:600;')
        layout.addWidget(self.caption)

    def paintEvent(self, event):
        """按必填 Qt 绘制事件绘制背景、边框和轻阴影，无返回值。"""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        area = QRectF(self.rect())
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(40, 82, 138, 24))
        painter.drawRoundedRect(area.adjusted(2, 2, -2, 0), 7, 7)
        painter.setPen(QColor('#b8d3f6'))
        painter.setBrush(QColor('#f3f8ff'))
        painter.drawRoundedRect(area.adjusted(0.5, 0.5, -0.5, -2.5), 7, 7)


class _HoverHints(QObject):
    def __init__(self, application):
        super().__init__(application)
        self._bubble = None
        self._owner = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._hide)

    def eventFilter(self, watched, event):
        """拦截非空控件提示。watched 是必填 Qt 对象，event 是必填事件，返回是否消费。"""
        kind = event.type()
        if kind == QEvent.ToolTip and isinstance(watched, QWidget) and watched.toolTip():
            self._show(watched)
            return True
        if self._owner is not None:
            if kind in (QEvent.MouseButtonPress, QEvent.KeyPress, QEvent.Wheel, QEvent.WindowDeactivate):
                self._hide()
            elif watched is self._owner and kind in (QEvent.Leave, QEvent.Hide, QEvent.Move, QEvent.Destroy):
                self._hide()
        return False

    def _show(self, owner):
        QToolTip.hideText()
        if self._bubble is None:
            self._bubble = _HintBubble()
        bubble = self._bubble
        bubble.caption.setText(owner.toolTip())
        bubble.adjustSize()
        screen = owner.screen().availableGeometry()
        anchor = owner.mapToGlobal(QPoint(0, 0))
        # 提示靠近触发按钮。优先放在下方，靠近屏幕边缘则向内移动或翻到上方。
        x = anchor.x() + (owner.width() - bubble.width()) // 2
        x = max(screen.left() + 4, min(x, screen.right() - bubble.width() - 3))
        y = anchor.y() + owner.height() + 4
        if y + bubble.height() > screen.bottom() - 3:
            y = anchor.y() - bubble.height() - 4
        bubble.move(x, max(screen.top() + 4, y))
        self._owner = owner
        bubble.show()
        duration = owner.toolTipDuration()
        self._timer.start(duration if duration > 0 else 3800)

    def _hide(self):
        self._owner = None
        self._timer.stop()
        if self._bubble is not None:
            self._bubble.hide()


def glyph(name: str, size: int = 16, tone: str = 'ink', tile: bool = False) -> QLabel:
    """创建必填图标名的 QLabel，size 默认 16 像素，tone 默认 ink，tile 默认无底板。

    有底板时使用 34 像素方形容器。缺失图标或色调抛 KeyError。
    """
    widget = QLabel()
    widget.setFixedSize(QSize(34, 34) if tile else QSize(size, size))
    widget.setAlignment(Qt.AlignCenter)
    widget.setPixmap(icon(name, tone).pixmap(QSize(size, size), widget.devicePixelRatioF()))
    if tile:
        widget.setObjectName('tile')
        widget.setProperty('tone', tone)
    return widget


def label(text: str = '', style: str = 'muted', wrap: bool = False) -> QLabel:
    """返回纯文本标签。text、style 和 wrap 可选，依次默认空串、muted 和 False。"""
    widget = QLabel(text)
    widget.setTextFormat(Qt.PlainText)
    widget.setObjectName(style)
    widget.setWordWrap(wrap)
    if wrap:
        widget.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        widget.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
    return widget


def button(text, fn, primary=False, *, symbol='', danger=False, destructive=False):
    """返回按钮。必填文字 text 和槽函数 fn；可选样式开关默认 False、图标名默认空串。

    点击触发 fn。危险确认用 danger，普通删除入口用 destructive。
    """
    widget = QPushButton(text)
    widget.clicked.connect(fn)
    if primary:
        widget.setObjectName('primary')
    elif danger:
        widget.setObjectName('danger')
    elif destructive:
        widget.setObjectName('destructive')
    if symbol:
        widget.setIcon(icon(symbol, 'white' if primary or danger else 'red' if destructive else 'ink'))
        widget.setIconSize(QSize(16, 16))
    return widget


def callout(text: str, tone: str = 'blue', symbol: str = 'info') -> QFrame:
    """返回提示块。text 必填，tone 默认蓝色，symbol 默认 info，均为字符串。"""
    widget = QFrame()
    widget.setObjectName('callout')
    widget.setProperty('tone', tone)
    layout = QHBoxLayout(widget)
    layout.setContentsMargins(9, 6, 9, 6)
    layout.setSpacing(7)
    layout.addWidget(glyph(symbol, 16, tone), 0, Qt.AlignTop)
    layout.addWidget(label(text, 'small', wrap=True), 1)
    return widget


def configure_table(table, height: int = 32) -> None:
    """给必填 Qt 表格设置公共外观。行高 height 默认为 32 逻辑像素。"""
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(height)
    table.verticalHeader().setMinimumSectionSize(height)
    table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    table.horizontalHeader().setFixedHeight(30)
    table.setAlternatingRowColors(True)
    table.setMouseTracking(True)
    table.setShowGrid(False)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)


def _chrome(name, title, callback, width=30):
    widget = button('', callback, symbol=name)
    widget.setObjectName('chrome')
    widget.setFixedSize(width, 29)
    widget.setAccessibleName(title)
    widget.setToolTip(title)
    if name == 'close':
        widget.setProperty('close', True)
    return widget


class TitleBar(QFrame):
    """构建设计稿标题条。window 必填；title 和 symbol 为必填字符串。

    dialog 为可选布尔值，默认 False。tone 默认为 blue，主窗口显示窗口控制，
    弹窗仅显示关闭。支持系统拖动和主窗口双击最大化。
    """

    def __init__(self, window, title, symbol, *, dialog=False, tone='blue'):
        super().__init__(window)
        self._window = window
        self._dialog = dialog
        self.setObjectName('dialogHead' if dialog else 'mainHead')
        layout = QHBoxLayout(self)
        layout.setContentsMargins(13, 7, 13, 7) if dialog else layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10 if dialog else 8)
        self._tone = tone
        self._badge = glyph(symbol, 24, tone, tile=dialog)
        layout.addWidget(self._badge)
        caption = label(title, 'title' if dialog else 'appTitle')
        layout.addWidget(caption, 1)
        window.windowTitleChanged.connect(caption.setText)
        if not dialog:
            layout.addWidget(_chrome('minus', '最小化', window.showMinimized, 28))
            self.maximize = _chrome('max', '最大化', self._toggle_maximize, 28)
            layout.addWidget(self.maximize)
        layout.addWidget(_chrome('close', '关闭', window.close, 28))
        self.setFixedHeight(51 if dialog else 27)

    def set_symbol(self, name: str) -> None:
        """更换必填图标名对应的标题图标；未知名称抛 KeyError，无返回值。"""
        self._badge.setPixmap(icon(name, self._tone).pixmap(QSize(24, 24), self.devicePixelRatioF()))

    def sync_maximize(self) -> None:
        """同步主标题栏的最大化按钮，无参数、无返回值。弹窗不显示此按钮。"""
        if not self._dialog:
            maximized = self._window.isMaximized()
            self.maximize.setIcon(icon('restore' if maximized else 'max'))
            self.maximize.setToolTip('还原' if maximized else '最大化')
            self.maximize.setAccessibleName(self.maximize.toolTip())

    def _toggle_maximize(self):
        if self._window.isMaximized():
            self._window.showNormal()
        else:
            self._window.showMaximized()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self._window.windowHandle():
            if self._window.windowHandle().startSystemMove():
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton and not self._dialog:
            self._toggle_maximize()
            return
        super().mouseDoubleClickEvent(event)


class DesignDialog(QDialog):
    """具有统一标题、正文和按钮区的对话框。

    parent 为 Qt 父窗口或 None，title 为标题，symbol 为图标名，均必填。
    tone 可选，默认 blue。现有对话框向 content 和 actions 两个布局添加控件。
    """

    def __init__(self, parent, title: str, symbol: str, *, tone: str = 'blue'):
        super().__init__(parent, Qt.Dialog | Qt.FramelessWindowHint)
        self.setObjectName('designDialog')
        self.setWindowTitle(title)
        self.setWindowIcon(icon('app'))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(1, 1, 1, 1)
        outer.setSpacing(0)
        self.titlebar = TitleBar(self, title, symbol, dialog=True, tone=tone)
        outer.addWidget(self.titlebar)
        main = QWidget(self)
        self.content = QVBoxLayout(main)
        self.content.setContentsMargins(13, 11, 13, 11)
        self.content.setSpacing(8)
        outer.addWidget(main, 1)
        foot = QFrame(self)
        foot.setObjectName('dialogFoot')
        self.actions = QHBoxLayout(foot)
        self.actions.setContentsMargins(13, 7, 13, 7)
        self.actions.setSpacing(8)
        outer.addWidget(foot)
        self.setMinimumWidth(290)

    def footer(self, confirm: str, action, symbol: str = 'check', danger: bool = False) -> None:
        """添加取消和确认按钮。confirm 与 action 必填，symbol 默认 check，danger 默认 False。"""
        self.actions.addStretch()
        cancel = button('取消', self.reject)
        self.actions.addWidget(cancel)
        submit = button(confirm, action, not danger, symbol=symbol, danger=danger)
        self.actions.addWidget(submit)
        # 危险操作只在用户明确选择红色按钮后执行，避免默认 Enter 删除。
        if danger:
            submit.setAutoDefault(False)
            cancel.setDefault(True)
            cancel.setFocus()
        else:
            submit.setDefault(True)


    def resizeEvent(self, event):
        """根据必填 Qt 尺寸事件裁出与设计稿一致的圆角边框，无返回值。"""
        super().resizeEvent(event)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), 13, 13)
        self.setMask(QRegion(path.toFillPolygon().toPolygon()))


class _ComboOptionDelegate(QStyledItemDelegate):
    def __init__(self, combo, parent):
        super().__init__(parent)
        self._combo = combo

    def sizeHint(self, option, index):
        """返回必填 Qt 选项和索引对应的列表行尺寸，单位为逻辑像素。"""
        return QSize(super().sizeHint(option, index).width() + 22, 30)

    def paint(self, painter, option, index):
        """绘制必填 Qt 画笔、选项和索引所指定的一行，无返回值。"""
        self.initStyleOption(option, index)
        rect = option.rect.adjusted(0, 1, 0, -1)
        current = index.row() == self._combo.currentIndex()
        highlighted = bool(option.state & (QStyle.State_Selected | QStyle.State_MouseOver))
        enabled = bool(option.state & QStyle.State_Enabled)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        if current or highlighted:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor('#d9eafe' if current and highlighted else '#eaf3ff'))
            painter.drawRoundedRect(QRectF(rect), 6, 6)
        x = rect.left() + 8
        if not option.icon.isNull():
            mode = QIcon.Normal if enabled else QIcon.Disabled
            option.icon.paint(painter, QRect(x, rect.center().y() - 8, 16, 16), mode=mode)
            x += 23
        if current:
            icon('check', 'blue').paint(painter, QRect(rect.right() - 22, rect.center().y() - 7, 14, 14))
        font = option.font
        font.setPixelSize(13)
        if current:
            font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor('#085daf' if current else INK if enabled else MUTED))
        text_rect = QRect(x, rect.y(), max(0, rect.right() - x - 27), rect.height())
        text = painter.fontMetrics().elidedText(option.text, Qt.ElideRight, text_rect.width())
        painter.drawText(text_rect, Qt.AlignVCenter, text)
        painter.restore()


class _ComboPopup(QFrame):
    def __init__(self, owner):
        super().__init__(owner, Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)

    def paintEvent(self, event):
        """回应必填绘制事件，绘制独立于系统菜单边框的圆角面板。无返回值。"""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect())
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor('#172c492d'))
        painter.drawRoundedRect(rect.adjusted(1, 3, -1, 0), 10, 10)
        painter.setBrush(QColor('#fbfdff'))
        painter.setPen(QColor('#b0caed'))
        painter.drawRoundedRect(rect.adjusted(1.5, 0.5, -1.5, -2.5), 9, 9)


class ThemeComboBox(QComboBox):
    """为非编辑下拉框提供主题选项面板。parent 是可选 Qt 父控件，默认 None。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._popup = None
        self._options = None

    def showPopup(self):
        """下拉菜单显示在控件附近并限制于可用屏幕范围。无参数、无返回值。"""
        if self.isEditable():
            super().showPopup()
            return
        if not self.count() or self._popup and self._popup.isVisible():
            return
        if self._popup is None:
            self._create_popup()
        self._options.setModel(self.model())
        self._options.setModelColumn(self.modelColumn())
        self._options.setRootIndex(self.rootModelIndex())
        selected = self.model().index(self.currentIndex(), self.modelColumn(), self.rootModelIndex())
        self._options.setCurrentIndex(selected)
        screen = self.screen().availableGeometry()
        anchor = self.mapToGlobal(QPoint(0, 0))
        below = screen.bottom() - anchor.y() - self.height() - 3
        above = anchor.y() - screen.top() - 4
        height = min(self.count(), self.maxVisibleItems(), 8) * 30 + 12
        open_below = below >= height or below >= above
        height = max(36, min(height, max(below, above)))
        text_width = max(self.fontMetrics().horizontalAdvance(self.itemText(row)) for row in range(self.count()))
        width = min(screen.width() - 8, max(self.width(), text_width + 76, 136))
        x = max(screen.left() + 3, min(anchor.x(), screen.right() - width - 3))
        y = anchor.y() + self.height() + 4 if open_below else anchor.y() - height - 4
        y = max(screen.top() + 3, min(y, screen.bottom() - height - 3))
        self._popup.setGeometry(x, y, width, height)
        self._open_style(True)
        self._popup.show()
        self._options.scrollTo(selected, QAbstractItemView.EnsureVisible)
        self._options.setFocus(Qt.PopupFocusReason)

    def hidePopup(self):
        """关闭下拉面板并清除展开样式，无参数、无返回值。"""
        if self._popup:
            self._popup.hide()
        else:
            super().hidePopup()

    def eventFilter(self, watched, event):
        """处理必填 watched 控件及 Qt 事件，返回事件是否已消费。"""
        if watched is self._popup and event.type() == QEvent.Hide:
            self._open_style(False)
        if watched is self._options and event.type() == QEvent.KeyPress:
            if event.key() == Qt.Key_Escape:
                self.hidePopup()
                self.setFocus(Qt.PopupFocusReason)
                return True
            if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
                self._select(self._options.currentIndex())
                return True
        return super().eventFilter(watched, event)

    def _create_popup(self):
        # 延迟创建弹层，规则表有大量可编辑行时不为每个下拉控件预先创建窗口。
        self._popup = _ComboPopup(self)
        self._popup.installEventFilter(self)
        layout = QVBoxLayout(self._popup)
        layout.setContentsMargins(6, 6, 6, 6)
        self._options = QListView(self._popup)
        self._options.setObjectName('comboOptions')
        self._options.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._options.setSelectionMode(QAbstractItemView.SingleSelection)
        self._options.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._options.setUniformItemSizes(True)
        self._options.setMouseTracking(True)
        self._options.setItemDelegate(_ComboOptionDelegate(self, self._options))
        self._options.clicked.connect(self._select)
        self._options.installEventFilter(self)
        layout.addWidget(self._options)

    def _open_style(self, opened):
        self.setProperty('popupOpen', opened)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def _select(self, index):
        if not index.isValid() or not index.flags() & Qt.ItemIsEnabled:
            return
        row = index.row()
        self.hidePopup()
        self.setFocus(Qt.PopupFocusReason)
        self.setCurrentIndex(row)
        self.activated.emit(row)
        self.textActivated.emit(self.currentText())


class TabWidget(QTabWidget):
    """具有通栏浅蓝底板的设置页标签控件，无构造参数。"""

    def __init__(self):
        super().__init__()
        self.tabBar().setObjectName('fullTabBar')

    def paintEvent(self, event):
        """绘制必填 Qt 事件对应的标签底板，不改变选项或焦点，无返回值。"""
        super().paintEvent(event)
        rect = QRectF(self.tabBar().geometry())
        rect.setWidth(self.width() - rect.x() - 1)
        rect.adjust(0.5, 0.5, -0.5, -0.5)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QColor('#dce9f9'))
        painter.setBrush(QColor('#edf4fe'))
        painter.drawRoundedRect(rect, 8, 8)


class ProgressStrip(QProgressBar):
    """可读标题和分离计数的检测进度条，无构造参数。"""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(23)

    def paintEvent(self, event):
        """按必填 Qt 绘制事件显示当前进度、标题和计数，无返回值。"""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect())
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor('#eaf3ff'))
        painter.drawRoundedRect(rect, 6, 6)
        total = max(1, self.maximum())
        width = rect.width() * max(0, self.value()) / total
        if width:
            painter.setBrush(QColor('#dbeaff'))
            painter.drawRoundedRect(QRectF(0, 0, width, rect.height()), 6, 6)
        complete = self.value() == self.maximum()
        icon('okay' if complete else 'pulse', 'blue').paint(painter, QRect(8, 3, 16, 16))
        font = self.font()
        font.setWeight(QFont.Weight.Bold)
        font.setPixelSize(13)
        painter.setFont(font)
        painter.setPen(QColor('#1559a7'))
        painter.drawText(rect.adjusted(32, 0, -9, 0), Qt.AlignVCenter, self.format())
        painter.drawText(rect.adjusted(0, 0, -9, 0), Qt.AlignVCenter | Qt.AlignRight,
                         f'{max(0, self.value())} / {self.maximum()}')


def show_notice(parent, title: str, text: str, tone: str = 'amber', symbol: str = '') -> None:
    """以统一设计显示消息。parent、title、text 必填，tone 默认 amber，symbol 可覆盖默认图标。

    模态阻塞到关闭，不修改业务数据，无返回值。
    """
    defaults = {'amber': 'alert', 'red': 'error', 'blue': 'info', 'green': 'okay'}
    dialog = DesignDialog(parent, title, symbol or defaults[tone], tone=tone)
    dialog.resize(420, 150)
    body = label(text, 'small', wrap=True)
    body.setTextInteractionFlags(Qt.TextSelectableByMouse)
    body.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.MinimumExpanding)
    dialog.content.addWidget(body)
    dialog.actions.addStretch()
    confirm = button('知道了', dialog.accept, True)
    confirm.setDefault(True)
    dialog.actions.addWidget(confirm)
    dialog.exec()
