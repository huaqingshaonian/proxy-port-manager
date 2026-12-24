r"""使用说明
Windows 项目根目录运行 .venv\Scripts\python.exe app.py，无命令行参数。
需按 requirements.txt 安装依赖，保留 assets、mihomo.exe 与同目录模块。
界面使用 Windows 自带 Segoe UI 和 Microsoft YaHei UI，旗帜随 assets 提供。
启动管理窗口、已启用的代理服务和 API。LOCALAPPDATA 可选，默认用户 AppData/Local，
其下 ProxyManager 保存并覆盖节点、设置及运行配置，日志轮转。首次运行可从 data 导入。
无地名的在线节点会通过各自代理端口请求 ipwho.is；定位状态仅缓存在本次运行内。
"""
import copy, json, sys, time, ipaddress, math, re
from collections import deque
from functools import lru_cache
import secrets
from urllib.parse import urlsplit
from datetime import datetime
from api_server import ApiBridge, ApiServer
from desktop_proxy import RandomProxy, desktop_rules, desktop_port_for
from windows_network import SystemProxy, tun_preflight
from desktop_proxy import RandomProxy, desktop_rules
from windows_network import SystemProxy, tun_preflight
from managed_subscriptions import fetch_source, new_sources, preview_source
from concurrent.futures import ThreadPoolExecutor, as_completed
from PySide6.QtCore import Qt, QEvent, QThread, Signal, QTimer, QLockFile, QSize, QRect, QRectF
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import *
from backend import *
from node_regions import LOOKUP_HOST, RegionCatalog, lookup_exit_region
from ui_theme import (
    BLUE, INK, MUTED, PALETTES, STATUS, STYLE, DesignDialog, ProgressStrip, TabWidget, ThemeComboBox, TitleBar, button,
    callout, configure_application, configure_table, glyph, icon, label, show_notice,
)


REGIONS = RegionCatalog(RESOURCE / 'assets')
IDENTITY_ROLE = Qt.UserRole + 1
STATUS_ROLE = Qt.UserRole + 2
GEO_SUCCESS_TTL = 12 * 60 * 60
GEO_FAILURE_TTL = 30 * 60
GEO_CONCURRENCY = 4


def _operation_icon(kind, active=False):
    name = {'probe': 'pulse', 'pin': 'pinon' if active else 'pin'}.get(kind, kind)
    return icon(name, 'blue' if active else 'ink')


@lru_cache(maxsize=249)
def _flag_icon(code):
    path = REGIONS.flag_path(code)
    return QIcon(str(path)) if path else QIcon()


def _named_identity(name, code):
    # 订阅方可能已经加上两位地区代码。保留原名，只补旗帜，避免出现 JP JP。
    existing = re.search(r'(?<![A-Za-z])' + re.escape(code) + r'(?![A-Za-z])', name, re.IGNORECASE)
    return code, '' if existing else code, '', ''


def _strong_font(font):
    font = QFont(font)
    font.setWeight(QFont.Weight.Bold)
    return font


def _pill(painter, rect, caption, font, tone, symbol=None):
    fg, bg = PALETTES[tone]
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(bg))
    painter.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
    painter.setPen(QColor(fg))
    painter.setFont(font)
    if symbol:
        icon(symbol, tone if tone != 'neutral' else 'muted').paint(
            painter, QRect(round(rect.x()) + 7, round(rect.center().y()) - 7, 14, 14),
        )
    else:
        painter.setBrush(QColor(fg))
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(QRectF(rect.x() + 7, rect.center().y() - 3.5, 7, 7))
        painter.setPen(QColor(fg))
    painter.drawText(rect.adjusted(24 if symbol else 19, 0, 0, 0), Qt.AlignVCenter, caption)


class RowDelegate(QStyledItemDelegate):
    """用 Qt 绘制节点名称前缀与状态胶囊；parent 是必填的节点表格。"""

    def paint(self, painter, option, index):
        """绘制必填 painter、option、index 对应的单元格，无返回值。"""
        identity = index.data(IDENTITY_ROLE)
        status = index.data(STATUS_ROLE)
        opt = QStyleOptionViewItem(option)
        opt.state &= ~QStyle.State_HasFocus
        if not (identity or status):
            super().paint(painter, opt, index)
            return
        # 仍由 Qt 绘制选中和基础背景。原节点名称保留为模型文本，显示前缀不进入排序或存储。
        self.initStyleOption(opt, index)
        opt.text = ''
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        painter.save()
        painter.setClipRect(opt.rect)
        painter.setRenderHint(QPainter.Antialiasing)
        x = opt.rect.x() + 9
        mid = opt.rect.center().y()
        if status:
            font = _strong_font(opt.font)
            font.setPixelSize(12)
            painter.setFont(font)
            width = painter.fontMetrics().horizontalAdvance(status) + 27
            tone = STATUS.get(status, {'已同步':'green', '刷新失败':'red', '新增':'green',
                                       '更新':'blue', '移除':'amber'}.get(status, 'neutral'))
            _pill(painter, QRectF(x, mid - 10, width, 20), status, font, tone)
        else:
            self._draw_name(painter, opt, index.data(), identity, x, mid)
        painter.restore()

    def _draw_name(self, painter, opt, name, identity, x, mid):
        code, prefix, symbol, suffix = identity
        if code:
            rect = QRect(x, mid - 8, 22, 16)
            corners = QPainterPath()
            corners.addRoundedRect(QRectF(rect), 3, 3)
            painter.save()
            painter.setClipPath(corners, Qt.IntersectClip)
            _flag_icon(code).paint(painter, rect)
            painter.restore()
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor('#dce5ef'), 0.8))
            painter.drawPath(corners)
        else:
            icon(symbol, 'blue' if symbol == 'spinner' else 'muted').paint(
                painter, QRect(x + 3, mid - 8, 16, 16),
            )
        x += 29
        if prefix:
            font = _strong_font(opt.font)
            font.setPixelSize(12)
            painter.setFont(font)
            width = painter.fontMetrics().horizontalAdvance(prefix)
            if ' ' in prefix:
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor('#e9f2fe'))
                painter.drawRoundedRect(QRectF(x - 3, mid - 10, width + 10, 20), 5, 5)
                x += 2
            painter.setPen(QColor('#35567e'))
            painter.drawText(QRectF(x, opt.rect.y(), width + 1, opt.rect.height()), Qt.AlignVCenter, prefix)
            x += width + 9
            if ' ' in prefix:
                painter.setPen(QColor('#bed1eb'))
                painter.drawLine(x, mid - 7, x, mid + 7)
                x += 9
        painter.setFont(_strong_font(opt.font))
        painter.setPen(QColor(INK))
        room = max(0, opt.rect.right() - x - 8)
        suffix_width = 0
        if suffix:
            font = QFont(opt.font)
            font.setPixelSize(13)
            painter.setFont(font)
            suffix_width = painter.fontMetrics().horizontalAdvance(suffix) + 8
            painter.setFont(_strong_font(opt.font))
        if room - suffix_width < 65:
            suffix_width = 0
        shown = painter.fontMetrics().elidedText(name, Qt.ElideRight, max(0, room - suffix_width))
        painter.drawText(QRectF(x, opt.rect.y(), room, opt.rect.height()), Qt.AlignVCenter, shown)
        if suffix_width:
            x += painter.fontMetrics().horizontalAdvance(shown) + 8
            painter.setPen(QColor(MUTED))
            painter.setFont(font)
            painter.drawText(QRectF(x, opt.rect.y(), suffix_width, opt.rect.height()), Qt.AlignVCenter, suffix)


class CountPill(QLabel):
    """绘制统计胶囊。symbol 为必填图标名，tone 为可选色调，默认 neutral。"""

    def __init__(self, symbol, tone='neutral'):
        super().__init__()
        self._symbol = symbol
        self._tone = tone
        self.setFixedHeight(23)

    def caption(self, text):
        """设置必填文本并重算统计胶囊宽度，无返回值。"""
        font = _strong_font(self.font())
        font.setPixelSize(12)
        self.setText(text)
        self.setFixedWidth(QFontMetrics(font).horizontalAdvance(text) + 33)

    def paintEvent(self, event):
        """以必填 Qt 绘图事件绘制统计胶囊，无返回值。"""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        font = _strong_font(self.font())
        font.setPixelSize(12)
        _pill(painter, QRectF(self.rect()), self.text(), font, self._tone, self._symbol)


class ProbeWorker(QThread):
    started_node=Signal(str); result=Signal(object); done=Signal(object); failed=Signal(str)
    def __init__(self,nodes,concurrency=8):
        """nodes 为必填检测节点列表，concurrency 为线程数，默认 8，限制在 1～64。"""
        super().__init__()
        self.nodes = nodes
        self.concurrency = max(1, min(64, int(concurrency)))
        self._cancelled = threading.Event()

    def cancel_pending(self):
        """跳过尚未启动的探测，无参数、无返回值，正在执行的请求按各自超时收尾。"""
        self._cancelled.set()

    def run(self):
        """在线程中执行探测，通过信号交付结果，无参数、无返回值。"""
        try:
            def one(n):
                if self._cancelled.is_set():
                    return None
                self.started_node.emit(n['key']); return probe(n)
            with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
                futures=[pool.submit(one,n) for n in self.nodes]
                for future in as_completed(futures):
                    result = future.result()
                    if result is not None:
                        self.result.emit(result)
            self.done.emit(None)
        except Exception as e: self.failed.emit(str(e))


def panel():
    """返回采用设计稿浅色边框的 Qt 容器，无参数。"""
    frame = QFrame()
    frame.setObjectName('panel')
    return frame

class Worker(QThread):
    done=Signal(object); failed=Signal(str)
    def __init__(self,fn): super().__init__(); self.fn=fn
    def run(self):
        try: self.done.emit(self.fn())
        except Exception as e: self.failed.emit(str(e))

class DirectDialog(DesignDialog):
    """编辑直连白名单。

    entries 是必填白名单字典列表，parent 为可选 Qt 父窗口。
    staged 为可选布尔值，默认 False，设为 True 时提示随上级设置一起应用。
    确认时将校验后的列表放入 entries 属性，不直接写文件或重启核心。
    """

    def __init__(self, entries, parent=None, *, staged=False):
        super().__init__(parent, '直连地址', 'direct')
        self.resize(550, 338)
        self.content.addWidget(label(
            '清单中的地址从本机直连。可填内网 IP、网段或精确域名；域名解析到公网时拒绝连接。',
            wrap=True,
        ))
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(['启用', 'IP / 精确域名 / 网段', '备注'])
        configure_table(self.table, 30)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setColumnWidth(0, 75)
        self.table.setColumnWidth(2, 132)
        self.content.addWidget(self.table, 1)
        for entry in entries:
            self.add_row(entry)
        actions = QHBoxLayout()
        actions.addWidget(button('添加地址', lambda: self.add_row(), symbol='plus'))
        actions.addWidget(button('删除选中', self.remove_rows, symbol='trash', destructive=True))
        actions.addStretch()
        self.content.addLayout(actions)
        warning = ('清单随代理设置一起应用。应用后将重启代理核心，现有连接会中断。' if staged else
                   '所有端口共用此清单。保存将重启代理核心，现有连接会中断。')
        self.content.addWidget(callout(warning, 'amber', 'alert'))
        self.footer('保存地址' if staged else '保存并应用', self.validate, 'save')

    def add_row(self, entry=None):
        """插入可选白名单字典 entry，默认空地址且启用。仅修改表格，无返回值。"""
        entry = entry or {}
        row = self.table.rowCount()
        self.table.insertRow(row)
        enabled = QTableWidgetItem()
        enabled.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemIsSelectable)
        enabled.setCheckState(Qt.Checked if entry.get('enabled', True) else Qt.Unchecked)
        self.table.setItem(row, 0, enabled)
        for column, key in ((1, 'address'), (2, 'note')):
            self.table.setItem(row, column, QTableWidgetItem(entry.get(key, '')))

    def remove_rows(self):
        """删除当前表格选中行，无参数和返回值。"""
        for row in sorted({item.row() for item in self.table.selectedIndexes()}, reverse=True):
            self.table.removeRow(row)

    def validate(self):
        """校验当前地址列表，成功时确认对话框，失败时显示消息。无参数和返回值。"""
        rows = [{
            'enabled': self.table.item(row, 0).checkState() == Qt.Checked,
            'address': self.table.item(row, 1).text(), 'note': self.table.item(row, 2).text(),
        } for row in range(self.table.rowCount())]
        try:
            self.entries = validate_direct_entries(rows)
        except ValueError as exc:
            show_notice(self, '地址格式有误', str(exc))
            return
        self.accept()


