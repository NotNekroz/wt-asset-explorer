"""skin_dialog.py - FlightDesk-styled UserSkin template texture picker with live .blk preview."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QPlainTextEdit, QPushButton, QScrollArea, QSizeGrip, QVBoxLayout, QWidget,
)

from wtx.icons import SlashMark
from wtx.skin_blk import SKIN_EXT, blk_text
from wtx.skin_export import SkinTextureItem
from wtx.window_chrome import EdgeGrip, ShadowShell


_CHAN_ON_QSS = (
    "QPushButton { background:#48352a; border:1px solid #ff7942; border-radius:2px; "
    "color:#ffb995; font-family:Consolas, monospace; font-size:11px; font-weight:700; padding:2px 6px; }"
    "QPushButton:hover { background:#594032; }"
)
_CHAN_OFF_QSS = (
    "QPushButton { background:#171a18; border:1px solid #4e514c; border-radius:2px; "
    "color:#7e847b; font-family:Consolas, monospace; font-size:11px; font-weight:700; padding:2px 6px; }"
    "QPushButton:hover { border-color:#ff7942; color:#eeeae1; }"
)
_CHAN_NA_QSS = (
    "QPushButton { background:#1a1d1b; border:1px solid #2f332f; border-radius:2px; "
    "color:#424741; font-family:Consolas, monospace; font-size:11px; font-weight:700; padding:2px 6px; }"
)
_PRESET_ACTIVE_QSS = (
    "QPushButton { background:#48352a; border:1px solid #ff7942; border-radius:2px; "
    "color:#ffb995; padding:5px 12px; font-size:12px; }"
    "QPushButton:hover { background:#594032; }"
)
_PRESET_IDLE_QSS = (
    "QPushButton { background:#292d2a; border:1px solid #4e514c; border-radius:2px; "
    "color:#eeeae1; padding:5px 12px; font-size:12px; }"
    "QPushButton:hover { background:#3a3e38; }"
)


class _SkinPaperHeader(QWidget):
    """Warm technical-paper header with dot grid and drag-to-move matching SettingsDialog."""

    def __init__(self, dialog: QDialog, vehicle_name: str, vehicle_id: str):
        super().__init__(dialog)
        self._dlg = dialog
        self.setObjectName("settingsHead")
        self.setFixedHeight(64)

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
        hl.setContentsMargins(16, 10, 16, 10)
        hl.setSpacing(12)
        hl.addWidget(SlashMark(28, 22, color="#ed642d", stripe_w=4.4, gap=2.8))

        ttl = QLabel("CREATE USERSKIN TEMPLATE")
        ttl.setObjectName("settingsTitle")
        ttl.setStyleSheet("font-size:25px;")
        hl.addWidget(ttl)

        sub_txt = f"{vehicle_name}  \u00b7  {vehicle_id}" if vehicle_name and vehicle_name != vehicle_id else vehicle_id
        sub = QLabel(sub_txt)
        sub.setStyleSheet("font-family:Consolas, monospace; font-size:12px; font-weight:700; color:#4a5046; padding-top:4px;")
        hl.addWidget(sub)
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


class _TextureRow(QFrame):
    """One paired texture row: tristate master checkbox + name/id + independent _c and _n toggle pills."""

    def __init__(self, item: SkinTextureItem, localize_names: bool, on_change, parent=None, *, is_shared_n: bool = False):
        super().__init__(parent)
        self.item = item
        self._on_change = on_change
        self.c_on = bool(item.tex_c)
        self.n_on = bool(item.tex_n)
        self._updating = False

        self.setStyleSheet("QFrame { background:transparent; border-bottom:1px solid #2f332f; } QFrame:hover { background:#2c302c; }")

        hl = QHBoxLayout(self)
        hl.setContentsMargins(18, 6, 14, 6)
        hl.setSpacing(10)

        self.chk = QCheckBox()
        self.chk.setTristate(True)
        self.chk.setFixedSize(17, 17)
        self.chk.setStyleSheet("QCheckBox { background:transparent; spacing:0px; }")
        self.chk.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk.clicked.connect(self._on_master_clicked)
        hl.addWidget(self.chk, 0, Qt.AlignmentFlag.AlignVCenter)

        lbl_col = QVBoxLayout()
        lbl_col.setContentsMargins(0, 0, 0, 0)
        lbl_col.setSpacing(1)

        self.lbl_name = QLabel(item.display_name if localize_names else item.base_id)
        self.lbl_name.setCursor(Qt.CursorShape.PointingHandCursor)
        lbl_col.addWidget(self.lbl_name)

        shared_n = bool(
            item.tex_c
            and item.tex_n
            and (is_shared_n or item.tex_n[:-2].lower() != item.base_id.lower())
        )
        avail = " / ".join(s for s, has in (("_c", bool(item.tex_c)), ("_n", bool(item.tex_n))) if has)
        if shared_n:
            n_label = item.out_n if (localize_names and item.out_n) else item.tex_n
            sub_text = f"{item.base_id} (_c)  \u00b7  shared _n: {n_label}"
        else:
            sub_text = f"{item.base_id} ({avail})" if localize_names and item.display_name != item.base_id else avail
        self.lbl_sub = QLabel(sub_text)
        self.lbl_sub.setCursor(Qt.CursorShape.PointingHandCursor)
        lbl_col.addWidget(self.lbl_sub)
        hl.addLayout(lbl_col, 1)

        self.btn_c = QPushButton("_c")
        self.btn_c.setFixedSize(44, 22)
        if item.tex_c:
            self.btn_c.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_c.setToolTip(f"Include {item.out_c or item.tex_c}{SKIN_EXT}")
            self.btn_c.clicked.connect(self._toggle_c)
        else:
            self.btn_c.setEnabled(False)
            self.btn_c.setStyleSheet(_CHAN_NA_QSS)
        hl.addWidget(self.btn_c)

        self.btn_n = QPushButton("_n")
        self.btn_n.setFixedSize(44, 22)
        if item.tex_n:
            self.btn_n.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_n.setToolTip(f"Include {item.out_n or item.tex_n}{SKIN_EXT}")
            self.btn_n.clicked.connect(self._toggle_n)
        else:
            self.btn_n.setEnabled(False)
            self.btn_n.setStyleSheet(_CHAN_NA_QSS)
        hl.addWidget(self.btn_n)

        self.sync_visuals()

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            pos = e.position().toPoint()
            if not (
                self.chk.geometry().contains(pos)
                or self.btn_c.geometry().contains(pos)
                or self.btn_n.geometry().contains(pos)
            ):
                self._on_master_clicked()
        super().mouseReleaseEvent(e)

    def _on_master_clicked(self) -> None:
        any_on = (self.c_on and bool(self.item.tex_c)) or (self.n_on and bool(self.item.tex_n))
        target = not any_on
        prev_n = self.n_on
        self.set_channels(target, target, notify=False)
        n_changed = bool(self.item.tex_n) and (self.n_on != prev_n)
        self._on_change(self, target and bool(self.item.tex_c), target and bool(self.item.tex_n), n_changed=n_changed)

    def _toggle_c(self) -> None:
        self.c_on = not self.c_on
        self.sync_visuals()
        self._on_change(self, self.c_on, False, n_changed=False)

    def _toggle_n(self) -> None:
        self.n_on = not self.n_on
        self.sync_visuals()
        self._on_change(self, False, self.n_on, n_changed=True)

    def set_channels(self, c_val: bool, n_val: bool, *, notify: bool = False) -> None:
        self.c_on = bool(c_val) if self.item.tex_c else False
        self.n_on = bool(n_val) if self.item.tex_n else False
        self.sync_visuals()
        if notify:
            self._on_change(self, self.c_on, self.n_on)

    def is_fully_checked(self) -> bool:
        return (not self.item.tex_c or self.c_on) and (not self.item.tex_n or self.n_on)

    def sync_visuals(self) -> None:
        total = int(bool(self.item.tex_c)) + int(bool(self.item.tex_n))
        checked = int(self.c_on and bool(self.item.tex_c)) + int(self.n_on and bool(self.item.tex_n))

        self._updating = True
        if checked == 0:
            self.chk.setCheckState(Qt.CheckState.Unchecked)
        elif checked == total:
            self.chk.setCheckState(Qt.CheckState.Checked)
        else:
            self.chk.setCheckState(Qt.CheckState.PartiallyChecked)
        self._updating = False

        if checked == 0:
            self.lbl_name.setStyleSheet("font-weight:600; font-size:13px; color:#8c9288; border:none;")
            self.lbl_sub.setStyleSheet("font-family:Consolas, monospace; font-size:11px; color:#676d65; border:none;")
        else:
            self.lbl_name.setStyleSheet("font-weight:600; font-size:13px; color:#f0f0e8; border:none;")
            self.lbl_sub.setStyleSheet("font-family:Consolas, monospace; font-size:11px; color:#999f94; border:none;")

        if self.item.tex_c:
            self.btn_c.setStyleSheet(_CHAN_ON_QSS if self.c_on else _CHAN_OFF_QSS)
        if self.item.tex_n:
            self.btn_n.setStyleSheet(_CHAN_ON_QSS if self.n_on else _CHAN_OFF_QSS)


class SkinTemplateDialog(QDialog):
    """Popup allowing the user to pick which textures (_c / _n) enter the UserSkin .blk and export."""

    DEFAULT_SIZE = QSize(920, 760)
    MIN_SIZE = QSize(720, 520)

    def __init__(
        self,
        parent,
        vehicle_name: str,
        vehicle_id: str,
        items: list[SkinTextureItem],
        *,
        localize_names: bool = False,
        initial_size: QSize | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Create UserSkin Template")
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(self.MIN_SIZE)
        self._apply_initial_size(initial_size)

        self._vehicle_id = vehicle_id
        self._localize = localize_names
        self._rows: list[_TextureRow] = []
        self._rows_by_base: dict[str, _TextureRow] = {}
        self._group_rows: dict[str, list[_TextureRow]] = {}
        self._group_btns: dict[str, QPushButton] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        shell = ShadowShell()
        outer.addWidget(shell)

        grid = QGridLayout(shell)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(0)
        E = Qt.Edge
        C = Qt.CursorShape
        for r, c, edges, cur, kind in (
            (0, 0, E.TopEdge | E.LeftEdge, C.SizeFDiagCursor, "c"),
            (0, 1, E.TopEdge, C.SizeVerCursor, "h"),
            (0, 2, E.TopEdge | E.RightEdge, C.SizeBDiagCursor, "c"),
            (1, 0, E.LeftEdge, C.SizeHorCursor, "v"),
            (1, 2, E.RightEdge, C.SizeHorCursor, "v"),
            (2, 0, E.BottomEdge | E.LeftEdge, C.SizeBDiagCursor, "c"),
            (2, 1, E.BottomEdge, C.SizeVerCursor, "h"),
            (2, 2, E.BottomEdge | E.RightEdge, C.SizeFDiagCursor, "c"),
        ):
            grid.addWidget(EdgeGrip(edges, cur, kind), r, c)

        root = QFrame()
        root.setObjectName("settingsRoot")
        grid.addWidget(root, 1, 1)
        grid.setRowStretch(1, 1)
        grid.setColumnStretch(1, 1)

        lay = QVBoxLayout(root)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # 1. Warm paper header
        lay.addWidget(_SkinPaperHeader(self, vehicle_name, vehicle_id))

        # 2. Compact preset bar (no search bar)
        bar = QFrame()
        bar.setStyleSheet("QFrame { background:#1d201f; border-bottom:1px solid #434642; }")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(18, 10, 18, 10)
        bl.setSpacing(8)

        lbl_pre = QLabel("SELECT:")
        lbl_pre.setStyleSheet("font-family:Consolas, monospace; font-size:10px; font-weight:700; letter-spacing:1.4px; color:#999f94; border:none;")
        bl.addWidget(lbl_pre)

        self.btn_all = QPushButton("All")
        self.btn_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_all.clicked.connect(lambda: self._apply_preset("all"))
        bl.addWidget(self.btn_all)

        self.btn_veh = QPushButton("Vehicle only")
        self.btn_veh.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_veh.clicked.connect(lambda: self._apply_preset("vehicle"))
        bl.addWidget(self.btn_veh)

        self.btn_none = QPushButton("None")
        self.btn_none.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_none.clicked.connect(lambda: self._apply_preset("none"))
        bl.addWidget(self.btn_none)

        bl.addStretch(1)
        if localize_names:
            loc_tag = QLabel("LOCALIZED NAMES ON")
            loc_tag.setStyleSheet("font-family:Consolas, monospace; font-size:10px; font-weight:700; letter-spacing:1.2px; color:#ff915e; border:none;")
            bl.addWidget(loc_tag)
        lay.addWidget(bar)

        # 3. Split body: grouped texture picker (left) + live .blk preview (right)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        # Left pane
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(0)

        col_hdr = QFrame()
        col_hdr.setStyleSheet("QFrame { background:#191c1a; border-bottom:1px solid #343834; }")
        chl = QHBoxLayout(col_hdr)
        chl.setContentsMargins(18, 6, 14, 6)
        chl.setSpacing(10)
        h_lbl = QLabel("TEXTURE SET")
        h_lbl.setStyleSheet("font-family:Consolas, monospace; font-size:10px; font-weight:700; letter-spacing:1.4px; color:#999f94; border:none;")
        chl.addWidget(h_lbl, 1)
        for ch_txt in ("COLOR", "NORM"):
            hl_c = QLabel(ch_txt)
            hl_c.setFixedWidth(44)
            hl_c.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hl_c.setStyleSheet("font-family:Consolas, monospace; font-size:10px; font-weight:700; letter-spacing:0.8px; color:#999f94; border:none;")
            chl.addWidget(hl_c)
        ll.addWidget(col_hdr)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background:#222522; border:none; }")
        list_host = QWidget()
        list_host.setObjectName("skinListHost")
        list_host.setStyleSheet("QWidget#skinListHost { background:#222522; }")
        list_lay = QVBoxLayout(list_host)
        list_lay.setContentsMargins(0, 0, 0, 0)
        list_lay.setSpacing(0)

        group_order: list[str] = []
        grouped: dict[str, list[SkinTextureItem]] = {}
        n_counts: dict[str, int] = {}
        for it in items:
            if it.tex_n:
                nl = it.tex_n.lower()
                n_counts[nl] = n_counts.get(nl, 0) + 1
            if it.group not in grouped:
                group_order.append(it.group)
                grouped[it.group] = []
            grouped[it.group].append(it)

        for grp_name in group_order:
            grp_items = grouped[grp_name]
            gh = QFrame()
            gh.setStyleSheet("QFrame { background:#1c1f1d; border-bottom:1px solid #2e322e; }")
            ghl = QHBoxLayout(gh)
            ghl.setContentsMargins(18, 6, 14, 5)
            glbl = QLabel(f"{grp_name} ({len(grp_items)})")
            glbl.setStyleSheet("font-family:Consolas, monospace; font-size:10px; font-weight:700; letter-spacing:1.4px; color:#ff915e; border:none;")
            ghl.addWidget(glbl)
            ghl.addStretch(1)
            gbtn = QPushButton("Uncheck group")
            gbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            gbtn.setStyleSheet(
                "QPushButton { background:transparent; border:none; color:#b3baad; "
                "font-family:Consolas, monospace; font-size:10px; padding:0 2px; }"
                "QPushButton:hover { color:#ff915e; text-decoration:underline; }"
            )
            gbtn.clicked.connect(lambda _=False, g=grp_name: self._toggle_group(g))
            ghl.addWidget(gbtn)
            self._group_btns[grp_name] = gbtn
            list_lay.addWidget(gh)

            g_rows: list[_TextureRow] = []
            for it in grp_items:
                is_shared = bool(it.tex_n and n_counts.get(it.tex_n.lower(), 0) > 1)
                row = _TextureRow(it, localize_names, self._on_selection_changed, list_host, is_shared_n=is_shared)
                list_lay.addWidget(row)
                self._rows.append(row)
                self._rows_by_base[it.base_id.lower()] = row
                g_rows.append(row)
            self._group_rows[grp_name] = g_rows

        # Annotate rows that auto-include carrying pylons
        for row in self._rows:
            if row.item.linked_pylons:
                pl_names = [
                    (self._rows_by_base[b].item.display_name if localize_names else self._rows_by_base[b].item.base_id)
                    for b in row.item.linked_pylons
                    if b in self._rows_by_base
                ]
                if pl_names:
                    row.setToolTip("Auto-includes carrying pylon(s): " + ", ".join(pl_names))

        list_lay.addStretch(1)
        scroll.setWidget(list_host)
        ll.addWidget(scroll, 1)
        body.addWidget(left, 13)

        # Right pane: live .blk preview
        right = QFrame()
        right.setStyleSheet("QFrame { background:#171a18; border-left:1px solid #434642; }")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)

        r_hdr = QFrame()
        r_hdr.setStyleSheet("QFrame { background:#191c1a; border-bottom:1px solid #343834; border-left:none; }")
        rhl = QHBoxLayout(r_hdr)
        rhl.setContentsMargins(14, 6, 14, 6)
        r_lbl = QLabel("LIVE .BLK PREVIEW")
        r_lbl.setStyleSheet("font-family:Consolas, monospace; font-size:10px; font-weight:700; letter-spacing:1.4px; color:#999f94; border:none;")
        rhl.addWidget(r_lbl)
        rhl.addStretch(1)
        r_file = QLabel(f"{vehicle_id}.blk")
        r_file.setStyleSheet("font-family:Consolas, monospace; font-size:10px; font-weight:700; color:#ff915e; border:none;")
        rhl.addWidget(r_file)
        rl.addWidget(r_hdr)

        self.blk_preview = QPlainTextEdit()
        self.blk_preview.setReadOnly(True)
        self.blk_preview.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.blk_preview.setStyleSheet(
            "QPlainTextEdit { background:#171a18; color:#c8cec4; border:none; "
            "font-family:Consolas, monospace; font-size:11px; padding:10px 12px; }"
        )
        rl.addWidget(self.blk_preview, 1)
        body.addWidget(right, 9)

        lay.addLayout(body, 1)

        # 4. Companion output toggles
        opts = QFrame()
        opts.setStyleSheet("QFrame { background:#1d201f; border-top:1px solid #434642; }")
        ol = QHBoxLayout(opts)
        ol.setContentsMargins(18, 9, 18, 9)
        ol.setSpacing(20)
        self.chk_uv = QCheckBox("Generate UV Guides (selected only)")
        self.chk_uv.setChecked(True)
        self.chk_uv.setCursor(Qt.CursorShape.PointingHandCursor)
        ol.addWidget(self.chk_uv)

        self.chk_details = QCheckBox("Generate Details / Panel Lines (selected only)")
        self.chk_details.setChecked(True)
        self.chk_details.setCursor(Qt.CursorShape.PointingHandCursor)
        ol.addWidget(self.chk_details)
        ol.addStretch(1)
        lay.addWidget(opts)

        # 5. Bottom action bar
        actions = QWidget()
        actions.setObjectName("settingsActions")
        al = QHBoxLayout(actions)
        al.setContentsMargins(18, 13, 18, 13)
        al.setSpacing(10)

        self.lbl_summary = QLabel()
        self.lbl_summary.setStyleSheet("font-family:Consolas, monospace; font-size:11px; color:#b3baad;")
        al.addWidget(self.lbl_summary)
        al.addStretch(1)

        cancel = QPushButton("Cancel")
        cancel.setMinimumWidth(92)
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.clicked.connect(self.reject)
        al.addWidget(cancel)

        self.btn_create = QPushButton("Create Template")
        self.btn_create.setObjectName("primary")
        self.btn_create.setMinimumWidth(156)
        self.btn_create.setDefault(True)
        self.btn_create.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_create.clicked.connect(self.accept)
        al.addWidget(self.btn_create)

        grip = QSizeGrip(self)
        grip.setFixedSize(14, 14)
        al.addWidget(grip, 0, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight)
        lay.addWidget(actions)

        self._apply_preset("vehicle")

    def _apply_initial_size(self, initial_size: QSize | None) -> None:
        has_saved = isinstance(initial_size, QSize) and initial_size.isValid()
        target = initial_size if has_saved else self.DEFAULT_SIZE
        w = max(self.MIN_SIZE.width(), target.width())
        h = max(self.MIN_SIZE.height(), target.height())
        scr = (self.parentWidget().screen() if self.parentWidget() is not None else None) or QApplication.primaryScreen()
        if scr is not None:
            avail = scr.availableGeometry()
            cap = 1.0 if has_saved else 0.92
            w = min(w, max(self.MIN_SIZE.width(), int(avail.width() * cap)))
            h = min(h, max(self.MIN_SIZE.height(), int(avail.height() * cap)))
        self.resize(w, h)

    # ------------------------------------------------------------------ interactions
    def _set_preset_style(self, active: str | None) -> None:
        self.btn_all.setStyleSheet(_PRESET_ACTIVE_QSS if active == "all" else _PRESET_IDLE_QSS)
        self.btn_veh.setStyleSheet(_PRESET_ACTIVE_QSS if active == "vehicle" else _PRESET_IDLE_QSS)
        self.btn_none.setStyleSheet(_PRESET_ACTIVE_QSS if active == "none" else _PRESET_IDLE_QSS)

    def _apply_preset(self, mode: str) -> None:
        for row in self._rows:
            if mode == "all":
                row.set_channels(True, True)
            elif mode == "vehicle":
                is_veh = row.item.group == "VEHICLE"
                row.set_channels(is_veh, is_veh)
            else:
                row.set_channels(False, False)
        self._set_preset_style(mode)
        self._refresh()

    def _sync_shared_n(self, source_row: _TextureRow) -> None:
        tex_n = source_row.item.tex_n
        if not tex_n:
            return
        n_low = tex_n.lower()
        val = source_row.n_on
        for other in self._rows:
            if other is source_row or not other.item.tex_n:
                continue
            if other.item.tex_n.lower() == n_low and other.n_on != val:
                other.n_on = val
                other.sync_visuals()

    def _enable_linked_pylons(self, row: _TextureRow, want_c: bool, want_n: bool) -> None:
        if not (want_c or want_n) or not row.item.linked_pylons:
            return
        for pl_base in row.item.linked_pylons:
            pl_row = self._rows_by_base.get(pl_base)
            if pl_row is None:
                continue
            prev_n = pl_row.n_on
            new_c = pl_row.c_on or (want_c and bool(pl_row.item.tex_c))
            new_n = pl_row.n_on or (want_n and bool(pl_row.item.tex_n))
            # If the pylon only has one channel (e.g. _n only like MER), enable it whenever its weapon is selected
            if not pl_row.item.tex_c and pl_row.item.tex_n:
                new_n = True
            elif not pl_row.item.tex_n and pl_row.item.tex_c:
                new_c = True
            if new_c != pl_row.c_on or new_n != pl_row.n_on:
                pl_row.set_channels(new_c, new_n, notify=False)
                if new_n != prev_n:
                    self._sync_shared_n(pl_row)

    def _toggle_group(self, grp_name: str) -> None:
        rows = self._group_rows.get(grp_name) or []
        all_on = all(r.is_fully_checked() for r in rows)
        target = not all_on
        for r in rows:
            prev_n = r.n_on
            r.set_channels(target, target)
            if r.item.tex_n and r.n_on != prev_n:
                self._sync_shared_n(r)
            if target:
                self._enable_linked_pylons(r, bool(r.item.tex_c), bool(r.item.tex_n))
        self._set_preset_style(None)
        self._refresh()

    def _on_selection_changed(
        self,
        row: _TextureRow | None = None,
        added_c: bool = False,
        added_n: bool = False,
        *,
        n_changed: bool = False,
    ) -> None:
        if row is not None and n_changed:
            self._sync_shared_n(row)
        if row is not None and (added_c or added_n):
            self._enable_linked_pylons(row, added_c, added_n)
        self._set_preset_style(None)
        self._refresh()

    def _refresh(self) -> None:
        for grp_name, rows in self._group_rows.items():
            btn = self._group_btns.get(grp_name)
            if btn is not None:
                btn.setText("Uncheck group" if all(r.is_fully_checked() for r in rows) else "Check group")

        ordered_names: list[str] = []
        seen_low: set[str] = set()
        to_names: dict[str, str] = {}
        cnt_c = cnt_n = 0
        for row in self._rows:
            it = row.item
            if row.c_on and it.tex_c and it.tex_c.lower() not in seen_low:
                seen_low.add(it.tex_c.lower())
                ordered_names.append(it.tex_c)
                if self._localize and it.out_c:
                    to_names[it.tex_c] = it.out_c
                cnt_c += 1
            if row.n_on and it.tex_n and it.tex_n.lower() not in seen_low:
                seen_low.add(it.tex_n.lower())
                ordered_names.append(it.tex_n)
                if self._localize and it.out_n:
                    to_names[it.tex_n] = it.out_n
                cnt_n += 1

        total = cnt_c + cnt_n
        if total == 0:
            self.blk_preview.setPlainText(
                f"// Select at least one texture on the left\n// to include in {self._vehicle_id}.blk"
            )
            self.btn_create.setEnabled(False)
            self.btn_create.setText("Create Template")
        else:
            self.blk_preview.setPlainText(blk_text(ordered_names, SKIN_EXT, to_names=to_names if self._localize else None).rstrip())
            self.btn_create.setEnabled(True)
            self.btn_create.setText(f"Create Template ({total})")

        noun = "texture" if total == 1 else "textures"
        enoun = "entry" if total == 1 else "entries"
        self.lbl_summary.setText(f"{total} {noun} selected ({cnt_c} _c \u00b7 {cnt_n} _n) \u00b7 {total} .blk {enoun}")

    # ------------------------------------------------------------------ results
    def selected_textures(self) -> set[str]:
        out: set[str] = set()
        for row in self._rows:
            if row.c_on and row.item.tex_c:
                out.add(row.item.tex_c)
            if row.n_on and row.item.tex_n:
                out.add(row.item.tex_n)
        return out

    def include_uv_guides(self) -> bool:
        return self.chk_uv.isChecked()

    def include_details(self) -> bool:
        return self.chk_details.isChecked()
