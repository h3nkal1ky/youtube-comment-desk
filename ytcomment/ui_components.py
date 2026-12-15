"""Shared Qt presentation helpers; no application business logic."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QBrush
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame,
    QScrollArea, QHeaderView, QAbstractItemView, QTableWidgetItem)
from qfluentwidgets import TableWidget

INK = '#EAF1FF'
MUTED = '#96A7C1'
BLUE = '#69ADFF'
GREEN = '#66D6A7'
AMBER = '#F6C778'
RED = '#FF858E'

STYLES = '''
QWidget#pageRoot { background: #0B111E; }
QFrame#surface { background: #131D2F; border: 1px solid #26344B; border-radius: 15px; }
QFrame#hero { background: #17243A; border: 1px solid #354869; border-radius: 18px; }
QFrame#metric { background: #142037; border: 1px solid #2B3C56; border-radius: 15px; }
QLabel#eyebrow { color: #72B2FA; font: 700 10px 'Segoe UI'; letter-spacing: 1px; }
QLabel#pageTitle { color: #F6F9FF; font: 700 27px 'Segoe UI'; }
QLabel#section { color: #EFF5FF; font: 650 16px 'Segoe UI'; }
QLabel#metricValue { color: #F7FAFF; font: 700 26px 'Segoe UI'; }
QLabel#metricLabel { color: #9AAEC9; font: 500 11px 'Segoe UI'; }
QLabel#description { color: #A9BCD6; font: 400 12px 'Segoe UI'; }
QLabel#small { color: #A7B9D3; font: 400 11px 'Segoe UI'; }
QLabel#footer { color: #B7C9E1; font: 500 11px 'Segoe UI'; }
QSpinBox { color: #E9F1FF; background: #1B2A42; border: 1px solid #304461; border-radius: 7px; padding: 6px; }
QScrollArea { border: none; background: transparent; }
QTableWidget { background: #131D2F; color: #EDF3FD; border: none; outline: none;
               alternate-background-color: #19263A; gridline-color: #24344A; }
QHeaderView::section { background: #1D2B40; color: #AFBFDA; border: none;
                       border-bottom: 1px solid #31425B; padding: 10px; font-weight: 600; }
QTableWidget::item { padding: 7px; }
QTableWidget::item:selected { background: #23476A; color: #FFFFFF; }
QToolTip { background: #253753; color: #EAF1FF; border: 1px solid #506282; padding: 6px; }
'''


def label(text, kind='description', parent=None):
    item = QLabel(str(text), parent)
    item.setObjectName(kind)
    item.setWordWrap(True)
    return item


def vbox(parent, margins=(0, 0, 0, 0), gap=12):
    lay = QVBoxLayout(parent)
    lay.setContentsMargins(*margins)
    lay.setSpacing(gap)
    return lay


def hbox(parent=None, margins=(0, 0, 0, 0), gap=10):
    lay = QHBoxLayout(parent)
    lay.setContentsMargins(*margins)
    lay.setSpacing(gap)
    return lay


def surface(parent=None, name='surface', padding=19, gap=12):
    w = QFrame(parent)
    w.setObjectName(name)
    vbox(w, (padding, padding, padding, padding), gap)
    return w


def page_view(key):
    page = QWidget()
    page.setObjectName(key)
    outer = vbox(page)
    scroll = QScrollArea(page)
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    body = QWidget()
    body.setObjectName('pageRoot')
    body.setStyleSheet(STYLES)
    inner = vbox(body, (27, 24, 27, 24), 17)
    inner.setAlignment(Qt.AlignmentFlag.AlignTop)
    scroll.setWidget(body)
    outer.addWidget(scroll)
    return page, inner


def page_intro(layout, eyebrow, title, subtitle):
    layout.addWidget(label(eyebrow.upper(), 'eyebrow'))
    layout.addWidget(label(title, 'pageTitle'))
    layout.addWidget(label(subtitle, 'description'))


def stat_card(title):
    card = surface(name='metric', padding=16, gap=5)
    card.layout().addWidget(label(title.upper(), 'metricLabel'))
    value = label('—', 'metricValue')
    card.layout().addWidget(value)
    return card, value


def make_table(headers, widths=None, stretch=None):
    table = TableWidget()
    table.setColumnCount(len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    table.setWordWrap(False)
    table.verticalHeader().setDefaultSectionSize(45)
    table.setMinimumHeight(290)
    header = table.horizontalHeader()
    header.setStretchLastSection(False)
    for i, width in enumerate(widths or []):
        table.setColumnWidth(i, width)
    for i in stretch or []:
        header.setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch)
    return table


def table_item(value, color=None, data=None):
    item = QTableWidgetItem(str(value))
    if color:
        item.setForeground(QBrush(QColor(color)))
    if data is not None:
        item.setData(Qt.ItemDataRole.UserRole, data)
    return item

