"""theme.py - Military aviation catalogue stylesheet (tokens from FlightDesk/hangar.css & settings.css)."""
from __future__ import annotations

import tempfile
from pathlib import Path

# Core FlightDesk palette
BG = "#1d201f"           # main dark console
CHROME = "#141715"       # top header & bottom footer
SIDEBAR = "#222522"      # left vehicle index & settings body
SIDEBAR_HEAD = "#191c1a" # VEHICLE / NATION bar & settings action bar
RACK = "#262a27"         # loadout strip
FIELD = "#171a18"        # inputs, dropdowns
SLOT_BG = "#191c1b"      # loadout 72x72 slot background
BTN_BG = "#292d2a"       # standard button
BTN_HOVER = "#3a3e38"    # hover surface
BORDER = "#4e514c"       # control outline
RULE = "#434642"         # structural hairline divider
ROW_RULE = "#343834"     # sidebar item separator
TEXT = "#eeeae1"         # primary warm off-white ink
MUTED = "#b3baad"        # secondary muted text
MUTED_DIM = "#999f94"    # captions / counts
HOT = "#ff7942"          # burnt orange primary accent
HOT_HOVER = "#ff9567"    # burnt orange hover
HOT_INK = "#1a1b17"      # dark ink on burnt orange CTA
SELECT_BG = "#48352a"    # active row / slot fill
SELECT_INK = "#ffb995"   # active row text

# Write tiny crisp SVG checkmark + down-arrow into temp for QSS url()
_ASSET_DIR = Path(tempfile.gettempdir()) / "wt_asset_explorer_ui_svg"
_ASSET_DIR.mkdir(parents=True, exist_ok=True)

_CHECK_SVG = _ASSET_DIR / "check.svg"
_CHECK_SVG.write_text(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
    '<rect width="16" height="16" rx="2" fill="#ff7942"/>'
    '<path d="M3.5 8.3L6.6 11.4L12.6 4.8" fill="none" stroke="#1a1b17" '
    'stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    encoding="utf-8",
)

_CHECK_DIS_SVG = _ASSET_DIR / "check_dis.svg"
_CHECK_DIS_SVG.write_text(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
    '<rect width="16" height="16" rx="2" fill="#63402e"/>'
    '<path d="M3.5 8.3L6.6 11.4L12.6 4.8" fill="none" stroke="#262420" '
    'stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    encoding="utf-8",
)

_INDET_SVG = _ASSET_DIR / "indet.svg"
_INDET_SVG.write_text(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
    '<rect x="0.5" y="0.5" width="15" height="15" rx="2" fill="#48352a" stroke="#ff7942"/>'
    '<line x1="3.5" y1="8" x2="12.5" y2="8" stroke="#ffb995" stroke-width="2.3" stroke-linecap="round"/></svg>',
    encoding="utf-8",
)

_ARROW_SVG = _ASSET_DIR / "arrow_down.svg"
_ARROW_SVG.write_text(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 12 12">'
    '<path d="M2.5 4.2L6 7.8L9.5 4.2" fill="none" stroke="#c9cac4" '
    'stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    encoding="utf-8",
)

_CHK_URL = _CHECK_SVG.as_posix()
_CHK_DIS_URL = _CHECK_DIS_SVG.as_posix()
_INDET_URL = _INDET_SVG.as_posix()
_ARR_URL = _ARROW_SVG.as_posix()

