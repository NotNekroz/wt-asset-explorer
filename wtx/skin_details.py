"""skin_details.py - "Details" layers for custom-skin painting: the panel lines, rivets and weld seams of a vehicle, as pictures
that can be pasted over a flat paint job. One file per game texture, same name as the skin texture, all TGA:

  Details/<c>.png   grey layer with an alpha (PNG, so Photoshop shows it as transparent): panel lines and details only (grooves dark, rivet edges light), flat areas transparent;
                    the curvature of the _n of the same material, same size as the _c. Nothing from the game's paint (no markings, no camo). Materials without
                    a normal map get no file. Put it above your paint in Overlay / Soft Light
  Details/<n>.tga   the normal map in the game's own layout (X in alpha, Y in green, red and blue 0): paste only its alpha and
                    green channels over your own normal map

Nothing here has a hand-set strength for the detail itself: the grey map is scaled by the strongest 0.5 % of its own
values, so every texture uses its full range. DETAIL_CONTRAST only says how much of the grey range that is.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

DETAILS_DIR = "Details"
C_DETAIL_FORMAT = "png"      # "png" or "tga" for the _c layers. PNG: Photoshop opens its alpha as real transparency
DETAIL_SLOPE_DEADZONE = 0.030  # soft deadzone on raw normal magnitude to strip flat DXT5 block noise before diff
DETAIL_GAIN = 1.95           # soft tanh gain so fine panel seams and micro-rivets pop cleanly without clipping
DETAIL_NOISE_FLOOR = 0.08    # deadzone below which flat/residual Scharr pixels become 100% transparent
DETAIL_ALPHA_GAMMA = 0.85    # crisp yet anti-aliased Scharr edge ramp
DETAIL_RED_FLOOR = 0.10      # deadzone for normal-gated Red (smoothness) local trough
DETAIL_RED_GAMMA = 0.90      # ramp for normal-gated Red (smoothness) local trough
DETAIL_RED_GATE_LO = 0.025   # normal-slope floor for Red trough gating (blocks flat-panel grime)
DETAIL_RED_GATE_SPAN = 0.075 # ramp width from 0 -> 1 for the 1px normal-presence gate
DETAIL_CORR_WEIGHT_S = 0.55  # Scharr (Normal X+Y) weight in correlated blend
DETAIL_CORR_WEIGHT_R = 0.55  # Normal-gated Red (smoothness) weight in correlated blend
DETAIL_CORR_FLOOR = 0.06     # final residual noise deadzone after weighted correlation
DETAIL_MAX_ALPHA = 255       # full black ink opacity at strong groove/rivet centers
FLIP_Y = False               # War Thunder _n uses DirectX +Y-down; set True only for inverted OpenGL normals


def _robust_scale(values: np.ndarray) -> float:
    stride = 4 if min(values.shape[:2]) >= 256 else 1
    sample = np.abs(values[::stride, ::stride])
    if sample.size == 0:
        return 0.0
    nz = sample[sample > 1e-4]
    if nz.size >= 16:
        return float(np.percentile(nz, 90))
    return float(np.percentile(sample, 99))


def _norm(values: np.ndarray) -> np.ndarray:
    """Signed local relief -> soft tanh-mapped float32 in [-1, 1] scaled robustly from active feature pixels."""
    scale = _robust_scale(values)
    if scale < 1e-9:
        return np.zeros(values.shape, np.float32)
    return np.tanh((values / scale) * DETAIL_GAIN).astype(np.float32)


def _norm_positive(values: np.ndarray, gain: float, floor: float, gamma: float) -> tuple[np.ndarray, float]:
    """Positive feature map -> normalized float32 in [0, 1] plus its robust scale."""
    scale = _robust_scale(values)
    if scale < 1e-5:
        return np.zeros(values.shape, np.float32), 0.0
    t = np.tanh((values / scale) * gain)
    a = np.clip((t - floor) / max(1e-6, 1.0 - floor), 0.0, 1.0)
    if gamma != 1.0:
        a = np.power(a, gamma)
    return a.astype(np.float32), scale


def _blur3(arr: np.ndarray) -> np.ndarray:
    """Separable 3x3 binomial blur ([1, 2, 1] / 4)."""
    p = np.pad(arr, 1, mode="edge")
    t = (p[:, :-2] + np.float32(2.0) * p[:, 1:-1] + p[:, 2:]) * np.float32(0.25)
    return (t[:-2, :] + np.float32(2.0) * t[1:-1, :] + t[2:, :]) * np.float32(0.25)


def _max3(arr: np.ndarray) -> np.ndarray:
    """Separable 3x3 maximum filter (1px dilation)."""
    p = np.pad(arr, 1, mode="edge")
    m = np.maximum(np.maximum(p[:, :-2], p[:, 1:-1]), p[:, 2:])
    return np.maximum(np.maximum(m[:-2, :], m[1:-1, :]), m[2:, :])


def _scharr_divergence(arr: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Compute raw 3x3 isotropic Scharr divergence d(nx)/dx + d(ny)/dy and raw normal magnitude."""
    nx = arr[..., 3].astype(np.float32) * np.float32(2.0 / 255.0) - np.float32(1.0)
    ny = arr[..., 1].astype(np.float32) * np.float32(2.0 / 255.0) - np.float32(1.0)
    if FLIP_Y:
        ny = -ny

    mag_n = np.hypot(nx, ny)
    if DETAIL_SLOPE_DEADZONE > 0.0:
        scale_n = np.clip((mag_n - DETAIL_SLOPE_DEADZONE) / np.maximum(mag_n, np.float32(1e-6)), 0.0, 1.0)
        nx = nx * scale_n
        ny = ny * scale_n

    px = np.pad(nx, 1, mode="edge")
    py = np.pad(ny, 1, mode="edge")
    dx = (
        np.float32(3.0) * (px[:-2, 2:] - px[:-2, :-2])
        + np.float32(10.0) * (px[1:-1, 2:] - px[1:-1, :-2])
        + np.float32(3.0) * (px[2:, 2:] - px[2:, :-2])
    ) * np.float32(1.0 / 32.0)
    dy = (
        np.float32(3.0) * (py[2:, :-2] - py[:-2, :-2])
        + np.float32(10.0) * (py[2:, 1:-1] - py[:-2, 1:-1])
        + np.float32(3.0) * (py[2:, 2:] - py[:-2, 2:])
    ) * np.float32(1.0 / 32.0)
    return dx + dy, mag_n


