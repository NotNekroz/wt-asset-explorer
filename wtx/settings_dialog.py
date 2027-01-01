"""settings_dialog.py - Redesigned Settings modal matching FlightDesk/settings.png & settings.css."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QVBoxLayout, QWidget,
)

from wtx.icons import SlashMark, svg_icon


def fast_export_default() -> bool:
    """Fast export is on by default; the Settings checkbox is the switch (it also sets WTX_FAST_MATH for the modules)."""
    return True


def apply_fast_export(on: bool) -> None:
    """Switch the fast paths of the export code: vertex / face decoding, vertex scaling, face copy, GLB animation maths and
    the OBJ writer. Modules that are already loaded change at once; the ones loaded later read the environment variable."""
    import os
    import sys
    os.environ["WTX_FAST_MATH"] = "1" if on else "0"
    for module, flag in (("parse.mesh", "FAST_DECODE"), ("parse.a2d_anim", "FAST_MATH")):
        mod = sys.modules.get(module)
        if mod is not None:
            setattr(mod, flag, bool(on))


class _PaperHeader(QWidget):
    """Warm technical-paper header with dot grid and drag-to-move for SettingsDialog."""

    def __init__(self, dialog: QDialog):
        super().__init__(dialog)
        self._dlg = dialog
        self._drag_pos = None
        self.setObjectName("settingsHead")
        self.setFixedHeight(68)
        tile = QPixmap(14, 14)
        tile.fill(Qt.GlobalColor.transparent)
        p = QPainter(tile)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(65, 72, 62, 36))
        p.drawEllipse(QPointF(1.2, 1.2), 0.8, 0.8)
        p.end()
        self._dots = QBrush(tile)

        hl = QHBoxLayout(self)
        hl.setContentsMargins(28, 12, 18, 12)
        hl.setSpacing(14)
        hl.addWidget(SlashMark(24, 24, color="#ed642d", stripe_w=4.8, gap=3.0))
        ttl = QLabel("SETTINGS")
        ttl.setObjectName("settingsTitle")
        hl.addWidget(ttl)
        hl.addStretch(1)
        btn_x = QPushButton("\u00d7")
        btn_x.setObjectName("settingsClose")
        btn_x.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_x.clicked.connect(dialog.reject)
        hl.addWidget(btn_x)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#deded2"))
        p.fillRect(self.rect(), self._dots)
        p.fillRect(0, self.height() - 1, self.width(), 1, QColor("#383c32"))
        p.end()

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            h = self._dlg.windowHandle()
            if h is not None:
                h.startSystemMove()
                e.accept()
                return
        super().mousePressEvent(e)


class _RichOption(QWidget):
    """Checkbox + bold label (+ optional orange mono badge) + muted description line underneath."""

    def __init__(self, title: str, desc: str, checked: bool, badge: str = "", tooltip: str = "", parent=None):
        super().__init__(parent)
        self.chk = QCheckBox()
        self.chk.setChecked(bool(checked))
        self.chk.setCursor(Qt.CursorShape.PointingHandCursor)

        hl = QHBoxLayout(self)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(10)
        hl.setAlignment(Qt.AlignmentFlag.AlignTop)
        chk_wrap = QVBoxLayout()
        chk_wrap.setContentsMargins(0, 2, 0, 0)
        chk_wrap.addWidget(self.chk)
        hl.addLayout(chk_wrap)

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(3)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        lbl = QLabel(title)
        lbl.setObjectName("settingsFieldLbl")
        lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        top.addWidget(lbl)
        if badge:
            b = QLabel(badge.upper())
            b.setObjectName("settingsBadge")
            top.addWidget(b)
        top.addStretch(1)
        col.addLayout(top)

        d = QLabel(desc)
        d.setObjectName("settingsDesc")
        d.setWordWrap(True)
        col.addWidget(d)

        hl.addLayout(col, 1)
        if tooltip:
            self.setToolTip(tooltip)
            self.chk.setToolTip(tooltip)

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton and not self.chk.geometry().contains(e.position().toPoint()):
            self.chk.toggle()
        super().mouseReleaseEvent(e)


class SettingsDialog(QDialog):
    """Paths, reload / cache and export / display options. The caller reads the values after exec()."""

    def __init__(self, parent, game_dir: str, out_dir: str, all_armament: bool, loadout_icons: bool,
                 fast_export: bool = True, separate_internals: bool = False, localize_names: bool = True,
                 can_reload: bool = True):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setFixedWidth(790)
        self.reload_mode: str | None = None          # "cache" / "clear" when a reload button closed the dialog

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        root = QFrame()
        root.setObjectName("settingsRoot")
        outer.addWidget(root)

        lay = QVBoxLayout(root)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # 1. Warm technical-paper header (/// SETTINGS)
        lay.addWidget(_PaperHeader(self))

        # 2. WAR THUNDER group
        g_wt, wt_body = self._make_group("WAR THUNDER")
        lbl_gf = QLabel("Game folder")
        lbl_gf.setObjectName("settingsFieldLbl")
        wt_body.addWidget(lbl_gf)
        lbl_gdesc = QLabel('Choose the folder containing <span style="font-family:Consolas;color:#e1e2d8;">aces.vromfs.bin</span>.')
        lbl_gdesc.setObjectName("settingsDesc")
        wt_body.addWidget(lbl_gdesc)

        wt_body.addSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(9)
        self.game_edit = QLineEdit(game_dir)
        self.game_edit.setPlaceholderText(r"...\steamapps\common\War Thunder")
        self.game_edit.setStyleSheet("font-family:Consolas, monospace; font-size:13px;")
        self.game_edit.setFixedHeight(36)
        row.addWidget(self.game_edit, 1)
        b = QPushButton(" Browse\u2026")
        b.setIcon(svg_icon("folder", "#eeeae1", 15))
        b.setIconSize(QSize(15, 15))
        b.setFixedHeight(36)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(self._browse_game)
        row.addWidget(b)
        wt_body.addLayout(row)

        wt_body.addSpacing(6)
        row2 = QHBoxLayout()
        row2.setSpacing(9)
        self.btn_reload = QPushButton("Reload game data")
        self.btn_reload.setToolTip("Save the settings and reload the vehicle list (uses the cache)")
        self.btn_reload.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reload.clicked.connect(lambda: self._finish("cache"))
        self.btn_clear = QPushButton("Clear cache and reload")
        self.btn_clear.setToolTip("Save the settings, throw the cached vehicle / asset index away and rebuild it")
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.clicked.connect(lambda: self._finish("clear"))
        if not can_reload:
            self.game_edit.setEnabled(False)
            b.setEnabled(False)
            self.btn_reload.setEnabled(False)
            self.btn_clear.setEnabled(False)
        row2.addWidget(self.btn_reload)
        row2.addWidget(self.btn_clear)
        row2.addStretch(1)
        wt_body.addLayout(row2)
        lay.addWidget(g_wt)

        # 3. EXPORT group
        g_exp, exp_body = self._make_group("EXPORT")
        lbl_of = QLabel("Output folder")
        lbl_of.setObjectName("settingsFieldLbl")
        exp_body.addWidget(lbl_of)

        exp_body.addSpacing(6)
        row3 = QHBoxLayout()
        row3.setSpacing(9)
        self.out_edit = QLineEdit(out_dir)
        self.out_edit.setPlaceholderText("Where the exported files go")
        self.out_edit.setStyleSheet("font-family:Consolas, monospace; font-size:13px;")
        self.out_edit.setFixedHeight(36)
        row3.addWidget(self.out_edit, 1)
        b2 = QPushButton(" Browse\u2026")
        b2.setIcon(svg_icon("folder", "#eeeae1", 15))
        b2.setIconSize(QSize(15, 15))
        b2.setFixedHeight(36)
        b2.setCursor(Qt.CursorShape.PointingHandCursor)
        b2.clicked.connect(self._browse_out)
        row3.addWidget(b2)
        exp_body.addLayout(row3)

        exp_body.addSpacing(14)
        opt_all = _RichOption(
            "Export all weapons",
            "Export Armament ignores the weapon dropdown and exports every weapon.",
            all_armament,
        )
        self.chk_all = opt_all.chk
        exp_body.addWidget(opt_all)

        exp_body.addSpacing(12)
        opt_sep = _RichOption(
            "Export internal modules as separate files",
            "When Internal modules is enabled, write X-Ray and collision/DM meshes to separate files instead of merging them into the main GLB/OBJ.",
            separate_internals,
            tooltip=(
                "Saves <model>_xray and <model>_collision next to the main exported model instead of\n"
                "merging them into a single GLB or OBJ file."
            ),
        )
        self.chk_sep_internals = opt_sep.chk
        exp_body.addWidget(opt_sep)

        exp_body.addSpacing(12)
        opt_loc = _RichOption(
            "Localize material and texture names",
            "Rename exported materials and texture files to their in-game localized names (e.g. R-74M instead of su_rvv_md). Creates readable fallback names when no localization exists.",
            localize_names,
            tooltip=(
                "Applies to GLB, OBJ, and UserSkin template exports. Updates material names, texture filenames,\n"
                "UV Guides, Details, and model references. In UserSkin .blk files, 'from:' keeps the internal\n"
                "War Thunder texture name while 'to:' points to the localized .tga file."
            ),
        )
        self.chk_localize = opt_loc.chk
        exp_body.addWidget(opt_loc)

        exp_body.addSpacing(12)
        opt_fast = _RichOption(
            "Fast export",
            "Speeds up decoding, animation calculations and OBJ writing. Turn off if an export looks wrong.",
            fast_export,
            badge="EXPERIMENTAL",
            tooltip=(
                "Applies to GLB and OBJ exports. Vertex / face decoding, vertex scaling and the OBJ text are\n"
                "computed with numpy instead of per-vertex Python loops; the GLB animation is decoded once.\n"
                "Takes effect on the next export."
            ),
        )
        self.chk_fast = opt_fast.chk
        exp_body.addWidget(opt_fast)
        lay.addWidget(g_exp)

        # 4. DISPLAY group
        g_disp, disp_body = self._make_group("DISPLAY")
        opt_icons = _RichOption(
            "Show weapon icons in loadout slots",
            "Turn off to show weapon names only.",
            loadout_icons,
        )
        self.chk_icons = opt_icons.chk
        disp_body.addWidget(opt_icons)
        lay.addWidget(g_disp)

        # 5. Bottom action bar (#191c19)
        actions = QWidget()
        actions.setObjectName("settingsActions")
        al = QHBoxLayout(actions)
        al.setContentsMargins(28, 16, 28, 16)
        al.setSpacing(10)
        al.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.setMinimumWidth(96)
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.clicked.connect(self.reject)
        save = QPushButton("Save")
        save.setObjectName("primary")
        save.setMinimumWidth(116)
        save.setDefault(True)
        save.setCursor(Qt.CursorShape.PointingHandCursor)
        save.clicked.connect(self.accept)
        al.addWidget(cancel)
        al.addWidget(save)
        lay.addWidget(actions)

    @staticmethod
    def _make_group(category: str) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("settingsGroup")
        hl = QHBoxLayout(frame)
        hl.setContentsMargins(28, 20, 28, 20)
        hl.setSpacing(16)

        cat = QLabel(category)
        cat.setObjectName("settingsCat")
        cat.setFixedWidth(140)
        cat.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        hl.addWidget(cat, 0, Qt.AlignmentFlag.AlignTop)

        body = QVBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(3)
        hl.addLayout(body, 1)
        return frame, body

    def _finish(self, mode: str) -> None:
        self.reload_mode = mode
        self.accept()

    def _browse_game(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Select the War Thunder folder",
                                             self.game_edit.text() or str(Path.home()))
        if d:
            self.game_edit.setText(d)

    def _browse_out(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Select the output folder",
                                             self.out_edit.text() or str(Path.home()))
        if d:
            self.out_edit.setText(d)

    # values ---------------------------------------------------------------------------------
    def game_dir(self) -> str:
        return self.game_edit.text().strip().strip('"')

    def out_dir(self) -> str:
        return self.out_edit.text().strip().strip('"')

    def all_armament(self) -> bool:
        return self.chk_all.isChecked()

    def loadout_icons(self) -> bool:
        return self.chk_icons.isChecked()

    def fast_export(self) -> bool:
        return self.chk_fast.isChecked()

    def separate_internals(self) -> bool:
        return self.chk_sep_internals.isChecked()

    def localize_names(self) -> bool:
        return self.chk_localize.isChecked()