class AddDialog(DesignDialog):
    """导入节点分享链接。parent 为必填主窗口，包含现有节点和端口信息。

    成功时提供 result_data 给调用方。弹窗解析输入，不直接修改主窗口节点。
    """

    def __init__(self, parent):
        super().__init__(parent, '添加节点', 'plus')
        self.resize(510, 375)
        self.result_data = None
        self.tabs = QTabBar()
        self.tabs.addTab('VLESS / 分享链接')
        self.content.addWidget(self.tabs)
        self.content.addWidget(label('节点链接', 'formLabel'))
        self.text = QPlainTextEdit()
        self.text.setPlaceholderText('粘贴分享链接，每行一个节点。')
        self.content.addWidget(self.text, 1)
        self.port = QSpinBox()
        self.port.setRange(1024, 65535)
        self.port.setValue(min(65535, max([n['port'] for n in parent.nodes] + [20000]) + 1))
        form = QFormLayout()
        form.addRow(label('起始端口', 'formLabel'), self.port)
        self.content.addLayout(form)
        row = QHBoxLayout()
        self.busy = QCheckBox('跳过占用端口')
        self.busy.setChecked(True)
        self.dup = QCheckBox('跳过重复节点')
        self.dup.setChecked(True)
        self.pin = QCheckBox('添加后置顶')
        for control in (self.busy, self.dup, self.pin):
            row.addWidget(control)
        row.addStretch()
        self.content.addLayout(row)
        self.content.addWidget(label('支持 VLESS、VMess、Trojan、SS。机场订阅请使用「订阅管理」。', wrap=True))
        self.message = label('', 'small', wrap=True)
        self.message.hide()
        self.content.addWidget(self.message)
        self.cancel = button('取消', self.reject)
        self.submit = button('解析并添加', self.submit_data, True, symbol='plus')
        self.submit.setDefault(True)
        self.actions.addStretch()
        self.actions.addWidget(self.cancel)
        self.actions.addWidget(self.submit)

    def submit_data(self):
        """在线程中解析输入，处理时禁用重复提交与关闭。无参数和返回值。"""
        args = (self.text.toPlainText(), False, self.port.value(), copy.deepcopy(self.parent().nodes),
                self.busy.isChecked(), self.dup.isChecked(), self.pin.isChecked())
        self.submit.setEnabled(False)
        self.cancel.setEnabled(False)
        self.message.setText('正在解析，请稍候…')
        self.message.setStyleSheet('color:#0865d9;')
        self.message.show()
        self.worker = Worker(lambda: import_nodes(*args))
        self.worker.done.connect(self.success)
        self.worker.failed.connect(self.error)
        self.worker.start()

    def success(self, result):
        """保存必填导入结果并确认窗口；不写用户数据，无返回值。"""
        self.worker.wait()
        self.result_data = result
        self.accept()

    def error(self, msg):
        """显示必填错误字符串并恢复操作。无返回值。"""
        self.message.setText(msg)
        self.message.setStyleSheet('color:#bd3143;')
        self.submit.setEnabled(True)
        self.cancel.setEnabled(True)

    def reject(self):
        """关闭窗口。导入线程还在运行时忽略请求，无参数和返回值。"""
        if hasattr(self, 'worker') and self.worker.isRunning():
            return
        super().reject()


class SubscriptionDialog(DesignDialog):
    """管理机场和自建节点，并将用户选择作为 action 交还调用方。"""

    def __init__(self, sources, nodes, parent=None):
        """sources 和 nodes 为必填字典列表，parent 为可选 Qt 父窗口。

        操作通过 action 返回给调用者。弹窗本身不下载、不写配置。
        """
        super().__init__(parent, '订阅管理', 'list')
        self.sources = sources
        self.action = None
        self.resize(580, 335)
        tabs = TabWidget()
        self.content.addWidget(tabs)
        airport = QWidget()
        airport_layout = QVBoxLayout(airport)
        airport_layout.setContentsMargins(0, 9, 0, 0)
        tabs.addTab(airport, '机场订阅')
        self.table = QTableWidget(len(sources), 5)
        self.table.setHorizontalHeaderLabels(['机场', '节点', '定时刷新', '上次成功', '刷新状态'])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        configure_table(self.table, 32)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setItemDelegate(RowDelegate(self.table))
        for row, source in enumerate(sources):
            last = source['last_success']
            status = source.get('error')
            values = (source['name'], str(sum(n.get('subscription_id') == source['id'] for n in nodes)),
                      f"{source['interval']} 分钟" if source['interval'] else '关闭',
                      datetime.fromtimestamp(last).strftime('%m-%d %H:%M') if last else '—')
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(value))
            caption = '刷新失败' if status else '已同步' if last else '待刷新'
            item = QTableWidgetItem(caption)
            item.setData(STATUS_ROLE, caption)
            item.setToolTip(status or caption)
            self.table.setItem(row, 4, item)
        airport_layout.addWidget(self.table, 1)
        if sources:
            airport_layout.addWidget(label('每行可添加一个订阅链接。刷新周期设为 0 可关闭定时刷新。', wrap=True))
        else:
            self.table.hide()
            empty = QFrame()
            empty.setObjectName('empty')
            box = QVBoxLayout(empty)
            box.setAlignment(Qt.AlignCenter)
            box.addWidget(glyph('list', 23, 'blue', tile=True), 0, Qt.AlignHCenter)
            box.addWidget(label('还没有订阅', 'sectionTitle'), 0, Qt.AlignHCenter)
            box.addWidget(label('添加订阅链接后即可刷新节点。'), 0, Qt.AlignHCenter)
            box.addWidget(button('添加订阅', self._add, True, symbol='plus'), 0, Qt.AlignHCenter)
            airport_layout.addWidget(empty, 1)

        manual = QWidget()
        manual_layout = QVBoxLayout(manual)
        manual_layout.setContentsMargins(0, 9, 0, 0)
        tabs.addTab(manual, '自建 V2 节点')
        standalone = [n for n in nodes if not n.get('subscription_id') and n.get('source') != '机场订阅']
        self.manual_table = QTableWidget(len(standalone), 3)
        self.manual_table.setHorizontalHeaderLabels(['节点名称', '协议', '本地端口'])
        self.manual_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        configure_table(self.manual_table, 32)
        self.manual_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.manual_table.setItemDelegate(RowDelegate(self.manual_table))
        self.manual_table.setColumnWidth(1, 105)
        self.manual_table.setColumnWidth(2, 105)
        for row, node in enumerate(standalone):
            for column, value in enumerate((node['name'], node['protocol'].upper(), str(node['port']))):
                item = QTableWidgetItem(value)
                if column == 0:
                    if parent is not None:
                        parent._set_identity(item, node)
                    else:
                        code = REGIONS.from_name(node['name'])
                        item.setData(IDENTITY_ROLE, _named_identity(value, code) if code else ('', '', 'globe', ''))
                self.manual_table.setItem(row, column, item)
        manual_layout.addWidget(self.manual_table, 1)
        manual_layout.addWidget(label('在这里管理手动导入的自建节点。'))
        source_buttons = [
            button('添加订阅', self._add, True, symbol='plus'),
            button('刷新所选机场', self._refresh, symbol='refresh'),
            button('设置周期', self._interval, symbol='clock'),
        ]
        for widget in source_buttons:
            self.actions.addWidget(widget)
        manual_button = button('添加节点', self._add_manual, True, symbol='plus')
        self.actions.addWidget(manual_button)
        self.actions.addStretch()
        self.actions.addWidget(button('关闭', self.reject))

        def show_actions(index):
            for widget in source_buttons:
                widget.setVisible(index == 0 and bool(sources))
            manual_button.setVisible(index == 1)

        tabs.currentChanged.connect(show_actions)
        show_actions(0)
        if sources:
            self.table.selectRow(0)

    def _add_manual(self):
        self.action = ('manual', None)
        self.accept()

    def _add(self):
        dialog = DesignDialog(self, '批量添加订阅', 'batch')
        dialog.resize(408, 248)
        dialog.content.addWidget(label('订阅链接', 'formLabel'))
        field = QPlainTextEdit()
        field.setPlaceholderText('https://sub.example.net/a')
        dialog.content.addWidget(field, 1)
        dialog.content.addWidget(label('每行一个链接，支持 HTTP / HTTPS。'))

        def add():
            try:
                additions = new_sources(field.toPlainText(), self.sources)
            except ValueError as exc:
                show_notice(dialog, '订阅地址有误', str(exc))
                return
            if not additions:
                show_notice(dialog, '没有新订阅', '请输入尚未添加的订阅链接。', 'blue')
                return
            self.action = ('add', additions)
            dialog.accept()

        dialog.footer('添加订阅', add, 'plus')
        field.setFocus()
        if dialog.exec() == QDialog.Accepted:
            self.accept()

    def _refresh(self):
        row = self.table.currentRow()
        if row >= 0:
            self.action = ('refresh', self.sources[row]['id'])
            self.accept()

    def _interval(self):
        row = self.table.currentRow()
        if row < 0:
            return
        source = self.sources[row]
        dialog = DesignDialog(self, '定时刷新', 'clock')
        dialog.resize(314, 180)
        dialog.content.addWidget(label(source['name'], 'sectionTitle'))
        interval = QSpinBox()
        interval.setRange(0, 10080)
        interval.setValue(source['interval'])
        interval.setSuffix(' 分钟')
        form = QFormLayout()
        form.addRow(label('刷新间隔', 'formLabel'), interval)
        dialog.content.addLayout(form)
        dialog.content.addWidget(label('范围 0–10080 分钟，设为 0 可关闭。', wrap=True))
        dialog.footer('保存周期', dialog.accept)
        if dialog.exec() == QDialog.Accepted:
            self.action = ('interval', (source['id'], interval.value()))
            self.accept()


class RuleDialog(DesignDialog):
    """编辑桌面和 TUN 的规则，按列表先后匹配。"""

    def __init__(self, entries, parent=None):
        """entries 为必填规则列表，parent 为可选 Qt 窗口；不读写系统或磁盘。"""
        super().__init__(parent, '规则设置', 'rules')
        self.resize(576, 382)
        layout = self.content
        filters = QHBoxLayout()
        self.filter = ThemeComboBox()
        for caption, value, symbol in [('全部', '', 'layers'), ('代理', 'proxy', 'route'),
                                       ('直连', 'direct', 'direct'), ('拒绝', 'reject', 'block')]:
            self.filter.addItem(icon(symbol), caption, value)
        filters.addWidget(glyph('filter'))
        filters.addWidget(label('动作筛选', 'formLabel'))
        filters.addWidget(self.filter)
        filters.addStretch()
        layout.addLayout(filters)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(['匹配类型', '匹配内容', '动作'])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setColumnWidth(0, 120)
        self.table.setColumnWidth(2, 120)
        configure_table(self.table, 32)
        layout.addWidget(self.table, 1)
        row = QHBoxLayout()
        row.addWidget(button('添加规则', lambda: self._add({'action': self.filter.currentData() or 'proxy'}), symbol='plus'))
        row.addWidget(button('批量添加', self._batch, symbol='batch'))
        row.addWidget(button('删除规则', self._remove, symbol='trash', destructive=True))
        row.addStretch()
        for title, symbol, offset in (('上移', 'up', -1), ('下移', 'down', 1)):
            control = button('', lambda _, step=offset: self._move(step), symbol=symbol)
            control.setObjectName('action')
            control.setFixedSize(30, 29)
            control.setToolTip(title)
            control.setAccessibleName(title)
            row.addWidget(control)
        layout.addLayout(row)
        layout.addWidget(label('按从上到下的顺序匹配。未匹配的流量使用当前代理节点。', wrap=True))
        self.footer('保存规则', self._accept, 'save')
        for entry in entries:
            self._add(entry)
        self.filter.currentIndexChanged.connect(self._filter)

    def _add(self, entry):
        row = self.table.rowCount()
        self.table.insertRow(row)
        self._fill(row, entry)
        self._filter()

    def _batch(self):
        dialog = DesignDialog(self, '批量添加规则', 'batch')
        dialog.resize(418, 285)
        layout = dialog.content
        form = QFormLayout()
        kind, action = ThemeComboBox(), ThemeComboBox()
        for caption, value, symbol in [('域名', 'domain', 'globe'), ('网段', 'network', 'network'),
                                       ('应用', 'app', 'open')]:
            kind.addItem(icon(symbol), caption, value)
        for caption, value, symbol in [('代理', 'proxy', 'route'), ('直连', 'direct', 'direct'),
                                       ('拒绝', 'reject', 'block')]:
            action.addItem(icon(symbol), caption, value)
        action.setCurrentIndex(max(0, action.findData(self.filter.currentData())))
        form.addRow(label('匹配类型', 'formLabel'), kind)
        form.addRow(label('动作', 'formLabel'), action)
        layout.addLayout(form)
        content = QPlainTextEdit()
        content.setPlaceholderText('粘贴匹配内容，每行一个，空行跳过')
        layout.addWidget(content, 1)
        layout.addWidget(label('每行一条匹配内容，自动跳过空行。'))

        def accept():
            entries = [dict(kind=kind.currentData(), action=action.currentData(), value=line.strip())
                       for line in content.toPlainText().splitlines() if line.strip()]
            if not entries:
                return
            try:
                desktop_rules(entries, 'placeholder')
            except ValueError as exc:
                show_notice(dialog, '批量规则无效', str(exc))
                return
            for entry in entries:
                new_row = self.table.rowCount()
                self.table.insertRow(new_row)
                self._fill(new_row, entry)
            self._filter()
            dialog.accept()

        dialog.footer('添加规则', accept, 'plus')
        dialog.exec()

    def _fill(self, row, entry):
        for column, key, choices in (
            (0, 'kind', [('域名', 'domain', 'globe'), ('网段', 'network', 'network'), ('应用', 'app', 'open')]),
            (2, 'action', [('代理', 'proxy', 'route'), ('直连', 'direct', 'direct'), ('拒绝', 'reject', 'block')]),
        ):
            selector = ThemeComboBox()
            for caption, value, symbol in choices:
                selector.addItem(icon(symbol), caption, value)
            selector.setCurrentIndex(max(0, selector.findData(entry.get(key))))
            self.table.setCellWidget(row, column, selector)
            if column == 2:
                selector.currentIndexChanged.connect(self._filter)
        self.table.setItem(row, 1, QTableWidgetItem(entry.get('value', '')))

    def _entry(self, row):
        return dict(kind=self.table.cellWidget(row, 0).currentData(),
                    value=self.table.item(row, 1).text(), action=self.table.cellWidget(row, 2).currentData())

    def _filter(self):
        target = self.filter.currentData()
        for row in range(self.table.rowCount()):
            self.table.setRowHidden(row, bool(target and self._entry(row)['action'] != target))

    def _remove(self):
        for row in sorted({idx.row() for idx in self.table.selectedIndexes()}, reverse=True):
            self.table.removeRow(row)

    def _move(self, offset):
        row = self.table.currentRow()
        other = row + offset
        if row < 0 or not 0 <= other < self.table.rowCount() or self.table.isRowHidden(other):
            return
        first, second = self._entry(row), self._entry(other)
        self._fill(row, second)
        self._fill(other, first)
        self.table.selectRow(other)

    def _accept(self):
        entries = [entry for row in range(self.table.rowCount()) if (entry := self._entry(row))['value'].strip()]
        try:
            desktop_rules(entries, 'placeholder')
        except ValueError as exc:
            show_notice(self, '规则无效', str(exc))
            return
        self.entries = entries
        self.accept()