def normal_game(arr: np.ndarray) -> np.ndarray:
    """RGBA in the game's layout: alpha = X, green = Y, red and blue 0 (no gloss, no metal)."""
    out = np.zeros(arr.shape[:2] + (4,), np.uint8)
    out[..., 1] = arr[..., 1]
    out[..., 3] = arr[..., 3]
    return out


def cavity(arr: np.ndarray) -> np.ndarray:
    """Signed high-definition curvature map ([-1, 1]) via compact 3x3 isotropic Scharr divergence.

    Strictly 1-pixel spatial support guarantees zero Poisson halo bleed and zero FFT Gibbs ringing,
    while Scharr's [3, 10, 3] perpendicular weights keep diagonal seams and rivet rings smoothly
    anti-aliased (sharp without jaggies). Recessed grooves/rivets are negative; raised edges positive.
    """
    div, _ = _scharr_divergence(arr)
    return _norm(div)


def panel_alpha(arr: np.ndarray) -> np.ndarray:
    """Crisp [0, 1] panel-line & rivet ink alpha correlating Normal X+Y Scharr divergence with the
    normal-gated Red (smoothness) local trough.

    - Local dark trough of R (blur3(blur3(R)) - R) extracts razor-clean painted seams and round rivets
      while discarding broad weathering/sheen stains.
    - Gating R by 1px-dilated Normal X+Y slope magnitude rejects flat-panel grime/scratches.
    - Weighted correlation (0.55*S + 0.55*R) halves single-channel noise while reinforcing shared lines
      and rivets, automatically falling back to pure X+Y Scharr if R is uniform.
    """
    div, mag_n = _scharr_divergence(arr)
    scharr_pos = np.maximum(-div, np.float32(0.0))
    s_norm, _ = _norm_positive(scharr_pos, DETAIL_GAIN, DETAIL_NOISE_FLOOR, DETAIL_ALPHA_GAMMA)

    red = arr[..., 0].astype(np.float32) * np.float32(1.0 / 255.0)
    r_local_bg = _blur3(_blur3(red))
    r_trough = np.maximum(r_local_bg - red, np.float32(0.0))
    n_gate = np.clip((_max3(mag_n) - DETAIL_RED_GATE_LO) / DETAIL_RED_GATE_SPAN, 0.0, 1.0)
    r_norm, r_scale = _norm_positive(r_trough * n_gate, DETAIL_GAIN, DETAIL_RED_FLOOR, DETAIL_RED_GAMMA)

    if r_scale < 1e-4:
        return s_norm
    combined = DETAIL_CORR_WEIGHT_S * s_norm + DETAIL_CORR_WEIGHT_R * r_norm
    return np.clip((combined - DETAIL_CORR_FLOOR) / max(1e-6, 1.0 - DETAIL_CORR_FLOOR), 0.0, 1.0).astype(np.float32)


