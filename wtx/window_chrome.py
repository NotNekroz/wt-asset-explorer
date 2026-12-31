"""Frameless window chrome: custom FlightDesk title bar, soft drop-shadow shell, edge resize grips, and dark palette."""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontDatabase, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QWidget,
)

from wtx.icons import svg_icon, svg_pixmap


def _icon_font_family() -> str | None:
    try:
        fams = set(QFontDatabase.families())
    except Exception:
        return None
    for f in ("Segoe Fluent Icons", "Segoe MDL2 Assets"):
        if f in fams:
            return f
    return None


class TitleBar(QWidget):
    """FlightDesk top header (#141715): WT logo + brand + Settings / Output Folder + window buttons."""

    def __init__(self, win: QMainWindow, on_settings, on_outdir):
        super().__init__()
        self._win = win
        self._fam = _icon_font_family()
        self.setObjectName("titlebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(52)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(18, 0, 0, 0)
        lay.setSpacing(12)

        logo = QLabel()
        logo.setPixmap(svg_pixmap("wt_logo", size=24))
        lay.addWidget(logo)

        brand = QLabel("WAR THUNDER")
        brand.setObjectName("brandTitle")
        lay.addWidget(brand)

        sep = QFrame()
        sep.setObjectName("brandSep")
        sep.setFixedHeight(18)
        lay.addWidget(sep)

        sub = QLabel("Vehicle & Loadout Explorer")
        sub.setObjectName("brandSub")
        lay.addWidget(sub)

        lay.addStretch(1)

        self.btn_settings = QPushButton(" Settings")
        self.btn_settings.setObjectName("headerBtn")
        self.btn_settings.setIcon(svg_icon("gear", "#c9cac4", 16))
        self.btn_settings.setIconSize(QSize(16, 16))
        self.btn_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_settings.clicked.connect(on_settings)
        lay.addWidget(self.btn_settings)

        self.btn_outdir = QPushButton(" Output Folder")
        self.btn_outdir.setObjectName("headerBtn")
        self.btn_outdir.setIcon(svg_icon("folder", "#c9cac4", 16))
        self.btn_outdir.setIconSize(QSize(16, 16))
        self.btn_outdir.setToolTip("Open the output folder set in Settings")
        self.btn_outdir.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_outdir.clicked.connect(on_outdir)
        lay.addWidget(self.btn_outdir)

        sep2 = QFrame()
        sep2.setObjectName("brandSep")
        sep2.setFixedHeight(18)
        lay.addWidget(sep2)

        self.btn_min = self._button("\uE921", "\u2013", "winbtn", "Minimize")
        self.btn_max = self._button("\uE922", "\u25A1", "winbtn", "Maximize")
        self.btn_close = self._button("\uE8BB", "\u2715", "winclose", "Close")
        self.btn_min.clicked.connect(win.showMinimized)
        self.btn_max.clicked.connect(self.toggle_max)
        self.btn_close.clicked.connect(win.close)

        cap_wrap = QHBoxLayout()
        cap_wrap.setContentsMargins(0, 0, 0, 0)
        cap_wrap.setSpacing(0)
        for b in (self.btn_min, self.btn_max, self.btn_close):
            cap_wrap.addWidget(b)
        lay.addLayout(cap_wrap)

    def _button(self, glyph: str, fallback: str, name: str, tip: str) -> QPushButton:
        b = QPushButton(glyph if self._fam else fallback)
        b.setObjectName(name)
        b.setToolTip(tip)
        b.setFixedSize(44, 52)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if self._fam:
            b.setStyleSheet(f"font-family:'{self._fam}'; font-size:10px;")
        return b

    def toggle_max(self):
        if self._win.isMaximized():
            self._win.showNormal()
        else:
            self._win.showMaximized()

    def sync(self):
        if self._win.isMaximized():
            self.btn_max.setText("\uE923" if self._fam else "\u2750")
            self.btn_max.setToolTip("Restore")
        else:
            self.btn_max.setText("\uE922" if self._fam else "\u25A1")
            self.btn_max.setToolTip("Maximize")

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            h = self._win.windowHandle()
            if h is not None:
                h.startSystemMove()
                e.accept()
                return
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.toggle_max()
            e.accept()
        else:
            super().mouseDoubleClickEvent(e)


class ShadowShell(QWidget):
    """Transparent outer widget of the frameless window; paints a soft drop shadow in its PAD-px margin."""

    PAD = 10
    RADIUS = 6

    def paintEvent(self, e):
        if self.window().isMaximized():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pad = self.PAD
        for i in range(pad):
            a = int(70 * ((i + 1) / pad) ** 2)
            p.setPen(QPen(QColor(0, 0, 0, a), 1))
            r = QRectF(self.rect().adjusted(i, i + 2, -i, -i + 2)).adjusted(0.5, 0.5, -0.5, -0.5)
            p.drawRoundedRect(r, self.RADIUS + pad - i, self.RADIUS + pad - i)
        p.end()


class EdgeGrip(QWidget):
    """Invisible resize border along each edge/corner of the frameless window."""

    SIZE = ShadowShell.PAD

    def __init__(self, edges, cursor, kind: str):
        super().__init__()
        self._edges = edges
        self.setCursor(cursor)
        if kind == "h":
            self.setFixedHeight(self.SIZE)
        elif kind == "v":
            self.setFixedWidth(self.SIZE)
        else:
            self.setFixedSize(self.SIZE, self.SIZE)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            h = self.window().windowHandle()
            if h is not None:
                h.startSystemResize(self._edges)
                e.accept()
                return
        super().mousePressEvent(e)


def _dark_fallback(app: QApplication) -> None:
    app.setStyle("Fusion")
    p = QPalette()
    p.setColor(QPalette.ColorRole.Window, QColor(29, 32, 31))
    p.setColor(QPalette.ColorRole.WindowText, QColor(238, 234, 225))
    p.setColor(QPalette.ColorRole.Base, QColor(23, 26, 24))
    p.setColor(QPalette.ColorRole.AlternateBase, QColor(34, 37, 34))
    p.setColor(QPalette.ColorRole.Text, QColor(238, 234, 225))
    p.setColor(QPalette.ColorRole.Button, QColor(41, 45, 42))
    p.setColor(QPalette.ColorRole.ButtonText, QColor(238, 234, 225))
    p.setColor(QPalette.ColorRole.Highlight, QColor(72, 53, 42))
    p.setColor(QPalette.ColorRole.HighlightedText, QColor(255, 185, 149))
    p.setColor(QPalette.ColorRole.PlaceholderText, QColor(127, 133, 123))
    app.setPalette(p)