class SettingsDialog(DesignDialog):
    """编辑认证、健康检测和直连规则，通过 values 返回已确认设置。"""

    def __init__(self, settings, parent=None):
        """settings 为必填设置字典，parent 为可选 Qt 父窗口，默认 None。

        构建弹窗，不写文件，保存时在窗口内提示校验错误。
        """
        super().__init__(parent, '代理与检测设置', 'gear')
        self.resize(430, 373)
        self.setMinimumWidth(405)
        self.direct = copy.deepcopy(settings.get('direct_entries', []))
        self._direct_edited = False
        tabs = TabWidget()
        self.content.addWidget(tabs, 1)

        access, access_form = self._form_page()
        self.desktop_port, self.random_port = QSpinBox(), QSpinBox()
        for control, key, default in ((self.desktop_port, 'desktop_port', 7891),
                                      (self.random_port, 'random_port', 7895)):
            control.setRange(1024, 65535)
            control.setValue(settings.get(key, default))
        self._setting(access_form, '系统代理固定端口', self.desktop_port)
        self._setting(access_form, '随机访问端口', self.random_port)
        modes = QHBoxLayout()
        self.rule_mode = QRadioButton('规则模式')
        self.global_mode = QRadioButton('全局模式')
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.rule_mode)
        self.mode_group.addButton(self.global_mode)
        (self.global_mode if settings.get('desktop_mode') == 'global' else self.rule_mode).setChecked(True)
        modes.addWidget(self.rule_mode)
        modes.addWidget(self.global_mode)
        modes.addStretch()
        self._setting(access_form, '代理模式', modes)
        self.rules = copy.deepcopy(settings.get('desktop_rules', []))
        rules = QHBoxLayout()
        rules.addWidget(button('规则设置', self._edit_rules, symbol='rules'))
        rules.addWidget(button('直连地址', self._edit_direct, symbol='direct'))
        rules.addStretch()
        self._setting(access_form, '桌面与 TUN 规则', rules)
        self.tun = QCheckBox()
        self.tun.setObjectName('switch')
        self.tun.setAccessibleName('启用 TUN')
        self.tun.setChecked(settings.get('tun_active', False))
        self._switch_state(self.tun)
        self._setting(access_form, 'TUN 模式', self.tun)
        access_form.addRow(callout('启用 TUN 前请检查权限和网络。随机端口仅供本机 TCP 客户端使用。'))
        tabs.addTab(access, '网络代理')

        network, auth = self._form_page()
        self.username = QLineEdit(settings.get('proxy_username', ''))
        self.username.setPlaceholderText('输入用户名')
        self.password = QLineEdit(settings.get('proxy_password', ''))
        self.password.setPlaceholderText('输入密码')
        self.token = QLineEdit(settings.get('api_token', ''))
        self.token.setPlaceholderText('输入或生成 Token')
        for field in (self.password, self.token):
            field.setEchoMode(QLineEdit.Password)
        self._eye = self.password.addAction(icon('eyeoff'), QLineEdit.TrailingPosition)
        self._eye.setToolTip('显示密码和 Token')
        self._setting(auth, '代理用户名', self.username)
        self._setting(auth, '代理密码', self.password)
        token_row = QHBoxLayout()
        token_row.addWidget(self.token, 1)
        token_row.addWidget(button('生成', lambda: self.token.setText(secrets.token_urlsafe(32)), symbol='key'))
        self._setting(auth, 'API Token', token_row)
        reveal = QCheckBox('显示密码和 Token')
        reveal.toggled.connect(self._show_credentials)
        self._eye.triggered.connect(reveal.toggle)
        auth.addRow(reveal)
        auth.addRow(callout('留空可关闭对应认证。代理用户名和密码须同时填写。', symbol='lock'))
        tabs.addTab(network, '访问认证')

        health, form = self._form_page()
        self.target = ThemeComboBox()
        for key, (name, _, _) in PROBE_TARGETS.items():
            self.target.addItem(icon('globe'), name, key)
        self.target.addItem(icon('link'), '自定义 HTTPS 地址', 'custom')
        self.target.setCurrentIndex(max(0, self.target.findData(settings.get('probe_target', 'cloudflare'))))
        self.url = QLineEdit(settings.get('probe_url', ''))
        self.url.setPlaceholderText('https://example.net/health')
        self.url.setEnabled(self.target.currentData() == 'custom')
        self.target.currentIndexChanged.connect(lambda _: self.url.setEnabled(self.target.currentData() == 'custom'))
        self._setting(form, '检测目标', self.target)
        self._setting(form, '自定义地址', self.url)
        self.concurrency = QSpinBox()
        self.concurrency.setRange(1, 64)
        self.concurrency.setValue(settings.get('concurrency', 8))
        self._setting(form, '检测并发', self.concurrency)
        self.auto = QCheckBox()
        self.auto.setObjectName('switch')
        self.auto.setAccessibleName('启用自动检测')
        self.auto.setChecked(settings.get('auto', True))
        self._switch_state(self.auto)
        self.interval = QSpinBox()
        self.interval.setRange(1, 1440)
        self.interval.setSuffix(' 分钟')
        self.interval.setValue(settings.get('interval', 5))
        self.auto.toggled.connect(self.interval.setEnabled)
        self.interval.setEnabled(self.auto.isChecked())
        self._setting(form, '自动检测', self.auto)
        self._setting(form, '检测间隔', self.interval)
        form.addRow(label('并发 1–64，间隔 1–1440 分钟。自定义目标须填写 HTTPS 地址。', wrap=True))
        tabs.addTab(health, '健康检测')
        tabs.currentChanged.connect(lambda index: self.titlebar.set_symbol(('gear', 'lock', 'pulse')[index]))
        self.footer('保存设置', self._validate, 'save')

    def _form_page(self):
        page = QWidget()
        layout = QFormLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        layout.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        layout.setSpacing(7)
        return page, layout

    def _setting(self, form, title, widget):
        name = label(title, 'formLabel')
        name.setMinimumWidth(122)
        if isinstance(widget, QWidget):
            name.setBuddy(widget)
        form.addRow(name, widget)

    def _switch_state(self, widget):
        widget.setText('已开启' if widget.isChecked() else '已关闭')
        widget.toggled.connect(lambda value: widget.setText('已开启' if value else '已关闭'))

    def _edit_direct(self):
        dialog = DirectDialog(self.direct, self, staged=True)
        if dialog.exec() == QDialog.Accepted:
            self.direct = dialog.entries
            self._direct_edited = True

    def _show_credentials(self, visible):
        for field in (self.password, self.token):
            field.setEchoMode(QLineEdit.Normal if visible else QLineEdit.Password)
        self._eye.setIcon(icon('eye' if visible else 'eyeoff'))
        self._eye.setToolTip('隐藏密码和 Token' if visible else '显示密码和 Token')

    def _edit_rules(self):
        dialog = RuleDialog(self.rules, self)
        if dialog.exec() == QDialog.Accepted:
            self.rules = dialog.entries

    def _validate(self):
        username, password, token = self.username.text(), self.password.text(), self.token.text()
        target, url = self.target.currentData(), self.url.text().strip()
        try:
            if bool(username) != bool(password):
                raise ValueError('代理用户名和密码须同时填写或留空。')
            if max(len(username), len(password)) > 255:
                raise ValueError('代理用户名和密码各最多 255 个字符。')
            if any(not 33 <= ord(c) <= 126 for c in username + password) or ':' in username:
                raise ValueError('代理凭据仅支持可打印 ASCII 且不含空格，用户名不能含冒号。')
            if any(not 33 <= ord(c) <= 126 for c in token):
                raise ValueError('API Token 仅支持不含空格的可打印 ASCII。')
            if target == 'custom':
                parsed = urlsplit(url)
                parsed.port
                if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
                        or any(c.isspace() for c in url)):
                    raise ValueError('请输入不含用户名和密码的有效 HTTPS 地址。')
        except ValueError as exc:
            show_notice(self, '设置无效', str(exc))
            return
        self.values = dict(proxy_username=username, proxy_password=password, api_token=token,
                           probe_target=target, probe_url=url, concurrency=self.concurrency.value(),
                           auto=self.auto.isChecked(), interval=self.interval.value(),
                           desktop_port=self.desktop_port.value(), random_port=self.random_port.value(),
                           desktop_mode='rule' if self.rule_mode.isChecked() else 'global', desktop_rules=self.rules,
                           tun_active=self.tun.isChecked())
        if self._direct_edited:
            self.values['direct_entries'] = self.direct
        self.accept()


