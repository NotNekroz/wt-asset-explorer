"""Reusable Qt widgets, background job plumbing, log console, asset picker dialog, and sidebar delegate."""

from __future__ import annotations

import re
import traceback

from PySide6.QtCore import QObject, QRect, QRunnable, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
)

from wtx.assets import AssetRef


def safe_name(s: str) -> str:
    """Convert a display name or ID into a Windows-safe directory name."""
    clean_name = re.sub(r'[\\/:*?"<>|]', "_", str(s)).strip(" ._")
    return clean_name or "unnamed"


class Bridge(QObject):
    line = Signal(str, int)  # text, kind
    progress = Signal(int, int)


class TeeStream:
    def __init__(self, bridge: Bridge, original, kind: int):
        self._bridge, self._orig, self._kind, self._buf = bridge, original, kind, ""

    def write(self, text: str):
        if self._orig:
            try:
                self._orig.write(text)
            except Exception:
                pass
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self._bridge.line.emit(line.rstrip(), self._kind)

    def flush(self):
        if self._orig:
            try:
                self._orig.flush()
            except Exception:
                pass


class _JobSignals(QObject):
    done = Signal(object)
    failed = Signal(str)


class Job(QRunnable):
    def __init__(self, fn):
        super().__init__()
        self.setAutoDelete(False)
        self.fn = fn
        self.signals = _JobSignals()

    def run(self):
        try:
            result = self.fn()
        except Exception:
            self.signals.failed.emit(traceback.format_exc())
            return
        self.signals.done.emit(result)


class Console(QPlainTextEdit):
    def __init__(self):
        super().__init__()
        self.setObjectName("logConsole")
        self.setReadOnly(True)
        self.setMaximumBlockCount(30000)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        font = QFont("Cascadia Mono")
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPointSize(9)
        self.setFont(font)
        self._fmt = {}
        for kind, color in {0: "#cccccc", 1: "#f9f1a5", 2: "#f14c4c", 3: "#ffb995"}.items():
            f = QTextCharFormat()
            f.setForeground(QColor(color))
            self._fmt[kind] = f

    def add(self, text: str, kind: int = 0):
        self.add_batch([(text, kind)])

    def add_batch(self, items: list[tuple[str, int]]):
        """Append many log lines in one QTextCursor edit block so high-volume logs never freeze the UI."""
        if not items:
            return
        bar = self.verticalScrollBar()
        stick = bar.value() >= bar.maximum() - 4
        cur = QTextCursor(self.document())
        cur.movePosition(QTextCursor.MoveOperation.End)
        cur.beginEditBlock()
        is_empty = self.document().isEmpty()
        for text, kind in items:
            if kind == 0:
                head = text[:30]
                if "[E]" in head:
                    kind = 2
                elif "[W]" in head:
                    kind = 1
            if not is_empty:
                cur.insertBlock()
            else:
                is_empty = False
            cur.insertText(text, self._fmt.get(kind, self._fmt[0]))
        cur.endEditBlock()
        if stick:
            bar.setValue(bar.maximum())


class AssetPicker(QDialog):
    """Manual fallback picker when automatic model matching finds no candidates."""

    def __init__(self, parent, models: list[AssetRef], title: str, prefill: str):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(640, 480)
        self._models = models
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        lay.addWidget(
            QLabel(
                "No 3D model was matched automatically. Search the game's model"
                " list and pick one.\nYour choice is remembered for next time."
            )
        )
        self.search = QLineEdit(prefill)
        self.search.setPlaceholderText("Search model or .grp name...")
        self.search.textChanged.connect(self._refill)
        lay.addWidget(self.search)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda _i: self.accept())
        lay.addWidget(self.list, 1)
        self.info = QLabel()
        self.info.setObjectName("muted")
        lay.addWidget(self.info)
        box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay.addWidget(box)
        self._refill()

    def _refill(self):
        q = self.search.text().strip().lower()
        self.list.clear()
        shown = 0
        total = 0
        for r in self._models:
            if q and q not in r.name.lower() and q not in r.grp.lower():
                continue
            total += 1
            if shown < 400:
                it = QListWidgetItem(f"{r.name}    [{r.kind}]    {r.grp_file}")
                it.setData(Qt.ItemDataRole.UserRole, r)
                self.list.addItem(it)
                shown += 1
        if self.list.count():
            self.list.setCurrentRow(0)
        self.info.setText(
            f"{total} match(es)"
            + (" - showing the first 400, refine the search" if total > 400 else "")
        )

    def chosen(self) -> AssetRef | None:
        it = self.list.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None


class _VehicleRowDelegate(QStyledItemDelegate):
    """Paints FlightDesk sidebar rows: 1px bottom rule, right-aligned Consolas nation, 4px orange bar when selected."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._name_font: QFont | None = None
        self._nation_font = QFont("Consolas", 9)

    def set_name_font(self, font: QFont) -> None:
        self._name_font = QFont(font)

    def sizeHint(self, option, index):
        s = super().sizeHint(option, index)
        return QSize(s.width(), 34)

    def paint(self, painter: QPainter, option, index):
        painter.save()
        rect: QRect = option.rect
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        if selected:
            painter.fillRect(rect, QColor("#48352a"))
            if index.column() == 0:
                painter.fillRect(rect.left(), rect.top(), 4, rect.height(), QColor("#ff7942"))
        elif hovered:
            painter.fillRect(rect, QColor("#3a3e38"))
        else:
            painter.fillRect(rect, QColor("#222522"))

        painter.fillRect(rect.left(), rect.bottom(), rect.width(), 1, QColor("#343834"))

        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        if index.column() == 0:
            painter.setFont(self._name_font if self._name_font is not None else option.font)
            painter.setPen(QColor("#ffb995" if selected else "#eeeae1"))
            tr = rect.adjusted(16, 0, -6, 0)
            elided = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, tr.width())
            painter.drawText(tr, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)
        else:
            painter.setFont(self._nation_font)
            painter.setPen(QColor("#ffb995" if selected else "#b7bbb1"))
            tr = rect.adjusted(4, 0, -16, 0)
            elided = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, tr.width())
            painter.drawText(tr, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, elided)
        painter.restore()
