"""Main window: War Thunder Vehicle & Loadout Explorer (FlightDesk military aviation catalogue)."""

from __future__ import annotations

from collections import deque
import ctypes
import os
from pathlib import Path
import re
import sys
import threading

from PySide6.QtCore import (
    QEvent,
    QSettings,
    QSize,
    QStandardPaths,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
)
from PySide6.QtGui import QDesktopServices, QFont, QIcon, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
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
from wtx.widgets import AssetPicker, Bridge, Console, Job, TeeStream, _VehicleRowDelegate, safe_name
from wtx.window_chrome import EdgeGrip, ShadowShell, TitleBar, _dark_fallback

APP_NAME = "WT Asset Explorer"
CDN = "https://static.encyclopedia.warthunder.com/images/{}.png"
UA = b"Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/115.0.0.0"

# Maps live log lines to human-readable status bar phases.
_PHASES = [
    (re.compile(rx, re.I), text)
    for rx, text in (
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
    )
]


class MainWindow(QMainWindow):
    def __init__(self, bridge: Bridge):
        super().__init__()
        self.bridge = bridge
        self.settings = QSettings("WTAssetExplorer", "WTAssetExplorer")
        self.cache_root = Path(
            QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
            or (Path.home() / ".wt_asset_explorer")
        )

        self.catalog: VehicleCatalog | None = None
        self.library: AssetLibrary | None = None
        self.current: Vehicle | None = None
        self._busy = 0
        self._closing = False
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

        # Thread-safe batched log queue: flushes into Console every 50 ms so thousands of
        # background debug lines never stall the Qt main event loop.
        self._log_queue: deque[tuple[str, int]] = deque()
        self._log_lock = threading.Lock()
        self._log_timer = QTimer(self, interval=50)
        self._log_timer.timeout.connect(self._flush_logs)
        self._log_timer.start()

        bridge.line.connect(self._on_log_line)
        bridge.progress.connect(self._on_progress)

        self._startup()

    # ------------------------------------------------------------------ UI construction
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

        self.titlebar = TitleBar(self, self._open_settings, self._open_output_folder)
        self.btn_settings = self.titlebar.btn_settings
        self.btn_outdir = self.titlebar.btn_outdir
        frame.addWidget(self.titlebar)

        split = QSplitter()
        split.setChildrenCollapsible(False)
        split.setHandleWidth(1)
        frame.addWidget(split, 1)

        split.addWidget(self._build_sidebar())
        split.addWidget(self._build_main_pane())
        split.setSizes([285, 1055])
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)

        self.console = Console()
        self.console.setFixedHeight(170)
        self.console.hide()
        frame.addWidget(self.console)

        frame.addWidget(self._build_footer())

    def _build_sidebar(self) -> QFrame:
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

        caps_bar = QFrame()
        caps_bar.setStyleSheet(
            "background:#191c1a; border-top:1px solid #2b2f2b; border-bottom:1px solid #2b2f2b;"
        )
        cl = QHBoxLayout(caps_bar)
        cl.setContentsMargins(16, 9, 16, 9)
        caps_style = (
            "font-family:Consolas,monospace; font-size:10px; font-weight:700; "
            "letter-spacing:1.6px; color:#999f94;"
        )
        c_left = QLabel("VEHICLE")
        c_left.setStyleSheet(caps_style)
        c_right = QLabel("NATION")
        c_right.setStyleSheet(caps_style)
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
        return sidebar

    def _build_main_pane(self) -> QWidget:
        right = QWidget()
        right.setObjectName("mainPane")
        r = QVBoxLayout(right)
        r.setContentsMargins(0, 0, 0, 0)
        r.setSpacing(0)

        self.preview = VehicleBanner()
        r.addWidget(self.preview, 1)

        self.grp_loadout = LoadoutPanel()
        self.grp_loadout.message.connect(self._say)
        self.grp_loadout.changed.connect(self._update_summary)
        r.addWidget(self.grp_loadout)

        r.addWidget(self._build_console_bar())
        return right

    def _build_console_bar(self) -> QFrame:
        console_bar = QFrame()
        console_bar.setObjectName("consoleBar")
        art = QHBoxLayout(console_bar)
        art.setContentsMargins(0, 18, 0, 18)
        art.setSpacing(0)

        # Column 1: EXPORT PARAMETERS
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
        self.combo_format.setToolTip(
            "OBJ: .obj + .mtl + textures.  GLB: one binary glTF file (animations, loadout models)"
        )
        self.combo_format.currentIndexChanged.connect(lambda _i: self._update_buttons())
        c1.addWidget(self.combo_format)

        chk_grid = QGridLayout()
        chk_grid.setContentsMargins(0, 2, 0, 0)
        chk_grid.setHorizontalSpacing(12)
        chk_grid.setVerticalSpacing(7)
        self.chk_tex = QCheckBox("Textures")
        self.chk_tex.setToolTip("Also export the textures (and the MTL material file for OBJ)")
        self.chk_anim = QCheckBox("Animations")
        self.chk_anim.setToolTip(
            "GLB only: also write the vehicle's .a2d animation (gear, flaps, ...) as glTF animations"
        )
        self.chk_wpn = QCheckBox("Weapon models")
        self.chk_wpn.setToolTip(
            "Put the 3D models of the chosen loadout (missiles, bombs, racks, tanks) on the vehicle's weapon nodes"
        )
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

        # Column 4: Primary CTA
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

        self.btn_vehicle.clicked.connect(lambda _c=False: self._export_vehicle())
        self.btn_weapon.clicked.connect(self._extract_weapon)
        self.btn_skin.clicked.connect(self._create_skin_template)
        self.btn_preview.clicked.connect(self._preview_custom_skin)
        self.chk_wpn.toggled.connect(lambda _v: self._update_summary())
        return console_bar

    def _build_footer(self) -> QWidget:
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
        return footer

    # ------------------------------------------------------------------ jobs / busy state
    def _say(self, text: str):
        self.bridge.line.emit(text, 3)

    def _run(self, fn, ok, label: str = ""):
        job = Job(fn)
        self._jobs.add(job)
        self._set_busy(+1)

        def finish():
            self._jobs.discard(job)
            if not self._closing:
                self._set_busy(-1)

        def on_ok(res):
            finish()
            if self._closing:
                return
            ok(res)

        def on_fail(tb):
            finish()
            if self._closing:
                return
            self.bridge.line.emit(tb.rstrip(), 2)
            self.bridge.line.emit(f"[ERROR] {label or 'Task'} failed - see the trace above.", 2)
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
            if self.library is not None and self.current is not None:
                self.library.vehicle_blk = self.current.path
        self._update_buttons()

    def _on_progress(self, done: int, total: int):
        if self._closing:
            return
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
        ready = self.library is not None and self.current is not None and self._busy == 0
        self.btn_settings.setEnabled(self._busy == 0)
        self.btn_vehicle.setEnabled(ready)
        self.btn_skin.setEnabled(ready)
        self.btn_preview.setEnabled(ready)
        self.chk_anim.setEnabled(self._is_glb())
        self.combo_loadout.setToolTip(
            "Export all weapons is enabled in Settings — 'Export All Armament' exports every weapon in this list"
            if self.all_armament
            else "The weapon that 'Export Armament' writes"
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

    # ------------------------------------------------------------------ startup / settings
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
        self.localize_names = s.value("localize_names", True, type=bool)
        apply_fast_export(self.fast_export)
        self.grp_loadout.set_use_icons(s.value("loadout_icons", True, type=bool))
        fmt = str(s.value("export_format", "OBJ"))
        self.combo_format.setCurrentIndex(max(0, self.combo_format.findText(fmt)))
        self.chk_tex.setChecked(s.value("opt_tex", True, type=bool))
        self.chk_anim.setChecked(s.value("opt_anim", True, type=bool))
        self.chk_wpn.setChecked(s.value("opt_wpn", True, type=bool))
        self.chk_internals.setChecked(s.value("opt_internals", False, type=bool))
        self.chk_hq_cockpit.setChecked(s.value("opt_hq_cockpit", False, type=bool))
        dae_log.setSink(self._enqueue_log)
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
        if self._busy > 0:
            self._say("Busy - wait for the current task to finish before changing Settings.")
            return
        dlg = SettingsDialog(
            self,
            self.game_dir,
            self.out_dir,
            self.all_armament,
            self.grp_loadout.use_icons,
            fast_export=getattr(self, "fast_export", True),
            separate_internals=getattr(self, "separate_internals", False),
            localize_names=getattr(self, "localize_names", True),
            can_reload=(self._busy == 0),
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        old_game = self.game_dir
        self.game_dir, self.out_dir = dlg.game_dir(), dlg.out_dir()
        self.all_armament = dlg.all_armament()
        self.separate_internals = dlg.separate_internals()
        self.localize_names = dlg.localize_names()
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
        s.setValue("localize_names", self.localize_names)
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

    def _enqueue_log(self, text: str, kind: int = 0):
        """Thread-safe non-blocking log sink (does not flood Qt's queued signal loop per line)."""
        with self._log_lock:
            self._log_queue.append((text, int(kind)))

    def _on_log_line(self, text: str, kind: int = 0):
        self._enqueue_log(text, kind)

    def _flush_logs(self):
        if self._closing:
            return
        with self._log_lock:
            if not self._log_queue:
                return
            batch = list(self._log_queue)
            self._log_queue.clear()

        self.console.add_batch(batch)
        if self._busy:
            # Scan newest high-level status lines (kind == 3) first so status bar stays instant
            for text, kind in reversed(batch):
                if kind == 2:
                    continue
                line = text.strip().strip("=").strip()
                if not line or "[warning]" in line.lower():
                    continue
                matched = False
                for rx, phase in _PHASES:
                    if rx.search(line):
                        self._set_status(phase, with_ctx=True)
                        matched = True
                        break
                if matched:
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
                "That doesn't look like a War Thunder folder:\naces.vromfs.bin was not found in it.",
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

        if self.library is not None:
            self.library.close()
        self.library = self.catalog = self.current = None
        self.tree.clear()
        self.lbl_count.setText("0 VEHICLES")
        self._clear_details()
        say = self._say
        cache_root = self.cache_root

        def work():
            from concurrent.futures import ThreadPoolExecutor

            catalog = VehicleCatalog(game, wt_ext, cache_root)
            if not use_cache:
                catalog.clear_cache()
                for pat in ("asset_index_*.json", "asset_index_*.db*", "desc_cache_*.bin"):
                    for f in cache_root.glob(pat):
                        f.unlink(missing_ok=True)

            library = AssetLibrary(game, cache_root)

            def _do_catalog():
                catalog.extract(say, use_cache=use_cache)
                catalog.scan(say)

            # Run catalog unpack/scan, asset SQLite indexing, and font extraction concurrently
            with ThreadPoolExecutor(max_workers=3) as pool:
                f_cat = pool.submit(_do_catalog)
                f_idx = pool.submit(library.build_index, say, lambda d, t: self.bridge.progress.emit(d, t))
                f_font = pool.submit(ensure_game_font, game, wt_ext, cache_root, say)
                f_cat.result()
                f_idx.result()
                font_path = f_font.result()
            return catalog, library, font_path

        def ok(res):
            self.catalog, self.library, font_path = res
            self.library.names_map = self.catalog.names_map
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
            self._say(f"Ready - {len(self.catalog.vehicles)} vehicles. Select one and extract it.")
            self._update_buttons()

            def descs_done(_r):
                say("Material descriptions loaded.")
                self._finish_status("Ready for export" if self.current else "Ready - select a vehicle")

            self._finish_status("Loading material descriptions...")
            lib = self.library
            self._run(
                lambda: lib.preload_base_descs(say),
                descs_done,
                "Loading material descriptions",
            )

        say(f"Loading War Thunder data from {game}")
        self._finish_status("Reading game files...")
        self._run(work, ok, "Loading")

    # ------------------------------------------------------------------ vehicle list & details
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
            it = QTreeWidgetItem([str(veh.name or "N/A"), shown_nation])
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
        self._preview_token += 1
        self.combo_loadout.clear()
        self._loadout, self._selection = None, {}
        self._current_refs = []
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
        if self.library and self._busy == 0:
            self.library.vehicle_blk = veh.path

        if veh.nation == "N/A" and getattr(veh, "non_techtree", False):
            nation_label = "Infantry" if veh.type == "Infantry" else "Non-Techtree / NPC"
        else:
            nation_label = veh.nation

        asset_text = "-"
        has_hq_cockpit = False
        self._current_refs = []
        if self.library:
            refs = self.library.find_vehicle_models(veh.id, veh.model_id)
            self._current_refs = refs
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
        if isinstance(data, str):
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
        if self._loadout is None:
            return None
        sel = self.grp_loadout.selection() if self.grp_loadout.isVisible() else {}
        return self._loadout.hidden_nodes(sel)

    def _loadout_hidden_dm(self) -> set[str] | None:
        if self._loadout is None:
            return None
        sel = self.grp_loadout.selection() if self.grp_loadout.isVisible() else {}
        return self._loadout.hidden_dm_parts(sel) or None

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
        cands = list(dict.fromkeys([vid, vid.replace("_", "-"), vid.replace("-", "_")]))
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
        data = reply.readAll() if reply.error() == QNetworkReply.NetworkError.NoError else None
        reply.deleteLater()
        if self._closing or token != self._preview_token:
            return
        if data is not None:
            pm = QPixmap()
            if pm.loadFromData(data) and not pm.isNull():
                self.preview.show_pixmap(pm)
                return
        self._request_preview(token, list(rest))

    # ------------------------------------------------------------------ extraction (unified OBJ / GLB)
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
        return out / safe_name(nation) / safe_name(veh.type) / safe_name(display_or_id)

    def _resolve_vehicle_ref(self, log_candidates: bool = True) -> tuple[Vehicle, Path, AssetRef] | None:
        """Validate current vehicle, library, output folder, and resolve (or manually pick) its 3D AssetRef."""
        veh, lib = self.current, self.library
        if not veh:
            self._say("No vehicle selected in the list.")
            return None
        if not lib:
            self._say("Asset library not ready.")
            return None
        out = self._out_dir()
        if not out:
            return None

        refs = getattr(self, "_current_refs", None) or lib.find_vehicle_models(veh.id, veh.model_id)
        if refs:
            ref = refs[0]
            if log_candidates and len(refs) > 1:
                self._say(
                    f"{len(refs)} candidate models; using '{ref.name}'. Others: "
                    + ", ".join(r.name for r in refs[1:4])
                )
        else:
            self._say(f"No 3D model matched '{veh.model_id}' / '{veh.id}' automatically.")
            ref = self._pick_asset(f"vehicle:{veh.id}", f"Pick the 3D model for {veh.name}", veh.model_id)
            if not ref:
                return None
            self._current_refs = [ref]
            self.chk_hq_cockpit.setVisible(lib.find_hq_cockpit(ref) is not None)
        return veh, out, ref

    def _export_vehicle(self, skin_dir=None, *, force_gltf: bool | None = None):
        resolved = self._resolve_vehicle_ref()
        if not resolved:
            return
        veh, out, ref = resolved

        gltf = self._is_glb() if force_gltf is None else force_gltf
        dest = self._vehicle_dir(veh, out)
        if skin_dir:
            dest = dest / f"skin_preview_{safe_name(Path(skin_dir).name)}"

        # Snapshot UI widget state on the main thread (instant); compute heavy loadout BLK parsing off-thread!
        lib = self.library
        vehicle_id = veh.id
        vehicle_blk = veh.path
        vehicle_name = veh.name
        vehicle_type = veh.type
        loadout_obj = self._loadout
        loadout_visible = loadout_obj is not None and self.grp_loadout.isVisible()
        loadout_sel = dict(self.grp_loadout.selection()) if loadout_visible else ({} if loadout_obj is not None else None)
        loadout_summary = self._loadout_summary() if loadout_visible else ""
        want_wpn = self.chk_wpn.isChecked() and loadout_visible
        hq_cockpit = self.chk_hq_cockpit.isVisible() and self.chk_hq_cockpit.isChecked() and not skin_dir
        internals = self.chk_internals.isChecked() and not skin_dir
        separate_internals = getattr(self, "separate_internals", False)
        localize_names = getattr(self, "localize_names", True)
        animations = self.chk_anim.isChecked() if gltf else False
        textures = self.chk_tex.isChecked()
        say = self._say
        fmt_tag = " as glb" if gltf else ""

        self._begin_status(vehicle_name)
        say(f"=== Extracting vehicle {vehicle_name}{fmt_tag}: {ref.name} ({ref.grp_file}) ===")
        if loadout_visible:
            say(f"Loadout: {loadout_summary}")

        def work():
            hide = hide_dm = mounts = mirror = None
            if loadout_obj is not None and loadout_sel is not None:
                hide = loadout_obj.hidden_nodes(loadout_sel)
                hide_dm = loadout_obj.hidden_dm_parts(loadout_sel) or None
                try:
                    mirror = loadout_obj.mirrored_nodes(loadout_sel) or None
                except Exception as e:
                    say(f"[WARNING] pod mirroring skipped: {type(e).__name__}: {e}")
                if want_wpn:
                    try:
                        mounts = loadout_obj.mounts(loadout_sel) or None
                    except Exception as e:
                        say(f"[WARNING] weapon models skipped: {type(e).__name__}: {e}")
            fn = lib.export_gltf if gltf else lib.export_obj
            kwargs = dict(
                textures=textures,
                hide_nodes=hide,
                mounts=mounts,
                mirror_nodes=mirror,
                skin_dir=skin_dir,
                hq_cockpit=hq_cockpit,
                internals=internals,
                hide_dm=hide_dm,
                separate_internals=separate_internals,
                localize_names=localize_names,
                vehicle_id=vehicle_id,
                vehicle_blk=vehicle_blk,
                vehicle_name=vehicle_name,
                vehicle_type=vehicle_type,
            )
            if gltf:
                kwargs["animations"] = animations
            return fn(ref, dest, say, **kwargs)

        def ok(path):
            say(f"=== Done: {path} ===")
            self._finish_status(f"{vehicle_name} exported successfully")

        self._run(work, ok, f"Extracting vehicle {vehicle_name}{fmt_tag}")

    def _extract_vehicle(self, skin_dir=None):
        self._export_vehicle(skin_dir=skin_dir, force_gltf=False)

    def _extract_vehicle_gltf(self, skin_dir=None):
        self._export_vehicle(skin_dir=skin_dir, force_gltf=True)

    def _preview_custom_skin(self):
        veh = self.current
        if not veh or not self.library:
            self._say("Select a vehicle first.")
            return
        out = self._out_dir()
        if not out:
            return
        from wtx.skin_blk import read_skin_folder

        start = str(self.settings.value("skin_preview_dir", "") or "")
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
        self._export_vehicle(skin_dir=folder)

    def _create_skin_template(self):
        resolved = self._resolve_vehicle_ref(log_candidates=False)
        if not resolved:
            return
        veh, out, ref = resolved
        lib = self.library
        veh_id = veh.id
        veh_blk = veh.path
        veh_name = veh.name

        cat = self.catalog
        loadout_obj = self._loadout
        localize_names = getattr(self, "localize_names", True)
        skin_dir = self._vehicle_dir(veh, out) / f"skin_{safe_name(veh_id)}"
        say = self._say
        self._begin_status(veh_name, "Scanning skin textures for")

        def scan_work():
            from types import SimpleNamespace

            prev_blk = lib.vehicle_blk
            lib.vehicle_blk = veh_blk
            try:
                levels = []
                seen_lv: set[str] = set()
                preset_links = []
                lo = loadout_obj
                if lo is None and cat is not None:
                    try:
                        lo = cat.loadout(veh)
                    except Exception:
                        lo = None
                # 1. Collect EVERY weapon/pylon/pod across ALL loadout slots & presets (even if not equipped!)
                if lo is not None:
                    try:
                        for slot in getattr(lo, "slots", ()) or ():
                            for pr in getattr(slot, "presets", ()) or ():
                                mounts = lo.mounts({slot.index: pr.name}) or []
                                chains = []
                                for _s, _p, mount in mounts:
                                    lv_list = list(getattr(mount, "levels", ()) or ())
                                    if lv_list:
                                        chains.append(lv_list)
                                    for lv in lv_list:
                                        key = "|".join((lv.stem, *lv.hints)).lower()
                                        if key not in seen_lv:
                                            seen_lv.add(key)
                                            levels.append(lv)
                                if chains or getattr(pr, "show", ()):
                                    preset_links.append((getattr(pr, "show", ()), chains))
                    except Exception as e:
                        say(f"[WARNING] loadout armament scan partial: {type(e).__name__}: {e}")
                # 2. Also include any catalog weapons not covered by WeaponSlots (tanks/ships/fixed armament)
                if cat is not None:
                    try:
                        known_stems = {lv.stem.lower() for lv in levels}
                        for _w_name, wid in (cat.weapons(veh) or []):
                            if not wid or wid.lower() in known_stems:
                                continue
                            hints = tuple(cat.weapon_model_hints(wid) or ())
                            if not hints:
                                continue
                            key = "|".join((wid, *hints)).lower()
                            if key not in seen_lv:
                                seen_lv.add(key)
                                known_stems.add(wid.lower())
                                levels.append(SimpleNamespace(stem=wid, hints=hints))
                    except Exception as e:
                        say(f"[WARNING] catalog armament scan partial: {type(e).__name__}: {e}")
                items = lib.list_skin_template_textures(
                    ref,
                    say,
                    weapon_levels=levels,
                    vehicle_name=veh_name,
                    localize_names=localize_names,
                    preset_links=preset_links,
                )
                return levels, items
            finally:
                lib.vehicle_blk = prev_blk

        def on_scanned(scan_res):
            from wtx.skin_dialog import SkinTemplateDialog

            levels, items = scan_res
            if not items:
                say(f"No replaceable skin textures (_c / _n) found for {veh_name}.")
                self._finish_status("Ready for export")
                return

            saved_size = self.settings.value("skin_dialog_size", None)
            if not isinstance(saved_size, QSize):
                saved_size = None
            dlg = SkinTemplateDialog(
                self,
                veh_name,
                veh_id,
                items,
                localize_names=localize_names,
                initial_size=saved_size,
            )
            res_code = dlg.exec()
            self.settings.setValue("skin_dialog_size", dlg.size())
            if res_code != QDialog.DialogCode.Accepted:
                self._finish_status("Ready for export")
                return

            selected = dlg.selected_textures()
            if not selected:
                self._finish_status("Ready for export")
                return
            want_uv = dlg.include_uv_guides()
            want_det = dlg.include_details()

            self._begin_status(veh_name, "Creating skin template for")
            say(f"=== Creating skin template for {veh_name} ({veh_id}) — {len(selected)} texture(s) selected ===")

            def export_work():
                prev_blk = lib.vehicle_blk
                lib.vehicle_blk = veh_blk
                try:
                    return lib.export_skin_template(
                        ref,
                        skin_dir,
                        veh_id,
                        say,
                        weapon_levels=levels,
                        vehicle_name=veh_name,
                        localize_names=localize_names,
                        selected_textures=selected,
                        include_uv_guides=want_uv,
                        include_details=want_det,
                    )
                finally:
                    lib.vehicle_blk = prev_blk

            def on_done(res):
                blk, count = res
                say(f"=== Done: {count} texture(s) + {blk.name} in {skin_dir} ===")
                say(
                    "Edit the .tga files (keep their names; the UV Guides folder shows where each part sits, "
                    "INSTRUCTIONS.txt explains the .blk). 'Preview custom skin...' shows your painting on the model. "
                    "Then copy the whole folder into War Thunder/UserSkins and pick it under 'User skin' in the vehicle's "
                    "customization screen."
                )
                self._finish_status(f"{veh_name} skin template created")

            self._run(export_work, on_done, "Creating skin template")

        self._run(scan_work, on_scanned, "Scanning skin textures")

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
        localize_names = getattr(self, "localize_names", True)
        veh_id = veh.id
        veh_blk = veh.path
        veh_name = veh.name
        veh_dir = self._vehicle_dir(veh, out)

        if self.all_armament:
            weapons = cat.weapons(veh)
            if not weapons:
                self._say(f"No mounted weapons found for {veh_name}.")
                return

            say = self._say
            self._begin_status(veh_name, "Exporting armament of")
            say(f"=== Starting batch extraction of {len(weapons)} weapon(s) for {veh_name} ===")

            def work_batch():
                success_count = 0
                for w_name, wid in weapons:
                    if not wid:
                        continue
                    try:
                        hints = cat.weapon_model_hints(wid)
                        refs = lib.find_weapon_models(wid, hints)
                        if refs:
                            ref = refs[0]
                            w_label = w_name if w_name and w_name != "N/A" else wid
                            dest_dir = veh_dir / "armament" / safe_name(w_label)
                            say(f"--> Extracting armament: {w_name} ({wid})")
                            if gltf:
                                lib.export_gltf(
                                    ref,
                                    dest_dir,
                                    say,
                                    textures=textures,
                                    animations=False,
                                    vehicle_id=veh_id,
                                    vehicle_blk=veh_blk,
                                    vehicle_name=w_label,
                                    localize_names=localize_names,
                                )
                            else:
                                lib.export_obj(
                                    ref,
                                    dest_dir,
                                    say,
                                    textures=textures,
                                    vehicle_id=veh_id,
                                    vehicle_blk=veh_blk,
                                    vehicle_name=w_label,
                                    localize_names=localize_names,
                                )
                            success_count += 1
                        else:
                            say(f"[Warning] No 3D model found automatically for weapon '{w_name}' ({wid}) - skipping.")
                    except Exception as e:
                        say(f"[ERROR] Failed to export weapon '{w_name}' ({wid}): {type(e).__name__}: {e}")
                return success_count

            def ok_batch(count):
                say(f"=== Done: Extracted {count}/{len(weapons)} weapons for {veh_name} ===")
                self._finish_status(f"{veh_name}: {count} armament model(s) exported")

            self._run(work_batch, ok_batch, f"Batch extracting armament for {veh_name}")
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

        w_label = w_name if w_name and w_name != "N/A" else wid
        self._export(
            ref,
            veh_dir / "armament" / safe_name(w_label),
            f"armament {w_label}",
            gltf=gltf,
            animations=False,
            vehicle_id=veh_id,
            vehicle_blk=veh_blk,
            vehicle_name=w_label,
        )

    def _export(
        self,
        ref: AssetRef,
        out_dir: Path,
        label: str,
        hide_nodes=None,
        mounts=None,
        mirror_nodes=None,
        gltf: bool = False,
        animations: bool = False,
        skin_dir=None,
        hq_cockpit: bool = False,
        internals: bool = False,
        hide_dm=None,
        separate_internals: bool = False,
        vehicle_id: str | None = None,
        vehicle_blk: Path | None = None,
        vehicle_name: str | None = None,
        vehicle_type: str | None = None,
    ):
        lib = self.library
        if lib is None:
            self._say("Asset library not ready.")
            return
        textures = self.chk_tex.isChecked()
        localize_names = getattr(self, "localize_names", True)
        resolved_blk = vehicle_blk if vehicle_blk is not None else (self.current.path if self.current else None)
        say = self._say
        name = label.split(" ", 1)[-1]
        fmt_tag = " as glb" if gltf else ""
        self._begin_status(name)
        say(f"=== Extracting {label}{fmt_tag}: {ref.name} ({ref.grp_file}) ===")

        def work():
            if gltf:
                return lib.export_gltf(
                    ref,
                    out_dir,
                    say,
                    textures=textures,
                    animations=animations,
                    hide_nodes=hide_nodes,
                    mounts=mounts,
                    mirror_nodes=mirror_nodes,
                    skin_dir=skin_dir,
                    hq_cockpit=hq_cockpit,
                    internals=internals,
                    hide_dm=hide_dm,
                    separate_internals=separate_internals,
                    localize_names=localize_names,
                    vehicle_id=vehicle_id,
                    vehicle_blk=resolved_blk,
                    vehicle_name=vehicle_name,
                    vehicle_type=vehicle_type,
                )
            return lib.export_obj(
                ref,
                out_dir,
                say,
                textures=textures,
                hide_nodes=hide_nodes,
                mounts=mounts,
                mirror_nodes=mirror_nodes,
                skin_dir=skin_dir,
                hq_cockpit=hq_cockpit,
                internals=internals,
                hide_dm=hide_dm,
                separate_internals=separate_internals,
                localize_names=localize_names,
                vehicle_id=vehicle_id,
                vehicle_blk=resolved_blk,
                vehicle_name=vehicle_name,
                vehicle_type=vehicle_type,
            )

        def ok(path):
            say(f"=== Done: {path} ===")
            self._finish_status(f"{name} exported successfully")

        self._run(work, ok, f"Extracting {label}{fmt_tag}")

    # ------------------------------------------------------------------ window events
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
        self._closing = True
        self._log_timer.stop()
        self._search_timer.stop()
        s = self.settings
        s.setValue("geometry", self.saveGeometry())
        s.setValue("out_dir", self.out_dir)
        s.setValue("export_format", self.combo_format.currentText())
        s.setValue("opt_tex", self.chk_tex.isChecked())
        s.setValue("opt_anim", self.chk_anim.isChecked())
        s.setValue("opt_wpn", self.chk_wpn.isChecked())
        s.setValue("opt_internals", self.chk_internals.isChecked())
        s.setValue("opt_hq_cockpit", self.chk_hq_cockpit.isChecked())
        self._pool.waitForDone(5000)
        dae_log.setSink(None)
        if isinstance(sys.stdout, TeeStream):
            sys.stdout = sys.__stdout__ if sys.__stdout__ is not None else open(os.devnull, "w", encoding="utf-8")
        if isinstance(sys.stderr, TeeStream):
            sys.stderr = sys.__stderr__ if sys.__stderr__ is not None else open(os.devnull, "w", encoding="utf-8")
        if self.library is not None:
            try:
                self.library.close()
            except Exception:
                pass
        super().closeEvent(e)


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
