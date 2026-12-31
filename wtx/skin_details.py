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
DETAIL_SIGMA_PX = 2.5        # band-pass radius (px) for Poisson height: keeps 1..5px seams/rivets, drops macro curves
DETAIL_GAIN = 1.15           # soft tanh gain so fine wing panel lines stay crisp alongside deeper vents/hatches
DETAIL_NOISE_FLOOR = 0.08    # deadzone below which tiny DXT5 compression ripples become fully transparent (alpha=0)
DETAIL_MAX_ALPHA = 225       # max opacity for strong grooves/edges (avoids harsh clipping while staying crisp)
FLIP_Y = False               # War Thunder _n uses DirectX +Y-down; set True only for inverted OpenGL normals


def _norm(values: np.ndarray) -> np.ndarray:
    """Signed local relief -> soft tanh-mapped float32 in [-1, 1] scaled robustly from active feature pixels."""
    sample = np.abs(values[::4, ::4])
    if sample.size == 0:
        return np.zeros(values.shape, np.float32)
    floor = float(np.percentile(sample, 75))
    active = sample[sample > floor]
    scale = float(np.percentile(active, 92)) if active.size >= 16 else float(np.percentile(sample, 99))
    if scale < 1e-9:
        return np.zeros(values.shape, np.float32)
    return np.tanh((values / scale) * DETAIL_GAIN).astype(np.float32)


def normal_game(arr: np.ndarray) -> np.ndarray:
    """RGBA in the game's layout: alpha = X, green = Y, red and blue 0 (no gloss, no metal)."""
    out = np.zeros(arr.shape[:2] + (4,), np.uint8)
    out[..., 1] = arr[..., 1]
    out[..., 3] = arr[..., 3]
    return out


def cavity(arr: np.ndarray) -> np.ndarray:
    """Signed local relief map ([-1, 1]) via band-pass 2D FFT Poisson integration of the normal map.

    Recessed panel lines, grooves, and rivets come out negative (dark); raised plates, hatch rims,
    and weld seams come out positive (light); flat surfaces sit at 0.
    """
    h, w = arr.shape[:2]
    nx = arr[..., 3].astype(np.float32) * (2.0 / 255.0) - 1.0
    ny = arr[..., 1].astype(np.float32) * (2.0 / 255.0) - 1.0
    if FLIP_Y:
        ny = -ny
    nz = np.sqrt(np.clip(1.0 - nx * nx - ny * ny, 0.04, 1.0))

    # War Thunder _n tangent space (+X right, +Y down): surface slope is dH/dx = -nx/nz, dH/dy = -ny/nz.
    gx = -nx / nz
    gy = -ny / nz

    fx = np.fft.rfftfreq(w).astype(np.float32) * np.float32(2.0 * np.pi)
    fy = np.fft.fftfreq(h).astype(np.float32) * np.float32(2.0 * np.pi)
    kx = fx[None, :]
    ky = fy[:, None]
    k2 = kx * kx + ky * ky

    hp_filt = np.float32(1.0) - np.exp(np.float32(-0.5 * DETAIL_SIGMA_PX * DETAIL_SIGMA_PX) * k2)
    denom = np.where(k2 > 1e-12, -k2, np.float32(1.0))
    H_f = (1j * kx * np.fft.rfft2(gx) + 1j * ky * np.fft.rfft2(gy)) / denom * hp_filt
    H_f[0, 0] = 0.0
    H = np.fft.irfft2(H_f, s=(h, w)).astype(np.float32)
    return _norm(H)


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
    return np.asarray(Image.fromarray(norm, "F").resize(tuple(size), Image.BILINEAR), dtype=np.float32)


def write_normal_details(out_dir: Path, name: str, arr: np.ndarray) -> int:
    """<n>.tga in the game's layout. Returns the number of files written (1)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    Image.fromarray(np.ascontiguousarray(normal_game(arr)), "RGBA").save(str(out_dir / f"{name}.tga"), format="TGA")
    return 1


def write_colour_details(out_dir: Path, name: str, rgb: np.ndarray, normal_arr: np.ndarray | None) -> int:
    """<c>.png (or .tga, see C_DETAIL_FORMAT): pure black (recessed grooves/rivets) and pure white
    (raised edges/welds) modulated solely by alpha so there is zero double-attenuation in Photoshop/GIMP,
    while flat surfaces stay 100% transparent (alpha = 0). Returns the number of files written."""
    if normal_arr is None:
        return 0
    out_dir.mkdir(parents=True, exist_ok=True)
    size = (rgb.shape[1], rgb.shape[0])
    detail = _resized(cavity(normal_arr), size)
    mag = np.clip((np.abs(detail) - DETAIL_NOISE_FLOOR) / (1.0 - DETAIL_NOISE_FLOOR), 0.0, 1.0)
    tone = np.where(detail >= 0.0, 255, 0).astype(np.uint8)
    out = np.empty(detail.shape + (4,), dtype=np.uint8)
    out[..., 0] = tone
    out[..., 1] = tone
    out[..., 2] = tone
    out[..., 3] = np.clip(mag * DETAIL_MAX_ALPHA + 0.5, 0, 255).astype(np.uint8)
    img = Image.fromarray(np.ascontiguousarray(out), "RGBA")
    if C_DETAIL_FORMAT == "png":
        img.save(str(out_dir / f"{name}.png"), compress_level=1)
    else:
        img.save(str(out_dir / f"{name}.tga"), format="TGA")
    return 1