def lines_from_colour(rgb: np.ndarray) -> np.ndarray:
    """Signed map ([-1, 1]) of the fine detail of a colour texture: luminance minus its Gaussian blur (radius = width / 512)."""
    lum = Image.fromarray(np.ascontiguousarray(rgb[..., :3]), "RGB").convert("L")
    radius = max(2.0, lum.size[0] / 512.0)
    blurred = lum.filter(ImageFilter.GaussianBlur(radius))
    diff = np.asarray(lum, dtype=np.float32) - np.asarray(blurred, dtype=np.float32)
    return _norm(diff)


def _resized(norm: np.ndarray, size) -> np.ndarray:
    if norm.shape[1] == size[0] and norm.shape[0] == size[1]:
        return norm
    return np.asarray(Image.fromarray(norm, "F").resize(tuple(size), Image.BICUBIC), dtype=np.float32)


def write_normal_details(out_dir: Path, name: str, arr: np.ndarray) -> int:
    """<n>.tga in the game's layout. Returns the number of files written (1)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    Image.fromarray(np.ascontiguousarray(normal_game(arr)), "RGBA").save(str(out_dir / f"{name}.tga"), format="TGA")
    return 1


def write_colour_details(out_dir: Path, name: str, rgb: np.ndarray, normal_arr: np.ndarray | None) -> int:
    """<c>.png (or .tga, see C_DETAIL_FORMAT): crisp black panel lines & rivets on a 100% transparent
    background with zero white halo bleeding. Returns the number of files written."""
    if normal_arr is None:
        return 0
    out_dir.mkdir(parents=True, exist_ok=True)
    size = (rgb.shape[1], rgb.shape[0])
    alpha = np.clip(_resized(panel_alpha(normal_arr), size), 0.0, 1.0)
    out = np.zeros(alpha.shape + (4,), dtype=np.uint8)
    out[..., 3] = np.clip(alpha * DETAIL_MAX_ALPHA + 0.5, 0, 255).astype(np.uint8)
    img = Image.fromarray(np.ascontiguousarray(out), "RGBA")
    if C_DETAIL_FORMAT == "png":
        img.save(str(out_dir / f"{name}.png"), compress_level=1)
    else:
        img.save(str(out_dir / f"{name}.tga"), format="TGA")
    return 1