QSS = f"""
QMainWindow {{ background:transparent; }}
QDialog {{ background:{SIDEBAR}; color:{TEXT}; }}
QWidget {{ color:{TEXT}; font-size:13px; }}
QLabel {{ background:transparent; }}

/* Frameless window root */
QFrame#root {{ background:{BG}; border:1px solid #353834; border-radius:6px; }}
QFrame#root[max="true"] {{ border-radius:0px; border:none; }}

/* Top header bar (#141715) */
QWidget#titlebar {{ background:{CHROME}; border-bottom:1px solid #101210; border-top-left-radius:5px; border-top-right-radius:5px; }}
QFrame#root[max="true"] QWidget#titlebar {{ border-radius:0px; }}
QLabel#brandTitle {{ font-family:'Impact', 'Arial Narrow', sans-serif; font-size:20px; font-weight:400; letter-spacing:0.6px; color:{TEXT}; }}
QFrame#brandSep {{ background:#60615a; max-width:1px; min-width:1px; }}
QLabel#brandSub {{ color:#c9cac4; font-size:13px; }}
QPushButton#headerBtn {{ background:transparent; border:none; border-radius:2px; padding:6px 10px; color:{TEXT}; font-size:13px; }}
QPushButton#headerBtn:hover {{ background:#252926; }}
QPushButton#winbtn, QPushButton#winclose {{ background:transparent; border:none; border-radius:0px; padding:0; color:#c9cac4; }}
QPushButton#winbtn:hover {{ background:#292d2a; color:{TEXT}; }}
QPushButton#winclose:hover {{ background:#c42b1c; color:white; }}

/* Splitter */
QSplitter::handle {{ background:#121513; width:1px; }}

/* Left sidebar (#222522) */
QFrame#sidebar {{ background:{SIDEBAR}; border-right:1px solid #121513; }}
QLabel#secHead {{ font-family:'Consolas', monospace; font-size:11px; font-weight:700; letter-spacing:1.6px; color:#d0d1c8; }}
QLabel#rackHead {{ font-family:'Consolas', monospace; font-size:11px; font-weight:700; letter-spacing:1.6px; color:#eeeeee; }}
QLabel#rackTotal {{ font-family:'Consolas', monospace; font-size:12px; color:{MUTED}; }}
QLabel#sidebarCaps {{ background:{SIDEBAR_HEAD}; color:{MUTED_DIM}; font-family:'Consolas', monospace; font-size:10px; font-weight:700; letter-spacing:1.6px; padding:8px 16px; border-top:1px solid #2b2f2b; border-bottom:1px solid #2b2f2b; }}
QLabel#sidebarCount {{ color:{MUTED_DIM}; font-family:'Consolas', monospace; font-size:10px; font-weight:700; letter-spacing:1.6px; padding:10px 16px; border-top:1px solid #2b2f2b; }}

/* Sidebar vehicle list */
QTreeWidget#vehicleTree {{ background:{SIDEBAR}; border:none; outline:0; }}
QTreeWidget#vehicleTree::item {{ padding:7px 14px; border-bottom:1px solid {ROW_RULE}; color:{TEXT}; }}
QTreeWidget#vehicleTree::item:hover {{ background:{BTN_HOVER}; }}
QTreeWidget#vehicleTree::item:selected {{ background:{SELECT_BG}; color:{SELECT_INK}; border-left:4px solid {HOT}; }}

/* Standard list widget (AssetPicker / Popup) */
QListWidget {{ background:{FIELD}; border:1px solid {BORDER}; border-radius:2px; outline:0; }}
QListWidget::item {{ padding:6px 10px; }}
QListWidget::item:hover {{ background:{BTN_HOVER}; }}
QListWidget::item:selected {{ background:{SELECT_BG}; color:{SELECT_INK}; }}

/* Inputs & ComboBoxes */
QLineEdit, QComboBox {{ background:{FIELD}; border:1px solid {BORDER}; border-radius:2px; padding:7px 10px; color:{TEXT}; selection-background-color:{SELECT_BG}; selection-color:{SELECT_INK}; }}
QComboBox:hover {{ border-color:#5a6058; background:#232724; }}
QLineEdit:focus, QComboBox:focus {{ border-color:{HOT}; }}
QLineEdit:disabled, QComboBox:disabled {{ color:#6d726a; background:#212422; border-color:#353834; }}
QLineEdit::placeholder {{ color:#7f857b; }}
QComboBox::drop-down {{ border:none; width:24px; subcontrol-position:right center; }}
QComboBox::down-arrow {{ image:url({_ARR_URL}); width:10px; height:10px; }}
QComboBox QAbstractItemView {{ background:#242824; border:1px solid #51564f; selection-background-color:{SELECT_BG}; selection-color:{SELECT_INK}; outline:0; padding:2px 0; }}
QComboBox#filterCombo {{ padding:6px 8px; font-size:12px; }}

/* Standard Buttons */
QPushButton {{ background:{BTN_BG}; color:{TEXT}; border:1px solid {BORDER}; border-radius:2px; padding:8px 14px; }}
QPushButton:hover {{ background:{BTN_HOVER}; }}
QPushButton:pressed {{ background:#313530; }}
QPushButton:disabled {{ color:#6d726a; background:#212422; border-color:#353834; }}

/* Burnt-orange Primary CTA (Export Vehicle & Settings Save) */
QPushButton#primary {{ background:{HOT}; color:{HOT_INK}; border:none; border-radius:2px; font-size:15px; font-weight:700; padding:12px 16px; }}
QPushButton#primary:hover {{ background:{HOT_HOVER}; }}
QPushButton#primary:pressed {{ background:#e56632; }}
QPushButton#primary:disabled {{ background:#55392a; color:#9b887b; }}

/* Loadout rack (#262a27) */
QFrame#rack {{ background:{RACK}; border-top:1px solid #161816; border-bottom:1px solid {RULE}; }}
QLabel#slotNum {{ font-family:'Consolas', monospace; font-size:10px; font-weight:700; letter-spacing:1.4px; color:#a1a79f; }}
QToolButton#slot {{ background:{SLOT_BG}; border:1px solid #555951; border-radius:4px; color:{TEXT}; font-size:10px; padding:3px 2px; }}
QToolButton#slot:hover {{ border-color:{HOT}; background:#493529; }}
QToolButton#slot[active="true"] {{ border-color:{HOT}; background:#493529; }}
QToolButton#slot[empty="true"] {{ font-family:'Consolas', monospace; font-size:22px; color:#929890; }}

/* Loadout popup (.pop) */
QFrame#choicePopup {{ background:#242824; border:1px solid #51564f; }}
QWidget#popHeader {{ background:#242824; border-bottom:1px solid {ROW_RULE}; }}
QLabel#popTitle {{ color:{TEXT}; font-weight:700; font-size:13px; }}
QPushButton#popClose {{ background:transparent; border:none; color:{MUTED}; font-size:16px; padding:2px 6px; }}
QPushButton#popClose:hover {{ color:{TEXT}; background:{BTN_HOVER}; }}
QListWidget#popList {{ background:#242824; border:none; outline:0; }}
QListWidget#popList::item {{ padding:6px 12px; border-bottom:1px solid #2e322e; color:{TEXT}; }}
QListWidget#popList::item:hover {{ background:{BTN_HOVER}; }}
QListWidget#popList::item:selected {{ background:{SELECT_BG}; color:{SELECT_INK}; }}

/* Bottom 4-column console (article #1d201f) */
QWidget#mainPane {{ background:{BG}; }}
QFrame#consoleBar {{ background:{BG}; }}
QFrame#colSep {{ background:{RULE}; max-width:1px; min-width:1px; }}
QLabel#summary {{ font-family:'Consolas', monospace; font-size:12px; color:{MUTED}; }}
QLabel#muted {{ color:{MUTED}; }}

/* Checkboxes with burnt-orange tick */
QCheckBox {{ spacing:8px; color:{TEXT}; }}
QCheckBox:disabled {{ color:#70756d; }}
QCheckBox::indicator {{ width:15px; height:15px; border:1px solid #5a5e58; border-radius:2px; background:{FIELD}; }}
QCheckBox::indicator:hover {{ border-color:{HOT}; }}
QCheckBox::indicator:checked {{ image:url({_CHK_URL}); border:none; background:transparent; }}
QCheckBox::indicator:indeterminate {{ image:url({_INDET_URL}); border:none; background:transparent; }}
QCheckBox::indicator:checked:disabled {{ image:url({_CHK_DIS_URL}); border:none; background:transparent; }}
QCheckBox::indicator:disabled {{ border-color:#3a3d38; background:#1c1f1d; }}

/* Footer status bar (#141715, 33px) */
QWidget#footer {{ background:{CHROME}; border-top:1px solid #282b28; border-bottom-left-radius:5px; border-bottom-right-radius:5px; }}
QFrame#root[max="true"] QWidget#footer {{ border-radius:0px; }}
QLabel#statusText {{ color:#c6cabf; font-size:12px; }}
QPushButton#logs {{ background:transparent; border:none; padding:2px 8px; color:#c6cabf; font-size:12px; }}
QPushButton#logs:hover {{ color:{TEXT}; }}
QPushButton#logs:checked {{ color:{HOT}; }}

/* Log console */
QPlainTextEdit#logConsole {{ background:#111312; color:#cccccc; border:none; border-top:1px solid {RULE}; selection-background-color:{SELECT_BG}; }}

/* Progress bar */
QProgressBar {{ background:#262a27; border:none; border-radius:2px; max-height:5px; }}
QProgressBar::chunk {{ background:{HOT}; border-radius:2px; }}

/* Settings dialog (settings.css) */
QFrame#settingsRoot {{ background:{SIDEBAR}; border:1px solid #575b51; }}
QWidget#settingsHead {{ background:#deded2; border-bottom:1px solid #383c32; }}
QLabel#settingsTitle {{ font-family:'Impact', 'Arial Narrow', sans-serif; font-size:30px; font-weight:400; letter-spacing:1px; color:#232821; }}
QPushButton#settingsClose {{ background:transparent; border:none; color:#232821; font-size:24px; padding:2px 10px; border-radius:2px; }}
QPushButton#settingsClose:hover {{ background:#c8cabd; }}
QFrame#settingsGroup {{ background:transparent; border-bottom:1px solid {RULE}; }}
QLabel#settingsCat {{ font-family:'Consolas', monospace; font-size:11px; font-weight:700; letter-spacing:1.6px; color:#ff915e; }}
QLabel#settingsFieldLbl {{ font-weight:600; font-size:13px; color:#f0f0e8; }}
QLabel#settingsDesc {{ color:#b9bfb4; font-size:12px; }}
QLabel#settingsBadge {{ font-family:'Consolas', monospace; font-size:10px; font-weight:700; letter-spacing:1px; color:#ffa06f; }}
QWidget#settingsActions {{ background:{SIDEBAR_HEAD}; }}

/* Scrollbars */
QScrollBar:vertical {{ background:transparent; width:8px; margin:0; }}
QScrollBar::handle:vertical {{ background:#444842; border-radius:4px; min-height:28px; }}
QScrollBar::handle:vertical:hover {{ background:#585d56; }}
QScrollBar:horizontal {{ background:transparent; height:7px; margin:0; }}
QScrollBar::handle:horizontal {{ background:#444842; border-radius:3px; min-width:28px; }}
QScrollBar::handle:horizontal:hover {{ background:#585d56; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background:none; width:0; height:0; }}

QToolTip {{ background:#242824; color:{TEXT}; border:1px solid #575b51; padding:5px 7px; }}
"""
