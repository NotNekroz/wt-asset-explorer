"""Main window: War Thunder Vehicle & Loadout Explorer (FlightDesk military aviation catalogue redesign)."""

from __future__ import annotations

import ctypes
from pathlib import Path
import re
import sys
import traceback

from PySide6.QtCore import (
    QEvent,
    QObject,
    QRect,
    QRectF,
    QSize,
    QRunnable,
    QSettings,
    QStandardPaths,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QFontDatabase,
    QIcon,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStyle,
    QStyledItemDelegate,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

import util.log as dae_log
from vehicle_core.Loadout import LoadoutData
from vehicle_core.VehicleLook import auto_find_wt_path
from wtx import ROOT
from wtx.assets import AssetLibrary, AssetRef
from wtx.banner import VehicleBanner
from wtx.fonts import ensure_game_font, name_symbol_report, register_symbol_font, symbols_first
from wtx.icons import SlashMark, svg_icon, svg_pixmap
from wtx.loadout_panel import LoadoutPanel
from wtx.settings_dialog import SettingsDialog, apply_fast_export, fast_export_default
from wtx.theme import QSS
from wtx.vehicles import (
    VEHICLE_TYPES,
    Vehicle,
    VehicleCatalog,
    find_wt_ext,
    looks_like_wt_dir,
)

APP_NAME = "WT Asset Explorer"
CDN = "https://static.encyclopedia.warthunder.com/images/{}.png"
UA = b"Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/115.0.0.0"


def safe_name(s: str) -> str:
    """Converts a display name or ID into a Windows-safe directory name."""
    clean_name = re.sub(r'[\\/:*?"<>|]', "_", str(s)).strip(" ._")
    return clean_name or "unnamed"


# ---------------------------------------------------------------------------------------- plumbing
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
        for kind, color in {
            0: "#cccccc",
            1: "#f9f1a5",
            2: "#f14c4c",
            3: "#ffb995",
        }.items():
            f = QTextCharFormat()
            f.setForeground(QColor(color))
            self._fmt[kind] = f

    def add(self, text: str, kind: int = 0):
        if kind == 0:
            if "[E]" in text[:30]:
                kind = 2
            elif "[W]" in text[:30]:
                kind = 1
        bar = self.verticalScrollBar()
        stick = bar.value() >= bar.maximum() - 4
        cur = QTextCursor(self.document())
        cur.movePosition(QTextCursor.MoveOperation.End)
        if not self.document().isEmpty():
            cur.insertBlock()
        cur.insertText(text, self._fmt.get(kind, self._fmt[0]))
        if stick:
            bar.setValue(bar.maximum())


class AssetPicker(QDialog):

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
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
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


# ---------------------------------------------------------------------------------------- sidebar delegate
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

        # Subtle bottom hairline between rows (#343834)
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


# What the status line says while the tool works: the first pattern that matches a log line sets it.
_PHASES = [(re.compile(rx, re.I), text) for rx, text in (
    (r"^(unpacking |preparing localization|using cached game data)", "Reading game files..."),
    (r"^(loading cached localizations|reading localization|reading nations)", "Reading game data..."),
    (r"^(indexing weapon files|sorting vehicles|\d+ vehicles found)", "Indexing vehicles..."),
    (r"^scanning content folders", "Scanning model packs..."),
    (r"^indexing \d+ model packs", "Indexing models and textures..."),
    (r"^asset index ready", "Asset index ready"),
    (r"^loading .*\.grp", "Loading model files..."),
    (r"^loading ", "Reading files..."),
    (r"^(model uses \d+ textures|texture pack)", "Building textures..."),
    (r"^reading \w+ '", "Reading model..."),
    (r"^building lod", "Building model..."),
    (r"^writing obj", "Writing OBJ..."),
    (r"^writing gltf", "Writing GLB..."),
    (r"(animtree|animation\(s\)|\.a2d)", "Building animations..."),
    (r"\[weapons\]", "Adding weapon models..."),
    (r"\[skin\]", "Building skin template..."),
)]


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
    """FlightDesk top header (#141715): WT logo + WAR THUNDER | Vehicle & Loadout Explorer + Settings / Output Folder + window buttons."""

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


# ---------------------------------------------------------------------------------------- main window
class MainWindow(QMainWindow):

    def __init__(self, bridge: Bridge):
        super().__init__()
        self.bridge = bridge
        self.settings = QSettings("WTAssetExplorer", "WTAssetExplorer")
        self.cache_root = Path(
            QStandardPaths.writableLocation(
                QStandardPaths.StandardLocation.AppLocalDataLocation
            )
            or (Path.home() / ".wt_asset_explorer")
        )

        self.catalog: VehicleCatalog | None = None
        self.library: AssetLibrary | None = None
        self.current: Vehicle | None = None
        self._busy = 0
        self._jobs: set[Job] = set()
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._preview_token = 0
        self._loadout: LoadoutData | None = None
        self._selection: dict[int, str] = {}
        self.game_dir = ""
        self.out_dir = ""
        self.all_armament = False
        self._status_ctx = ""

        self.setWindowTitle("War Thunder Vehicle & Loadout Explorer")
        self.setWindowFlags(
            Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowMinMaxButtonsHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(1140, 680)
        self.resize(1340, 840)
        icon_path = ROOT / "res" / "icon.ico"
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))

        self._build_ui()
        geo = self.settings.value("geometry")
        if geo is not None:
            self.restoreGeometry(geo)

        self.net = QNetworkAccessManager(self)
        self.net.finished.connect(self._on_preview_reply)

        self._search_timer = QTimer(self, singleShot=True, interval=150)
        self._search_timer.timeout.connect(self._filter_vehicles)

        bridge.line.connect(self._on_log_line)
        bridge.progress.connect(self._on_progress)

        self._startup()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        self.setStyleSheet(QSS)
        shell = ShadowShell()
        self.setCentralWidget(shell)
        grid = QGridLayout(shell)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(0)
        E, C = Qt.Edge, Qt.CursorShape
        self._grips = []
        for row, col, edges, cur, kind in (
            (0, 0, E.TopEdge | E.LeftEdge, C.SizeFDiagCursor, "c"),
            (0, 1, E.TopEdge, C.SizeVerCursor, "h"),
            (0, 2, E.TopEdge | E.RightEdge, C.SizeBDiagCursor, "c"),
            (1, 0, E.LeftEdge, C.SizeHorCursor, "v"),
            (1, 2, E.RightEdge, C.SizeHorCursor, "v"),
            (2, 0, E.BottomEdge | E.LeftEdge, C.SizeBDiagCursor, "c"),
            (2, 1, E.BottomEdge, C.SizeVerCursor, "h"),
            (2, 2, E.BottomEdge | E.RightEdge, C.SizeFDiagCursor, "c"),
        ):
            grip = EdgeGrip(edges, cur, kind)
            self._grips.append(grip)
            grid.addWidget(grip, row, col)

        root = QFrame()
        root.setObjectName("root")
        self._root = root
        grid.addWidget(root, 1, 1)
        grid.setRowStretch(1, 1)
        grid.setColumnStretch(1, 1)

        frame = QVBoxLayout(root)
        frame.setContentsMargins(1, 1, 1, 1)
        frame.setSpacing(0)

        # 1. Top header bar (FlightDesk <header>)
        self.titlebar = TitleBar(self, self._open_settings, self._open_output_folder)
        self.btn_settings = self.titlebar.btn_settings
        self.btn_outdir = self.titlebar.btn_outdir
        frame.addWidget(self.titlebar)

        # 2. Main split body: Left sidebar (280px) + Right main workspace
        split = QSplitter()
        split.setChildrenCollapsible(False)
        split.setHandleWidth(1)
        frame.addWidget(split, 1)

        # --- Left sidebar (<aside>, #222522)
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setMinimumWidth(240)
        sb = QVBoxLayout(sidebar)
        sb.setContentsMargins(0, 0, 0, 0)
        sb.setSpacing(0)

        sb_top = QWidget()
        sbt = QVBoxLayout(sb_top)
        sbt.setContentsMargins(16, 18, 16, 14)
        sbt.setSpacing(8)

        head_row = QHBoxLayout()
        head_row.setSpacing(9)
        head_row.addWidget(SlashMark(16, 12))
        lbl_idx = QLabel("VEHICLE INDEX")
        lbl_idx.setObjectName("secHead")
        head_row.addWidget(lbl_idx)
        head_row.addStretch(1)
        sbt.addLayout(head_row)
        sbt.addSpacing(4)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search vehicles")
        self.search.setClearButtonEnabled(True)
        self.search.setToolTip("Matches the vehicle name or its ID")
        self.search.textChanged.connect(lambda _t: self._search_timer.start())
        sbt.addWidget(self.search)

        flt = QHBoxLayout()
        flt.setSpacing(6)
        self.combo_nation = QComboBox()
        self.combo_nation.setObjectName("filterCombo")
        self.combo_nation.addItem("All Nations")
        self.combo_nation.currentIndexChanged.connect(self._filter_vehicles)
        flt.addWidget(self.combo_nation, 1)

        self.combo_type = QComboBox()
        self.combo_type.setObjectName("filterCombo")
        self.combo_type.addItems(["All Types"] + VEHICLE_TYPES)
        self.combo_type.currentIndexChanged.connect(self._filter_vehicles)
        flt.addWidget(self.combo_type, 1)
        sbt.addLayout(flt)
        sb.addWidget(sb_top)

        # Flat caps header: VEHICLE  ...  NATION
        caps_bar = QFrame()
        caps_bar.setStyleSheet("background:#191c1a; border-top:1px solid #2b2f2b; border-bottom:1px solid #2b2f2b;")
        cl = QHBoxLayout(caps_bar)
        cl.setContentsMargins(16, 9, 16, 9)
        c_left = QLabel("VEHICLE")
        c_left.setStyleSheet("font-family:Consolas,monospace; font-size:10px; font-weight:700; letter-spacing:1.6px; color:#999f94;")
        c_right = QLabel("NATION")
        c_right.setStyleSheet("font-family:Consolas,monospace; font-size:10px; font-weight:700; letter-spacing:1.6px; color:#999f94;")
        cl.addWidget(c_left)
        cl.addStretch(1)
        cl.addWidget(c_right)
        sb.addWidget(caps_bar)

        self.tree = QTreeWidget()
        self.tree.setObjectName("vehicleTree")
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setRootIsDecorated(False)
        self.tree.setIndentation(0)
        self.tree.setMouseTracking(True)
        self._row_delegate = _VehicleRowDelegate(self.tree)
        self.tree.setItemDelegate(self._row_delegate)
        hdr = self.tree.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.tree.setColumnWidth(1, 92)
        self.tree.itemSelectionChanged.connect(self._on_vehicle_selected)
        sb.addWidget(self.tree, 1)

        self.lbl_count = QLabel("0 VEHICLES")
        self.lbl_count.setObjectName("sidebarCount")
        sb.addWidget(self.lbl_count)
        split.addWidget(sidebar)

        # --- Right main area (<main>)
        right = QWidget()
        right.setObjectName("mainPane")
        r = QVBoxLayout(right)
        r.setContentsMargins(0, 0, 0, 0)
        r.setSpacing(0)

        # 2a. Technical-paper nation banner (expands when Loadout rack is hidden)
        self.preview = VehicleBanner()
        r.addWidget(self.preview, 1)

        # 2b. Loadout rack (#262a27, hidden when vehicle has no loadout choices)
        self.grp_loadout = LoadoutPanel()
        self.grp_loadout.message.connect(self._say)
        self.grp_loadout.changed.connect(self._update_summary)
        r.addWidget(self.grp_loadout)

        # 2c. Bottom 4-column equipment / export console (<article>, #1d201f)
        console_bar = QFrame()
        console_bar.setObjectName("consoleBar")
        art = QHBoxLayout(console_bar)
        art.setContentsMargins(0, 18, 0, 18)
        art.setSpacing(0)

        # Column 1: EXPORT PARAMETERS (format dropdown + 2x2 checkboxes)
        col1 = QWidget()
        c1 = QVBoxLayout(col1)
        c1.setContentsMargins(16, 0, 16, 0)
        c1.setSpacing(10)
        h1 = QHBoxLayout()
        h1.setSpacing(8)
        ic_sl = QLabel()
        ic_sl.setPixmap(svg_pixmap("sliders", "#d0d1c8", 15))
        h1.addWidget(ic_sl)
        t1 = QLabel("EXPORT PARAMETERS")
        t1.setObjectName("secHead")
        h1.addWidget(t1)
        h1.addStretch(1)
        c1.addLayout(h1)

        self.combo_format = QComboBox()
        self.combo_format.addItems(["OBJ", "GLB"])
        self.combo_format.setToolTip("OBJ: .obj + .mtl + textures.  GLB: one binary glTF file (animations, loadout models)")
        self.combo_format.currentIndexChanged.connect(lambda _i: self._update_buttons())
        c1.addWidget(self.combo_format)

        chk_grid = QGridLayout()
        chk_grid.setContentsMargins(0, 2, 0, 0)
        chk_grid.setHorizontalSpacing(12)
        chk_grid.setVerticalSpacing(7)
        self.chk_tex = QCheckBox("Textures")
        self.chk_tex.setToolTip("Also export the textures (and the MTL material file for OBJ)")
        self.chk_anim = QCheckBox("Animations")
        self.chk_anim.setToolTip("GLB only: also write the vehicle's .a2d animation (gear, flaps, ...) as glTF animations")
        self.chk_wpn = QCheckBox("Weapon models")
        self.chk_wpn.setToolTip("Put the 3D models of the chosen loadout (missiles, bombs, racks, tanks) on the vehicle's weapon nodes")
        self.chk_internals = QCheckBox("Internal modules")
        self.chk_internals.setToolTip(
            "Also include internal X-Ray modules (_xray) and damage/collision geometry (_collision) aligned under "
            "'internal_modules', filtered by the selected loadout"
        )
        self.chk_hq_cockpit = QCheckBox("HQ cockpit")
        self.chk_hq_cockpit.setToolTip(
            "Also export the high-res aircraft cockpit (_cockpit) as its own separate GLB/OBJ file when the "
            "HQ Cockpits DLC is installed (ignored for vehicles without one)"
        )
        for c in (self.chk_tex, self.chk_anim, self.chk_wpn):
            c.setChecked(True)
        for c in (self.chk_internals, self.chk_hq_cockpit):
            c.setChecked(False)
        for c in (self.chk_tex, self.chk_anim, self.chk_wpn, self.chk_internals, self.chk_hq_cockpit):
            c.setCursor(Qt.CursorShape.PointingHandCursor)
        chk_grid.addWidget(self.chk_tex, 0, 0)
        chk_grid.addWidget(self.chk_anim, 0, 1)
        chk_grid.addWidget(self.chk_wpn, 1, 0)
        chk_grid.addWidget(self.chk_internals, 1, 1)
        chk_grid.addWidget(self.chk_hq_cockpit, 2, 0)
        self.chk_hq_cockpit.hide()
        c1.addLayout(chk_grid)
        c1.addStretch(1)

        # Column 2: CUSTOMIZATION
        col2 = QWidget()
        c2 = QVBoxLayout(col2)
        c2.setContentsMargins(16, 0, 16, 0)
        c2.setSpacing(10)
        t2 = QLabel("CUSTOMIZATION")
        t2.setObjectName("secHead")
        c2.addWidget(t2)
        self.btn_preview = QPushButton(" Preview custom skin\u2026")
        self.btn_preview.setIcon(svg_icon("image", "#eeeae1", 15))
        self.btn_preview.setIconSize(QSize(15, 15))
        self.btn_preview.setToolTip(
            "Pick a custom-skin folder (the one 'Create skin template' wrote, after you painted it) and export the vehicle "
            "as OBJ or GLB (the format selected here) with that skin's textures on it, into its own 'skin_preview_...' folder."
        )
        self.btn_skin = QPushButton(" Create skin template (.blk)")
        self.btn_skin.setIcon(svg_icon("file", "#eeeae1", 15))
        self.btn_skin.setIconSize(QSize(15, 15))
        self.btn_skin.setToolTip(
            "Write a custom-skin folder: the vehicle's _c / _n textures (plus the chosen loadout's weapons if "
            "'Weapon models' is ticked) and the .blk that maps them. Edit the textures, then copy the folder "
            "into War Thunder/UserSkins."
        )
        c2.addWidget(self.btn_preview)
        c2.addWidget(self.btn_skin)
        c2.addStretch(1)

        # Column 3: ARMAMENT
        col3 = QWidget()
        c3 = QVBoxLayout(col3)
        c3.setContentsMargins(16, 0, 16, 0)
        c3.setSpacing(10)
        t3 = QLabel("ARMAMENT")
        t3.setObjectName("secHead")
        c3.addWidget(t3)
        self.combo_loadout = QComboBox()
        self.combo_loadout.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_loadout.setMinimumContentsLength(14)
        self.combo_loadout.setToolTip("The weapon that 'Export Armament' writes")
        self.combo_loadout.currentIndexChanged.connect(self._on_weapon_changed)
        c3.addWidget(self.combo_loadout)
        self.btn_weapon = QPushButton(" Export Armament")
        self.btn_weapon.setIcon(svg_icon("export", "#eeeae1", 15))
        self.btn_weapon.setIconSize(QSize(15, 15))
        c3.addWidget(self.btn_weapon)
        c3.addStretch(1)

        # Column 4: Primary CTA (summary + burnt-orange Export Vehicle)
        col4 = QWidget()
        c4 = QVBoxLayout(col4)
        c4.setContentsMargins(16, 0, 16, 0)
        c4.setSpacing(8)
        c4.addStretch(1)
        self.lbl_summary = QLabel("Vehicle export")
        self.lbl_summary.setObjectName("summary")
        c4.addWidget(self.lbl_summary)
        self.btn_vehicle = QPushButton(" Export Vehicle")
        self.btn_vehicle.setObjectName("primary")
        self.btn_vehicle.setIcon(svg_icon("export", "#1a1b17", 17, stroke=2.0))
        self.btn_vehicle.setIconSize(QSize(17, 17))
        self.btn_vehicle.setMinimumHeight(48)
        c4.addWidget(self.btn_vehicle)
        c4.addStretch(1)

        for bt in (self.btn_weapon, self.btn_vehicle, self.btn_skin, self.btn_preview):
            bt.setCursor(Qt.CursorShape.PointingHandCursor)
            bt.setEnabled(False)

        def _vsep() -> QFrame:
            f = QFrame()
            f.setObjectName("colSep")
            return f

        art.addWidget(col1, 165)
        art.addWidget(_vsep())
        art.addWidget(col2, 125)
        art.addWidget(_vsep())
        art.addWidget(col3, 105)
        art.addWidget(_vsep())
        art.addWidget(col4, 105)
        r.addWidget(console_bar)

        self.btn_vehicle.clicked.connect(self._export_vehicle)
        self.btn_weapon.clicked.connect(self._extract_weapon)
        self.btn_skin.clicked.connect(self._create_skin_template)
        self.btn_preview.clicked.connect(self._preview_custom_skin)
        self.chk_wpn.toggled.connect(lambda _v: self._update_summary())

        split.addWidget(right)
        split.setSizes([285, 1055])
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)

        # 3. Collapsible Log Console (hidden by default)
        self.console = Console()
        self.console.setFixedHeight(170)
        self.console.hide()
        frame.addWidget(self.console)

        # 4. Bottom footer status bar (FlightDesk <footer>, #141715, 33px)
        footer = QWidget()
        footer.setObjectName("footer")
        footer.setFixedHeight(33)
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(18, 0, 14, 0)
        fl.setSpacing(10)

        self._status_dot = QFrame()
        self._status_dot.setFixedSize(7, 7)
        self._status_dot.setStyleSheet("background:#a7cd93; border:none;")
        fl.addWidget(self._status_dot)

        self.status_lbl = QLabel("Starting...")
        self.status_lbl.setObjectName("statusText")
        self.status_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        fl.addWidget(self.status_lbl, 1)

        self.progress = QProgressBar()
        self.progress.setFixedWidth(200)
        self.progress.setTextVisible(False)
        self.progress.hide()
        fl.addWidget(self.progress)

        self.btn_logs = QPushButton("Logs  \u2303")
        self.btn_logs.setObjectName("logs")
        self.btn_logs.setCheckable(True)
        self.btn_logs.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_logs.setToolTip("Show / hide the log panel")
        self.btn_logs.toggled.connect(self._toggle_logs)
        fl.addWidget(self.btn_logs)
        frame.addWidget(footer)

    # ------------------------------------------------------------------ jobs / busy state
    def _say(self, text: str):
        self.bridge.line.emit(text, 3)

    def _run(self, fn, ok, label: str = ""):
        job = Job(fn)
        self._jobs.add(job)
        self._set_busy(+1)

        def finish():
            self._jobs.discard(job)
            self._set_busy(-1)

        def on_ok(res):
            finish()
            ok(res)

        def on_fail(tb):
            finish()
            self.bridge.line.emit(tb.rstrip(), 2)
            self.bridge.line.emit(
                f"[ERROR] {label or 'Task'} failed - see the trace above.", 2
            )
            self._set_dot("#f14c4c")
            self._finish_status(f"{label or 'Task'} failed - open Logs for details")

        job.signals.done.connect(on_ok)
        job.signals.failed.connect(on_fail)
        self._pool.start(job)

    def _set_dot(self, color: str):
        self._status_dot.setStyleSheet(f"background:{color}; border:none;")

    def _set_busy(self, delta: int):
        self._busy = max(0, self._busy + delta)
        busy = self._busy > 0
        self.progress.setVisible(busy)
        if busy:
            self._set_dot("#ff7942")
            if self.progress.maximum() != 0 and self.progress.value() <= 0:
                self.progress.setRange(0, 0)
        else:
            self._set_dot("#a7cd93")
            self.progress.setRange(0, 100)
            self.progress.setValue(0)
        self._update_buttons()

    def _on_progress(self, done: int, total: int):
        if total > 0:
            self.progress.setRange(0, total)
            self.progress.setValue(done)

    def _update_summary(self):
        if not hasattr(self, "lbl_summary"):
            return
        if self._loadout is not None and self.grp_loadout.isVisible() and self.chk_wpn.isChecked():
            filled, _total = self.grp_loadout.counts()
            if filled:
                self.lbl_summary.setText(f"Vehicle + {filled} station{'s' if filled != 1 else ''}")
                return
        self.lbl_summary.setText("Vehicle export")

    def _update_buttons(self):
        ready = (
            self.library is not None
            and self.current is not None
            and self._busy == 0
        )
        self.btn_vehicle.setEnabled(ready)
        self.btn_skin.setEnabled(ready)
        self.btn_preview.setEnabled(ready)
        self.chk_anim.setEnabled(self._is_glb())
        self.combo_loadout.setToolTip(
            "Export all weapons is enabled in Settings — 'Export All Armament' exports every weapon in this list"
            if self.all_armament else
            "The weapon that 'Export Armament' writes"
        )
        self.btn_weapon.setText(" Export All Armament" if self.all_armament else " Export Armament")

        has_weapon = (self._selected_weapon() is not None) or (
            self.all_armament
            and self.combo_loadout.count() > 0
            and self.combo_loadout.itemText(0) != "No mounted weapons found"
        )
        self.btn_weapon.setEnabled(ready and has_weapon)
        self._update_summary()

    def _is_glb(self) -> bool:
        return self.combo_format.currentText() == "GLB"

    def _export_vehicle(self):
        if self._is_glb():
            self._extract_vehicle_gltf()
        else:
            self._extract_vehicle()

    # ------------------------------------------------------------------ startup / loading
    def _startup(self):
        s = self.settings
        self.out_dir = str(s.value("out_dir", str(Path.home() / "Documents" / "WT Exports")))
        game = str(s.value("game_dir", "") or "")
        if not game:
            found = auto_find_wt_path()
            game = str(found) if found else ""
        self.game_dir = game
        self.all_armament = s.value("all_armament", False, type=bool)
        self.fast_export = s.value("fast_export", fast_export_default(), type=bool)
        self.separate_internals = s.value("separate_internals", False, type=bool)
        apply_fast_export(self.fast_export)
        self.grp_loadout.set_use_icons(s.value("loadout_icons", True, type=bool))
        fmt = str(s.value("export_format", "OBJ"))
        self.combo_format.setCurrentIndex(max(0, self.combo_format.findText(fmt)))
        self.chk_tex.setChecked(s.value("opt_tex", True, type=bool))
        self.chk_anim.setChecked(s.value("opt_anim", True, type=bool))
        self.chk_wpn.setChecked(s.value("opt_wpn", True, type=bool))
        self.chk_internals.setChecked(s.value("opt_internals", False, type=bool))
        self.chk_hq_cockpit.setChecked(s.value("opt_hq_cockpit", False, type=bool))
        dae_log.setSink(lambda text, kind: self.bridge.line.emit(text, int(kind)))
        self._say("War Thunder Asset Explorer ready.")
        if game and looks_like_wt_dir(Path(game)):
            self._start_loading()
        else:
            self._say(
                "Open Settings and point 'Game folder' at your War Thunder installation (the folder"
                " that contains aces.vromfs.bin)."
            )
            self._finish_status("Set the game folder in Settings")
            QTimer.singleShot(0, self._open_settings)

    def _open_settings(self):
        dlg = SettingsDialog(
            self, self.game_dir, self.out_dir, self.all_armament, self.grp_loadout.use_icons,
            fast_export=getattr(self, "fast_export", True),
            separate_internals=getattr(self, "separate_internals", False),
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        old_game = self.game_dir
        self.game_dir, self.out_dir = dlg.game_dir(), dlg.out_dir()
        self.all_armament = dlg.all_armament()
        self.separate_internals = dlg.separate_internals()
        self.grp_loadout.set_use_icons(dlg.loadout_icons())
        if dlg.fast_export() != getattr(self, "fast_export", True):
            self._say(
                "Fast export (experimental): "
                + ("on" if dlg.fast_export() else "off")
                + " - applies to the next export."
            )
        self.fast_export = dlg.fast_export()
        apply_fast_export(self.fast_export)
        s = self.settings
        s.setValue("game_dir", self.game_dir)
        s.setValue("out_dir", self.out_dir)
        s.setValue("all_armament", self.all_armament)
        s.setValue("fast_export", self.fast_export)
        s.setValue("separate_internals", self.separate_internals)
        s.setValue("loadout_icons", dlg.loadout_icons())
        self._update_buttons()
        if dlg.reload_mode:
            self._start_loading(use_cache=dlg.reload_mode != "clear")
        elif self.game_dir and self.game_dir != old_game:
            self._start_loading()

    def _open_output_folder(self):
        out = self.out_dir.strip()
        if not out:
            self._say("No output folder set - choose one in Settings.")
            self._open_settings()
            return
        path = Path(out)
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self._say(f"[WARNING] cannot create the output folder {path}: {e}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _toggle_logs(self, on: bool):
        self.console.setVisible(on)
        self.btn_logs.setText("Logs  \u2304" if on else "Logs  \u2303")

    def _on_log_line(self, text: str, kind: int = 0):
        self.console.add(text, kind)
        if self._busy:
            line = text.strip().strip("=").strip()
            if line and kind != 2 and "[warning]" not in line.lower():
                for rx, phase in _PHASES:
                    if rx.search(line):
                        self._set_status(phase, with_ctx=True)
                        break

    def _set_status(self, text: str, with_ctx: bool = False):
        if with_ctx and self._status_ctx:
            text = f"{text} ({self._status_ctx})"
        self.status_lbl.setText(text)

    def _finish_status(self, text: str):
        self._status_ctx = ""
        self._set_status(text)

    def _begin_status(self, name: str, what: str = "Exporting"):
        self._status_ctx = name
        self._set_status(f"{what} {name}...")

    def _start_loading(self, use_cache: bool = True):
        if self._busy:
            self._say("Busy - wait for the current task to finish.")
            return
        game = Path(self.game_dir.strip().strip('"'))
        if not looks_like_wt_dir(game):
            QMessageBox.warning(
                self,
                APP_NAME,
                "That doesn't look like a War Thunder folder:\naces.vromfs.bin was"
                " not found in it.",
            )
            return
        wt_ext = find_wt_ext(ROOT)
        if wt_ext is None:
            p, _ = QFileDialog.getOpenFileName(
                self, "Locate wt_ext_cli.exe", str(ROOT), "wt_ext_cli.exe (*.exe)"
            )
            if not p:
                return
            wt_ext = Path(p)
        self.settings.setValue("game_dir", str(game))

        # reset state
        self.library = self.catalog = self.current = None
        self.tree.clear()
        self.lbl_count.setText("0 VEHICLES")
        self._clear_details()
        say = self._say
        cache_root = self.cache_root

        def work():
            catalog = VehicleCatalog(game, wt_ext, cache_root)
            if not use_cache:
                catalog.clear_cache()
                for f in cache_root.glob("asset_index_*.json"):
                    f.unlink(missing_ok=True)
            catalog.extract(say, use_cache=use_cache)
            font_path = ensure_game_font(game, wt_ext, cache_root, say)
            catalog.scan(say)
            library = AssetLibrary(game, cache_root)
            library.build_index(say, lambda d, t: self.bridge.progress.emit(d, t))
            return catalog, library, font_path

        def ok(res):
            self.catalog, self.library, font_path = res
            if register_symbol_font(QApplication.instance(), font_path):
                sym_font = symbols_first(QFont("Segoe UI", 10))
                self.tree.setFont(sym_font)
                self._row_delegate.set_name_font(sym_font)
                self.status_lbl.setFont(symbols_first(QFont("Segoe UI", 9)))
                self.preview.set_symbol_font_ready(True)
            try:
                rep = name_symbol_report(self.catalog.vehicles)
                (self.cache_root / "name_symbols.txt").write_text("\n".join(rep), encoding="utf-8")
            except Exception:
                pass
            self._fill_nations()
            self._filter_vehicles()
            self._say(
                f"Ready - {len(self.catalog.vehicles)} vehicles. Select one and"
                " extract it."
            )
            self._update_buttons()

            def descs_done(_r):
                say("Material descriptions loaded.")
                self._finish_status("Ready for export" if self.current else "Ready - select a vehicle")

            self._finish_status("Loading material descriptions...")
            self._run(
                lambda: self.library.preload_base_descs(say),
                descs_done,
                "Loading material descriptions",
            )

        say(f"Loading War Thunder data from {game}")
        self._finish_status("Reading game files...")
        self._run(work, ok, "Loading")

    # ------------------------------------------------------------------ vehicle list
    def _fill_nations(self):
        self.combo_nation.blockSignals(True)
        self.combo_nation.clear()
        self.combo_nation.addItem("All Nations")
        self.combo_nation.addItems(self.catalog.nations())
        self.combo_nation.blockSignals(False)

    def _filter_vehicles(self):
        if not self.catalog or not getattr(self.catalog, "vehicles", None):
            return

        nation = self.combo_nation.currentText()
        vtype = self.combo_type.currentText()
        q = self.search.text().strip().lower()
        items = []

        for veh in self.catalog.vehicles:
            v_id = str(veh.id or "").lower()
            v_name = str(veh.name or "").lower()
            v_nation = str(veh.nation or "N/A")
            v_type = str(veh.type or "N/A")

            if nation != "All Nations" and v_nation.lower() != nation.lower():
                continue
            if vtype != "All Types" and v_type.lower() != vtype.lower():
                continue
            if q and not (q in v_id or q in v_id.replace("_", "-") or q in v_name):
                continue

            if v_nation == "N/A" and getattr(veh, "non_techtree", False):
                shown_nation = "Infantry" if veh.type == "Infantry" else "NPC"
            else:
                shown_nation = v_nation
            it = QTreeWidgetItem([
                str(veh.name or "N/A"),
                shown_nation,
            ])
            it.setData(0, Qt.ItemDataRole.UserRole, veh)
            it.setToolTip(0, f"{veh.id}  ({v_type})")
            items.append(it)

        self.tree.setUpdatesEnabled(False)
        self.tree.blockSignals(True)
        self.tree.clear()
        self.tree.addTopLevelItems(items)
        self.tree.blockSignals(False)
        self.tree.setUpdatesEnabled(True)

        self.lbl_count.setText(f"{len(items):,} VEHICLE{'S' if len(items) != 1 else ''}")
        self.current = None
        self._clear_details()

    def _clear_details(self):
        self.combo_loadout.clear()
        self._loadout, self._selection = None, {}
        self.grp_loadout.hide()
        self.chk_hq_cockpit.hide()
        self.preview.set_empty("Select a vehicle to load preview")
        self._update_buttons()

    def _on_vehicle_selected(self):
        sel = self.tree.selectedItems()
        if not sel or not self.catalog:
            return
        veh: Vehicle = sel[0].data(0, Qt.ItemDataRole.UserRole)
        self.current = veh
        if self.library:
            self.library.vehicle_blk = veh.path

        if veh.nation == "N/A" and getattr(veh, "non_techtree", False):
            nation_label = "Infantry" if veh.type == "Infantry" else "Non-Techtree / NPC"
        else:
            nation_label = veh.nation

        asset_text = "-"
        has_hq_cockpit = False
        if self.library:
            refs = self.library.find_vehicle_models(veh.id, veh.model_id)
            if refs:
                asset_text = Path(str(refs[0].grp_file)).name
                has_hq_cockpit = self.library.find_hq_cockpit(refs[0]) is not None
            else:
                asset_text = "Manual pick"
        self.chk_hq_cockpit.setVisible(has_hq_cockpit)

        self.preview.set_vehicle(
            name=veh.name,
            vid=veh.id,
            nation=veh.nation,
            nation_label=nation_label,
            vtype=veh.type,
            asset=asset_text,
        )

        self.combo_loadout.blockSignals(True)
        self.combo_loadout.clear()
        weapons = self.catalog.weapons(veh)
        if weapons:
            for i, (name, w_id) in enumerate(weapons):
                shown = name if name and name != "N/A" else w_id
                self.combo_loadout.addItem(shown, (name, w_id))
                self.combo_loadout.setItemData(i, w_id, Qt.ItemDataRole.ToolTipRole)
        else:
            self.combo_loadout.addItem("No mounted weapons found")
        self.combo_loadout.blockSignals(False)

        self._build_loadout_ui(veh)
        self._load_preview(veh.id)
        self._update_buttons()
        if self._busy == 0 and self.library:
            self._finish_status(f"{veh.name} selected")

    def _selected_weapon(self) -> str | None:
        info = self._selected_weapon_info()
        return info[1] if info else None

    def _selected_weapon_info(self) -> tuple[str, str] | None:
        if not self.combo_loadout.count():
            return None
        data = self.combo_loadout.currentData()
        if isinstance(data, tuple) and len(data) == 2:
            return data
        elif isinstance(data, str):
            return ("N/A", data)
        return None

    def _on_weapon_changed(self):
        self._update_buttons()

    # ------------------------------------------------------------------ loadout
    def _build_loadout_ui(self, veh: Vehicle):
        data = self.catalog.loadout(veh) if self.catalog else None
        self._loadout = data
        try:
            name_for = self.catalog.weapon_display_name if self.catalog else None
            self.grp_loadout.set_data(data, getattr(self.catalog, "icons", None), name_for)
        except Exception as e:
            self._loadout = None
            self.grp_loadout.set_data(None)
            self._say(f"[WARNING] loadout panel skipped: {type(e).__name__}: {e}")
        self._update_summary()

    def _clear_loadout(self):
        self.grp_loadout.clear()

    def _loadout_hidden(self) -> set[str] | None:
        if self._loadout is None or not self.grp_loadout.isVisible():
            return None
        return self._loadout.hidden_nodes(self.grp_loadout.selection())

    def _loadout_hidden_dm(self) -> set[str] | None:
        if self._loadout is None or not self.grp_loadout.isVisible():
            return None
        return self._loadout.hidden_dm_parts(self.grp_loadout.selection()) or None

    def _loadout_mirrored(self) -> set[str] | None:
        if self._loadout is None or not self.grp_loadout.isVisible():
            return None
        try:
            return self._loadout.mirrored_nodes(self.grp_loadout.selection()) or None
        except Exception as e:
            self._say(f"[WARNING] pod mirroring skipped: {type(e).__name__}: {e}")
            return None

    def _loadout_mounts(self):
        if self._loadout is None or not self.grp_loadout.isVisible() or not self.chk_wpn.isChecked():
            return None
        try:
            return self._loadout.mounts(self.grp_loadout.selection()) or None
        except Exception as e:
            self._say(f"[WARNING] weapon models skipped: {type(e).__name__}: {e}")
            return None

    def _loadout_summary(self) -> str:
        return self.grp_loadout.summary()

    # ------------------------------------------------------------------ preview image
    def _load_preview(self, vid: str):
        self._preview_token += 1
        self.preview.show_text("Loading preview...")
        cands = list(
            dict.fromkeys([vid, vid.replace("_", "-"), vid.replace("-", "_")])
        )
        self._request_preview(self._preview_token, cands)

    def _request_preview(self, token: int, cands: list[str]):
        if not cands:
            self.preview.show_text("No Wiki preview available")
            return
        req = QNetworkRequest(QUrl(CDN.format(cands[0])))
        req.setRawHeader(b"User-Agent", UA)
        reply = self.net.get(req)
        reply.setProperty("token", token)
        reply.setProperty("rest", cands[1:])

    def _on_preview_reply(self, reply: QNetworkReply):
        token, rest = reply.property("token"), reply.property("rest") or []
        data = (
            reply.readAll()
            if reply.error() == QNetworkReply.NetworkError.NoError
            else None
        )
        reply.deleteLater()
        if token != self._preview_token:
            return
        if data is not None:
            pm = QPixmap()
            if pm.loadFromData(data) and not pm.isNull():
                self.preview.show_pixmap(pm)
                return
        self._request_preview(token, list(rest))

    # ------------------------------------------------------------------ extraction
    def _out_dir(self) -> Path | None:
        out = self.out_dir.strip().strip('"')
        if not out:
            QMessageBox.information(self, APP_NAME, "Choose an output folder in Settings first.")
            return None
        return Path(out)

    def _pick_asset(self, key: str, title: str, prefill: str) -> AssetRef | None:
        dlg = AssetPicker(self, self.library.all_models(), title, prefill)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        ref = dlg.chosen()
        if ref:
            self.library.remember(key, ref)
        return ref

    def _vehicle_dir(self, veh: Vehicle, out: Path) -> Path:
        display_or_id = veh.name if veh.name and veh.name != "N/A" else veh.id
        nation = veh.nation if veh.nation and veh.nation != "N/A" else "Non-Techtree"
        return (
            out
            / safe_name(nation)
            / safe_name(veh.type)
            / safe_name(display_or_id)
        )

    def _extract_vehicle(self, skin_dir=None):
        veh, lib = self.current, self.library
        if not veh:
            self._say("No vehicle selected in the list.")
            return
        if not lib:
            self._say("Asset library not ready.")
            return
        out = self._out_dir()
        if not out:
            return

        refs = lib.find_vehicle_models(veh.id, veh.model_id)
        if refs:
            ref = refs[0]
            if len(refs) > 1:
                self._say(
                    f"{len(refs)} candidate models; using '{ref.name}'. Others: "
                    + ", ".join(r.name for r in refs[1:4])
                )
        else:
            self._say(
                f"No 3D model matched '{veh.model_id}' / '{veh.id}' automatically."
            )
            ref = self._pick_asset(
                f"vehicle:{veh.id}",
                f"Pick the 3D model for {veh.name}",
                veh.model_id,
            )
            if not ref:
                return
        hide = self._loadout_hidden()
        hide_dm = self._loadout_hidden_dm()
        mounts = self._loadout_mounts()
        mirror = self._loadout_mirrored()
        if hide is not None:
            self._say(f"Loadout: {self._loadout_summary()}")
        dest = self._vehicle_dir(veh, out)
        if skin_dir:
            dest = dest / f"skin_preview_{safe_name(Path(skin_dir).name)}"
        hq_cockpit = self.chk_hq_cockpit.isVisible() and self.chk_hq_cockpit.isChecked() and not skin_dir
        internals = self.chk_internals.isChecked() and not skin_dir
        separate_internals = getattr(self, "separate_internals", False)
        self._export(
            ref, dest, f"vehicle {veh.name}", hide_nodes=hide,
            mounts=mounts, mirror_nodes=mirror, skin_dir=skin_dir,
            hq_cockpit=hq_cockpit, internals=internals, hide_dm=hide_dm,
            separate_internals=separate_internals,
            vehicle_name=veh.name, vehicle_type=veh.type,
        )

    def _extract_vehicle_gltf(self, skin_dir=None):
        veh, lib = self.current, self.library
        if not veh:
            self._say("No vehicle selected in the list.")
            return
        if not lib:
            self._say("Asset library not ready.")
            return
        out = self._out_dir()
        if not out:
            return

        refs = lib.find_vehicle_models(veh.id, veh.model_id)
        if refs:
            ref = refs[0]
            if len(refs) > 1:
                self._say(
                    f"{len(refs)} candidate models; using '{ref.name}'. Others: "
                    + ", ".join(r.name for r in refs[1:4])
                )
        else:
            self._say(
                f"No 3D model matched '{veh.model_id}' / '{veh.id}' automatically."
            )
            ref = self._pick_asset(
                f"vehicle:{veh.id}",
                f"Pick the 3D model for {veh.name}",
                veh.model_id,
            )
            if not ref:
                return

        textures = self.chk_tex.isChecked()
        animations = self.chk_anim.isChecked()
        hq_cockpit = self.chk_hq_cockpit.isVisible() and self.chk_hq_cockpit.isChecked() and not skin_dir
        internals = self.chk_internals.isChecked() and not skin_dir
        separate_internals = getattr(self, "separate_internals", False)
        say = self._say
        dest_dir = self._vehicle_dir(veh, out)
        if skin_dir:
            dest_dir = dest_dir / f"skin_preview_{safe_name(Path(skin_dir).name)}"
        hide = self._loadout_hidden()
        hide_dm = self._loadout_hidden_dm()
        mounts = self._loadout_mounts()
        mirror = self._loadout_mirrored()
        self._begin_status(veh.name)
        say(f"=== Extracting vehicle as glb: {ref.name} ({ref.grp_file}) ===")
        if hide is not None:
            say(f"Loadout: {self._loadout_summary()}")

        def work():
            return self.library.export_gltf(
                ref, dest_dir, say, textures=textures, animations=animations, hide_nodes=hide,
                mounts=mounts, mirror_nodes=mirror, skin_dir=skin_dir,
                hq_cockpit=hq_cockpit, internals=internals, hide_dm=hide_dm,
                separate_internals=separate_internals,
                vehicle_name=veh.name, vehicle_type=veh.type,
            )

        def ok(path):
            say(f"=== Done: {path} ===")
            self._finish_status(f"{veh.name} exported successfully")

        self._run(work, ok, "Extracting vehicle as glb")

    def _preview_custom_skin(self):
        veh = self.current
        if not veh or not self.library:
            self._say("Select a vehicle first.")
            return
        from wtx.skin_blk import read_skin_folder
        start = str(self.settings.value("skin_preview_dir", "") or "")
        out = Path(self.out_dir)
        guess = self._vehicle_dir(veh, out) / f"skin_{safe_name(veh.id)}"
        if guess.is_dir():
            start = str(guess)
        folder = QFileDialog.getExistingDirectory(self, "Choose the custom-skin folder", start or str(out))
        if not folder:
            return
        if not read_skin_folder(folder):
            self._say(f"No skin textures (.tga / .png / .dds) found in {folder}.")
            return
        self.settings.setValue("skin_preview_dir", folder)
        if not self.chk_tex.isChecked():
            self._say("Textures were off: turning them on, the skin preview needs them.")
            self.chk_tex.setChecked(True)
        self._say(f"Skin preview of {veh.name} with the textures of '{Path(folder).name}'.")
        if self._is_glb():
            self._extract_vehicle_gltf(skin_dir=folder)
        else:
            self._extract_vehicle(skin_dir=folder)

    def _create_skin_template(self):
        veh, lib = self.current, self.library
        if not veh:
            self._say("No vehicle selected in the list.")
            return
        if not lib:
            self._say("Asset library not ready.")
            return
        out = self._out_dir()
        if not out:
            return

        refs = lib.find_vehicle_models(veh.id, veh.model_id)
        if refs:
            ref = refs[0]
        else:
            self._say(f"No 3D model matched '{veh.model_id}' / '{veh.id}' automatically.")
            ref = self._pick_asset(f"vehicle:{veh.id}", f"Pick the 3D model for {veh.name}", veh.model_id)
            if not ref:
                return

        levels = []
        if self.chk_wpn.isChecked():
            for _slot, _preset, mount in (self._loadout_mounts() or []):
                levels.extend(mount.levels)
        skin_dir = self._vehicle_dir(veh, out) / f"skin_{safe_name(veh.id)}"
        say = self._say
        self._begin_status(veh.name, "Creating skin template for")
        say(f"=== Creating skin template for {veh.name} ({veh.id}) ===")
        if levels:
            say("Including the textures of the weapon models in the chosen loadout.")

        def work():
            return lib.export_skin_template(ref, skin_dir, veh.id, say, weapon_levels=levels, vehicle_name=veh.name)

        def ok(res):
            blk, count = res
            say(f"=== Done: {count} texture(s) + {blk.name} in {skin_dir} ===")
            say(
                "Edit the .tga files (keep their names; the uv_guides_ROUGH folder shows where each part sits, "
                "INSTRUCTIONS.txt explains the .blk). 'Preview custom skin...' shows your painting on the model. "
                "Then copy the whole folder into War Thunder/UserSkins and pick it under 'User skin' in the vehicle's "
                "customization screen."
            )
            self._finish_status(f"{veh.name} skin template created")

        self._run(work, ok, "Creating skin template")

    def _extract_weapon(self):
        veh, lib, cat = self.current, self.library, self.catalog
        if not veh:
            self._say("No vehicle selected in the list.")
            return
        if not (lib and cat):
            self._say("Asset library or catalog not ready.")
            return
        out = self._out_dir()
        if not out:
            return

        textures = self.chk_tex.isChecked()
        gltf = self._is_glb()

        if self.all_armament:
            weapons = cat.weapons(veh)
            if not weapons:
                self._say(f"No mounted weapons found for {veh.name}.")
                return

            say = self._say
            self._begin_status(veh.name, "Exporting armament of")
            say(
                f"=== Starting batch extraction of {len(weapons)} weapon(s) for"
                f" {veh.name} ==="
            )

            def work_batch():
                success_count = 0
                for w_name, wid in weapons:
                    if not wid:
                        continue
                    hints = cat.weapon_model_hints(wid)
                    refs = lib.find_weapon_models(wid, hints)
                    if refs:
                        ref = refs[0]
                        folder_name = safe_name(
                            w_name if w_name and w_name != "N/A" else wid
                        )
                        dest_dir = self._vehicle_dir(veh, out) / "armament" / folder_name
                        say(f"--> Extracting armament: {w_name} ({wid})")
                        w_label = w_name if w_name and w_name != "N/A" else wid
                        if gltf:
                            lib.export_gltf(ref, dest_dir, say, textures=textures, animations=False, vehicle_name=w_label)
                        else:
                            lib.export_obj(ref, dest_dir, say, textures=textures, vehicle_name=w_label)
                        success_count += 1
                    else:
                        say(
                            "[Warning] No 3D model found automatically for weapon"
                            f" '{w_name}' ({wid}) - skipping."
                        )
                return success_count

            def ok_batch(count):
                say(
                    "=== Done: Extracted"
                    f" {count}/{len(weapons)} weapons for {veh.name} ==="
                )
                self._finish_status(f"{veh.name}: {count} armament model(s) exported")

            self._run(
                work_batch, ok_batch, f"Batch extracting armament for {veh.name}"
            )
            return

        w_info = self._selected_weapon_info()
        if not w_info or not w_info[1]:
            self._say("No weapon selected in the dropdown.")
            return

        w_name, wid = w_info
        hints = cat.weapon_model_hints(wid)
        refs = lib.find_weapon_models(wid, hints)
        if refs:
            ref = refs[0]
            if len(refs) > 1:
                self._say(
                    f"{len(refs)} candidate models; using '{ref.name}'. Others: "
                    + ", ".join(r.name for r in refs[1:4])
                )
        else:
            self._say(
                f"No 3D model matched weapon '{wid}'"
                + (f" (BLK mentions: {', '.join(hints)})" if hints else "")
                + "."
            )
            ref = self._pick_asset(
                f"weapon:{wid}",
                f"Pick the 3D model for {w_name if w_name != 'N/A' else wid}",
                hints[0] if hints else wid,
            )
            if not ref:
                return

        folder_name = safe_name(w_name if w_name and w_name != "N/A" else wid)
        self._export(
            ref,
            self._vehicle_dir(veh, out) / "armament" / folder_name,
            f"armament {w_name if w_name != 'N/A' else wid}",
            gltf=gltf,
            vehicle_name=w_name if w_name and w_name != "N/A" else wid,
        )

    def _export(self, ref: AssetRef, out_dir: Path, label: str, hide_nodes=None, mounts=None, mirror_nodes=None,
                gltf: bool = False, skin_dir=None, hq_cockpit: bool = False, internals: bool = False, hide_dm=None,
                separate_internals: bool = False, vehicle_name: str | None = None, vehicle_type: str | None = None):
        textures = self.chk_tex.isChecked()
        say = self._say
        name = label.split(" ", 1)[-1]
        self._begin_status(name)
        say(f"=== Extracting {label}: {ref.name} ({ref.grp_file}) ===")

        def work():
            if gltf:
                return self.library.export_gltf(
                    ref, out_dir, say, textures=textures, animations=False,
                    vehicle_name=vehicle_name, vehicle_type=vehicle_type,
                )
            return self.library.export_obj(
                ref, out_dir, say, textures=textures, hide_nodes=hide_nodes,
                mounts=mounts, mirror_nodes=mirror_nodes, skin_dir=skin_dir,
                hq_cockpit=hq_cockpit, internals=internals, hide_dm=hide_dm,
                separate_internals=separate_internals,
                vehicle_name=vehicle_name, vehicle_type=vehicle_type,
            )

        def ok(path):
            say(f"=== Done: {path} ===")
            self._finish_status(f"{name} exported successfully")

        self._run(work, ok, f"Extracting {label}")

    def _sync_max_state(self):
        self.titlebar.sync()
        for grip in self._grips:
            grip.setVisible(not self.isMaximized())
        self._root.setProperty("max", self.isMaximized())
        self._root.style().unpolish(self._root)
        self._root.style().polish(self._root)

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.Type.WindowStateChange and hasattr(self, "titlebar"):
            self._sync_max_state()

    def showEvent(self, e):
        super().showEvent(e)
        if hasattr(self, "titlebar"):
            self._sync_max_state()

    def closeEvent(self, e):
        s = self.settings
        s.setValue("geometry", self.saveGeometry())
        s.setValue("out_dir", self.out_dir)
        s.setValue("export_format", self.combo_format.currentText())
        s.setValue("opt_tex", self.chk_tex.isChecked())
        s.setValue("opt_anim", self.chk_anim.isChecked())
        s.setValue("opt_wpn", self.chk_wpn.isChecked())
        s.setValue("opt_internals", self.chk_internals.isChecked())
        s.setValue("opt_hq_cockpit", self.chk_hq_cockpit.isChecked())
        super().closeEvent(e)


# ---------------------------------------------------------------------------------------- entry point
def _dark_fallback(app: QApplication):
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


def run() -> int:
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "WTAssetExplorer.WTAssetExplorer.1"
        )
    except Exception:
        pass

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))

    icon_path = ROOT / "res" / "icon.ico"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    try:
        app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    except Exception:
        pass
    _dark_fallback(app)

    bridge = Bridge()
    sys.stdout = TeeStream(bridge, sys.__stdout__, 0)
    sys.stderr = TeeStream(bridge, sys.__stderr__, 2)
    win = MainWindow(bridge)
    win.show()
    return app.exec()