class Window(QMainWindow):
    def __init__(self, autostart=True, enable_api=True):
        """创建主界面。autostart、enable_api 为可选布尔值，默认 True，分别启动核心和本地 API。

        初始化读取并更新用户目录配置。数据不可读时保留文件并向上传递异常。
        """
        super().__init__()
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint | Qt.WindowMinMaxButtonsHint)
        self.setWindowTitle('代理管理工具')
        self.setWindowIcon(icon('app'))
        self.setMinimumSize(900, 590)
        screen = self.screen().availableGeometry()
        self.resize(min(1080, screen.width() - 24), min(670, screen.height() - 30))
        self.nodes=[]; self.settings={'interval':5,'auto':True,'listen':'127.0.0.1','concurrency':8,'subscriptions':[]}; self.core=Core(); self.workers=[]; self.busy=False; self.checking=False; self.sort_col=None; self.desc=False; self.next_check=time.time()+300; self.last_check='—'; self.api=None
        DATA.mkdir(parents=True, exist_ok=True)
        try:
            saved=json.loads((DATA/'nodes.json').read_text('utf-8')); self.nodes=saved['nodes']; self.settings.update(saved.get('settings',{}))
            for n in self.nodes:
                enabled = n.get('enabled', True)
                n.update(enabled=enabled, status='未检测' if enabled else '已停用',
                         delay=None, checked='', checked_at=None)
        except FileNotFoundError: pass
        except Exception:
            show_notice(self, '数据读取失败', '无法读取 data/nodes.json。原文件已保留，可检查文件后重新打开应用。', 'red', 'file')
            raise
        self.core.listen=self.settings.get('listen','127.0.0.1')
        self.core.direct_entries=copy.deepcopy(self.settings.get('direct_entries',[]))
        self.core.proxy_auth = self._proxy_credentials()
        self._restart_count = 0
        self._restart_at = None
        self._stable_since = None
        self._closing = False
        self._exit_requested = False
        self._network = dict(key=None, win=False, tun=False)
        self._tun_alias = 'ProxyMgr-' + uuid.uuid4().hex[:8]
        self._system_proxy = SystemProxy(DATA/'system-proxy-restore.json')
        self._random_proxy = None
        self._network_runtime = autostart
        self.tray = None
        self.active_api_token = self.settings.get('api_token', '')
        self._geo_queue = deque()
        self._geo_pending = set()
        self._geo_cache = {}
        self._geo_workers = set()
        self._geo_generation = 0
        root = QWidget()
        root.setObjectName('workspace')
        root.setAttribute(Qt.WA_StyledBackground)
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(10, 7, 10, 6)
        layout.setSpacing(6)
        self._titlebar = TitleBar(self, '代理管理工具', 'app')
        layout.addWidget(self._titlebar)
        tools = QHBoxLayout()
        tools.setSpacing(8)
        subscriptions = button('订阅管理', self._manage_subscriptions, True, symbol='list')
        self.detect = button('立即检测', lambda: self.check(), symbol='search')
        settings = button('设置', self._change_settings, symbol='gear')
        self.mutations = [subscriptions, self.detect, settings]
        for widget in (subscriptions, self.detect):
            widget.setIconSize(QSize(18, 18))
            tools.addWidget(widget)
        tools.addStretch()
        self.retry_core_button = button('重试核心', self._retry_core, symbol='refresh')
        self.retry_core_button.hide()
        tools.addWidget(self.retry_core_button)
        self.core_label = CountPill('pulse')
        self.core_label.caption('核心未启动')
        tools.addWidget(self.core_label)
        self.desktop_label = label('系统代理已关闭', 'small')
        self.tun_label = label('TUN 已关闭', 'small')
        tools.addWidget(self.desktop_label)
        tools.addWidget(self.tun_label)
        tools.addWidget(settings)
        layout.addLayout(tools)

        # 保留现有检测控件供运行时读取，编辑入口统一在设置弹窗。
        self.concurrency = QSpinBox(root)
        self.concurrency.setRange(1, 64)
        self.concurrency.setValue(self.settings['concurrency'])
        self.concurrency.hide()
        self.auto = QCheckBox(root)
        self.auto.setChecked(self.settings['auto'])
        self.auto.hide()
        self.interval = QSpinBox(root)
        self.interval.setRange(1, 1440)
        self.interval.setValue(self.settings['interval'])
        self.interval.hide()

        node_panel = panel()
        nodes_layout = QVBoxLayout(node_panel)
        nodes_layout.setContentsMargins(7, 7, 7, 7)
        nodes_layout.setSpacing(5)
        layout.addWidget(node_panel, 1)
        header = QHBoxLayout()
        header.setSpacing(7)
        header.addWidget(glyph('chart', 23, 'blue'))
        header.addWidget(label('节点列表', 'sectionTitle'))
        self.counters = [CountPill(symbol, tone) for symbol, tone in (
            ('layers', 'neutral'), ('check', 'green'), ('error', 'red'), ('unknown', 'neutral')
        )]
        for count in self.counters:
            header.addWidget(count)
        header.addStretch()
        self.search = QLineEdit()
        self.search.setObjectName('search')
        self.search.setPlaceholderText('搜索节点 / 地址 / 端口')
        self.search.addAction(icon('search'), QLineEdit.LeadingPosition)
        self.search.setFixedWidth(192)
        self.search.textChanged.connect(self.render)
        header.addWidget(self.search)
        self.filter = ThemeComboBox()
        self.filter.setObjectName('filter')
        self.filter.setAccessibleName('节点状态筛选')
        self.filter.setFixedWidth(102)
        for status, symbol, tone in (
            ('全部', 'layers', 'blue'), ('在线', 'okay', 'green'), ('超时', 'clock', 'amber'),
            ('连接失败', 'error', 'red'), ('未检测', 'unknown', 'muted'),
            ('正在检测', 'spinner', 'blue'), ('已停用', 'pause', 'muted'),
        ):
            self.filter.addItem(icon(symbol, tone), status)
        self.filter.currentTextChanged.connect(self.render)
        header.addWidget(self.filter)
        nodes_layout.addLayout(header)

        self.concurrency.valueChanged.connect(self.update_settings)
        self.auto.toggled.connect(self.update_settings)
        self.interval.valueChanged.connect(self.update_settings)
        self.progress = ProgressStrip()
        self.progress.hide()
        nodes_layout.addWidget(self.progress)
        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels(['', '置顶', '本地端口', '节点名称', '协议', '状态', '延迟', '最近检测', '操作'])
        header_check = self.table.horizontalHeaderItem(0)
        header_check.setIcon(icon('box', 'muted'))
        header_check.setToolTip('全选 / 取消')
        for column, symbol in ((4, 'server'), (5, 'pulse'), (6, 'bolt'), (7, 'clock')):
            self.table.horizontalHeaderItem(column).setIcon(icon(symbol))
        configure_table(self.table, 30)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setItemDelegate(RowDelegate(self.table))
        self.table.setIconSize(QSize(16, 16))
        self.table.setTextElideMode(Qt.ElideRight)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        header_view = self.table.horizontalHeader()
        header_view.setSectionResizeMode(3, QHeaderView.Stretch)
        header_view.setSectionsClickable(True)
        header_view.setSortIndicator(-1, Qt.AscendingOrder)
        header_view.setSortIndicatorShown(False)
        for column in range(2, 8):
            self.table.horizontalHeaderItem(column).setToolTip('单击切换：正序 → 反序 → 不排序')
        header_view.sectionClicked.connect(self._node_header_clicked)
        self._resize_main_columns()
        self.table.itemSelectionChanged.connect(self.details)
        self.table.itemChanged.connect(self.selection_count)
        nodes_layout.addWidget(self.table, 1)
        actions = QHBoxLayout()
        self.selected_label = label('已选 0 项', 'small')
        actions.addWidget(self.selected_label)
        actions.addWidget(button('全选 / 取消', self.select_all))
        self._check_selection_button = button('检测所选', lambda: self.check(self.selected()), True, symbol='okay')
        self._delete_selection_button = button('删除', self.delete_selected, symbol='trash')
        actions.addWidget(self._check_selection_button)
        actions.addWidget(self._delete_selection_button)
        actions.addStretch()
        self.total = label('', 'small')
        actions.addWidget(self.total)
        nodes_layout.addLayout(actions)

        details = panel()
        details.setObjectName('details')
        detail_layout = QVBoxLayout(details)
        detail_layout.setContentsMargins(8, 5, 8, 5)
        detail_layout.setSpacing(4)
        summary = QHBoxLayout()
        summary.setSpacing(7)
        self.detail_fields = []
        self._detail_region = QLabel()
        self._detail_region.setFixedSize(22, 16)
        self._detail_prefix = label('', 'formLabel')
        for i, (title, symbol, width) in enumerate((
            ('当前节点', 'globe', 3), ('服务器', 'server', 3), ('传输', 'link', 2), ('SNI', 'shield', 3),
        )):
            field = QHBoxLayout()
            field.setSpacing(6)
            field.addWidget(glyph(symbol, 20, 'blue', tile=True))
            value_box = QVBoxLayout()
            value_box.setSpacing(0)
            value_box.addWidget(label(title, 'detailHeading'))
            value = label('—', 'detailValue')
            value.setMinimumWidth(0)
            value.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            text_row = QHBoxLayout()
            text_row.setSpacing(6)
            if i == 0:
                text_row.addWidget(self._detail_region)
                text_row.addWidget(self._detail_prefix)
            text_row.addWidget(value, 1)
            value_box.addLayout(text_row)
            field.addLayout(value_box, 1)
            summary.addLayout(field, width)
            self.detail_fields.append(value)
        detail_layout.addLayout(summary)
        line = QFrame()
        line.setObjectName('divider')
        detail_layout.addWidget(line)
        links = QHBoxLayout()
        links.addWidget(glyph('home', 18, 'blue'))
        self.local = label('本地代理  —', 'detailValue')
        links.addWidget(self.local)
        links.addWidget(button('复制', self.copy_current, symbol='copy'))
        self.copy_hint = label('', 'small')
        self.copy_hint.setStyleSheet('color:#147642')
        links.addWidget(self.copy_hint)
        links.addStretch()
        links.addWidget(glyph('desktop', 16))
        self.extra_ports = label('', 'small')
        links.addWidget(self.extra_ports)
        detail_layout.addLayout(links)
        layout.addWidget(details)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addWidget(glyph('network'))
        self.listen_button = button('监听地址 '+self.core.listen, self.change_listen)
        self.listen_button.setObjectName('link')
        self.listen_button.setToolTip('修改本机 IPv4 监听地址')
        footer.addWidget(self.listen_button)
        self.api_label = button('API 启动中', self.copy_api)
        self.api_label.setObjectName('link')
        footer.addWidget(self.api_label)
        self.notice = label('就绪', 'footerText')
        self.notice.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        footer.addWidget(self.notice, 1)
        footer.addWidget(glyph('clock'))
        self.clock = label('', 'footerText')
        footer.addWidget(self.clock)
        footer.addWidget(QSizeGrip(root), 0, Qt.AlignBottom)
        layout.addLayout(footer)
        self.timer=QTimer(self); self.timer.timeout.connect(self.tick); self.timer.start(1000); self.update_settings(); self.render()
        self.api_enabled=enable_api; self.api_bridge=ApiBridge(self.api_request)
        if enable_api:
            try:
                self.api=ApiServer(self.api_bridge,reserved={n['port'] for n in self.nodes},host=self.core.listen,token=self.active_api_token); self.update_api_label()
            except OSError as exc: self.api_label.setText('API 未启动'); self.api_label.setToolTip(str(exc))
        else: self.api_label.hide()
        if autostart:
            try:
                self._system_proxy.restore()
                self.core.recover_tun()
                if any(n['port'] == self.settings.get('random_port', 7895) for n in self.nodes):
                    raise ValueError('随机端口与现有固定端口冲突，请在设置中修改。')
                self._random_proxy = RandomProxy(self.settings.get('random_port', 7895))
            except (OSError, ValueError) as exc:
                self.notice.setText(f'网络入口初始化失败：{exc}')
            self._setup_tray()
            self._update_network_indicators()
        if autostart and any(n['enabled'] for n in self.nodes):
            QTimer.singleShot(0, lambda: self.apply(copy.deepcopy(self.nodes)))
    def save(self):
        """将当前节点和设置原子写入用户目录，无参数和返回值。

        文件含凭据。写入或替换失败时抛 OSError。
        """
        atomic_write(DATA/'nodes.json',json.dumps({
            'schema_version': 2, 'nodes':self.nodes,'settings':self.settings
        },ensure_ascii=False,indent=2))
    def update_settings(self,*_):
        self.settings.update(auto=self.auto.isChecked(),interval=self.interval.value(),concurrency=self.concurrency.value()); self.next_check=time.time()+self.interval.value()*60; self.save()
    def selected(self): return [self.table.item(r,0).data(Qt.UserRole) for r in range(self.table.rowCount()) if self.table.item(r,0).checkState()==Qt.Checked]
    def current(self):
        r=self.table.currentRow(); return self.find(self.table.item(r,0).data(Qt.UserRole)) if r>=0 else None
    def find(self,key): return next((n for n in self.nodes if n['key']==key),None)
    def _node_identity(self, node):
        code = REGIONS.from_name(node['name'])
        if code:
            return _named_identity(node['name'], code), '节点名称'
        if not node.get('enabled', True) or node.get('status') != '在线':
            return ('', '', 'globe', ''), '在线后识别出口'
        identity = self._location_key(node)
        cached = self._geo_cache.get(node['key'])
        if cached and cached[0] == identity and cached[2] > time.monotonic():
            code = cached[1]
            country = REGIONS.name(code) if code else None
            if country:
                return (code, f'{country} {code}', '', ''), '代理出口 IP'
            return ('', '', 'unknown', '位置未知'), '未能识别代理出口位置'
        if identity in self._geo_pending:
            return ('', '', 'spinner', '识别出口中'), '正在识别代理出口 IP'
        return ('', '', 'globe', ''), '等待识别代理出口'

    def _set_identity(self, item, node, active=False):
        identity, source = self._node_identity(node)
        item.setData(IDENTITY_ROLE, identity)
        item.setData(Qt.UserRole, True if active else None)
        code, _, _, _ = identity
        location = REGIONS.name(code) if code else None
        info = f'\n{location} {code} · 来源：{source}' if location else f'\n{source}'
        item.setToolTip(node['name'] + info + ('\n当前系统代理' if active else ''))

    def render(self, *_):
        """刷新筛选、排序后的节点表，保留选择及滚动位置。信号参数可省略且不使用。"""
        scroll = self.table.verticalScrollBar()
        position = scroll.value()
        selected = set(self.selected())
        current = self.current()
        current_key = current['key'] if current else None
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        query = self.search.text().casefold()
        status = self.filter.currentText()
        nodes = []
        for node in self.nodes:
            if status != '全部' and node['status'] != status:
                continue
            identity, _ = self._node_identity(node)
            location = REGIONS.name(identity[0]) or ''
            haystack = f"{node['name']} {node['server']} {node['port']} {location} {identity[1]}"
            if query in haystack.casefold():
                nodes.append(node)
        pinned = sorted((n for n in nodes if n.get('pin')), key=lambda n: n['pin'])
        normal = [n for n in nodes if not n.get('pin')]
        field = {2:'port', 3:'name', 4:'protocol', 5:'status', 6:'delay', 7:'checked'}.get(self.sort_col)
        if field:
            # 无检测值的节点在两种方向下都排在有值节点之后，取消排序时恢复原有顺序。
            present = [n for n in normal if n.get(field) not in (None, '')]
            absent = [n for n in normal if n.get(field) in (None, '')]
            normal = sorted(present, key=lambda n: n[field], reverse=self.desc) + absent
        active_key = self._network['key'] if self._network['win'] else None
        nodes = sorted(pinned + normal, key=lambda node: node['key'] != active_key)
        self.table.setRowCount(len(nodes))
        for r, node in enumerate(nodes):
            active = node['key'] == active_key
            pin = bool(node.get('pin'))
            values = ['', '', str(node['port']), node['name'], node['protocol'].upper(),
                      node['status'], f"{node['delay']} ms" if node.get('delay') is not None else '—',
                      node.get('checked') or '—', '']
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                if active:
                    item.setBackground(QColor('#e9f3ff'))
                if col == 0:
                    item.setData(Qt.UserRole, node['key'])
                    item.setCheckState(Qt.Checked if node['key'] in selected else Qt.Unchecked)
                elif col == 1:
                    item.setIcon(_operation_icon('pin', pin))
                    item.setToolTip('已置顶' if pin else '未置顶')
                elif col in (2, 7):
                    mono = QFont(self.table.font())
                    mono.setFamilies(['Cascadia Mono', 'Consolas'])
                    mono.setPixelSize(13)
                    item.setFont(mono)
                elif col == 3:
                    self._set_identity(item, node, active)
                elif col == 5:
                    item.setData(STATUS_ROLE, node['status'])
                elif col == 6 and node.get('delay') is not None:
                    item.setForeground(QColor('#147642'))
                    item.setFont(_strong_font(self.table.font()))
                self.table.setItem(r, col, item)
            controls = QWidget()
            row = QHBoxLayout(controls)
            row.setContentsMargins(4, 2, 1, 2)
            row.setSpacing(3)
            key = node['key']
            for kind, tip, pressed, fn in (
                ('desktop', '取消系统代理' if active else '设为系统代理', active,
                 lambda _, k=key: self._select_desktop(k)),
                ('pin', '取消置顶' if pin else '置顶', pin, lambda _, k=key: self.toggle_pin(k)),
                ('probe', '检测此节点', False, lambda _, k=key: self._check_row(k)),
                ('more', '更多操作', False, lambda _, k=key: self.more(k)),
            ):
                control = button('', fn)
                control.setObjectName('action')
                control.setProperty('active', pressed)
                control.setFixedSize(24, 22)
                control.setIcon(_operation_icon(kind, pressed))
                control.setIconSize(QSize(15, 15))
                control.setToolTip(tip)
                control.setAccessibleName(tip)
                if kind == 'desktop':
                    control.setEnabled(node['enabled'])
                row.addWidget(control)
            row.addStretch()
            self.table.setCellWidget(r, 8, controls)
            if key == current_key:
                self.table.setCurrentCell(r, 3)
        self.table.doItemsLayout()
        scroll.setValue(position)
        self.table.blockSignals(False)
        self._update_counters()
        self.total.setText(f'共 {len(nodes)} 个节点')
        self.selection_count()
        self.details()

    def _update_counters(self):
        online = sum(n['status'] == '在线' for n in self.nodes)
        bad = sum(n['status'] in ('超时', '连接失败') for n in self.nodes)
        for counter, caption in zip(self.counters, (
            f'全部 {len(self.nodes)}', f'在线 {online}', f'异常 {bad}', f'未知 {len(self.nodes) - online - bad}',
        )):
            counter.caption(caption)

    def selection_count(self, *_):
        """更新勾选计数和批量按钮状态，忽略可选的 Qt 信号参数。"""
        count = len(self.selected())
        self.selected_label.setText(f'已选 {count} 项')
        symbol = 'box' if count == 0 else 'checked' if count == self.table.rowCount() else 'mixed'
        self.table.horizontalHeaderItem(0).setIcon(icon(symbol, 'blue' if count else 'muted'))
        self._check_selection_button.setEnabled(bool(count))
        self._delete_selection_button.setEnabled(bool(count))

    def _node_header_clicked(self, column):
        if column == 0:
            self.select_all()
        else:
            self.sort(column)

    def _resize_main_columns(self):
        # 最小窗口保留全部列。可伸缩的名称列吸收空间差异，四枚行内按钮保留最低宽度。
        scale = max(0.84, min(1.20, self.width() / 1080))
        for column, width, minimum in ((0, 36, 32), (1, 53, 44), (2, 88, 79), (4, 91, 79),
                                       (5, 98, 83), (6, 94, 80), (7, 108, 99), (8, 131, 120)):
            self.table.setColumnWidth(column, max(minimum, round(width * scale)))

    def sort(self, col):
        """让必填列号 col（2～7）循环正序、反序、不排序。其它列忽略，无返回值。"""
        if col not in (2, 3, 4, 5, 6, 7):
            return
        if self.sort_col != col:
            self.sort_col, self.desc = col, False
        elif not self.desc:
            self.desc = True
        else:
            self.sort_col, self.desc = None, False
        order = Qt.DescendingOrder if self.desc else Qt.AscendingOrder
        header = self.table.horizontalHeader()
        header.setSortIndicator(-1 if self.sort_col is None else self.sort_col, order)
        header.setSortIndicatorShown(self.sort_col is not None)
        self.render()

    def details(self):
        """用当前节点更新下方概览；没有选中节点时显示占位文本。无参数、无返回值。"""
        node = self.current()
        self._detail_region.setVisible(bool(node))
        self._detail_prefix.hide()
        if node:
            identity, source = self._node_identity(node)
            code, prefix, symbol, _ = identity
            image = _flag_icon(code) if code else icon(symbol, 'muted')
            self._detail_region.setPixmap(image.pixmap(QSize(22, 16), self.devicePixelRatioF()))
            self._detail_region.setToolTip(source)
            if prefix:
                self._detail_prefix.setText(prefix)
                self._detail_prefix.show()
            proxy = node['mihomo_proxy']
            texts = (node['name'], f"{node['server']}:{node['server_port']}",
                     proxy.get('network', 'tcp').upper() + (' + Reality' if proxy.get('reality-opts') else ''),
                     proxy.get('servername') or proxy.get('sni') or '—')
            self.local.setText(f"本地代理  {self.client_host()}:{node['port']}")
        else:
            texts = ('请选择节点', '—', '—', '—')
            self.local.setText('本地代理  —')
        for item, value in zip(self.detail_fields, texts):
            item.setToolTip(value)
            item.setText(item.fontMetrics().elidedText(value, Qt.ElideRight, max(60, item.width())))

    def resizeEvent(self, event):
        """处理必填 Qt 尺寸事件，更新概览中的名称省略，无返回值。"""
        super().resizeEvent(event)
        if hasattr(self, 'detail_fields'):
            self._resize_main_columns()
            self.details()

    def changeEvent(self, event):
        """处理必填 Qt 状态事件，最大化后更新边框和窗口按钮，无返回值。"""
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange and hasattr(self, '_titlebar'):
            self._titlebar.sync_maximize()
            root = self.centralWidget()
            root.setProperty('maximized', self.isMaximized())
            root.style().unpolish(root)
            root.style().polish(root)

    def toggle_pin(self,key):
        """必填 key 为现有节点字符串标识。切换并保存置顶状态，无返回值，写入失败抛 OSError。"""
        if self.busy:
            return
        unpin=bool(self.find(key).get('pin'))
        if unpin:
            # 先清除当前行，避免 Qt 在重新排序时追随取消置顶的节点。
            bar=self.table.verticalScrollBar()
            position=bar.value()
            self.table.setCurrentCell(-1,-1)
        n=self.find(key); n['pin']=0 if n.get('pin') else max([x.get('pin',0) for x in self.nodes]+[0])+1; self.save(); self.render()
        if unpin and self.table.rowCount():
            self.table.setCurrentCell(0,3)
            self.table.doItemsLayout()
            bar.setValue(position)
    def pin_selected(self):
        order=max([n.get('pin',0) for n in self.nodes]+[0])
        for k in self.selected():
            n=self.find(k)
            if not n.get('pin'): order+=1; n['pin']=order
        self.save(); self.render()
    def select_all(self):
        state=Qt.Unchecked if len(self.selected())==self.table.rowCount() else Qt.Checked
        for r in range(self.table.rowCount()): self.table.item(r,0).setCheckState(state)
    def client_host(self):
        address=self.settings.get('listen','127.0.0.1')
        return '127.0.0.1' if address=='0.0.0.0' else address
    def copied(self,text):
        QApplication.clipboard().setText(text); self.copy_hint.setText('✓ 已复制')
        QTimer.singleShot(2000,lambda:self.copy_hint.setText(''))
    def copy_selected(self):
        keys=self.selected()
        if keys: self.copied('\n'.join(f"http://{self.client_host()}:{self.find(k)['port']}" for k in keys))
    def copy_current(self):
        n=self.current()
        if n: self.copied(f"http://{self.client_host()}:{n['port']}")
    def change_listen(self):
        """打开监听地址表单，确认有效新地址后异步更新代理和 API。无参数和返回值。"""
        if self.busy or self.checking:
            self.notice.setText('请等待当前检测或端口更新完成')
            return
        dialog = DesignDialog(self, '修改监听地址', 'network')
        dialog.resize(458, 227)
        old_address = self.settings.get('listen', '127.0.0.1')
        value = QLineEdit(old_address)
        form = QFormLayout()
        form.addRow(label('本机 IPv4 地址', 'formLabel'), value)
        dialog.content.addLayout(form)
        dialog.content.addWidget(label('127.0.0.1 仅供本机使用。也可指定本机局域网 IP。', wrap=True))
        dialog.content.addWidget(callout(
            '0.0.0.0 会监听所有 IPv4 网卡。需要访问认证时，可在「设置 → 访问认证」配置。',
            symbol='shield',
        ))
        error = callout('请输入 0.0.0.0 或本机可用的 IPv4 地址。', 'red', 'error')
        error.hide()
        dialog.content.addWidget(error)
        address = old_address

        def validate():
            nonlocal address
            try:
                parsed = ipaddress.IPv4Address(value.text().strip())
                if parsed.is_multicast or int(parsed) == 0xffffffff:
                    raise ValueError()
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as test:
                    test.bind((str(parsed), 0))
            except (ValueError, OSError):
                self._field_error(value, error)
                return
            address = str(parsed)
            dialog.accept()

        value.textChanged.connect(lambda _: self._field_error(value, error, False))
        dialog.footer('保存监听地址', validate, 'save')
        value.selectAll()
        value.setFocus()
        if dialog.exec() == QDialog.Accepted and address != old_address and not (self.busy or self.checking):
            self.settings['listen'] = address
            self.apply(copy.deepcopy(self.nodes), old_address)

    def _field_error(self, field, message, visible=True):
        field.setProperty('invalid', visible)
        field.style().unpolish(field)
        field.style().polish(field)
        message.setVisible(visible)
        if visible:
            field.setFocus()

    def add_nodes(self):
        """打开自建节点导入，无参数、无返回值。确认后异步应用端口并保存。"""
        if self.busy or self.checking: return
        d=AddDialog(self)
        if d.exec()==QDialog.Accepted and d.result_data:
            nodes,msg=d.result_data; old=copy.deepcopy(self.nodes)
            for n in nodes: n['enabled']=True
            if nodes:
                self.nodes.extend(nodes)
                self.apply(old)
            else:
                self.notice.setText(msg)

    def _manage_subscriptions(self):
        if self.busy or self.checking:
            return
        sources = self.settings['subscriptions']
        dialog = SubscriptionDialog(sources, self.nodes, self)
        if dialog.exec() != QDialog.Accepted or self.busy or self.checking:
            return
        action, value = dialog.action
        if action == 'manual':
            self.add_nodes()
        elif action == 'add':
            sources.extend(value)
            self._refresh_subscriptions([source['id'] for source in value])
        elif action == 'refresh':
            self._refresh_subscriptions([value])
        else:
            source_id, interval = value
            for source in sources:
                if source['id'] == source_id:
                    source.update(interval=interval, last_attempt=time.time())
                    break
            self.save()
            self.notice.setText('订阅刷新周期已保存')

    def _refresh_subscriptions(self, source_ids, *, automatic=False):
        if self.busy or self.checking:
            return
        sources = [source for source in self.settings['subscriptions'] if source['id'] in source_ids]
        if not sources:
            return
        self.busy = True
        self._subscription_automatic = automatic
        for source in sources:
            source['last_attempt'] = time.time()
        self.save()
        self.notice.setText(f'正在刷新 {len(sources)} 个订阅…')

        def download(source):
            try:
                return source['id'], fetch_source(source['url']), ''
            except ValueError as exc:
                return source['id'], [], str(exc)

        def task():
            with ThreadPoolExecutor(max_workers=min(4, len(sources))) as pool:
                return list(pool.map(download, sources))

        def failed(_message):
            for source in sources:
                source['error'] = '订阅刷新未完成，已保留原节点。'
            self.busy = False
            self.save()
            self.notice.setText('订阅刷新未完成')

        worker = Worker(task)
        self.workers.append(worker)
        worker.done.connect(self._preview_subscriptions)
        worker.failed.connect(failed)
        worker.finished.connect(lambda: self.workers.remove(worker))
        worker.start()

    def _preview_subscriptions(self, results):
        if self._closing:
            self.busy = False
            return
        sources = {source['id']: source for source in self.settings['subscriptions']}
        candidate = self.nodes
        confirmed_sources = []
        summary = []
        reserved = {self.api.port} if self.api else set()
        if self.core.desktop:
            reserved.add(self.core.desktop['port'])
        if self._random_proxy:
            reserved.add(self._random_proxy.port)
        restart = False
        has_changes = False
        for source_id, nodes, error in results:
            source = sources[source_id]
            changes = []
            if not error:
                try:
                    candidate, changes = preview_source(candidate, source_id, nodes, self.core.listen, reserved)
                except ValueError as exc:
                    error = str(exc)
            source['error'] = error
            if not error:
                confirmed_sources.append(source_id)
                has_changes |= bool(changes)
                restart |= any(kind != '迁移' for kind, _, _ in changes)
            retained = sum(n.get('subscription_id') == source_id for n in candidate)
            retained -= sum(kind in ('新增', '变更', '迁移') for kind, _, _ in changes)
            summary.append((source['name'], error, changes, max(0, retained)))

        # 成功机场的候选节点仅在确认后提交。失败与尝试时间独立记录。
        self.save()
        if self._subscription_automatic and not has_changes:
            accepted = bool(confirmed_sources)
        else:
            accepted = self._confirm_subscription_preview(summary, bool(confirmed_sources))
        self.busy = False
        if not accepted:
            self.notice.setText('已保留当前订阅节点')
            return
        updated = copy.deepcopy(self.settings['subscriptions'])
        for source in updated:
            if source['id'] in confirmed_sources:
                source['last_success'] = time.time()
        old = self.nodes
        self.nodes = candidate
        if restart:
            self.apply(old, new_settings={'subscriptions': updated})
        else:
            self.settings['subscriptions'] = updated
            self.save()
            self.render()
            self.notice.setText('订阅刷新结果已保存')

    def _confirm_subscription_preview(self, summary, can_apply):
        dialog = DesignDialog(self, '订阅刷新预览', 'preview', tone='blue' if can_apply else 'red')
        dialog.resize(588, 393 if can_apply else 225)
        if can_apply:
            totals = {kind: 0 for kind in ('新增', '保留', '更新', '移除')}
            entries = []
            for source, error, changes, retained in summary:
                if error:
                    dialog.content.addWidget(callout(f'{source}：{error}', 'red', 'error'))
                    continue
                totals['保留'] += retained
                for change, name, port in changes:
                    kind = '更新' if change in ('变更', '迁移') else change
                    totals[kind] += 1
                    entries.append((source, kind, name, port))
            heading = '、'.join(source for source, error, _, _ in summary if not error)
            dialog.content.addWidget(label(heading, 'sectionTitle', wrap=True))
            stats = QHBoxLayout()
            for name, count in totals.items():
                block = QFrame()
                block.setObjectName('detailTile')
                box = QVBoxLayout(block)
                box.setSpacing(1)
                box.setContentsMargins(8, 5, 8, 5)
                box.addWidget(label(name))
                box.addWidget(label(str(count), 'sectionTitle'))
                stats.addWidget(block)
            dialog.content.addLayout(stats)
            if entries:
                table = QTableWidget(len(entries), 3)
                table.setHorizontalHeaderLabels(['变更', '节点', '本地端口'])
                configure_table(table, 30)
                table.setItemDelegate(RowDelegate(table))
                table.setEditTriggers(QAbstractItemView.NoEditTriggers)
                table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
                table.setColumnWidth(0, 112)
                table.setColumnWidth(2, 112)
                for row, (source, kind, name, port) in enumerate(entries):
                    status = QTableWidgetItem(kind)
                    status.setData(STATUS_ROLE, kind)
                    table.setItem(row, 0, status)
                    item = QTableWidgetItem(name)
                    code = REGIONS.from_name(name)
                    item.setData(IDENTITY_ROLE, _named_identity(name, code) if code else ('', '', 'globe', ''))
                    item.setToolTip(f'{source} · {name}')
                    table.setItem(row, 1, item)
                    table.setItem(row, 2, QTableWidgetItem(str(port)))
                dialog.content.addWidget(table, 1)
                dialog.content.addWidget(callout('应用变更可能短暂中断现有连接。', 'amber', 'alert'))
            else:
                dialog.content.addWidget(label('节点与端口无变化。'))
                dialog.content.addStretch()
            dialog.footer('应用刷新结果', dialog.accept)
        else:
            for source, error, _, _ in summary:
                dialog.content.addWidget(callout(f'{source}：{error or "没有可应用的变更"}', 'red', 'error'))
            dialog.content.addWidget(label('关闭预览后，可在订阅管理里重新刷新。', wrap=True))
            dialog.content.addStretch()
            dialog.actions.addStretch()
            dialog.actions.addWidget(button('关闭', dialog.reject))
        return dialog.exec() == QDialog.Accepted

    def run_job(self,fn,done):
        w=Worker(fn); self.workers.append(w); w.done.connect(done); w.failed.connect(self.failure); w.finished.connect(lambda:self.workers.remove(w)); w.start()
    def failure(self,msg):
        """显示必填错误文本 msg，恢复界面状态，无返回值。"""
        self.settings['last_check_finished']=time.time() if self.checking else self.settings.get('last_check_finished',0)
        self.busy=False; self.checking=False; self.detect.setText('立即检测'); self.progress.hide()
        self.detect.setEnabled(True)
        self.render()
        if not self._closing:
            show_notice(self, '操作失败', msg, 'red')
    def set_enabled(self,enabled,keys=None):
        if self.busy or self.checking: self.notice.setText('正在处理，请稍后再试'); return
        old=copy.deepcopy(self.nodes)
        for n in self.nodes:
            if keys is None or n['key'] in keys: n.update(enabled=enabled,status='未检测' if enabled else '已停用',delay=None)
        self.apply(old)
    def change_direct(self):
        if self.busy or self.checking: self.notice.setText('正在处理，请稍后再试'); return
        dialog=DirectDialog(self.settings.get('direct_entries',[]),self)
        if dialog.exec()!=QDialog.Accepted: return
        self.settings['direct_entries']=dialog.entries
        self.apply(copy.deepcopy(self.nodes))

    def _proxy_credentials(self, settings=None):
        settings = self.settings if settings is None else settings
        username, password = settings.get('proxy_username'), settings.get('proxy_password')
        return (username, password) if username and password else None

    def _change_settings(self):
        if self.busy or self.checking:
            return
        dialog = SettingsDialog({**self.settings, 'tun_active': self._network['tun']}, self)
        if dialog.exec() != QDialog.Accepted or self.busy or self.checking:
            return
        tun = dialog.values.pop('tun_active')
        state = {**self._network, 'tun': tun}
        if tun and not self._network['tun']:
            try:
                if not state['key']:
                    selected = self.current()
                    if not selected or not selected['enabled']:
                        raise ValueError('请先在节点列表选中一个已启用节点，再开启 TUN。')
                    state['key'] = selected['key']
                tun_preflight(self._tun_alias)
            except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
                show_notice(self, '无法开启 TUN', str(exc), symbol='tun')
                return
        if not tun and not state['win']:
            state['key'] = None
        self.apply(copy.deepcopy(self.nodes), new_settings=dialog.values, network=state)

    def _select_desktop(self, key):
        if self.busy or self.checking or self._closing:
            return
        node = self.find(key)
        if not node or not node['enabled']:
            return
        if self._network['win'] and self._network['key'] == key:
            self._disable_desktop()
        else:
            self.apply(copy.deepcopy(self.nodes), network={**self._network, 'key': key, 'win': True})

    def _disable_desktop(self):
        if self.busy or self.checking or self._closing:
            return
        state = {**self._network, 'win': False}
        if not state['tun']:
            state['key'] = None
        self.apply(copy.deepcopy(self.nodes), network=state)

    def _setup_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        menu = QMenu(self)
        self._tray_menu = menu
        menu.aboutToShow.connect(self._populate_tray)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda reason: (
            self._show_window() if reason == QSystemTrayIcon.DoubleClick else None))
        self.tray.show()

    def _show_window(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _populate_tray(self):
        menu = self.tray.contextMenu()
        menu.clear()
        node = self.find(self._network['key'])
        menu.addAction(icon('pulse'), '核心运行中' if self.core.ready() else '核心未就绪').setEnabled(False)
        menu.addAction(icon('globe'), '当前节点：' + (node['name'] if node else '未选择')).setEnabled(False)
        menu.addSeparator()
        toggler = menu.addAction(icon('desktop'), '系统代理')
        toggler.setCheckable(True)
        toggler.setChecked(self._network['win'])
        toggler.setEnabled(not self.busy and not self.checking)
        toggler.triggered.connect(self._toggle_tray_proxy)
        nodes = menu.addMenu(icon('layers'), '切换节点')
        self._tray_nodes_menu = nodes
        nodes.setEnabled(not self.busy and not self.checking)
        for n in self.nodes:
            if n['enabled']:
                delay = f"{n['delay']} ms" if n.get('delay') is not None else n.get('status', '未检测')
                (code, prefix, _, _), _ = self._node_identity(n)
                name = f"{prefix}  {n['name']}" if prefix else n['name']
                action = nodes.addAction(_flag_icon(code) if code else icon('globe', 'muted'),
                                         f"{name}  ({n['port']})  ·  {delay}")
                action.setCheckable(True)
                action.setChecked(n['key'] == self._network['key'])
                action.triggered.connect(lambda _, key=n['key']: self._select_desktop(key))
        menu.addSeparator()
        menu.addAction(icon('open'), '打开主界面', self._show_window)
        menu.addAction(icon('exit'), '退出', self._request_exit)

    def _toggle_tray_proxy(self, enabled):
        if not enabled:
            self._disable_desktop()
            return
        selected = self.find(self._network['key']) or self.current()
        if not selected or not selected['enabled']:
            self._show_window()
            self.notice.setText('请点击一个节点的电脑图标以开启系统代理')
            return
        self._select_desktop(selected['key'])

    def _request_exit(self):
        self._exit_requested = True
        self.close()

    def _update_network_indicators(self):
        selected = self.find(self._network['key'])
        mode = '规则模式' if self.settings.get('desktop_mode', 'rule') == 'rule' else '全局模式'
        desktop = '系统代理已开启' if self._network['win'] else '系统代理已关闭'
        self.desktop_label.setToolTip(mode if self._network['win'] else desktop)
        tun = 'TUN 已开启' if self._network['tun'] and self.core.ready() else 'TUN 已关闭'
        self.desktop_label.setText(desktop)
        self.desktop_label.setStyleSheet('color:#00852b' if self._network['win'] else '')
        self.tun_label.setText(tun)
        self.tun_label.setStyleSheet('color:#00852b' if tun.endswith('已开启') else '')
        current = (self.core.desktop or {}).get('port')
        bound = f'127.0.0.1:{current}' if current and self.core.ready() else '—'
        random_port = f'127.0.0.1:{self._random_proxy.port}' if self._random_proxy else '未监听'
        self.extra_ports.setText(f'桌面 {bound}   随机端口 {random_port}')
        if self.tray:
            name = selected['name'] if selected else '未选择节点'
            self.tray.setToolTip(f'{desktop} / {name}\n{tun} / {self.core_label.text()}')
        self._update_random_targets()

    def _update_random_targets(self):
        if self._random_proxy:
            current = set(self._random_proxy.targets)
            self._random_proxy.targets = tuple(
                (self.client_host(), node['port']) for node in self.nodes
                if node['enabled'] and (node['status'] == '在线' or (
                    node['status'] == '正在检测' and (self.client_host(), node['port']) in current))
            ) if self.core.ready() and not self.busy else ()

    def _commit_access_settings(self, values):
        self.settings.update(values)
        for key, control, setter in (('auto', self.auto, self.auto.setChecked),
                                     ('interval', self.interval, self.interval.setValue),
                                     ('concurrency', self.concurrency, self.concurrency.setValue)):
            if key in values:
                old_block = control.blockSignals(True)
                setter(values[key])
                control.blockSignals(old_block)
        if 'interval' in values or 'auto' in values:
            self.next_check = time.time() + self.interval.value() * 60
        self.active_api_token = self.settings.get('api_token', '')
        if self.api:
            self.api.token = self.active_api_token

    def apply(self,old,old_listen=None,*,schedule_check=True,new_settings=None,network=None):
        """异步应用端口并保存，返回 None。失败时尝试恢复并在窗口提示。
        old 为必填 list[dict] 节点快照，old_listen 可选 str，默认 None 使用当前监听地址。
        schedule_check 可选 bool，默认 True 提前安排自动检测，删除时保留原计划。
        new_settings 可选 dict，默认 None；仅在核心成功应用后提交给定的设置字段。
        network 为可选运行态字典（节点 key、win、tun），默认沿用当前选择。
        """
        self._invalidate_location_jobs()
        self.busy=True; snapshot=copy.deepcopy(self.nodes); previous_listen=old_listen or self.core.listen; new_listen=self.settings.get('listen','127.0.0.1'); self.notice.setText('正在更新代理端口…')
        candidate_settings = {**self.settings, **(new_settings or {})}
        previous_direct=copy.deepcopy(self.core.direct_entries); new_direct=copy.deepcopy(candidate_settings.get('direct_entries',[]))
        previous_auth = self.core.proxy_auth
        new_auth = self._proxy_credentials(candidate_settings)
        previous_desktop = self.core.desktop
        state = dict(self._network if network is None else network)
        if not any(n['enabled'] and n['key'] == state['key'] for n in snapshot):
            state = dict(key=None, win=False, tun=False)
        random_port = candidate_settings.get('random_port', 7895)
        reserved = {node['port'] for node in snapshot}
        old_random = self._random_proxy
        staged_random = None
        touched_system = False
        self._update_random_targets()

        def commit():
            nonlocal touched_system
            # 只有监听全部就绪才发布设置。写入失败由核心的配置事务处理。
            if state['win'] or self._network['win']:
                if state['win']:
                    self._system_proxy.enable(self.core.desktop['port'])
                else:
                    self._system_proxy.restore()
                touched_system = True
            atomic_write(DATA/'nodes.json', json.dumps({
                'schema_version': 2, 'nodes': snapshot, 'settings': candidate_settings
            }, ensure_ascii=False, indent=2))
        def task():
            nonlocal staged_random
            try:
                # 先切换 API。绑定失败时可以保留仍在服务的核心和连接。
                if self.api_enabled and (self.api is None or self.api.host!=new_listen):
                    self.rebind_api(new_listen)
                if self.api:
                    reserved.add(self.api.port)
                if self._network_runtime and new_settings and 'random_port' in new_settings:
                    if random_port in reserved:
                        raise ValueError(f'随机端口 {random_port} 与已有端口冲突。')
                    if not old_random or old_random.port != random_port:
                        staged_random = RandomProxy(random_port)
                if staged_random or old_random:
                    reserved.add((staged_random or old_random).port)
                self.core.desktop = None
                if state['key']:
                    requested = candidate_settings.get('desktop_port', 7891)
                    old_port = previous_desktop['port'] if previous_desktop else None
                    reusable = old_port if self.core.ready() else None
                    port = desktop_port_for(requested, reserved, lambda p: p == reusable or port_free(p),
                                            previous=old_port if requested == self.settings.get('desktop_port', 7891) else None)
                    self.core.desktop = dict(key=state['key'], port=port,
                                             mode=candidate_settings.get('desktop_mode', 'rule'),
                                             rules=candidate_settings.get('desktop_rules', []),
                                             tun=self._tun_alias if state['tun'] else None)
                self.core.direct_entries=new_direct
                self.core.proxy_auth = new_auth
                self.core.listen=new_listen; self.core.start(snapshot, commit=commit)
            except Exception as exc:
                if staged_random:
                    staged_random.close()
                try:
                    self.core.desktop = previous_desktop
                    self.core.proxy_auth = previous_auth
                    self.core.direct_entries=previous_direct; self.core.listen=previous_listen
                    if self.api_enabled and (self.api is None or self.api.host!=previous_listen): self.rebind_api(previous_listen)
                    if touched_system:
                        self._system_proxy.restore()
                        if self._network['win'] and self.core.ready() and previous_desktop:
                            self._system_proxy.enable(previous_desktop['port'])
                except Exception as rollback:
                    raise ValueError(f'{exc}\n回退未完成：{rollback}') from None
                raise
        def success(_):
            self._network = state
            if staged_random:
                if old_random:
                    old_random.close()
                self._random_proxy = staged_random
            self._restart_count = 0
            self._restart_at = None
            self._stable_since = time.monotonic() if self.core.running() else None
            if new_settings is not None:
                self._commit_access_settings(new_settings)
            self.busy=False; self.update_api_label(); self.listen_button.setText('监听地址 '+new_listen); self.render(); self.notice.setText('端口配置已更新'); self.next_check=time.time()+1 if schedule_check else self.next_check
            self._update_network_indicators()
        w=Worker(task); self.workers.append(w); w.done.connect(success)
        def fail(msg): self.settings['direct_entries']=previous_direct; self.core.direct_entries=previous_direct; self.nodes=old; self.settings['listen']=previous_listen; self.core.listen=previous_listen; self.update_api_label(); self.failure(msg)
        w.failed.connect(fail); w.finished.connect(lambda:self.workers.remove(w)); w.start()
    def more(self, key):
        """显示必填字符串 key 对应节点的操作菜单。可能打开编辑或确认弹窗，无返回值。"""
        node = self.find(key)
        if not node:
            return
        menu = QMenu(self)
        enabled = node['enabled']
        toggle = menu.addAction(icon('pause' if enabled else 'play'), '停用' if enabled else '启动')
        port = menu.addAction(icon('number'), '修改本地端口')
        rename = menu.addAction(icon('pencil'), '重命名')
        menu.addSeparator()
        remove = menu.addAction(icon('trash', 'red'), '删除节点')
        action = menu.exec(self.cursor().pos())
        if self.busy or self.checking:
            return
        if action == toggle:
            self.set_enabled(not enabled, [key])
        elif action == port:
            self._edit_node_port(node)
        elif action == rename:
            self._rename_node(node)
        elif action == remove:
            self.delete_selected([key])

    def _edit_node_port(self, node):
        dialog = DesignDialog(self, '修改本地端口', 'number')
        dialog.resize(336, 190)
        dialog.content.addWidget(label(node['name'], 'sectionTitle'))
        value = QSpinBox()
        value.setRange(1024, 65535)
        value.setValue(node['port'])
        form = QFormLayout()
        form.addRow(label('本地端口', 'formLabel'), value)
        dialog.content.addLayout(form)
        dialog.content.addWidget(label('可用范围 1024–65535。'))
        error = callout('该端口已被占用。请换一个端口。', 'red', 'error')
        error.hide()
        dialog.content.addWidget(error)

        def validate():
            port = value.value()
            if port != node['port'] and (any(n['port'] == port for n in self.nodes)
                                         or not port_free(port, self.core.listen)):
                self._field_error(value, error)
                return
            dialog.accept()

        value.valueChanged.connect(lambda _: self._field_error(value, error, False))
        dialog.footer('保存端口', validate, 'save')
        value.setFocus()
        value.selectAll()
        if dialog.exec() == QDialog.Accepted and value.value() != node['port'] and not (self.busy or self.checking):
            old = copy.deepcopy(self.nodes)
            node['port'] = value.value()
            self.apply(old)

    def _rename_node(self, node):
        dialog = DesignDialog(self, '重命名节点', 'pencil')
        dialog.resize(336, 170)
        field = QLineEdit(node['name'])
        form = QFormLayout()
        form.addRow(label('节点名称', 'formLabel'), field)
        dialog.content.addLayout(form)
        dialog.content.addWidget(label('旗帜和按出口识别的地名作为显示前缀。', wrap=True))
        dialog.footer('保存名称', dialog.accept, 'save')
        field.selectAll()
        field.setFocus()
        if dialog.exec() == QDialog.Accepted and field.text().strip() and not (self.busy or self.checking):
            node['name'] = field.text().strip()
            if node['status'] == '在线':
                self._queue_location(node)
            self.save()
            self.render()

    def delete_selected(self, keys=None):
        """确认后删除并重载端口。keys 可选节点 key 列表，默认使用勾选项，无返回值。"""
        if self.busy or self.checking:
            return
        keys = keys if isinstance(keys, list) else self.selected()
        if not keys:
            return
        dialog = DesignDialog(self, '删除节点', 'trash', tone='red')
        dialog.resize(366, 170)
        dialog.content.addWidget(label(f'删除选中的 {len(keys)} 个节点并释放本地端口？', 'small', wrap=True))
        dialog.content.addWidget(callout('使用这些端口的连接将断开。', 'amber', 'alert'))
        dialog.footer(f'删除 {len(keys)} 个节点', dialog.accept, 'trash', danger=True)
        if dialog.exec() == QDialog.Accepted and not (self.busy or self.checking):
            old = copy.deepcopy(self.nodes)
            self.nodes = [n for n in self.nodes if n['key'] not in keys]
            self.apply(old, schedule_check=False)

    def _check_row(self, key):
        if self.busy or self.checking:
            return
        scroll = self.table.verticalScrollBar()
        position = scroll.value()
        for row in range(self.table.rowCount()):
            if self.table.item(row, 0).data(Qt.UserRole) == key:
                self.table.setCurrentCell(row, 3)
                scroll.setValue(position)
                break
        self.check([key])
        self.table.doItemsLayout()
        scroll.setValue(position)

    def check(self,keys=None,all_nodes=False):
        """异步检测启用的节点，无返回值。keys 可选节点 key 列表，默认检测表格当前范围。

        all_nodes 可选布尔值，默认 False；True 时包含未通过筛选的节点。
        仅检测期间显示进度条。完成后收起进度条并保存状态，在线且无地名的节点另行定位。
        """
        if self.busy or self.checking: return
        order=[self.table.item(r,0).data(Qt.UserRole) for r in range(self.table.rowCount())]
        if all_nodes: order.extend(n['key'] for n in self.nodes if n['key'] not in order)
        targets=[copy.deepcopy(self.find(key)) for key in order if self.find(key)['enabled'] and (keys is None or key in keys)]
        target = self.settings.get('probe_target', 'cloudflare')
        if target == 'custom' and self.settings.get('probe_url'):
            url, statuses = self.settings['probe_url'], (200, 204)
        else:
            _, url, statuses = PROBE_TARGETS.get(target, PROBE_TARGETS['cloudflare'])
        for n in targets:
            n.update(_probe_host=self.client_host(), _probe_auth=self.core.proxy_auth,
                     _probe_url=url, _probe_statuses=statuses)
        if not targets: self.notice.setText('没有已启用的节点'); return
        self.checking=True; self.checked_count=0; self.check_total=len(targets)
        self.progress.setRange(0,len(targets)); self.progress.setValue(0); self.progress.setFormat('正在检测'); self.progress.show()
        self.detect.setText('正在检测…'); self.detect.setEnabled(False); self.notice.setText(f'正在检测 0 / {len(targets)} 个节点…')
        w=ProbeWorker(targets,self.concurrency.value()); self.workers.append(w); w.started_node.connect(self.probe_started); w.result.connect(self.probe_result)
        def done(_):
            self.checking=False; self.settings['last_check_finished']=time.time(); self.last_check=time.strftime('%H:%M:%S'); self.next_check=time.time()+self.interval.value()*60
            self.progress.hide()
            self.detect.setText('立即检测')
            self.detect.setEnabled(True)
            self.save(); self.render(); self.notice.setText(f'检测完成，共 {self.checked_count} 个节点')
        w.done.connect(done); w.failed.connect(self.failure); w.finished.connect(lambda:self.workers.remove(w)); w.start()
    def probe_started(self, key):
        """标记必填节点 key 已开始检测，无返回值。此时不查询出口位置。"""
        node = self.find(key)
        if node:
            node.update(status='正在检测', delay=None)
            self.refresh_probe_row(node)

    def probe_result(self, result):
        """接收必填 (节点 key, 状态, 延迟毫秒或 None)，更新 UI 并安排符合条件的定位。"""
        key, status, delay = result
        node = self.find(key)
        if node:
            node.update(status=status, delay=delay, checked=time.strftime('%H:%M:%S'),
                        checked_at=datetime.now().astimezone().isoformat(timespec='seconds'))
            if status == '在线':
                self._queue_location(node)
            self.refresh_probe_row(node)
        self._update_random_targets()
        self.checked_count += 1
        self.progress.setValue(self.checked_count)
        self.notice.setText(f'正在检测 {self.checked_count} / {self.check_total} 个节点…')

    def _location_key(self, node):
        # 订阅更新可能沿用节点 key 和端口。配置变化后禁止复用旧出口结果。
        return (node['key'], node['port'], self.core.listen,
                json.dumps(node.get('mihomo_proxy', {}), sort_keys=True, ensure_ascii=False))

    def _queue_location(self, node):
        if self._closing or not self.core.ready() or not node['enabled'] or REGIONS.from_name(node['name']):
            return
        key = self._location_key(node)
        cached = self._geo_cache.get(node['key'])
        if key in self._geo_pending or (cached and cached[0] == key and cached[2] > time.monotonic()):
            return
        # 明确直连定位域名时不能使用同一个入口查询，否则会把直连 IP 误当成节点出口。
        if any(entry.get('enabled', True) and entry.get('address', '').lower().rstrip('.') == LOOKUP_HOST
               for entry in self.core.direct_entries):
            self._geo_cache[node['key']] = (key, None, time.monotonic() + GEO_FAILURE_TTL)
            return
        proxy_url = node_proxy_url(node['port'], self.client_host(), self.core.proxy_auth)
        self._geo_queue.append((self._geo_generation, key, proxy_url))
        self._geo_pending.add(key)
        self._start_location_jobs()

    def _start_location_jobs(self):
        # 出口服务独立限流，慢响应不会占用健康检测线程或影响延迟统计。
        while (self._geo_queue and len(self._geo_workers) < GEO_CONCURRENCY
               and not self._closing and not self.busy and self.core.ready()):
            generation, key, proxy_url = self._geo_queue.popleft()
            node = self.find(key[0])
            if not node or not node['enabled'] or node['status'] != '在线' or self._location_key(node) != key:
                self._geo_pending.discard(key)
                continue
            worker = Worker(lambda g=generation, k=key, url=proxy_url: (g, k, lookup_exit_region(url)))
            self._geo_workers.add(worker)
            self.workers.append(worker)
            worker.done.connect(self._location_result)
            worker.failed.connect(lambda _, g=generation, k=key: self._location_result((g, k, None)))
            worker.finished.connect(lambda w=worker: self._location_finished(w))
            worker.start()

    def _location_finished(self, worker):
        self._geo_workers.remove(worker)
        self.workers.remove(worker)
        self._start_location_jobs()

    def _location_result(self, result):
        generation, key, code = result
        if generation != self._geo_generation or self._closing:
            return
        self._geo_pending.discard(key)
        node = self.find(key[0])
        if not node or not node['enabled'] or REGIONS.from_name(node['name']) or self._location_key(node) != key:
            return
        code = code if code and REGIONS.name(code) else None
        ttl = GEO_SUCCESS_TTL if code else GEO_FAILURE_TTL
        self._geo_cache[node['key']] = (key, code, time.monotonic() + ttl)
        if self.search.text().strip():
            self.render()
        else:
            self.refresh_probe_row(node)

    def _invalidate_location_jobs(self):
        self._geo_generation += 1
        self._geo_queue.clear()
        self._geo_pending.clear()
        keys = {node['key'] for node in self.nodes}
        self._geo_cache = {key: entry for key, entry in self._geo_cache.items() if key in keys}

    def refresh_probe_row(self, node):
        """更新必填节点字典对应的状态、延迟、时间和出口显示，无返回值。"""
        active = self._network['key'] if self._network['win'] else None
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            if self.table.item(row, 0).data(Qt.UserRole) != node['key']:
                continue
            self._set_identity(self.table.item(row, 3), node, node['key'] == active)
            state = self.table.item(row, 5)
            state.setText(node['status'])
            state.setData(STATUS_ROLE, node['status'])
            latency = self.table.item(row, 6)
            latency.setText(f"{node['delay']} ms" if node.get('delay') is not None else '—')
            latency.setForeground(QColor('#147642' if node.get('delay') is not None else INK))
            latency.setFont(_strong_font(self.table.font()) if node.get('delay') is not None else self.table.font())
            stamp = self.table.item(row, 7)
            stamp.setText(node.get('checked') or '—')
            stamp.setToolTip(stamp.text())
            break
        self.table.blockSignals(False)
        self._update_counters()
        if self.current() is node:
            self.details()

    def rebind_api(self,address):
        old_api=self.api; self.api=None
        if old_api: old_api.close()
        self.api=ApiServer(self.api_bridge,reserved={n['port'] for n in self.nodes},
                           host=address,token=self.active_api_token)
    def update_api_label(self):
        """按当前本地 API 是否运行刷新端口和提示文字，无参数、无返回值。"""
        if self.api:
            self.api_label.setText(f'API {self.api.port}')
            self.api_label.setToolTip(f'监听 {self.api.host}:{self.api.port} · 点击复制本机访问地址；监听所有网卡时，其他机器使用本机局域网 IP')
        elif self.api_enabled: self.api_label.setText('API 未启动')
    def copy_api(self):
        if self.api: self.copied(f'http://{self.client_host()}:{self.api.port}')
    def api_request(self,action):
        if action=='nodes':
            available=[]; unavailable=[]
            for n in self.nodes:
                good=n['status']=='在线'
                node={'id':n['key'],'port':n['port'],'node':f"{n['server']}:{n['server_port']}",'name':n['name'],'protocol':n['protocol'].upper(),'status':n['status'],'latency_ms':n.get('delay'),'last_checked_at':n.get('checked_at'),'enabled':n.get('enabled',False),'proxy_url':f"http://{self.client_host()}:{n['port']}"}
                (available if good else unavailable).append(node)
            def key(n): return (n['latency_ms'] is None,n['latency_ms'] if n['latency_ms'] is not None else 0,n['port'])
            return 200,{'available_nodes':sorted(available,key=key),'unavailable_nodes':sorted(unavailable,key=key),'checking':self.checking,'listen_address':self.settings.get('listen','127.0.0.1')}
        if self.checking: return 409,{'code':'checking','message':'正在检测'}
        elapsed=time.time()-self.settings.get('last_check_finished',0)
        if elapsed<30: return 429,{'code':'cooldown','message':'距离上次检测不足30秒','retry_after_seconds':max(1,math.ceil(30-elapsed))}
        if self.busy: return 409,{'code':'busy','message':'正在更新代理端口'}
        if not self.core.running() or not any(n.get('enabled') for n in self.nodes): return 409,{'code':'no_active_nodes','message':'没有已启用的节点'}
        self.check(all_nodes=True)
        return 202,{'code':'started','message':'开始检测','node_count':self.check_total}
    def _retry_core(self):
        if not self.busy and not self.checking and not self._closing:
            self.apply(copy.deepcopy(self.nodes))

    def _restart_core_when_due(self, now):
        delays = (1, 3, 8)
        if not self.core.can_restart() or self._restart_count >= len(delays):
            self._restart_at = None
            return
        if self._restart_at is None:
            self._restart_at = now + delays[self._restart_count]
            self.notice.setText(f'核心已退出，{delays[self._restart_count]} 秒后尝试恢复原端口')
            return
        if now < self._restart_at or self.checking:
            return
        self._invalidate_location_jobs()
        self._restart_count += 1
        self._restart_at = None
        self.busy = True
        self.notice.setText(f'正在恢复 Mihomo（{self._restart_count}/{len(delays)}）…')
        worker = Worker(self.core.restart)
        self.workers.append(worker)

        def recovered(_):
            self.busy = False
            self._stable_since = time.monotonic()
            for node in self.nodes:
                if node['enabled']:
                    node.update(status='未检测', delay=None, checked='', checked_at=None)
            self.render()
            self.next_check = time.time() + 1
            self.notice.setText('核心已恢复，继续使用原端口')

        def failed(_):
            self.busy = False
            if self._restart_count >= len(delays):
                self.notice.setText('自动恢复次数已用完，请查看 core.log 或点击「重试核心」')

        worker.done.connect(recovered)
        worker.failed.connect(failed)
        worker.finished.connect(lambda: self.workers.remove(worker))
        worker.start()

    def tick(self):
        """更新核心状态和定时任务，无参数、无返回值，可启动后台任务。"""
        if self._closing:
            if not self.workers:
                self.close()
            return
        if self._geo_queue:
            self._start_location_jobs()
        now_mono = time.monotonic()
        running = self.core.running()
        enabled = any(n['enabled'] for n in self.nodes)
        if running and not self.busy:
            if self._network['win']:
                try:
                    if not self._system_proxy.owns():
                        self._system_proxy.restore()
                        self._network['win'] = False
                        self.render()
                        self.notice.setText('系统代理已由其他程序修改')
                except (OSError, ValueError) as exc:
                    self.notice.setText(f'系统代理状态读取失败：{exc}')
            if self._stable_since is not None and now_mono - self._stable_since >= 60:
                # 短时间反复崩溃共享同一重试预算，稳定运行一分钟后恢复预算。
                self._restart_count = 0
        elif not self.busy and enabled:
            self._stable_since = None
            if self._network['win']:
                try:
                    self._system_proxy.restore()
                    self._network['win'] = False
                    self.render()
                except (OSError, ValueError) as exc:
                    self.notice.setText(f'恢复系统代理失败：{exc}')
            if not self.checking and any(n['enabled'] and n['status'] != '连接失败' for n in self.nodes):
                for node in self.nodes:
                    if node['enabled']:
                        node.update(status='连接失败', delay=None)
                self.render()
            self._restart_core_when_due(now_mono)
        ready = self.core.ready()
        status = ('核心运行中' if ready else '核心更新中' if self.busy
                  else '等待恢复' if self._restart_at is not None else '核心未就绪' if enabled else '核心未启动')
        self.core_label._tone = 'green' if ready else 'neutral'
        self.core_label.caption(status)
        self._update_network_indicators()
        self.retry_core_button.setVisible(enabled and not running and not self.busy
                                          and not self.checking and self._restart_at is None)
        remain=max(0,int(self.next_check-time.time())); self.clock.setText(f'上次检测 {self.last_check} · '+(f'下次检测 {remain//60:02d}:{remain%60:02d}' if self.auto.isChecked() else '自动检测已关闭'))
        if not self.busy and not self.checking and not QApplication.activeModalWidget():
            now = time.time()
            due = [source['id'] for source in self.settings['subscriptions']
                   if source['interval'] and now - source['last_attempt'] >= source['interval'] * 60]
            if due:
                self._refresh_subscriptions(due, automatic=True)
            elif self.auto.isChecked() and remain == 0 and running:
                self.check()
        for b in self.mutations: b.setEnabled(not self.busy and not self.checking)
    def closeEvent(self,event):
        """处理必填 Qt 关闭事件 event，收尾后停止核心并保存配置，无返回值。"""
        if self.tray and not self._exit_requested:
            self.hide()
            event.ignore()
            return
        if self.workers:
            self._invalidate_location_jobs()
            self._closing = True
            for worker in self.workers:
                if isinstance(worker, ProbeWorker):
                    worker.cancel_pending()
            self.centralWidget().setEnabled(False)
            self.notice.setText('正在结束后台任务，完成后自动退出')
            event.ignore()
            return
        try:
            self._system_proxy.restore()
            self.core.stop()
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            self._closing = False
            self.centralWidget().setEnabled(True)
            self._show_window()
            show_notice(self, '网络设置未完全恢复', f'{exc}\n请关闭相关占用后再次退出。')
            event.ignore()
            return
        if self._random_proxy:
            self._random_proxy.close()
        if self.api:
            self.api.close()
        if self.tray:
            self.tray.hide()
        self.save()
        event.accept()

if __name__=='__main__':
    import ctypes
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('LocalProxyManager.Desktop')
    app = QApplication(sys.argv)
    configure_application(app)
    migrate_data(); lock=QLockFile(str(DATA/'app.lock')); lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        show_notice(None, '程序已在运行', '可从任务栏或系统托盘打开已运行的窗口。', 'blue')
        sys.exit(0)
    window=Window(); window.show(); sys.exit(app.exec())



