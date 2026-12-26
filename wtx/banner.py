"""banner.py - Nation-specific technical-paper vehicle preview banner (FlightDesk/nations.html & clean.png)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
from PySide6.QtCore import QByteArray, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontMetrics, QImage, QLinearGradient, QPainter, QPen, QPixmap,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication, QSizePolicy, QWidget

from wtx.fonts import symbols_first

# ------------------------------------------------------------------ SVG flags & watermarks from FlightDesk/nations.html
_STAR = '<path d="M0-50 11-15 48-15 18 6 29 41 0 20-29 41-18 6-48-15-11-15Z"/>'

_FLAG_SVGS: dict[str, str] = {
    "USA": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60">'
        '<rect width="100" height="60" fill="#ffffff"/>'
        '<g fill="#ad4640">'
        '<rect y="0" width="100" height="4.62"/><rect y="9.23" width="100" height="4.62"/>'
        '<rect y="18.46" width="100" height="4.62"/><rect y="27.69" width="100" height="4.62"/>'
        '<rect y="36.92" width="100" height="4.62"/><rect y="46.15" width="100" height="4.62"/>'
        '<rect y="55.38" width="100" height="4.62"/></g>'
        '<rect width="42" height="32.4" fill="#2a4162"/></svg>'
    ),
    "Japan": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60">'
        '<rect width="100" height="60" fill="#ffffff"/>'
        '<circle cx="50" cy="30" r="17.5" fill="#bb3536"/></svg>'
    ),
    "France": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60">'
        '<rect width="33.4" height="60" fill="#244877"/>'
        '<rect x="33.3" width="33.4" height="60" fill="#ffffff"/>'
        '<rect x="66.6" width="33.4" height="60" fill="#bd4643"/></svg>'
    ),
    "Germany": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60">'
        '<rect y="0" width="100" height="20" fill="#252623"/>'
        '<rect y="20" width="100" height="20" fill="#bb3930"/>'
        '<rect y="40" width="100" height="20" fill="#dfa439"/></svg>'
    ),
    "Britain": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60">'
        '<rect width="100" height="60" fill="#173969"/>'
        '<path d="M0 0L100 60M100 0L0 60" stroke="#ffffff" stroke-width="11"/>'
        '<path d="M0 0L100 60M100 0L0 60" stroke="#b52c3b" stroke-width="4"/>'
        '<path d="M50 0V60M0 30H100" stroke="#ffffff" stroke-width="19"/>'
        '<path d="M50 0V60M0 30H100" stroke="#bb2234" stroke-width="11"/></svg>'
    ),
    "Italy": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60">'
        '<rect width="100" height="60" fill="#ffffff"/>'
        '<rect width="33.4" height="60" fill="#008650"/>'
        '<rect x="66.6" width="33.4" height="60" fill="#d63042"/></svg>'
    ),
    "Sweden": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60">'
        '<rect width="100" height="60" fill="#12639e"/>'
        '<path d="M37 0V60M0 30H100" stroke="#ffca19" stroke-width="12"/></svg>'
    ),
    "Israel": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60">'
        '<rect width="100" height="60" fill="#ffffff"/>'
        '<path d="M0 9H100M0 51H100" stroke="#1a54a3" stroke-width="7"/>'
        '<path d="M50 16L62 37H38ZM50 44L62 23H38Z" stroke="#1a54a3" stroke-width="2.5" fill="none"/></svg>'
    ),
    "China": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60">'
        '<rect width="100" height="60" fill="#c93129"/>'
        f'<g fill="#ffd649"><g transform="translate(17 16) scale(.21)">{_STAR}</g>'
        + "".join(f'<g transform="translate({x} {y}) scale(.07)">{_STAR}</g>' for x, y in ((34, 6), (40, 12), (40, 21), (34, 27)))
        + "</g></svg>"
    ),
    "USSR": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60">'
        '<rect width="100" height="60" fill="#b92624"/>'
        f'<g transform="translate(22 20) scale(.20)" fill="#ffd448">{_STAR}</g></svg>'
    ),
}

_WATERMARK_SVGS: dict[str, tuple[str, float]] = {
    "USA": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 100">'
        '<g transform="translate(125 50) rotate(-11) scale(0.19) translate(-300 -180)">'
        '<path fill="#244363" d="M0 120H600V240H0z"/>'
        '<path fill="#ffffff" d="M9 131H591V229H9z"/>'
        '<path fill="#bf4536" d="M9 164H591V196H9z"/>'
        '<circle cx="300" cy="180" r="174" fill="#244363"/>'
        '<path fill="#ffffff" d="M300 15L337 129H458L360 200L398 315L300 244L202 315L240 200L142 129H263Z"/>'
        "</g></svg>",
        0.15,
    ),
    "Japan": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 100">'
        '<circle cx="134" cy="48" r="34" fill="#ce4439"/></svg>',
        0.38,
    ),
    "France": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 100">'
        '<g transform="translate(122 -14) skewX(-24)">'
        '<rect x="0" y="0" width="24" height="130" fill="#42679c"/>'
        '<rect x="24" y="0" width="24" height="130" fill="#ffffff"/>'
        '<rect x="48" y="0" width="24" height="130" fill="#c24a45"/>'
        "</g></svg>",
        0.22,
    ),
    "Germany": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 100">'
        '<g transform="translate(116 56) rotate(-13) translate(-95 -14)">'
        '<rect y="0" width="210" height="9" fill="#272723"/>'
        '<rect y="9" width="210" height="9" fill="#be4631"/>'
        '<rect y="18" width="210" height="9" fill="#e6a622"/>'
        "</g></svg>",
        0.24,
    ),
    "Britain": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 100">'
        '<g transform="translate(10 -10) scale(2 2)">'
        '<rect width="100" height="60" fill="#173969"/>'
        '<path d="M0 0L100 60M100 0L0 60" stroke="#ffffff" stroke-width="11"/>'
        '<path d="M0 0L100 60M100 0L0 60" stroke="#b52c3b" stroke-width="4"/>'
        '<path d="M50 0V60M0 30H100" stroke="#ffffff" stroke-width="19"/>'
        '<path d="M50 0V60M0 30H100" stroke="#bb2234" stroke-width="11"/>'
        "</g></svg>",
        0.19,
    ),
    "Italy": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 100">'
        '<g transform="translate(131 -20) skewX(-27) scale(.87 2.5)">'
        '<rect width="100" height="60" fill="#ffffff"/>'
        '<rect width="33.4" height="60" fill="#008650"/>'
        '<rect x="66.6" width="33.4" height="60" fill="#d63042"/>'
        "</g></svg>",
        0.23,
    ),
    "USSR": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 100">'
        f'<g transform="translate(139 54) scale(1.07)" fill="#b3211f">{_STAR}'
        f'<g fill="#fff8d7" transform="scale(.85)">{_STAR}</g>'
        f'<g transform="scale(.77)">{_STAR}</g></g></svg>',
        0.19,
    ),
    "China": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 100">'
        f'<g fill="#c22f23" transform="translate(126 51) scale(.87)">{_STAR}</g>'
        + "".join(f'<g fill="#d09315" transform="translate({x} {y}) scale(.21)">{_STAR}</g>' for x, y in ((164, 9), (179, 29), (179, 59), (164, 82)))
        + "</svg>",
        0.19,
    ),
    "Sweden": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 100">'
        '<g transform="translate(37 -4) scale(2.2 1.8)">'
        '<rect width="100" height="60" fill="#12639e"/>'
        '<path d="M37 0V60M0 30H100" stroke="#ffca19" stroke-width="12"/>'
        "</g></svg>",
        0.24,
    ),
    "Israel": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 100">'
        '<g transform="translate(19 -9) scale(2.25 2)">'
        '<rect width="100" height="60" fill="#ffffff"/>'
        '<path d="M0 9H100M0 51H100" stroke="#1a54a3" stroke-width="7"/>'
        '<path d="M50 16L62 37H38ZM50 44L62 23H38Z" stroke="#1a54a3" stroke-width="2.5" fill="none"/>'
        "</g></svg>",
        0.16,
    ),
}


@dataclass(frozen=True)
class NationStyle:
    paper: str
    ink: str
    bar: tuple[tuple[float, str], ...]
    font_family: str
    bold: bool = False
    italic: bool = False
    fade_left: bool = True
    stamp_org: str = ""


_NATION_STYLES: dict[str, NationStyle] = {
    "USA": NationStyle(
        "#eef0e9", "#2b445e",
        ((0.0, "#24558c"), (0.699, "#24558c"), (0.70, "#ffffff"), (0.749, "#ffffff"), (0.75, "#bc393c"), (1.0, "#bc393c")),
        "Impact", bold=False, italic=False, fade_left=True, stamp_org="USA",
    ),
    "Japan": NationStyle(
        "#f5f1e9", "#ba3934",
        ((0.0, "#ba3934"), (1.0, "#ba3934")),
        "Impact", bold=False, italic=False, fade_left=False, stamp_org="JAPAN",
    ),
    "France": NationStyle(
        "#eeeade", "#254b77",
        ((0.0, "#174b9b"), (0.419, "#174b9b"), (0.42, "#ffffff"), (0.579, "#ffffff"), (0.58, "#d1373e"), (1.0, "#d1373e")),
        "Cambria", bold=True, italic=True, fade_left=False, stamp_org="FRANCE",
    ),
    "Germany": NationStyle(
        "#e8e8df", "#313330",
        ((0.0, "#1c1d1b"), (0.332, "#1c1d1b"), (0.333, "#ce3327"), (0.666, "#ce3327"), (0.667, "#efae18"), (1.0, "#efae18")),
        "Arial Narrow", bold=True, italic=False, fade_left=True, stamp_org="GERMANY",
    ),
    "Britain": NationStyle(
        "#e9efed", "#193d60",
        ((0.0, "#164578"), (0.459, "#164578"), (0.46, "#ffffff"), (0.539, "#ffffff"), (0.54, "#be3744"), (1.0, "#be3744")),
        "Cambria", bold=True, italic=False, fade_left=True, stamp_org="BRITAIN",
    ),
    "Italy": NationStyle(
        "#f3f0e5", "#167153",
        ((0.0, "#078052"), (0.399, "#078052"), (0.40, "#ffffff"), (0.599, "#ffffff"), (0.60, "#cd3e39"), (1.0, "#cd3e39")),
        "Cambria", bold=True, italic=True, fade_left=True, stamp_org="ITALY",
    ),
    "USSR": NationStyle(
        "#f2eadc", "#a33328",
        ((0.0, "#c43a31"), (0.779, "#c43a31"), (0.78, "#f0b937"), (1.0, "#f0b937")),
        "Impact", bold=False, italic=False, fade_left=True, stamp_org="USSR",
    ),
    "China": NationStyle(
        "#f4efe3", "#b83026",
        ((0.0, "#c43a31"), (0.779, "#c43a31"), (0.78, "#f0b937"), (1.0, "#f0b937")),
        "Impact", bold=False, italic=False, fade_left=True, stamp_org="CHINA",
    ),
    "Sweden": NationStyle(
        "#edf2ee", "#18639a",
        ((0.0, "#136598"), (0.359, "#136598"), (0.36, "#f5c128"), (0.539, "#f5c128"), (0.54, "#136598"), (1.0, "#136598")),
        "Arial Narrow", bold=True, italic=False, fade_left=True, stamp_org="SWEDEN",
    ),
    "Israel": NationStyle(
        "#f4f0e4", "#215a9c",
        ((0.0, "#255fab"), (0.409, "#255fab"), (0.41, "#ffffff"), (0.589, "#ffffff"), (0.59, "#255fab"), (1.0, "#255fab")),
        "Arial Narrow", bold=True, italic=False, fade_left=True, stamp_org="ISRAEL",
    ),
}

_NEUTRAL_STYLE = NationStyle(
    "#deded2", "#252a25",
    ((0.0, "#e55a27"), (1.0, "#e55a27")),
    "Impact", bold=False, italic=False, fade_left=False, stamp_org="",
)

_TYPE_LABEL: dict[str, str] = {
    "Planes": "AIRCRAFT",
    "Tanks": "GROUND VEHICLE",
    "Helicopters": "HELICOPTER",
    "Ships": "FLEET",
    "Infantry": "INFANTRY",
    "Non-Playable / NPC": "NON-PLAYABLE / NPC",
}


def _dot_tile(color: QColor, step: int = 12) -> QPixmap:
    pm = QPixmap(step, step)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    p.drawEllipse(QPointF(1.2, 1.2), 0.75, 0.75)
    p.end()
    return pm


class VehicleBanner(QWidget):
    """Technical-paper national banner showing vehicle name, metadata, watermark, and static Wiki PNG."""

    MAX_UPSCALE = 2.0

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumSize(360, 210)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self._name: str = ""
        self._vid: str = ""
        self._nation: str = ""
        self._nation_label: str = ""
        self._vtype: str = ""
        self._asset: str = ""
        self._status_text: str = "Select a vehicle to load preview"
        self._pm: Optional[QPixmap] = None
        self._pil = None
        self._scaled_pm: Optional[QPixmap] = None
        self._scaled_key: tuple[int, int, float] = (0, 0, 1.0)
        self._use_symbol_font: bool = False

        self._dot_brush = QBrush(_dot_tile(QColor(41, 43, 35, 24), step=10))
        self._wm_cache: dict[tuple[str, int, int], QPixmap] = {}
        self._flag_cache: dict[str, QPixmap] = {}
        self._id_rect = QRectF()

    # ------------------------------------------------------------------ public API
    def set_symbol_font_ready(self, on: bool = True) -> None:
        self._use_symbol_font = bool(on)
        self.update()

    def set_empty(self, message: str = "Select a vehicle to load preview") -> None:
        self._name = ""
        self._vid = ""
        self._nation = ""
        self._nation_label = ""
        self._vtype = ""
        self._asset = ""
        self._status_text = message
        self._pm = None
        self._pil = None
        self._scaled_pm = None
        self.setToolTip("")
        self.update()

    def set_vehicle(self, name: str, vid: str, nation: str, nation_label: str,
                    vtype: str, asset: str = "-") -> None:
        self._name = name
        self._vid = vid
        self._nation = nation
        self._nation_label = nation_label
        self._vtype = vtype
        self._asset = asset
        self.update()

    def set_asset(self, asset: str) -> None:
        self._asset = asset
        self.update()

    def show_text(self, text: str) -> None:
        self._pm = None
        self._pil = None
        self._scaled_pm = None
        self._status_text = text
        self.setToolTip("")
        self.update()

    def show_pixmap(self, pm: QPixmap) -> None:
        self._pm = pm
        self._pil = None
        self._scaled_pm = None
        self._status_text = ""
        self.setToolTip(f"Source image: {pm.width()} x {pm.height()} px  (click ID to copy)")
        self.update()

    # ------------------------------------------------------------------ click-to-copy ID
    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton and self._vid and self._id_rect.contains(e.position()):
            QApplication.clipboard().setText(self._vid)
        super().mousePressEvent(e)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._scaled_pm = None

    # ------------------------------------------------------------------ helpers
    def _style(self) -> NationStyle:
        return _NATION_STYLES.get(self._nation, _NEUTRAL_STYLE)

    def _flag_pixmap(self, nation: str) -> Optional[QPixmap]:
        if nation not in _FLAG_SVGS:
            return None
        if nation not in self._flag_cache:
            dpr = 2.0
            pm = QPixmap(int(26 * dpr), int(16 * dpr))
            pm.fill(Qt.GlobalColor.transparent)
            r = QSvgRenderer(QByteArray(_FLAG_SVGS[nation].encode("utf-8")))
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            r.render(p, QRectF(0, 0, pm.width(), pm.height()))
            p.end()
            pm.setDevicePixelRatio(dpr)
            self._flag_cache[nation] = pm
        return self._flag_cache[nation]

    def _watermark_pixmap(self, nation: str, w: int, h: int) -> Optional[QPixmap]:
        if nation not in _WATERMARK_SVGS or w <= 8 or h <= 8:
            return None
        key = (nation, w, h)
        if key in self._wm_cache:
            return self._wm_cache[key]
        if len(self._wm_cache) > 12:
            self._wm_cache.clear()
        xml, opacity = _WATERMARK_SVGS[nation]
        st = self._style()
        pm = QPixmap(w, h)
        pm.fill(Qt.GlobalColor.transparent)
        r = QSvgRenderer(QByteArray(xml.encode("utf-8")))
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setOpacity(opacity)
        r.render(p, QRectF(0, 0, w, h))
        if st.fade_left:
            # Soft horizontal fade on the left edge (matches nations.html mask-image)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            p.setOpacity(1.0)
            grad = QLinearGradient(0, 0, w, 0)
            grad.setColorAt(0.0, QColor(0, 0, 0, 0))
            grad.setColorAt(0.16, QColor(0, 0, 0, 0))
            grad.setColorAt(0.55, QColor(0, 0, 0, 255))
            if nation == "USA":
                grad.setColorAt(0.84, QColor(0, 0, 0, 255))
                grad.setColorAt(1.0, QColor(0, 0, 0, 0))
            else:
                grad.setColorAt(1.0, QColor(0, 0, 0, 255))
            p.fillRect(0, 0, w, h, grad)
        p.end()
        self._wm_cache[key] = pm
        return pm

    def _fitted_vehicle_pixmap(self, box_w: int, box_h: int) -> Optional[QPixmap]:
        pm = self._pm
        if pm is None or pm.isNull() or box_w <= 4 or box_h <= 4:
            return None
        dpr = self.devicePixelRatioF()
        key = (box_w, box_h, dpr)
        if self._scaled_pm is not None and self._scaled_key == key:
            return self._scaled_pm
        k = min(box_w * dpr / pm.width(), box_h * dpr / pm.height(), self.MAX_UPSCALE)
        size = QSize(max(1, round(pm.width() * k)), max(1, round(pm.height() * k)))
        out: Optional[QPixmap] = None
        try:
            from PIL import Image, ImageFilter
            if self._pil is None:
                img = pm.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
                pil = Image.frombytes("RGBA", (img.width(), img.height()), bytes(img.constBits()))
                # Smoothly feather any edge where the source Wiki PNG is hard-cropped
                arr = np.array(pil, dtype=np.float32)
                ah, aw, _ = arr.shape
                a = arr[:, :, 3]
                fade = min(34, max(12, aw // 15))
                if (a[:, 0] > 20).sum() >= 3:
                    a[:, :fade] *= (np.linspace(0.0, 1.0, fade, dtype=np.float32) ** 1.35)[None, :]
                if (a[:, aw - 1] > 20).sum() >= 3:
                    a[:, aw - fade:] *= (np.linspace(1.0, 0.0, fade, dtype=np.float32) ** 1.35)[None, :]
                if (a[0, :] > 20).sum() >= 3:
                    a[:fade, :] *= (np.linspace(0.0, 1.0, fade, dtype=np.float32) ** 1.35)[:, None]
                if (a[ah - 1, :] > 20).sum() >= 3:
                    a[ah - fade:, :] *= (np.linspace(1.0, 0.0, fade, dtype=np.float32) ** 1.35)[:, None]
                arr[:, :, 3] = np.clip(a, 0, 255)
                self._pil = Image.fromarray(arr.astype(np.uint8), "RGBA")
            im = self._pil.resize((size.width(), size.height()), Image.Resampling.LANCZOS)
            if k > 1.0:
                im = im.filter(ImageFilter.UnsharpMask(radius=1.2, percent=60, threshold=2))
            qi = QImage(im.tobytes(), im.width, im.height, im.width * 4, QImage.Format.Format_RGBA8888).copy()
            out = QPixmap.fromImage(qi)
        except Exception:
            out = None
        if out is None:
            out = pm.scaled(size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        out.setDevicePixelRatio(dpr)
        self._scaled_pm = out
        self._scaled_key = key
        return out

    # ------------------------------------------------------------------ paint
    def paintEvent(self, _e) -> None:
        w, h = self.width(), self.height()
        if w <= 2 or h <= 2:
            return
        st = self._style()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        # 1. Warm technical paper + subtle dot grid
        paper = QColor(st.paper)
        p.fillRect(0, 0, w, h, paper)
        p.fillRect(0, 0, w, h, self._dot_brush)

        # 2. National watermark (behind everything else)
        wm = self._watermark_pixmap(self._nation, w, h)
        if wm is not None:
            p.drawPixmap(0, 0, wm)

        # 3. Left national accent bar (width ~8px, crisp 2px paper gap)
        bar_w = max(6, min(10, int(w * 0.010)))
        bar_grad = QLinearGradient(0, 0, 0, h)
        for pos, col in st.bar:
            bar_grad.setColorAt(pos, QColor(col))
        p.fillRect(0, 0, bar_w, h, bar_grad)
        p.fillRect(bar_w, 0, 2, h, paper)

        # 4. Inner technical frame border
        inset = max(12, min(18, int(min(w, h) * 0.035)))
        frame_rect = QRectF(inset + 0.5, inset + 0.5, w - 2 * inset - 1, h - 2 * inset - 1)
        p.setPen(QPen(QColor(33, 39, 32, 46), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(frame_rect)

        left_x = inset + 22
        right_x = w - inset - 22
        top_y = inset + 16
        ink = QColor(st.ink)

        # 5. Technical ruler tick strip at top-right
        tick_w = min(140, max(72, int(w * 0.13)))
        tick_h = 11
        tx0 = right_x - tick_w
        p.setPen(QPen(ink, 1.0))
        p.drawLine(QPointF(tx0, top_y + 2), QPointF(right_x, top_y + 2))
        x_t = tx0
        while x_t <= right_x + 0.5:
            p.drawLine(QPointF(x_t, top_y + 2), QPointF(x_t, top_y + 2 + tick_h))
            x_t += 6.0

        # Empty / unselected state
        if not self._name:
            f_empty = QFont("Consolas", 11)
            f_empty.setBold(True)
            f_empty.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.4)
            p.setFont(f_empty)
            p.setPen(QColor(68, 74, 66))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, self._status_text.upper())
            p.end()
            return

        # 6. Top-left classification bar: [flag] NATION / TYPE
        cx = float(left_x)
        flag_pm = self._flag_pixmap(self._nation)
        if flag_pm is not None:
            p.drawPixmap(int(cx), int(top_y), flag_pm)
            p.setPen(QPen(QColor(0, 0, 0, 35), 1.0))
            p.drawRect(QRectF(cx + 0.5, top_y + 0.5, 25.0, 15.0))
            cx += 34.0
        else:
            # Neutral orange accent bar (matches clean.png #classify)
            p.fillRect(QRectF(cx, top_y + 1, 5.0, 14.0), QColor("#e55a27"))
            cx += 13.0

        f_cls = QFont("Consolas", 10)
        f_cls.setBold(True)
        f_cls.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.5)
        p.setFont(f_cls)
        p.setPen(ink)
        type_str = _TYPE_LABEL.get(self._vtype, self._vtype.upper())
        nation_str = (self._nation_label or self._nation or "NEUTRAL").upper()
        cls_text = f"{nation_str} / {type_str}" if nation_str != type_str else type_str
        p.drawText(QRectF(cx, top_y - 1, max(100, tx0 - cx - 12), 20), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, cls_text)

        # 7. Compute responsive title font & bounds across the full top width (never clipped!)
        avail_title_w = max(220.0, float(right_x - left_x))
        shown_title = self._name.upper() if self._nation == "Germany" else self._name

        # Target display size adapts smoothly to window width & height
        max_px = max(26, min(64, int(min(w * 0.064, h * 0.19))))
        min_single_px = max(22, int(max_px * 0.56))
        min_wrap_px = max(18, int(max_px * 0.42))

        def _make_title_font(px: int) -> QFont:
            f = QFont(st.font_family)
            f.setBold(st.bold)
            f.setItalic(st.italic)
            f.setPixelSize(px)
            return symbols_first(f) if self._use_symbol_font else f

        # First try fitting on ONE clean line across the top (down to min_single_px)
        px = max_px
        title_font = _make_title_font(px)
        fm = QFontMetrics(title_font)
        while px > min_single_px and fm.horizontalAdvance(shown_title) > avail_title_w:
            px -= 2
            title_font = _make_title_font(px)
            fm = QFontMetrics(title_font)

        # If still wider than one line (very long names), allow clean 2-line wrap and shrink to fit
        max_title_h = max(48.0, h * 0.30)
        wrap_flags = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap
        if fm.horizontalAdvance(shown_title) > avail_title_w:
            while px > min_wrap_px:
                br = fm.boundingRect(QRectF(0, 0, avail_title_w, max_title_h * 2).toRect(), int(wrap_flags), shown_title)
                if br.height() <= max_title_h and br.width() <= avail_title_w:
                    break
                px -= 2
                title_font = _make_title_font(px)
                fm = QFontMetrics(title_font)
            br = fm.boundingRect(QRectF(0, 0, avail_title_w, max_title_h * 2).toRect(), int(wrap_flags), shown_title)
            actual_title_h = float(br.height())
        else:
            actual_title_h = float(fm.height())

        title_y = float(top_y + 24)
        title_rect = QRectF(left_x, title_y, avail_title_w, max(actual_title_h + 6, max_title_h))

        # 8. Vehicle image (drawn UNDER the title so the title is always cleanly on top)
        # Leave breathing room below the title when the title extends across the middle
        spans_center = fm.horizontalAdvance(shown_title) > (w * 0.30)
        img_left = int(w * (0.18 if spans_center else 0.25))
        img_top = int(title_y + actual_title_h + 4) if spans_center else int(top_y + 14)
        img_w = max(80, int(right_x - img_left))
        img_h = max(80, h - img_top - inset - 44)
        vpm = self._fitted_vehicle_pixmap(img_w, img_h)
        if vpm is not None:
            lw = vpm.width() / vpm.devicePixelRatioF()
            lh = vpm.height() / vpm.devicePixelRatioF()
            ix = img_left + (img_w - lw) * (0.55 if spans_center else 0.52)
            iy = img_top + (img_h - lh) * 0.50
            p.drawPixmap(QPointF(ix, iy), vpm)
        elif self._status_text:
            f_st = QFont("Consolas", 10)
            f_st.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.2)
            p.setFont(f_st)
            p.setPen(QColor(82, 88, 80, 185))
            p.drawText(QRectF(img_left, img_top, img_w, img_h), Qt.AlignmentFlag.AlignCenter, self._status_text.upper())

        # 9. Draw title ON TOP of the preview so nothing ever obscures the name
        p.setFont(title_font)
        p.setPen(QColor("#232724"))
        p.drawText(title_rect, wrap_flags, shown_title)

        # 9. Lower-left bordered technical stamp (from nations.html .stamp)
        footer_y = h - inset - 34
        line1 = st.stamp_org or nation_str
        line2 = type_str
        two_lines = line1 != line2
        stamp_h = 30 if two_lines else 16
        stamp_y = footer_y - stamp_h - 14
        if stamp_y > top_y + 92:
            p.fillRect(QRectF(left_x, stamp_y, 3.0, stamp_h), ink)
            f_stamp = QFont("Consolas", 9)
            f_stamp.setBold(True)
            f_stamp.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.2)
            p.setFont(f_stamp)
            p.setPen(ink)
            p.drawText(QRectF(left_x + 10, stamp_y - 1, 240, 16), Qt.AlignmentFlag.AlignVCenter, line1)
            if two_lines:
                p.drawText(QRectF(left_x + 10, stamp_y + 14, 240, 16), Qt.AlignmentFlag.AlignVCenter, line2)

        # 10. Bottom technical footer bar (ID / ...  |  3D ASSET / ...)
        p.setPen(QPen(QColor(52, 55, 49, 85), 1.0))
        p.drawLine(QPointF(left_x, footer_y), QPointF(right_x, footer_y))

        f_foot = QFont("Consolas", 9)
        f_foot.setBold(True)
        f_foot.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.3)
        p.setFont(f_foot)
        p.setPen(QColor("#494e48"))
        id_text = f"ID / {self._vid.upper()}"
        asset_text = f"3D ASSET / {self._asset.upper()}"
        self._id_rect = QRectF(left_x, footer_y + 5, (right_x - left_x) * 0.55, 22)
        p.drawText(self._id_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, id_text)
        p.drawText(QRectF(left_x, footer_y + 5, right_x - left_x, 22), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, asset_text)
        p.end()
