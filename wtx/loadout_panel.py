"""loadout_panel.py - FlightDesk loadout rack (.rack): numbered 72x72 cells + 'Compatible equipment' popup.

All loadout rules (dependencies, bans, mass, grouping) stay in vehicle_core.Loadout; this module only renders them.
"""
from __future__ import annotations

import textwrap
from typing import Callable, Optional

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
    QScrollArea, QToolButton, QVBoxLayout, QWidget,
)

from vehicle_core.Icons import IconStore
from vehicle_core.Loadout import CHAPTER_TITLES, LoadoutData, PresetOption, fmt_kg
from wtx.icons import SlashMark

CELL = 72                        # exact 72x72 cell size from FlightDesk/hangar.css
ICON = 44                        # exact 44x44 icon size
_HEADER = Qt.ItemDataRole.UserRole + 1


def _dimmed(pix: QPixmap, opacity: float = 0.35) -> QPixmap:
    out = QPixmap(pix.size())
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setOpacity(opacity)
    p.drawPixmap(0, 0, pix)
    p.end()
    return out


class _ChoicePopup(QFrame):
    """Floating 'Compatible equipment' popup (matches FlightDesk/loadout.png)."""
    picked = Signal(str)
    closed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setObjectName("choicePopup")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        head = QWidget()
        head.setObjectName("popHeader")
        hl = QHBoxLayout(head)
        hl.setContentsMargins(14, 9, 8, 9)
        hl.setSpacing(8)
        ttl = QLabel("Compatible equipment")
        ttl.setObjectName("popTitle")
        hl.addWidget(ttl, 1)
        btn_x = QPushButton("\u00d7")
        btn_x.setObjectName("popClose")
        btn_x.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_x.clicked.connect(self.hide)
        hl.addWidget(btn_x)
        lay.addWidget(head)

        self.list = QListWidget()
        self.list.setObjectName("popList")
        self.list.setIconSize(QSize(32, 32))
        self.list.setUniformItemSizes(False)
        self.list.itemClicked.connect(self._clicked)
        lay.addWidget(self.list)

    def _clicked(self, item: QListWidgetItem):
        if item.data(_HEADER) or not (item.flags() & Qt.ItemFlag.ItemIsEnabled):
            return
        self.hide()
        self.picked.emit(item.data(Qt.ItemDataRole.UserRole) or "")

    def hideEvent(self, e):
        super().hideEvent(e)
        self.closed.emit()


