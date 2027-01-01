"""icons.py - Crisp vector icons and skewed slash markers matching the FlightDesk design."""
from __future__ import annotations

from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QWidget

# Exact SVG paths from FlightDesk/index.html
ICON_PATHS: dict[str, str] = {
    "gear": (
        "M10 2h4l1 3 3 1 3-1 2 4-3 3 2 4-2 3-4-1-2 4h-4l-2-4-4 1-2-4 2-3-2-4 2-3 4 1Z "
        "M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0"
    ),
    "folder": "M2 6V4h8l3 3h9v13H2V6M2 10h20",
    "sliders": "M2 6h5m4 0h11M2 17h11m4 0h5M7 3h4v6H7zM13 14h4v6h-4z",
    "image": "M3 3h18v18H3zM3 18l6-7 4 4 3-3 5 6M16 7v1",
    "file": "M5 2h9l5 5v15H5zM13 2v6h6M9 13h6M9 17h6",
    "export": "M12 16V2m-5 5 5-5 5 5M3 14v7h18v-7",
    "chevron_up": "M6 15l6-6 6 6",
    "chevron_down": "M6 9l6 6 6-6",
    "close": "M6 6l12 12M18 6L6 18",
    "check": "M5 12.5l4.5 4.5L19 7.5",
}

WT_LOGO_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<path fill="#ff783f" d="M16 1l14 24-14-8-14 8zM8 26l8-5 8 5-8 4z"/>'
    "</svg>"
)

_ICON_CACHE: dict[tuple[str, str, int], QIcon] = {}
_PIX_CACHE: dict[tuple[str, str, int], QPixmap] = {}


def render_svg_pixmap(svg_xml: str, w: int, h: int, dpr: float = 2.0) -> QPixmap:
    """Render an inline SVG string into a HiDPI QPixmap."""
    pw, ph = max(1, round(w * dpr)), max(1, round(h * dpr))
    pm = QPixmap(pw, ph)
    pm.fill(Qt.GlobalColor.transparent)
    renderer = QSvgRenderer(QByteArray(svg_xml.encode("utf-8")))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    renderer.render(p, QRectF(0, 0, pw, ph))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def svg_pixmap(name: str, color: str = "#eeeae1", size: int = 16, stroke: float = 1.6) -> QPixmap:
    key = (name, color, size)
    if key in _PIX_CACHE:
        return _PIX_CACHE[key]
    if name == "wt_logo":
        pm = render_svg_pixmap(WT_LOGO_SVG, size, size)
    else:
        path = ICON_PATHS.get(name, "")
        xml = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
            f'fill="none" stroke="{color}" stroke-width="{stroke}" '
            f'stroke-linecap="round" stroke-linejoin="round">'
            f'<path d="{path}"/></svg>'
        )
        pm = render_svg_pixmap(xml, size, size)
    _PIX_CACHE[key] = pm
    return pm


def svg_icon(name: str, color: str = "#eeeae1", size: int = 16, stroke: float = 1.6) -> QIcon:
    key = (name, color, size)
    if key not in _ICON_CACHE:
        _ICON_CACHE[key] = QIcon(svg_pixmap(name, color, size, stroke))
    return _ICON_CACHE[key]


class SlashMark(QWidget):
    """Skewed 3-stripe burnt-orange slash mark (`///`) from hangar.css / settings.css."""

    def __init__(self, width: int = 16, height: int = 12, color: str = "#ff7942",
                 stripe_w: float = 3.0, gap: float = 2.0, parent: QWidget | None = None):
        super().__init__(parent)
        self._color = QColor(color)
        self._sw = stripe_w
        self._gap = gap
        import math
        min_w = math.ceil(1.0 + 3.0 * stripe_w + 2.0 * gap + height * 0.32 + 1.0)
        self.setFixedSize(max(width, min_w), height)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._color)
        h = float(self.height())
        skew = h * 0.32          # ~18 deg slant
        x = 1.0
        for _ in range(3):
            path = QPainterPath()
            path.moveTo(QPointF(x + skew, 0.0))
            path.lineTo(QPointF(x + skew + self._sw, 0.0))
            path.lineTo(QPointF(x + self._sw, h))
            path.lineTo(QPointF(x, h))
            path.closeSubpath()
            p.drawPath(path)
            x += self._sw + self._gap
        p.end()