class LoadoutPanel(QFrame):
    changed = Signal()           # the selection changed (by the user or by a stock loadout)
    message = Signal(str)        # one-line notes for the status log

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("rack")
        self._data: Optional[LoadoutData] = None
        self._icons: Optional[IconStore] = None
        self._name_for: Optional[Callable[[str], Optional[str]]] = None
        self._sel: dict[int, str] = {}
        self._cells: dict[int, QToolButton] = {}
        self._cell_wraps: list[QWidget] = []
        self._pixcache: dict[str, Optional[QPixmap]] = {}
        self._icon_warned: set[str] = set()
        self._popup = _ChoicePopup(self)
        self._popup.picked.connect(self._on_picked)
        self._popup.closed.connect(self._on_popup_closed)
        self._popup_slot: Optional[int] = None
        self.use_icons = False                   # set from Settings (main window); off = weapon names

        lv = QVBoxLayout(self)
        lv.setContentsMargins(24, 12, 24, 14)
        lv.setSpacing(10)

        # Header row: /// LOADOUT  12 / 12   <stretch>   Stock loadout [combo] [Clear All Slots]
        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(SlashMark(16, 12))
        lbl_head = QLabel("LOADOUT")
        lbl_head.setObjectName("rackHead")
        top.addWidget(lbl_head)
        self.lbl_total = QLabel("")
        self.lbl_total.setObjectName("rackTotal")
        top.addWidget(self.lbl_total)
        top.addStretch(1)

        lbl_stock = QLabel("Stock loadout")
        lbl_stock.setObjectName("muted")
        top.addWidget(lbl_stock)
        self.combo_stock = QComboBox()
        self.combo_stock.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_stock.setMinimumContentsLength(14)
        self.combo_stock.setMinimumWidth(170)
        self.combo_stock.currentIndexChanged.connect(self._on_stock_changed)
        top.addWidget(self.combo_stock)

        btn_clear = QPushButton("Clear All Slots")
        btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_clear.clicked.connect(self.clear)
        top.addWidget(btn_clear)
        lv.addLayout(top)

        # Hidden state holder for icon toggle (controlled from Settings)
        self.chk_icons = QCheckBox("Icons", self)
        self.chk_icons.toggled.connect(self._on_icons_toggled)
        self.chk_icons.hide()

        # Horizontal scroll area holding numbered slot columns (01, 02, ... above each 72x72 cell)
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        self.area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setFixedHeight(CELL + 34)      # 18px slot number + 4px gap + 72px cell + 12px scrollbar room
        self.host = QWidget()
        self.host.setStyleSheet("background: transparent;")
        self.row = QHBoxLayout(self.host)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(10)
        self.row.addStretch(1)
        self.area.setWidget(self.host)
        lv.addWidget(self.area)
        self.hide()

    # ------------------------------------------------------------------ public
    def selection(self) -> dict[int, str]:
        return dict(self._sel)

    def data(self) -> Optional[LoadoutData]:
        return self._data

    def counts(self) -> tuple[int, int]:
        """(filled_slots, total_slots)."""
        if not self._data:
            return 0, 0
        cells = self._data.cells
        filled = sum(1 for s in cells if s.index in self._sel)
        return filled, len(cells)

    def summary(self) -> str:
        if not self._sel:
            return "bare jet (no slot chosen)"
        return ", ".join(f"slot {s}: {p}" for s, p in sorted(self._sel.items()))

    def set_data(self, data: Optional[LoadoutData], icons: Optional[IconStore] = None,
                 name_for: Optional[Callable[[str], Optional[str]]] = None) -> None:
        """Fill the panel for a vehicle. None (or a vehicle whose slots offer no choice) hides it."""
        self._data, self._icons, self._name_for = data, icons, name_for
        self._sel = {}
        self._pixcache = {}
        self._popup.hide()
        self._clear_row()
        self.combo_stock.blockSignals(True)
        self.combo_stock.clear()
        self.combo_stock.blockSignals(False)
        if data is None or not data.has_choices:
            self._data = None
            self.lbl_total.setText("")
            self.setVisible(False)
            return
        self.combo_stock.blockSignals(True)
        self.combo_stock.addItem("Custom / none", None)
        for st in data.stock:
            self.combo_stock.addItem(st.label, st.name)
        self.combo_stock.blockSignals(False)

        for disp_idx, slot in enumerate(data.cells, start=1):
            wrap = QWidget()
            wl = QVBoxLayout(wrap)
            wl.setContentsMargins(0, 0, 0, 0)
            wl.setSpacing(4)

            num = QLabel(f"{disp_idx:02d}")
            num.setObjectName("slotNum")
            num.setAlignment(Qt.AlignmentFlag.AlignCenter)
            wl.addWidget(num)

            btn = QToolButton()
            btn.setObjectName("slot")
            btn.setFixedSize(CELL, CELL)
            btn.setIconSize(QSize(ICON, ICON))
            btn.setAutoRaise(False)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setProperty("slot_index", slot.index)
            btn.installEventFilter(self)
            btn.clicked.connect(lambda _c=False, s=slot.index: self._open_popup(s))
            wl.addWidget(btn)

            self.row.insertWidget(self.row.count() - 1, wrap)
            self._cell_wraps.append(wrap)
            self._cells[slot.index] = btn

        self._refresh()
        self.setVisible(True)

    def eventFilter(self, obj, event):
        # Right-click a slot cell to clear it quickly (from FlightDesk/hangar.js)
        if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.RightButton:
            slot_idx = obj.property("slot_index")
            if slot_idx is not None and slot_idx in self._sel:
                self._popup_slot = int(slot_idx)
                self._on_picked("")
                return True
        return super().eventFilter(obj, event)

    def set_use_icons(self, on: bool) -> None:
        """Show the weapon icons (True) or the weapon names (False) in the slot cells."""
        self.chk_icons.setChecked(bool(on))

    def clear(self) -> None:
        self._set_selection({}, announce=False)
        self.combo_stock.blockSignals(True)
        self.combo_stock.setCurrentIndex(0)
        self.combo_stock.blockSignals(False)

    # ------------------------------------------------------------------ internals
    def _clear_row(self) -> None:
        for w in self._cell_wraps:
            self.row.removeWidget(w)
            w.deleteLater()
        self._cell_wraps = []
        self._cells = {}

    def _display(self, stem: str) -> str:
        name = None
        if self._name_for:
            try:
                name = self._name_for(stem)
            except Exception:
                name = None
        return name or stem.replace("_", " ")

    def _title(self, opt: PresetOption) -> str:
        names = []
        for e in opt.entries:
            n = self._display(e.stem)
            if n not in names:
                names.append(n)
        return ", ".join(names) or opt.label

    def _details(self, opt: PresetOption) -> str:
        if not opt.entries:
            return opt.label
        parts = []
        for e in opt.entries:
            ammo = f"Ammo: {e.ammo}, " if e.ammo else ""
            parts.append(f"{self._display(e.stem)} ({ammo}Mass: {fmt_kg(e.mass_kg)} kg)")
        return "\n".join(parts)

    def _pixmap(self, icon: str) -> Optional[QPixmap]:
        if icon in self._pixcache:
            return self._pixcache[icon]
        pix = None
        if self._icons is not None:
            path = self._icons.path(icon)
            if path:
                q = QPixmap(str(path))
                pix = q if not q.isNull() else None
        self._pixcache[icon] = pix
        return pix

    def _report_missing_icon(self, name: str) -> None:
        store = self._icons
        why = "no icon store (the game data was loaded without icons)" if store is None else store.why_missing(name)
        key = why.split(":")[0] if "folder" in why else (why.split(" in ")[0] if why.startswith("no ") else why)
        if why and key not in self._icon_warned:
            self._icon_warned.add(key)
            self.message.emit(f"[warning] weapon icons not shown ({name or '?'}): {why}")

    def _icon_for(self, opt: PresetOption, dim: bool = False, size: int = ICON) -> Optional[QIcon]:
        pix = self._pixmap(opt.icon)
        if pix is None:
            return None
        pix = pix.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        return QIcon(_dimmed(pix) if dim else pix)

    def _set_btn_prop(self, btn: QToolButton, key: str, val) -> None:
        if btn.property(key) != val:
            btn.setProperty(key, val)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _refresh(self) -> None:
        d = self._data
        if d is None:
            return
        filled, total = self.counts()
        self.lbl_total.setText(f"{filled} / {total}")
        for slot in d.cells:
            btn = self._cells.get(slot.index)
            if btn is None:
                continue
            chosen = d.option(slot.index, self._sel[slot.index]) if slot.index in self._sel else None
            btn.setText("")
            btn.setIcon(QIcon())
            if chosen is not None:
                ic = self._icon_for(chosen) if self.use_icons else None
                if ic is None and self.use_icons:
                    self._report_missing_icon(chosen.icon)
                if ic is not None:
                    btn.setIcon(ic)
                    btn.setText(textwrap.shorten(self._title(chosen), 12, placeholder="..."))
                    btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
                else:
                    btn.setText(textwrap.fill(self._title(chosen), 11, max_lines=4, placeholder="..."))
                    btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
                tip = self._details(chosen) + "\n(Right-click to clear)"
            else:
                tip = f"Slot {slot.index}: empty - click to choose"
                btn.setText("+")
                btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
            btn.setToolTip(tip)
            self._set_btn_prop(btn, "empty", chosen is None)
            self._set_btn_prop(btn, "active", self._popup.isVisible() and self._popup_slot == slot.index)
            btn.setCheckable(False)
            btn.setEnabled(True)

    def _set_selection(self, sel: dict[int, str], announce: bool = True) -> None:
        d = self._data
        if d is None:
            return
        valid = {s.index for s in d.slots}
        clean = {s: p for s, p in sel.items() if s in valid and d.option(s, p) is not None}
        old = self._sel
        self._sel = clean
        self._refresh()
        if announce:
            for s in sorted((set(old) | set(clean))):
                if old.get(s) != clean.get(s):
                    self.message.emit(f"Loadout: slot {s} -> {clean[s]}" if s in clean else f"Loadout: slot {s} cleared")
        self.changed.emit()

    def _on_popup_closed(self) -> None:
        for btn in self._cells.values():
            self._set_btn_prop(btn, "active", False)

    def _open_popup(self, slot_index: int) -> None:
        d = self._data
        slot = next((s for s in d.cells if s.index == slot_index), None) if d else None
        if slot is None or not slot.presets:
            return
        self._popup_slot = slot_index
        lst = self._popup.list
        lst.clear()
        cur = self._sel.get(slot_index)

        head_color = QColor("#ff915e")
        head_font = QFont("Consolas", 9)
        head_font.setBold(True)
        head_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.2)
        active_bg = QColor("#48352a")
        active_fg = QColor("#ffb995")

        for chapter, items in d.groups(slot):
            head = QListWidgetItem(CHAPTER_TITLES.get(chapter, "OTHER").upper())
            head.setData(_HEADER, True)
            head.setFlags(Qt.ItemFlag.NoItemFlags)
            head.setForeground(head_color)
            head.setBackground(QColor("#191c1a"))
            head.setFont(head_font)
            lst.addItem(head)
            for opt in items:
                label = f"{self._title(opt)}  ({fmt_kg(opt.mass_kg)} kg)"
                if opt.name == cur:
                    label = f"{label}   \u2713"
                it = QListWidgetItem(label)
                it.setData(Qt.ItemDataRole.UserRole, opt.name)
                is_banned = d.banned(self._sel, slot_index, opt.name)
                ic = self._icon_for(opt, dim=is_banned, size=32) if self.use_icons else None
                if ic is not None:
                    it.setIcon(ic)
                tip = self._details(opt)
                if is_banned:
                    it.setFlags(Qt.ItemFlag.NoItemFlags)
                    tip += "\n(not available with the weapons chosen in the other slots)"
                if opt.req_mod:
                    tip += "\nNeeds: " + ", ".join(opt.req_mod)
                it.setToolTip(tip)
                if opt.name == cur:
                    it.setBackground(active_bg)
                    it.setForeground(active_fg)
                    f = QFont(lst.font())
                    f.setBold(True)
                    it.setFont(f)
                lst.addItem(it)

        # "Remove equipment" at the bottom (matches FlightDesk/loadout.png)
        rem = QListWidgetItem("Remove equipment")
        rem.setData(Qt.ItemDataRole.UserRole, "")
        rem.setForeground(QColor("#b3baad"))
        lst.addItem(rem)

        btn = self._cells[slot_index]
        for s_idx, b in self._cells.items():
            self._set_btn_prop(b, "active", s_idx == slot_index)

        w = max(320, min(540, lst.sizeHintForColumn(0) + 72))
        row_h = max(38, lst.sizeHintForRow(0)) if lst.count() else 40
        h = min(500, row_h * min(lst.count(), 12) + 46)

        # Prefer opening ABOVE the slot (matches FlightDesk/loadout.png), fallback below if tight
        scr = btn.screen() or QGuiApplication.primaryScreen()
        area = scr.availableGeometry()
        above = btn.mapToGlobal(btn.rect().topLeft())
        below = btn.mapToGlobal(btn.rect().bottomLeft())
        room_above = above.y() - area.top() - 10
        room_below = area.bottom() - below.y() - 10
        if h <= room_above or room_above >= room_below:
            h = max(140, min(h, room_above))
            y = above.y() - h - 6
        else:
            h = max(140, min(h, room_below))
            y = below.y() + 6
        w = min(w, area.width() - 16)
        x = max(area.left() + 8, min(above.x(), area.right() - w - 8))
        self._popup.resize(w, h)
        self._popup.move(x, y)
        self._popup.show()

    def _on_icons_toggled(self, on: bool) -> None:
        self.use_icons = bool(on)
        self._refresh()

    def _on_picked(self, preset: str) -> None:
        if self._data is None or self._popup_slot is None:
            return
        slot = self._popup_slot
        old = dict(self._sel)
        if preset and self._data.banned(old, slot, preset):
            return
        new = self._data.choose(old, slot, preset or None)
        for s in sorted((set(old) | set(new)) - {slot}):
            if old.get(s) != new.get(s):
                self.message.emit(f"Loadout: slot {s} -> {new[s]} (required by slot {slot})" if s in new
                                  else f"Loadout: slot {s} cleared (it belonged to slot {slot})")
        self._set_selection(new, announce=False)
        if preset:
            self.message.emit(f"Loadout: slot {slot} -> {preset}")
        self.combo_stock.blockSignals(True)
        self.combo_stock.setCurrentIndex(0)
        self.combo_stock.blockSignals(False)

    def _on_stock_changed(self) -> None:
        name = self.combo_stock.currentData()
        if not name or self._data is None:
            return
        self._set_selection(self._data.stock_selection(name), announce=False)
        self.message.emit(f"Loadout: stock loadout '{self.combo_stock.currentText()}' loaded -> {self.summary()}")
