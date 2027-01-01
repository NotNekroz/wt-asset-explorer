"""
War Thunder Asset Explorer - Substance 3D Painter Plugin
=========================================================
One-click workflow for painting War Thunder skins in Adobe Substance 3D Painter
with exact in-game hangar lighting, DirectX normals, separated per-channel layers,
safe mesh-map baking, and direct War Thunder .tga channel-packed export.

Install:
  1. In Substance 3D Painter: Python > Plugins Folder (opens your plugins dir).
  2. Copy this file (wt_substance_plugin.py) plus the `hdri/` and `luts/` folders
     from `blender_script/` into that plugins folder (or set WT_ASSETS_DIR below).
  3. Restart Substance 3D Painter (or Python > Reload Plugins Folder).
  4. Use File > Import War Thunder Vehicle (.glb / .obj)... or the WT Asset Explorer dock panel.
"""

from __future__ import annotations

import bisect
import copy
import json
import math
import os
from pathlib import Path
import re
import struct
import tempfile
import traceback
from urllib.parse import unquote

# Optional custom path to the folder containing hdri/WT_Hangar_Sky.exr and luts/WT_Hangar_Lottes.exr
WT_ASSETS_DIR = ""

# Matches dae_core/parse/tex_bake.py GLOSS_SMOOTH_SCALE (used to restore exact Dagor 1 - smoothness)
EXPORTER_SMOOTH_SCALE = 0.78

# Precomputed 256-byte C-speed lookup tables (zero numpy/PIL dependency inside Substance Painter!)
_INVERT_LUT = bytes(255 - v for v in range(256))
_SMOOTH_DAMPED_ROUGH_LUT = bytes(
    max(0, min(255, int(255.0 - v * EXPORTER_SMOOTH_SCALE + 0.5))) for v in range(256)
)
_STEEP_NORM_LUT = bytes(1 if abs(v - 128) > 12 else 0 for v in range(256))
_NZ_TABLE: bytes | None = None
_SMOOTH_RESTORE_LUT = bytes(
    max(5, min(255, int((1.0 - min(0.98, max(0.0, ((255.0 - v) / 255.0) / EXPORTER_SMOOTH_SCALE))) * 255.0 + 0.5)))
    for v in range(256)
)
_SRGB_TO_LIN_LUT = bytes(
    max(
        0,
        min(
            255,
            int(
                (
                    (v / 255.0) / 12.92
                    if (v / 255.0) <= 0.04045
                    else (((v / 255.0) + 0.055) / 1.055) ** 2.4
                )
                * 255.0
                + 0.5
            ),
        ),
    )
    for v in range(256)
)


# --------------------------------------------------------------------------- Qt / SP Optional Imports
try:
    import substance_painter as sp
    import substance_painter.baking as sp_baking
    import substance_painter.colormanagement as sp_cm
    import substance_painter.display as sp_display
    import substance_painter.event as sp_event
    import substance_painter.export as sp_export
    import substance_painter.js as sp_js
    import substance_painter.layerstack as sp_ls
    import substance_painter.project as sp_project
    import substance_painter.resource as sp_res
    import substance_painter.textureset as sp_ts
    import substance_painter.ui as sp_ui

    HAS_SP = True
except ImportError:
    HAS_SP = False

try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:
    try:
        from PySide2 import QtCore, QtGui, QtWidgets
    except ImportError:
        QtCore = QtGui = QtWidgets = None


# --------------------------------------------------------------------------- Pure-Python Export Parsers
# (Zero Substance Painter dependency so these helpers can be tested offline.)

def find_bundled_asset(rel_path: str) -> Path | None:
    """Locate hdri/WT_Hangar_Sky.exr or luts/WT_Hangar_Lottes.exr relative to the plugin."""
    here = Path(__file__).resolve().parent
    candidates = []
    if WT_ASSETS_DIR:
        candidates.append(Path(WT_ASSETS_DIR) / rel_path)
    candidates.extend([
        here / rel_path,
        here.parent / rel_path,
        here / Path(rel_path).name,
    ])
    for p in candidates:
        if p.is_file():
            return p
    return None


def _resolve_tex_path(base_dir: Path, uri: str) -> Path | None:
    if not uri or uri.startswith("data:"):
        return None
    p = (base_dir / unquote(uri.replace("\\", "/"))).resolve()
    return p if p.is_file() else None


def _linear_to_srgb(v: float) -> float:
    v = max(0.0, min(1.0, float(v)))
    return 12.92 * v if v <= 0.0031308 else 1.055 * (v ** (1.0 / 2.4)) - 0.055


def parse_glb_materials(glb_path: Path) -> dict[str, dict[str, object]]:
    """Read a GLB's JSON chunk -> {material_name: {...}} supporting both external URIs and embedded bufferViews."""
    glb_path = Path(glb_path)
    base_dir = glb_path.parent
    with open(glb_path, "rb") as f:
        head = f.read(20)
        if len(head) < 20 or head[:4] != b"glTF":
            raise ValueError(f"Not a valid GLB file: {glb_path}")
        jl = struct.unpack_from("<I", head, 12)[0]
        js = json.loads(f.read(jl).decode("utf-8"))
        bin_chunk_offset = 20 + jl + 8

    images = js.get("images") or []
    textures = js.get("textures") or []
    buffer_views = js.get("bufferViews") or []

    def _tex_ref(tex_info):
        if not isinstance(tex_info, dict) or not isinstance(tex_info.get("index"), int):
            return None
        ti = tex_info["index"]
        if not (0 <= ti < len(textures)):
            return None
        si = textures[ti].get("source")
        if not isinstance(si, int) or not (0 <= si < len(images)):
            return None
        img = images[si]
        uri = img.get("uri", "")
        if uri:
            return _resolve_tex_path(base_dir, uri)
        bv_i = img.get("bufferView")
        if isinstance(bv_i, int) and 0 <= bv_i < len(buffer_views):
            bv = buffer_views[bv_i]
            return {
                "glb": glb_path,
                "offset": bin_chunk_offset + int(bv.get("byteOffset", 0)),
                "length": int(bv.get("byteLength", 0)),
                "mime": str(img.get("mimeType") or ""),
                "name": str(img.get("name") or f"embedded_{si}"),
            }
        return None

    out: dict[str, dict[str, object]] = {}
    used_names: dict[str, int] = {}
    for idx, mat in enumerate(js.get("materials") or []):
        raw_name = mat.get("name") or f"Material_{idx}"
        # Match Assimp/Substance Painter deduplication if a legacy GLB has duplicate material names
        if raw_name in out:
            n = used_names.get(raw_name, 1)
            cand = f"{raw_name}_{n}"
            while cand in out:
                n += 1
                cand = f"{raw_name}_{n}"
            used_names[raw_name] = n + 1
            name = cand
        else:
            name = raw_name
        pbr = mat.get("pbrMetallicRoughness") or {}
        base_ref = _tex_ref(pbr.get("baseColorTexture"))
        norm_ref = _tex_ref(mat.get("normalTexture"))
        mr_ref = _tex_ref(pbr.get("metallicRoughnessTexture"))
        occ_ref = _tex_ref(mat.get("occlusionTexture"))
        alpha_mode = str(mat.get("alphaMode") or "OPAQUE").upper()
        bc = pbr.get("baseColorFactor") or [1.0, 1.0, 1.0, 1.0]
        bc_srgb = (
            _linear_to_srgb(bc[0]) if len(bc) > 0 else 1.0,
            _linear_to_srgb(bc[1]) if len(bc) > 1 else 1.0,
            _linear_to_srgb(bc[2]) if len(bc) > 2 else 1.0,
        )
        alpha_factor = float(bc[3]) if len(bc) >= 4 else 1.0
        rough_factor = float(pbr.get("roughnessFactor", 1.0))
        metal_factor = float(pbr.get("metallicFactor", 1.0))
        mr_name = mr_ref.name.lower() if isinstance(mr_ref, Path) else (
            str(mr_ref.get("name", "")).lower() if isinstance(mr_ref, dict) else ""
        )
        out[name] = {
            "baseColor": base_ref,
            "normal": norm_ref,
            "mr": mr_ref,
            "ao": occ_ref,
            "roughness": None,
            "metallic": None,
            "opacity": base_ref if alpha_mode in ("MASK", "BLEND") else None,
            "opacity_from_alpha": bool(base_ref is not None and alpha_mode in ("MASK", "BLEND")),
            "has_ao": occ_ref is not None,
            "is_glass": ("glass" in name.lower()) or ("_glass_mr" in mr_name),
            "alpha_mode": alpha_mode,
            "base_color_srgb": bc_srgb,
            "alpha_factor": alpha_factor,
            "roughness_factor": rough_factor,
            "metallic_factor": metal_factor,
        }
    return out


def parse_obj_materials(obj_path: Path) -> dict[str, dict[str, object]]:
    """Read an OBJ's companion .mtl -> {material_name: {...}}."""
    obj_path = Path(obj_path)
    base_dir = obj_path.parent
    mtl_paths: list[Path] = []
    with open(obj_path, "r", encoding="utf-8", errors="replace") as f:
        for ln in f:
            s = ln.strip()
            if s.lower().startswith("mtllib "):
                mtl_paths.append(base_dir / s.split(None, 1)[1].strip())
    if not mtl_paths and obj_path.with_suffix(".mtl").is_file():
        mtl_paths.append(obj_path.with_suffix(".mtl"))

    out: dict[str, dict[str, object]] = {}
    for mtl in dict.fromkeys(mtl_paths):
        if not mtl.is_file():
            continue
        cur = None
        for ln in mtl.read_text(encoding="utf-8", errors="replace").splitlines():
            tok = ln.strip().split()
            if len(tok) < 2:
                continue
            k = tok[0].lower()
            if k == "newmtl":
                cur = ln.strip().split(None, 1)[1].strip()
                out.setdefault(cur, {
                    "baseColor": None, "normal": None, "mr": None, "ao": None,
                    "roughness": None, "metallic": None, "opacity": None,
                    "opacity_from_alpha": False,
                    "has_ao": False, "is_glass": "glass" in cur.lower(),
                    "alpha_mode": "OPAQUE",
                    "base_color_srgb": (1.0, 1.0, 1.0),
                    "alpha_factor": 1.0,
                    "roughness_factor": 1.0,
                    "metallic_factor": 0.0,
                })
            elif cur is not None:
                if k == "kd" and len(tok) >= 4:
                    try:
                        out[cur]["base_color_srgb"] = (float(tok[1]), float(tok[2]), float(tok[3]))
                    except ValueError:
                        pass
                elif k == "d":
                    try:
                        d_val = max(0.0, min(1.0, float(tok[1])))
                        out[cur]["alpha_factor"] = d_val
                        if d_val < 0.99:
                            out[cur]["alpha_mode"] = "BLEND"
                    except ValueError:
                        pass
                elif k == "tr":
                    try:
                        d_val = max(0.0, min(1.0, 1.0 - float(tok[1])))
                        out[cur]["alpha_factor"] = d_val
                        if d_val < 0.99:
                            out[cur]["alpha_mode"] = "BLEND"
                    except ValueError:
                        pass
                elif k == "pr":
                    try:
                        out[cur]["roughness_factor"] = max(0.0, min(1.0, float(tok[1])))
                    except ValueError:
                        pass
                elif k == "pm":
                    try:
                        out[cur]["metallic_factor"] = max(0.0, min(1.0, float(tok[1])))
                    except ValueError:
                        pass
                else:
                    p = _resolve_tex_path(base_dir, tok[-1])
                    if k == "map_kd":
                        out[cur]["baseColor"] = p
                    elif k in ("map_bump", "bump"):
                        # Prefer linear _gltf.png over OBJ's sRGB-preencoded _normal_s.png when available
                        if p and p.stem.lower().endswith("_normal_s"):
                            gltf_alt = p.with_name(p.stem[:-9] + "_gltf.png")
                            if gltf_alt.is_file():
                                p = gltf_alt
                            mr_alt = p.with_name(p.stem[:-9] + "_mr.png")
                            if mr_alt.is_file() and out[cur]["mr"] is None:
                                out[cur]["mr"] = mr_alt
                        out[cur]["normal"] = p
                    elif k == "map_pr":
                        out[cur]["roughness"] = p
                    elif k == "map_pm":
                        out[cur]["metallic"] = p
                    elif k == "map_d":
                        out[cur]["opacity"] = p
                        out[cur]["opacity_from_alpha"] = False
                        if out[cur]["alpha_mode"] == "OPAQUE":
                            out[cur]["alpha_mode"] = "BLEND"
    return out


def materialize_tex_ref(ref, work_dir: Path) -> Path | None:
    """Resolve either an on-disk Path or an embedded GLB bufferView descriptor into a file on disk."""
    if ref is None:
        return None
    if isinstance(ref, Path):
        return ref if ref.is_file() else None
    if isinstance(ref, dict) and "glb" in ref:
        work_dir = Path(work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        glb_path = Path(ref["glb"])
        off = int(ref["offset"])
        length = int(ref["length"])
        if length <= 0 or not glb_path.is_file():
            return None
        with open(glb_path, "rb") as f:
            f.seek(off)
            raw = f.read(length)
        if len(raw) != length:
            return None
        mime = str(ref.get("mime") or "").lower()
        if "dds" in mime or raw[:4] == b"DDS ":
            ext = ".dds"
        elif "png" in mime or raw[:4] == b"\x89PNG":
            ext = ".png"
        elif "jpeg" in mime or "jpg" in mime or raw[:2] == b"\xff\xd8":
            ext = ".jpg"
        else:
            ext = ".bin"
        safe_stem = re.sub(r"[^\w.-]+", "_", Path(str(ref.get("name") or f"emb_{off}")).stem) or f"emb_{off}"
        dst = work_dir / f"{safe_stem}_{off}{ext}"
        if not dst.exists():
            dst.write_bytes(raw)
        return dst
    return None


def extract_alpha_channel_png(src_path: Path, work_dir: Path) -> Path | None:
    """Extract the true Alpha channel of an RGBA image (.dds or .png) into a grayscale PNG for Opacity."""
    src_path = Path(src_path)
    if not src_path.is_file():
        return None
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    out_p = work_dir / f"{src_path.stem}_alpha.png"
    if out_p.exists():
        return out_p
    is_dds = src_path.suffix.lower() == ".dds"
    if is_dds and os.name == "nt" and QtGui is not None:
        w, h, rgba = _decode_dds_via_wic(src_path)
        alpha = rgba[3::4]
        if min(alpha) >= 254:
            return None
        _qimage_save_gray(alpha, w, h, out_p)
        return out_p
    if not is_dds and QtGui is not None:
        w, h, rgba = _qimage_load_rgba(src_path)
        alpha = rgba[3::4]
        if min(alpha) >= 254:
            return None
        _qimage_save_gray(alpha, w, h, out_p)
        return out_p
    import numpy as np
    from PIL import Image
    with Image.open(src_path) as im:
        arr = np.asarray(im.convert("RGBA"))
    alpha_ch = arr[..., 3]
    if int(alpha_ch.min()) >= 254:
        return None
    Image.fromarray(np.ascontiguousarray(alpha_ch), "L").save(out_p, compress_level=1)
    return out_p


def parse_export_materials(mesh_path: Path) -> dict[str, dict[str, Path | None]]:
    """Dispatch GLB or OBJ material discovery."""
    p = Path(mesh_path)
    ext = p.suffix.lower()
    if ext == ".glb":
        return parse_glb_materials(p)
    if ext == ".obj":
        return parse_obj_materials(p)
    raise ValueError(f"Unsupported mesh format '{ext}' (expected .glb or .obj)")


def _qimage_load_rgba(img_path: Path) -> tuple[int, int, bytes]:
    """Load an image into tightly packed RGBA8888 bytes using QtGui.QImage (built into Substance Painter)."""
    img = QtGui.QImage(str(img_path))
    if img.isNull():
        raise RuntimeError(f"QImage failed to load: {img_path}")
    rgba_fmt = (
        QtGui.QImage.Format.Format_RGBA8888
        if hasattr(QtGui.QImage, "Format")
        else QtGui.QImage.Format_RGBA8888
    )
    img = img.convertToFormat(rgba_fmt)
    w, h = img.width(), img.height()
    stride = img.bytesPerLine()
    raw = memoryview(img.constBits())
    row_bytes = w * 4
    if stride == row_bytes:
        return w, h, bytes(raw[: h * row_bytes])
    buf = bytearray(h * row_bytes)
    for y in range(h):
        buf[y * row_bytes : (y + 1) * row_bytes] = raw[y * stride : y * stride + row_bytes]
    return w, h, bytes(buf)


def _qimage_save_gray(data: bytes, w: int, h: int, out_path: Path) -> None:
    gray_fmt = (
        QtGui.QImage.Format.Format_Grayscale8
        if hasattr(QtGui.QImage, "Format")
        else QtGui.QImage.Format_Grayscale8
    )
    qim = QtGui.QImage(data, w, h, w, gray_fmt)
    if not qim.save(str(out_path), "PNG"):
        raise RuntimeError(f"QImage failed to save: {out_path}")


def _qimage_save_rgb(data: bytes, w: int, h: int, out_path: Path) -> None:
    rgb_fmt = (
        QtGui.QImage.Format.Format_RGB888
        if hasattr(QtGui.QImage, "Format")
        else QtGui.QImage.Format_RGB888
    )
    qim = QtGui.QImage(data, w, h, w * 3, rgb_fmt)
    if not qim.save(str(out_path), "PNG"):
        raise RuntimeError(f"QImage failed to save: {out_path}")


def _get_nz_table() -> bytes:
    """Lazy 64 KB lookup table mapping (nx_u8 << 8 | ny_u8) -> exact sqrt(1 - x^2 - y^2) u8."""
    global _NZ_TABLE
    if _NZ_TABLE is None:
        _NZ_TABLE = bytes(
            int(
                math.sqrt(max(0.0, 1.0 - ((x / 127.5 - 1.0) ** 2 + (y / 127.5 - 1.0) ** 2))) * 127.5
                + 127.5
                + 0.5
            )
            for x in range(256)
            for y in range(256)
        )
    return _NZ_TABLE


def _find_raw_n_dds(info: dict) -> Path | None:
    """Locate the original untouched War Thunder *_n.dds corresponding to converted *_gltf.png / *_mr.png."""
    for key in ("normal", "mr"):
        p = info.get(key)
        if not isinstance(p, (Path, str)):
            continue
        p = Path(p)
        if p.suffix.lower() == ".dds":
            return p if p.is_file() else None
        stem = p.stem
        low = stem.lower()
        for suf in ("_gltf", "_normal_s", "_glass_mr", "_mr", "_obj"):
            if low.endswith(suf):
                stem = stem[: -len(suf)]
                break
        # Check sibling dir and parent dir (textures/converted/ -> textures/)
        for parent in (p.parent, p.parent.parent):
            cand = parent / f"{stem}.dds"
            if cand.is_file():
                return cand
    return None


def unpack_raw_wt_normal_dds(
    dds_path: Path,
    work_dir: Path,
    restore_raw_smoothness: bool = True,
    is_glass: bool = False,
) -> dict[str, Path]:
    """Decode an untouched War Thunder *_n.dds directly into clean 1:1 DirectX Normal + Roughness + Metallic PNGs.
    Avoids any baked detail-map noise and eliminates 0.78 roughness round-trip quantization."""
    dds_path = Path(dds_path)
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    stem = dds_path.stem
    tag = "raw" if (restore_raw_smoothness or is_glass) else "damped"
    norm_p = work_dir / f"{stem}_dx_normal.png"
    rough_p = work_dir / f"{stem}_{tag}_roughness.png"
    metal_p = work_dir / f"{stem}_metallic.png"
    if norm_p.exists() and rough_p.exists() and metal_p.exists():
        return {"normal": norm_p, "roughness": rough_p, "metallic": metal_p}

    if os.name == "nt" and QtGui is not None:
        w, h, rgba = _decode_dds_via_wic(dds_path)
        smooth_b = rgba[0::4]
        ny_b = rgba[1::4]
        metal_b = rgba[2::4]
        nx_b = rgba[3::4]

        rough_b = smooth_b.translate(_INVERT_LUT if (restore_raw_smoothness or is_glass) else _SMOOTH_DAMPED_ROUGH_LUT)
        _qimage_save_gray(rough_b, w, h, rough_p)
        _qimage_save_gray(metal_b, w, h, metal_p)

        # Reconstruct exact DirectX normal Z (C-speed scan skips flat pixels where nz == 255)
        n_px = w * h
        nz_b = bytearray(b"\xff") * n_px
        nz_tbl = _get_nz_table()
        for mask_bytes in (nx_b.translate(_STEEP_NORM_LUT), ny_b.translate(_STEEP_NORM_LUT)):
            for m in re.finditer(b"[^\x00]+", mask_bytes):
                for idx in range(m.start(), m.end()):
                    nz_b[idx] = nz_tbl[(nx_b[idx] << 8) | ny_b[idx]]

        rgb = bytearray(n_px * 3)
        rgb[0::3] = nx_b
        rgb[1::3] = ny_b
        rgb[2::3] = nz_b
        _qimage_save_rgb(bytes(rgb), w, h, norm_p)
        return {"normal": norm_p, "roughness": rough_p, "metallic": metal_p}

    # Offline fallback when running outside Qt/Windows
    import numpy as np
    from PIL import Image

    with Image.open(dds_path) as im:
        arr = np.asarray(im.convert("RGBA"))
    smooth = arr[..., 0].astype(np.float32)
    ny = arr[..., 1]
    metal = arr[..., 2]
    nx = arr[..., 3]
    scale = 1.0 if (restore_raw_smoothness or is_glass) else EXPORTER_SMOOTH_SCALE
    rough = np.clip(255.0 - smooth * scale + 0.5, 0, 255).astype(np.uint8)
    fx = nx.astype(np.float32) * (2.0 / 255.0) - 1.0
    fy = ny.astype(np.float32) * (2.0 / 255.0) - 1.0
    fz = np.sqrt(np.clip(1.0 - fx * fx - fy * fy, 0.0, 1.0))
    nz = np.clip(fz * 127.5 + 127.5 + 0.5, 0, 255).astype(np.uint8)
    norm_rgb = np.stack([nx, ny, nz], axis=-1)
    Image.fromarray(np.ascontiguousarray(norm_rgb), "RGB").save(norm_p, compress_level=1)
    Image.fromarray(np.ascontiguousarray(rough), "L").save(rough_p, compress_level=1)
    Image.fromarray(np.ascontiguousarray(metal), "L").save(metal_p, compress_level=1)
    return {"normal": norm_p, "roughness": rough_p, "metallic": metal_p}


def split_orm_channels(
    mr_path: Path,
    work_dir: Path,
    has_ao: bool = True,
    restore_raw_smoothness: bool = True,
    is_glass: bool = False,
) -> dict[str, Path | None]:
    """Split a glTF ORM PNG (R=AO, G=Roughness, B=Metalness) into separate grayscale PNGs so
    Substance Painter's single-channel Fill Layers read the exact right channel.
    Uses PySide6 QImage (native in Substance Painter) with Pillow fallback for CLI tests."""
    mr_path = Path(mr_path)
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    stem = mr_path.stem

    rough_p = work_dir / f"{stem}_roughness.png"
    metal_p = work_dir / f"{stem}_metallic.png"
    ao_p: Path | None = None

    if QtGui is not None:
        w, h, rgba = _qimage_load_rgba(mr_path)
        ao_bytes = rgba[0::4]
        rough_bytes = rgba[1::4]
        metal_bytes = rgba[2::4]

        if restore_raw_smoothness and not is_glass:
            rough_bytes = rough_bytes.translate(_SMOOTH_RESTORE_LUT)

        _qimage_save_gray(rough_bytes, w, h, rough_p)
        _qimage_save_gray(metal_bytes, w, h, metal_p)

        if has_ao and min(ao_bytes) < 254:
            ao_p = work_dir / f"{stem}_ao.png"
            _qimage_save_gray(ao_bytes, w, h, ao_p)
        return {"ao": ao_p, "roughness": rough_p, "metallic": metal_p}

    # Offline fallback when running outside Qt/Substance Painter
    import numpy as np
    from PIL import Image

    with Image.open(mr_path) as im:
        arr = np.asarray(im.convert("RGB"))

    ao_ch = arr[..., 0]
    rough_ch = arr[..., 1]
    metal_ch = arr[..., 2]

    if restore_raw_smoothness and not is_glass:
        s_scaled = (255.0 - rough_ch.astype(np.float32)) / 255.0
        s_raw = np.clip(s_scaled / EXPORTER_SMOOTH_SCALE, 0.0, 0.98)
        rough_ch = np.clip((1.0 - s_raw) * 255.0 + 0.5, 5, 255).astype(np.uint8)

    Image.fromarray(np.ascontiguousarray(rough_ch), "L").save(rough_p, compress_level=1)
    Image.fromarray(np.ascontiguousarray(metal_ch), "L").save(metal_p, compress_level=1)

    if has_ao and int(ao_ch.min()) < 254:
        ao_p = work_dir / f"{stem}_ao.png"
        Image.fromarray(np.ascontiguousarray(ao_ch), "L").save(ao_p, compress_level=1)

    return {"ao": ao_p, "roughness": rough_p, "metallic": metal_p}


def _qimage_save_rgba(data: bytes, w: int, h: int, out_path: Path) -> None:
    rgba_fmt = (
        QtGui.QImage.Format.Format_RGBA8888
        if hasattr(QtGui.QImage, "Format")
        else QtGui.QImage.Format_RGBA8888
    )
    qim = QtGui.QImage(data, w, h, w * 4, rgba_fmt)
    if not qim.save(str(out_path), "PNG"):
        raise RuntimeError(f"QImage failed to save: {out_path}")


def _decode_dds_via_wic(dds_path: Path) -> tuple[int, int, bytes]:
    """Decode any Windows-supported DDS (DXT1/DXT3/DXT5/BC4/BC5/BC7/DX10/RGBA) into RGBA8888 bytes
    using Windows Imaging Component (ole32 + WindowsCodecs) with zero third-party Python deps (~35ms for 4K)."""
    import ctypes
    import ctypes.wintypes as wt
    import uuid

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wt.DWORD),
            ("Data2", wt.WORD),
            ("Data3", wt.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

        @classmethod
        def from_str(cls, s: str) -> "_GUID":
            return cls.from_buffer_copy(uuid.UUID(s).bytes_le)

    clsid_factory = _GUID.from_str("{CACAF262-9370-4615-A13B-9F5539DA4C0A}")
    iid_factory = _GUID.from_str("{EC5EC8A9-C395-4314-9C77-54D7A935FF70}")
    fmt_rgba32 = _GUID.from_str("{F5C7AD2D-6A8D-43DD-A7A8-A29935261AE9}")

    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wt.DWORD]
    ole32.CoInitializeEx.restype = wt.LONG
    hr_init = ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED; RPC_E_CHANGED_MODE is fine

    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID),
        ctypes.c_void_p,
        wt.DWORD,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = wt.LONG

    def _vcall(obj, idx: int, restype, *argtypes):
        vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[idx])
        return lambda *args: fn(obj, *args)

    def _check(hr: int, step: str) -> None:
        if hr < 0:
            raise OSError(f"WIC {step} failed (HRESULT=0x{hr & 0xFFFFFFFF:08X}) for {dds_path.name}")

    factory = ctypes.c_void_p()
    decoder = ctypes.c_void_p()
    frame = ctypes.c_void_p()
    conv = ctypes.c_void_p()
    try:
        _check(
            ole32.CoCreateInstance(
                ctypes.byref(clsid_factory), None, 1, ctypes.byref(iid_factory), ctypes.byref(factory)
            ),
            "CoCreateInstance",
        )
        _check(
            _vcall(factory, 3, wt.LONG, wt.LPCWSTR, ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.POINTER(ctypes.c_void_p))(
                str(dds_path), None, 0x80000000, 0, ctypes.byref(decoder)
            ),
            "CreateDecoderFromFilename",
        )
        _check(
            _vcall(decoder, 13, wt.LONG, wt.UINT, ctypes.POINTER(ctypes.c_void_p))(0, ctypes.byref(frame)),
            "GetFrame",
        )
        w, h = wt.UINT(), wt.UINT()
        _check(
            _vcall(frame, 3, wt.LONG, ctypes.POINTER(wt.UINT), ctypes.POINTER(wt.UINT))(
                ctypes.byref(w), ctypes.byref(h)
            ),
            "GetSize",
        )
        _check(
            _vcall(factory, 10, wt.LONG, ctypes.POINTER(ctypes.c_void_p))(ctypes.byref(conv)),
            "CreateFormatConverter",
        )
        _check(
            _vcall(
                conv, 8, wt.LONG, ctypes.c_void_p, ctypes.POINTER(_GUID), wt.DWORD, ctypes.c_void_p, ctypes.c_double, wt.DWORD
            )(frame, ctypes.byref(fmt_rgba32), 0, None, 0.0, 0),
            "FormatConverter.Initialize",
        )
        stride = w.value * 4
        buf = (ctypes.c_ubyte * (stride * h.value))()
        _check(
            _vcall(conv, 7, wt.LONG, ctypes.c_void_p, wt.UINT, wt.UINT, ctypes.c_void_p)(None, stride, len(buf), buf),
            "CopyPixels",
        )
        return w.value, h.value, bytes(buf)
    finally:
        for obj in (conv, frame, decoder, factory):
            if obj.value:
                try:
                    _vcall(obj, 2, wt.ULONG)()
                except Exception:
                    pass
        if hr_init in (0, 1):
            try:
                ole32.CoUninitialize()
            except Exception:
                pass


def ensure_painter_readable_image(
    src_path: Path,
    work_dir: Path,
    linearize_obj_srgb: bool = False,
) -> Path:
    """Return a path Substance Painter can decode cleanly.
    - Converts .dds (which Substance Painter's resource loader rejects) to lossless .png via Windows WIC + QImage.
    - Rewrites OBJ's sRGB-preencoded linear maps (*_normal_s.png / *_rough_s.png / *_metal_s.png) to linear."""
    src_path = Path(src_path)
    low_stem = src_path.stem.lower()
    is_dds = src_path.suffix.lower() == ".dds"
    needs_linearize = linearize_obj_srgb and low_stem.endswith(("_normal_s", "_rough_s", "_metal_s"))
    if not is_dds and not needs_linearize:
        return src_path

    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    dst_name = (src_path.stem + "_lin.png") if needs_linearize else (src_path.stem + ".png")
    dst = work_dir / dst_name
    if dst.exists():
        return dst

    if is_dds:
        if os.name == "nt" and QtGui is not None:
            w, h, rgba = _decode_dds_via_wic(src_path)
            _qimage_save_rgba(rgba, w, h, dst)
            return dst
        from PIL import Image
        with Image.open(src_path) as im:
            im.convert("RGBA").save(dst, compress_level=1)
        return dst

    is_gray = low_stem.endswith(("_rough_s", "_metal_s"))
    if QtGui is not None:
        w, h, rgba = _qimage_load_rgba(src_path)
        if is_gray:
            lin = rgba[0::4].translate(_SRGB_TO_LIN_LUT)
            _qimage_save_gray(lin, w, h, dst)
        else:
            rgb = bytearray(w * h * 3)
            rgb[0::3] = rgba[0::4].translate(_SRGB_TO_LIN_LUT)
            rgb[1::3] = rgba[1::4].translate(_SRGB_TO_LIN_LUT)
            rgb[2::3] = rgba[2::4].translate(_SRGB_TO_LIN_LUT)
            _qimage_save_rgb(bytes(rgb), w, h, dst)
        return dst

    import numpy as np
    from PIL import Image

    with Image.open(src_path) as im:
        mode = "L" if is_gray else "RGB"
        arr = np.asarray(im.convert(mode), dtype=np.float32) / 255.0
        lin = np.where(arr <= 0.04045, arr / 12.92, np.power((arr + 0.055) / 1.055, 2.4))
        out = np.clip(lin * 255.0 + 0.5, 0, 255).astype(np.uint8)
        Image.fromarray(np.ascontiguousarray(out), mode).save(dst, compress_level=1)
    return dst


def build_wt_export_config(
    export_dir: str | Path,
    texture_set_names: list[str],
    fill_alpha_white: bool = True,
) -> dict:
    """Build the Substance 3D Painter JSON export config for War Thunder UserSkins (.tga):
      - <tex>_c.tga : RGB = BaseColor, A = white (or Opacity)
      - <tex>_n.tga : R = Glossiness (1-Roughness), G = Normal DirectX Y, B = Metallic, A = Normal DirectX X
    """
    c_channels = [
        {"destChannel": "R", "srcChannel": "R", "srcMapType": "documentMap", "srcMapName": "baseColor"},
        {"destChannel": "G", "srcChannel": "G", "srcMapType": "documentMap", "srcMapName": "baseColor"},
        {"destChannel": "B", "srcChannel": "B", "srcMapType": "documentMap", "srcMapName": "baseColor"},
    ]
    if not fill_alpha_white:
        c_channels.append(
            {"destChannel": "A", "srcChannel": "L", "srcMapType": "documentMap", "srcMapName": "opacity"}
        )

    n_channels = [
        {"destChannel": "R", "srcChannel": "L", "srcMapType": "virtualMap", "srcMapName": "Glossiness"},
        {"destChannel": "G", "srcChannel": "G", "srcMapType": "virtualMap", "srcMapName": "Normal_DirectX"},
        {"destChannel": "B", "srcChannel": "L", "srcMapType": "documentMap", "srcMapName": "metallic"},
        {"destChannel": "A", "srcChannel": "R", "srcMapType": "virtualMap", "srcMapName": "Normal_DirectX"},
    ]

    return {
        "exportPath": str(Path(export_dir).resolve()).replace("\\", "/"),
        "exportShaderParams": False,
        "defaultExportPreset": "WarThunder_UserSkin",
        "exportPresets": [
            {
                "name": "WarThunder_UserSkin",
                "maps": [
                    {"fileName": "$textureSet_c", "channels": c_channels},
                    {"fileName": "$textureSet_n", "channels": n_channels},
                ],
            }
        ],
        "exportParameters": [
            {
                "parameters": {
                    "fileFormat": "tga",
                    "bitDepth": "8",
                    "dithering": True,
                    "paddingAlgorithm": "infinite",
                }
            }
        ],
        "exportList": [{"rootPath": str(name)} for name in texture_set_names],
    }


# --------------------------------------------------------------------------- Pure-Python GLB Animation Poser
# Matches Addons/Blender/wt_blender_addon.py labels & fallback grouping (zero numpy/PIL dependency!)
_ANIM_SKIP_WORDS = ("_anim",)
_ANIM_CLIP_LABELS: dict[str, tuple[str, int]] = {
    "gear": ("Landing Gear", 10),
    "gear_c": ("Nose / Center Gear", 11),
    "gear_l": ("Left Landing Gear", 12),
    "gear_r": ("Right Landing Gear", 13),
    "airbrake": ("Airbrake", 20),
    "airbrakes": ("Airbrakes", 20),
    "air_brake": ("Airbrake", 20),
    "blister": ("Canopy / Cockpit", 30),
    "canopy": ("Canopy / Cockpit", 30),
    "cockpit_door": ("Cockpit Door", 31),
    "flap": ("Flaps", 40),
    "flaps": ("Flaps", 40),
    "flaps_krueger": ("Krueger Flaps", 42),
    "slat": ("Leading Edge Slats", 45),
    "slats": ("Leading Edge Slats", 45),
    "bomb_hatch": ("Weapon / Bomb Bay (All)", 50),
    "bombhatch_1_proc": ("Bomb Bay Hatch 1", 51),
    "bombhatch_2_proc": ("Bomb Bay Hatch 2", 52),
    "bombhatch_3_proc": ("Bomb Bay Hatch 3", 53),
    "bombhatch_4_proc": ("Bomb Bay Hatch 4", 54),
    "wing_fold": ("Wing Fold", 60),
    "wing_sweep": ("Wing Sweep", 61),
    "sweep": ("Wing Sweep", 61),
    "hook": ("Arrestor Hook", 65),
    "nozzle": ("Exhaust Nozzle", 70),
    "radiator": ("Intake / Radiator", 75),
    "elevator": ("Elevators", 80),
    "elevator_act": ("Elevator Actuators", 81),
    "rudder": ("Rudder", 82),
    "aileron": ("Ailerons", 83),
    "ailerons": ("Ailerons", 83),
    "flaperon": ("Flaperons", 84),
    "refueling": ("Refueling Probe", 86),
    "fire_chute": ("Drag Chute", 88),
    "gun_cover_state": ("Gun Cover", 90),
    "gun_rotate_01": ("Gun Barrel Spin", 91),
    "pylon_launchers": ("Pylons / Launchers", 95),
    "turret": ("Turret Rotation", 100),
    "gun": ("Main Gun Elevation", 105),
    "radar": ("Radar Dish / Mast", 110),
}

_ANIM_PART_GROUP_RULES = (
    ("airbrake", "airbrakes"),
    ("air_brake", "airbrakes"),
    ("gear", "gear"),
    ("wheel", "gear"),
    ("blister", "blister"),
    ("canopy", "blister"),
    ("flap", "flaps"),
    ("slat", "slats"),
    ("hatch", "bomb_hatch"),
    ("bomb_bay", "bomb_hatch"),
    ("wing", "wing_fold"),
    ("hook", "hook"),
    ("nozzle", "nozzle"),
    ("radiator", "radiator"),
    ("blind", "radiator"),
    ("elevator", "elevator"),
    ("rudder", "rudder"),
    ("aileron", "aileron"),
    ("refuel", "refueling"),
    ("radar", "radar"),
    ("turret", "turret"),
    ("gun", "gun"),
    ("pylon_", "pylon_launchers"),
    ("pbs_pylon", "pylon_launchers"),
)


def _friendly_anim_label(key: str) -> tuple[str, int]:
    low = key.lower()
    if low in _ANIM_CLIP_LABELS:
        return _ANIM_CLIP_LABELS[low]
    pretty = re.sub(r"[_\-]+", " ", key).strip().title()
    return pretty or key, 150


def _fallback_anim_group(node_name: str) -> str:
    n = re.sub(r"\.\d+$", "", node_name).lower()
    for prefix, grp in _ANIM_PART_GROUP_RULES:
        if prefix in n:
            return grp
    return "other_full_clip"


def _read_glb_float_accessor(js: dict, bin_bytes: bytes, acc_i: int) -> list:
    acc = js["accessors"][acc_i]
    if acc.get("componentType") != 5126:  # FLOAT
        return []
    typ = acc.get("type", "SCALAR")
    comps = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}.get(typ, 0)
    if comps == 0:
        return []
    bv = js["bufferViews"][acc["bufferView"]]
    cnt = int(acc["count"])
    stride = int(bv.get("byteStride") or (comps * 4))
    off = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    fmt = f"<{comps}f"
    if stride == comps * 4:
        flat = struct.unpack_from(f"<{cnt * comps}f", bin_bytes, off)
        if comps == 1:
            return list(flat)
        return [list(flat[i * comps : (i + 1) * comps]) for i in range(cnt)]
    out = []
    for i in range(cnt):
        vals = struct.unpack_from(fmt, bin_bytes, off + i * stride)
        out.append(vals[0] if comps == 1 else list(vals))
    return out


def _slerp_quat(q0: list[float], q1: list[float], alpha: float) -> list[float]:
    x0, y0, z0, w0 = q0
    x1, y1, z1, w1 = q1
    dot = x0 * x1 + y0 * y1 + z0 * z1 + w0 * w1
    if dot < 0.0:
        x1, y1, z1, w1 = -x1, -y1, -z1, -w1
        dot = -dot
    if dot > 0.9995:
        x = x0 + alpha * (x1 - x0)
        y = y0 + alpha * (y1 - y0)
        z = z0 + alpha * (z1 - z0)
        w = w0 + alpha * (w1 - w0)
    else:
        theta0 = math.acos(max(-1.0, min(1.0, dot)))
        sin0 = math.sin(theta0)
        s0 = math.sin((1.0 - alpha) * theta0) / sin0
        s1 = math.sin(alpha * theta0) / sin0
        x = s0 * x0 + s1 * x1
        y = s0 * y0 + s1 * y1
        z = s0 * z0 + s1 * z1
        w = s0 * w0 + s1 * w1
    n = math.sqrt(x * x + y * y + z * z + w * w)
    return [x / n, y / n, z / n, w / n] if n > 1e-12 else [0.0, 0.0, 0.0, 1.0]


def _eval_anim_channel(times: list[float], values: list, frac: float, path: str, interp: str) -> list[float]:
    if not times or not values:
        return []
    n = min(len(times), len(values))
    if n == 1:
        return list(values[0])
    frac = max(0.0, min(1.0, float(frac)))
    t = times[0] + frac * (times[n - 1] - times[0])
    if t <= times[0]:
        return list(values[0])
    if t >= times[n - 1]:
        return list(values[n - 1])
    i1 = bisect.bisect_right(times, t, 0, n)
    i1 = max(1, min(n - 1, i1))
    i0 = i1 - 1
    if interp == "STEP":
        return list(values[i0])
    dt = times[i1] - times[i0]
    alpha = (t - times[i0]) / dt if dt > 1e-12 else 0.0
    v0, v1 = values[i0], values[i1]
    if path == "rotation" and len(v0) == 4 and len(v1) == 4:
        return _slerp_quat(v0, v1, alpha)
    return [v0[k] + alpha * (v1[k] - v0[k]) for k in range(len(v0))]


def parse_glb_animations(glb_path: Path) -> dict | None:
    """Parse all animation clips from a War Thunder .glb in pure Python for fast pose reloading."""
    glb_path = Path(glb_path)
    if not glb_path.is_file() or glb_path.suffix.lower() != ".glb":
        return None
    raw = glb_path.read_bytes()
    if len(raw) < 20 or raw[:4] != b"glTF":
        return None
    jl = struct.unpack_from("<I", raw, 12)[0]
    js = json.loads(raw[20 : 20 + jl].decode("utf-8"))
    anims = js.get("animations") or []
    if not anims:
        return None
    bin_start = 20 + jl
    bin_bytes = b""
    if bin_start + 8 <= len(raw):
        bl = struct.unpack_from("<I", raw, bin_start)[0]
        bin_bytes = raw[bin_start + 8 : bin_start + 8 + bl]

    nodes = js.get("nodes") or []
    named_clips: dict[str, list[tuple]] = {}
    master_channels: list[tuple] = []
    covered_nodes: set[tuple[int, str]] = set()

    for anim in anims:
        aname = str(anim.get("name") or "").strip()
        samplers = anim.get("samplers") or []
        is_master = any(w in aname.lower() for w in _ANIM_SKIP_WORDS)
        for ch in anim.get("channels") or ():
            tgt = ch.get("target") or {}
            ni = tgt.get("node")
            path = str(tgt.get("path") or "")
            si = ch.get("sampler")
            if not isinstance(ni, int) or path not in ("translation", "rotation", "scale"):
                continue
            if not isinstance(si, int) or not (0 <= si < len(samplers)):
                continue
            samp = samplers[si]
            times = _read_glb_float_accessor(js, bin_bytes, samp["input"])
            vals = _read_glb_float_accessor(js, bin_bytes, samp["output"])
            if not times or not vals:
                continue
            interp = str(samp.get("interpolation") or "LINEAR").upper()
            # Handle CUBICSPLINE (3 values per keyframe: in-tangent, value, out-tangent)
            if interp == "CUBICSPLINE" and len(vals) == len(times) * 3:
                vals = [vals[k * 3 + 1] for k in range(len(times))]
                interp = "LINEAR"
            rec = (ni, path, times, vals, interp)
            if is_master:
                master_channels.append(rec)
            else:
                key = aname or "anim"
                named_clips.setdefault(key, []).append(rec)
                covered_nodes.add((ni, path))

    # Add any parts that ONLY exist in the master *_anim clip, grouped by role
    for rec in master_channels:
        ni, path = rec[0], rec[1]
        if (ni, path) in covered_nodes:
            continue
        nname = str(nodes[ni].get("name") or "") if 0 <= ni < len(nodes) else ""
        grp = _fallback_anim_group(nname)
        named_clips.setdefault(grp, []).append(rec)

    if not named_clips:
        return None

    # Build a clean template JS for fast pose reloads: strip animations & external image URIs
    # (Painter keeps all Texture Sets, layers, masks, and shaders by exact material name!)
    base_js = copy.deepcopy(js)
    base_js.pop("animations", None)
    base_js.pop("images", None)
    base_js.pop("textures", None)
    base_js.pop("samplers", None)
    for mat in base_js.get("materials") or ():
        for tk in ("normalTexture", "occlusionTexture", "emissiveTexture"):
            mat.pop(tk, None)
        pbr = mat.get("pbrMetallicRoughness")
        if isinstance(pbr, dict):
            pbr.pop("baseColorTexture", None)
            pbr.pop("metallicRoughnessTexture", None)

    clips = []
    for key, chs in named_clips.items():
        label, prio = _friendly_anim_label(key)
        clips.append({"key": key, "label": label, "priority": prio, "channels": chs})
    clips.sort(key=lambda c: (c["priority"], c["label"].lower()))

    return {
        "source_path": glb_path,
        "base_js": base_js,
        "bin_bytes": bin_bytes,
        "clips": clips,
    }


def build_posed_glb(anim_data: dict, slider_values: dict[str, float], out_path: Path) -> Path:
    """Bake slider pose values (0.0..1.0 per clip key) into node TRS and write a valid .glb."""
    posed_js = copy.deepcopy(anim_data["base_js"])
    nodes = posed_js.get("nodes") or []

    # Track best (highest non-zero) clip value when multiple clips touch the same (node, path)
    applied: dict[tuple[int, str], tuple[float, list[float]]] = {}
    for clip in anim_data["clips"]:
        val = max(0.0, min(1.0, float(slider_values.get(clip["key"], 0.0))))
        if val <= 1e-6:
            continue
        for ni, path, times, vals, interp in clip["channels"]:
            if not (0 <= ni < len(nodes)):
                continue
            prev = applied.get((ni, path))
            if prev is not None and prev[0] >= val:
                continue
            ev = _eval_anim_channel(times, vals, val, path, interp)
            if ev:
                applied[(ni, path)] = (val, ev)

    for (ni, path), (_v, ev) in applied.items():
        nd = nodes[ni]
        nd.pop("matrix", None)
        nd[path] = ev

    js_bytes = json.dumps(posed_js, separators=(",", ":")).encode("utf-8")
    while len(js_bytes) % 4:
        js_bytes += b" "
    bin_bytes = anim_data["bin_bytes"]
    bin_pad = (-len(bin_bytes)) % 4
    total_len = 12 + 8 + len(js_bytes) + (8 + len(bin_bytes) + bin_pad if bin_bytes else 0)

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, total_len))
        f.write(struct.pack("<II", len(js_bytes), 0x4E4F534A))
        f.write(js_bytes)
        if bin_bytes:
            f.write(struct.pack("<II", len(bin_bytes) + bin_pad, 0x004E4942))
            f.write(bin_bytes)
            if bin_pad:
                f.write(b"\x00" * bin_pad)
    return out_path


# --------------------------------------------------------------------------- Substance 3D Painter Integration
_PLUGIN_UI_ELEMENTS: list = []
_TEMP_DIRS: list[tempfile.TemporaryDirectory] = []
_PENDING_IMPORT: dict | None = None
_WT_BAKING_ACTIVE: bool = False
_UI_WIDGETS: dict[str, object] = {}
_OPT_RESTORE_SMOOTH: bool = True
_OPT_AUTO_BAKE: bool = False
_OPT_RESOLUTION: int = 2048
_ANIM_DATA: dict | None = None
_ANIM_SLIDER_VALUES: dict[str, float] = {}
_ANIM_SLIDER_WIDGETS: dict[str, tuple] = {}
_ANIM_RELOAD_ACTIVE: bool = False
_LAST_GLASS_TSETS: tuple[list[str], list[str]] = ([], [])


def _safe_widget_get(key: str, getter, default):
    w = _UI_WIDGETS.get(key)
    if w is None:
        return default
    try:
        return getter(w)
    except RuntimeError:
        _UI_WIDGETS.pop(key, None)
        return default
    except Exception:
        return default


def _set_status(msg: str) -> None:
    print(f"[WT SP] {msg}")
    lbl = _UI_WIDGETS.get("status_label")
    if lbl is not None:
        try:
            lbl.setText(msg)
        except RuntimeError:
            _UI_WIDGETS.pop("status_label", None)
        except Exception:
            pass


def _apply_wt_viewport() -> None:
    """Load WT_Hangar_Sky.exr and WT_Hangar_Lottes.exr into the active project's viewport."""
    if not HAS_SP or not sp_project.is_open() or not sp_project.is_in_edition_state():
        return

    # Disable ACES so War Thunder's Lottes LUT is not double-tonemapped (ignored if OCIO/ACE managed)
    try:
        sp_display.set_tone_mapping(sp_display.ToneMappingFunction.Linear)
    except Exception as e:
        print(f"[WT SP] ToneMapping note: {e}")

    hdri = find_bundled_asset("hdri/WT_Hangar_Sky.exr")
    if hdri is not None:
        try:
            env_res = sp_res.import_project_resource(str(hdri), sp_res.Usage.ENVIRONMENT, name="WT_Hangar_Sky")
            sp_display.set_environment_resource(env_res.identifier())
            print(f"[WT SP] Applied environment: {hdri.name}")
        except Exception as e:
            print(f"[WT SP] Could not apply WT_Hangar_Sky.exr: {e}")
    else:
        print("[WT SP] hdri/WT_Hangar_Sky.exr not found next to plugin.")

    lut = find_bundled_asset("luts/WT_Hangar_Lottes.exr")
    if lut is not None:
        try:
            lut_res = sp_res.import_project_resource(str(lut), sp_res.Usage.COLOR_LUT, name="WT_Hangar_Lottes")
            sp_display.set_color_lut_resource(lut_res.identifier())
            print(f"[WT SP] Applied color LUT: {lut.name}")
        except Exception as e:
            print(f"[WT SP] Could not apply WT_Hangar_Lottes.exr: {e}")
    else:
        print("[WT SP] luts/WT_Hangar_Lottes.exr not found next to plugin.")


def _ensure_stack_channels(stack, want_ao: bool = False, want_opacity: bool = False) -> None:
    """Ensure BaseColor, Roughness, Metallic, Normal, Height (and optional AO / Opacity) exist."""
    needed = [
        (sp_ts.ChannelType.BaseColor, sp_ts.ChannelFormat.sRGB8),
        (sp_ts.ChannelType.Roughness, sp_ts.ChannelFormat.L8),
        (sp_ts.ChannelType.Metallic, sp_ts.ChannelFormat.L8),
        (sp_ts.ChannelType.Normal, sp_ts.ChannelFormat.RGB8),
        (sp_ts.ChannelType.Height, sp_ts.ChannelFormat.L16F),
    ]
    if want_ao:
        needed.append((sp_ts.ChannelType.AO, sp_ts.ChannelFormat.L8))
    if want_opacity:
        needed.append((sp_ts.ChannelType.Opacity, sp_ts.ChannelFormat.L8))
    for ch, fmt in needed:
        try:
            if not stack.has_channel(ch):
                stack.add_channel(ch, fmt)
        except Exception as e:
            print(f"[WT SP] Could not add channel {ch}: {e}")


def _add_single_channel_fill(stack, name: str, channel, source, blend_mode=None):
    """Insert a Fill Layer affecting ONLY `channel`, bound to a ResourceID or colormanagement.Color."""
    pos = sp_ls.InsertPosition.from_textureset_stack(stack)
    layer = sp_ls.insert_fill(pos)
    layer.set_name(name)
    layer.active_channels = {channel}
    layer.set_source(channel, source)
    if blend_mode is not None and layer.has_blending():
        try:
            layer.set_blending_mode(blend_mode, channel)
        except Exception:
            pass
    return layer


def _find_shader_url(shader_name: str) -> str:
    """Find a built-in Substance Painter shader URL (e.g. pbr-metal-rough-with-alpha-blending)."""
    try:
        hits = sp_res.search(f"u:shader n:{shader_name}")
        for r in hits:
            if r.identifier().name == shader_name:
                return r.identifier().url()
        if hits:
            return hits[0].identifier().url()
    except Exception:
        pass
    return f"resource://starter_assets/{shader_name}"


def _assign_transparent_shaders(blend_tsets: list[str], mask_tsets: list[str]) -> None:
    """Assign Substance Painter's alpha-blending / alpha-test shaders to glass & cutout texture sets."""
    if not HAS_SP or (not blend_tsets and not mask_tsets):
        return
    try:
        cur = sp_js.evaluate("alg.shaders.shaderInstancesToObject()")
        if not isinstance(cur, dict) or not cur:
            return
        print(f"[WT SP] shaderInstancesToObject keys={list(cur.keys())}")
        for k, v in cur.items():
            if k != "shaders":
                print(f"[WT SP]   cur[{k!r}] = {json.dumps(v)[:600]}")

        all_tsets = {str(t.name) for t in sp_ts.all_texture_sets()}
        blend_set = set(blend_tsets)
        mask_set = set(mask_tsets)
        moved = blend_set | mask_set
        blend_label = "WT Glass (Alpha Blending)"
        mask_label = "WT Cutout (Alpha Test)"

        shaders_dict = cur["shaders"] if isinstance(cur.get("shaders"), dict) else cur
        # Pick the default shader instance ("") or first valid shader dict as template
        template_inst = shaders_dict.get("")
        if not isinstance(template_inst, dict):
            template_inst = next(
                (v for v in shaders_dict.values() if isinstance(v, dict) and ("shader" in v or "parameters" in v)),
                None,
            )

        def _make_transparent_shader_inst(label: str, is_mask: bool) -> dict:
            inst = json.loads(json.dumps(template_inst)) if isinstance(template_inst, dict) else {}
            inst["shaderInstance"] = label
            shader_name = str(inst.get("shader") or "")
            if shader_name == "asm-metal-rough" or (
                isinstance(inst.get("parameters"), dict) and "Geometry/Opacity" in inst["parameters"]
            ):
                # Native Substance Painter 11+ Adobe Standard Material: enable alpha blending / alpha test directly
                params = inst.setdefault("parameters", {})
                geom = params.setdefault("Geometry", {})
                geom["doubleSided"] = True
                opac = params.setdefault("Geometry/Opacity", {})
                if is_mask:
                    opac["alphaBlendEnabled"] = False
                    opac["alpha_test_enabled"] = True
                else:
                    opac["alphaBlendEnabled"] = True
                    opac["alpha_test_enabled"] = False
            else:
                # Legacy PBR Metal/Rough fallback
                target_shader = "pbr-metal-rough-with-alpha-test" if is_mask else "pbr-metal-rough-with-alpha-blending"
                inst["shader"] = target_shader
                if "url" in inst:
                    inst["url"] = _find_shader_url(target_shader)
                if "parameters" in inst and isinstance(inst["parameters"], dict):
                    inst["parameters"] = {}
            return inst

        # Locate the TextureSet -> shader-instance mapping (MUST skip "shaders" and "format"!)
        tset_map_key = None
        for top_k, top_v in cur.items():
            if top_k in ("shaders", "format"):
                continue
            if isinstance(top_v, dict) and any(k in all_tsets for k in top_v.keys()):
                tset_map_key = top_k
                break

        def _assign_in_mapping(mapping: dict, ts_list: list[str], label: str) -> None:
            for m in ts_list:
                existing = mapping.get(m)
                if isinstance(existing, dict):
                    if "shaderInstance" in existing:
                        existing["shaderInstance"] = label
                    elif "shader" in existing:
                        existing["shader"] = label
                    else:
                        existing["shaderInstance"] = label
                else:
                    mapping[m] = label

        updated = False
        if tset_map_key is not None:
            mapping = cur[tset_map_key]
            if blend_tsets:
                shaders_dict[blend_label] = _make_transparent_shader_inst(blend_label, is_mask=False)
                _assign_in_mapping(mapping, blend_tsets, blend_label)
            if mask_tsets:
                shaders_dict[mask_label] = _make_transparent_shader_inst(mask_label, is_mask=True)
                _assign_in_mapping(mapping, mask_tsets, mask_label)
            updated = True
        else:
            # Fallback: check if any non-"shaders" top-level list holds [{textureSet/material/name, shaderInstance}]
            for top_k, top_v in cur.items():
                if top_k in ("shaders", "format") or not isinstance(top_v, list):
                    continue
                if any(isinstance(el, dict) and any(el.get(fk) in all_tsets for fk in ("name", "textureSet", "material")) for el in top_v):
                    if blend_tsets:
                        shaders_dict[blend_label] = _make_transparent_shader_inst(blend_label, is_mask=False)
                    if mask_tsets:
                        shaders_dict[mask_label] = _make_transparent_shader_inst(mask_label, is_mask=True)
                    for el in top_v:
                        if not isinstance(el, dict):
                            continue
                        nm = el.get("name") or el.get("textureSet") or el.get("material")
                        if nm in blend_set:
                            el["shaderInstance"] = blend_label
                        elif nm in mask_set:
                            el["shaderInstance"] = mask_label
                    updated = True
                    break

        if not updated:
            # Last resort: look for a list of TextureSet names inside each shader instance
            inst_list_key = None
            for inst_v in shaders_dict.values():
                if not isinstance(inst_v, dict):
                    continue
                for k, v in inst_v.items():
                    if isinstance(v, list) and any(isinstance(x, str) and x in all_tsets for x in v):
                        inst_list_key = k
                        break
                if inst_list_key:
                    break
            if inst_list_key:
                for inst_v in shaders_dict.values():
                    if isinstance(inst_v, dict) and isinstance(inst_v.get(inst_list_key), list):
                        inst_v[inst_list_key] = [x for x in inst_v[inst_list_key] if x not in moved]
                if blend_tsets:
                    inst = _make_transparent_shader_inst(blend_label, is_mask=False)
                    inst[inst_list_key] = list(blend_tsets)
                    shaders_dict[blend_label] = inst
                if mask_tsets:
                    inst = _make_transparent_shader_inst(mask_label, is_mask=True)
                    inst[inst_list_key] = list(mask_tsets)
                    shaders_dict[mask_label] = inst
                updated = True

        if not updated:
            print(f"[WT SP] Could not locate TextureSet->shader mapping in keys={list(cur.keys())}")
            return

        sp_js.evaluate(f"alg.shaders.shaderInstancesFromObject({json.dumps(cur)})")
        print(
            f"[WT SP] Assigned alpha-blending shader to {len(blend_tsets)} glass set(s), "
            f"alpha-test shader to {len(mask_tsets)} cutout set(s) via key={tset_map_key!r}."
        )
    except Exception as e:
        print(f"[WT SP] Glass shader assignment note: {e}")


def _add_isolated_paint_layer(stack, name: str, enabled_modes: dict):
    """Insert an empty Paint Layer whose blending mode is Disabled on every stack channel except
    those in `enabled_modes`, so painting on this layer only modifies its intended channel(s)."""
    pos = sp_ls.InsertPosition.from_textureset_stack(stack)
    layer = sp_ls.insert_paint(pos)
    layer.set_name(name)
    if layer.has_blending():
        for ch in stack.all_channels().keys():
            mode = enabled_modes.get(ch, sp_ls.BlendingMode.Disable)
            try:
                layer.set_blending_mode(mode, ch)
            except Exception:
                pass
    return layer


def _find_matching_material(tset, mat_map: dict[str, dict], mesh_path: Path | None = None) -> dict | None:
    candidates = [str(tset.name)]
    try:
        orig = str(tset.original_name)
        if orig and orig not in candidates:
            candidates.append(orig)
    except Exception:
        pass
    for nm in candidates:
        if nm in mat_map:
            return mat_map[nm]
    lower_map = {k.lower(): v for k, v in mat_map.items()}
    for nm in candidates:
        low = nm.lower()
        hit = lower_map.get(low)
        if hit is not None:
            return hit
        # Match across _c suffix differences (e.g. 'apu_27' <-> 'apu_27_c' or pre-rename detail suffix)
        for alt in (f"{low}_c", low[:-2] if low.endswith("_c") else ""):
            if alt and alt in lower_map:
                return lower_map[alt]
        for suf in ("_aircraft_normal_detail", "_normal_detail"):
            if low.endswith(suf):
                stem = low[: -len(suf)]
                for alt in (stem, f"{stem}_c"):
                    if alt in lower_map:
                        return lower_map[alt]
    # Direct disk fallback in textures/ if the GLB was still mid-export when parsed
    if mesh_path is not None:
        tdir = mesh_path.parent / "textures"
        cdir = tdir / "converted"
        if tdir.is_dir():
            for nm in candidates:
                stem = nm[:-2] if nm.lower().endswith("_c") else nm
                bc = tdir / f"{stem}_c.dds"
                if not bc.is_file():
                    bc = tdir / f"{nm}.dds"
                if bc.is_file():
                    n_gltf = cdir / f"{stem}_n_gltf.png"
                    n_mr = cdir / f"{stem}_n_mr.png"
                    n_dds = tdir / f"{stem}_n.dds"
                    return {
                        "baseColor": bc,
                        "normal": n_gltf if n_gltf.is_file() else (n_dds if n_dds.is_file() else None),
                        "mr": n_mr if n_mr.is_file() else None,
                        "ao": None,
                        "roughness": None,
                        "metallic": None,
                        "opacity": None,
                        "opacity_from_alpha": False,
                        "has_ao": False,
                        "is_glass": "glass" in nm.lower(),
                        "alpha_mode": "OPAQUE",
                        "base_color_srgb": (1.0, 1.0, 1.0),
                        "alpha_factor": 1.0,
                        "roughness_factor": 1.0,
                        "metallic_factor": 0.0,
                    }
    return None


def _configure_safe_bakers(tset, has_game_normal: bool, has_game_ao: bool) -> None:
    """Configure bakers so WT's layer-stack Normal (and AO if present) are never overwritten or doubled."""
    try:
        bp = sp_baking.BakingParameters.from_texture_set(tset)
        bakers = [
            sp_ts.MeshMapUsage.WorldSpaceNormal,
            sp_ts.MeshMapUsage.Curvature,
            sp_ts.MeshMapUsage.Position,
            sp_ts.MeshMapUsage.Thickness,
        ]
        if not has_game_normal:
            bakers.append(sp_ts.MeshMapUsage.Normal)
        if not has_game_ao:
            bakers.append(sp_ts.MeshMapUsage.AO)
        bp.set_enabled_bakers(bakers)
        bp.set_curvature_method(sp_baking.CurvatureMethod.FromMesh)
    except Exception as e:
        print(f"[WT SP] Baker setup note for {tset.name}: {e}")


def _start_wt_bake() -> None:
    global _WT_BAKING_ACTIVE
    if not HAS_SP or not sp_project.is_open() or not sp_project.is_in_edition_state():
        return
    try:
        _WT_BAKING_ACTIVE = True
        _set_status("Baking Curvature / AO / WorldNormal...")
        sp_baking.bake_selected_textures_async()
    except Exception as e:
        _WT_BAKING_ACTIVE = False
        _set_status(f"Bake skipped: {e}")


def _on_baking_ended(evt) -> None:
    global _WT_BAKING_ACTIVE
    if not _WT_BAKING_ACTIVE:
        return
    _WT_BAKING_ACTIVE = False
    try:
        sp_ui.switch_to_mode(sp_ui.UIMode.Edition)
    except Exception:
        pass
    _set_status(f"Ready! Bake finished ({evt.status}).")


def _finalize_wt_import(job: dict) -> None:
    """Runs strictly AFTER ProjectEditionEntered (once Assimp & scene creation have 100% finished)."""
    if not HAS_SP or not sp_project.is_open() or not sp_project.is_in_edition_state():
        _set_status("Import aborted: project not in edition state.")
        return

    mesh_path: Path = job["mesh_path"]
    try:
        mat_map: dict = parse_export_materials(mesh_path)
    except Exception:
        mat_map = job["mat_map"]
    restore_raw_smoothness: bool = job["restore_raw_smoothness"]
    auto_bake_mesh_maps: bool = job["auto_bake_mesh_maps"]

    try:
        _set_status("Applying WT Hangar HDRI & Lottes LUT...")
        _apply_wt_viewport()

        tmp_obj = tempfile.TemporaryDirectory(prefix="wt_sp_ch_")
        _TEMP_DIRS.append(tmp_obj)
        work_dir = Path(tmp_obj.name)

        res_cache: dict[Path, object] = {}

        def _import_tex(p: Path | None, linearize_obj_srgb: bool = False):
            if p is None or not p.is_file():
                return None
            readable = ensure_painter_readable_image(p, work_dir, linearize_obj_srgb=linearize_obj_srgb)
            hit = res_cache.get(readable)
            if hit is None:
                try:
                    hit = sp_res.import_project_resource(
                        str(readable), sp_res.Usage.TEXTURE, name=readable.stem
                    )
                    res_cache[readable] = hit
                except Exception as e:
                    print(f"[WT SP] Failed to import texture {readable.name}: {e}")
                    return None
            return hit.identifier()

        tsets = sp_ts.all_texture_sets()
        _set_status(f"Wiring {len(tsets)} texture set(s)...")

        wired_count = 0
        blend_tsets: list[str] = []
        mask_tsets: list[str] = []
        # ScopedModification batches all layerstack edits into 1 GPU rebuild (avoids GPU TDR timeout!)
        with sp_ls.ScopedModification("Setup War Thunder Vehicle Layers"):
            for tset in tsets:
                info = _find_matching_material(tset, mat_map, mesh_path=mesh_path)
                if info is None:
                    print(f"[WT SP] No material mapping for TextureSet '{tset.name}'")
                    continue
                wired_count += 1
                stack = tset.get_stack()

                # Resolve any embedded GLB bufferView images (e.g. weapon textures) onto work_dir
                base_p = materialize_tex_ref(info.get("baseColor"), work_dir)
                norm_p = materialize_tex_ref(info.get("normal"), work_dir)
                mr_p = materialize_tex_ref(info.get("mr"), work_dir)
                ao_p = materialize_tex_ref(info.get("ao"), work_dir)
                rough_p = materialize_tex_ref(info.get("roughness"), work_dir)
                metal_p = materialize_tex_ref(info.get("metallic"), work_dir)
                opac_src = materialize_tex_ref(info.get("opacity"), work_dir)

                # Prefer untouched raw WT *_n.dds (1:1 clean DirectX Normal + exact Smoothness/Metallic,
                # zero baked detail-map noise). Fall back to converted _gltf.png + _mr.png if unavailable.
                raw_n_dds = _find_raw_n_dds({"normal": norm_p, "mr": mr_p})
                if raw_n_dds is not None:
                    try:
                        unpacked = unpack_raw_wt_normal_dds(
                            raw_n_dds,
                            work_dir,
                            restore_raw_smoothness=restore_raw_smoothness,
                            is_glass=bool(info.get("is_glass")),
                        )
                        norm_p = unpacked["normal"]
                        rough_p = unpacked["roughness"]
                        metal_p = unpacked["metallic"]
                    except Exception as e:
                        print(f"[WT SP] Raw _n.dds unpack failed for {tset.name} ({raw_n_dds.name}): {e}")
                        raw_n_dds = None

                if mr_p is not None and (raw_n_dds is None or info.get("has_ao")):
                    try:
                        split = split_orm_channels(
                            mr_p,
                            work_dir,
                            has_ao=bool(info.get("has_ao")),
                            restore_raw_smoothness=restore_raw_smoothness,
                            is_glass=bool(info.get("is_glass")),
                        )
                        if raw_n_dds is None:
                            rough_p = split["roughness"] or rough_p
                            metal_p = split["metallic"] or metal_p
                        ao_p = split["ao"] or ao_p
                    except Exception as e:
                        print(f"[WT SP] ORM split failed for {tset.name}: {e}")

                # Extract true Alpha channel into a grayscale PNG for textured BLEND/MASK materials
                opac_p = None
                if opac_src is not None:
                    if info.get("opacity_from_alpha"):
                        try:
                            opac_p = extract_alpha_channel_png(opac_src, work_dir)
                        except Exception as e:
                            print(f"[WT SP] Alpha extraction failed for {tset.name}: {e}")
                    else:
                        opac_p = opac_src

                base_id = _import_tex(base_p)
                norm_id = _import_tex(norm_p, linearize_obj_srgb=(raw_n_dds is None))
                rough_id = _import_tex(rough_p, linearize_obj_srgb=(raw_n_dds is None))
                metal_id = _import_tex(metal_p, linearize_obj_srgb=(raw_n_dds is None))
                ao_id = _import_tex(ao_p)
                opac_id = _import_tex(opac_p)

                alpha_mode = str(info.get("alpha_mode") or "OPAQUE").upper()
                alpha_factor = float(info.get("alpha_factor", 1.0))
                is_untextured_glass = bool(base_id is None and (info.get("is_glass") or alpha_mode == "BLEND"))
                want_blend = bool(alpha_mode == "BLEND" and (opac_id is not None or alpha_factor < 0.99 or is_untextured_glass))
                want_mask = bool(alpha_mode == "MASK" and opac_id is not None)
                want_opacity = bool(opac_id is not None or want_blend or want_mask)
                if want_blend:
                    blend_tsets.append(str(tset.name))
                elif want_mask:
                    mask_tsets.append(str(tset.name))

                _ensure_stack_channels(stack, want_ao=(ao_id is not None), want_opacity=want_opacity)

                # NOTE: Do NOT assign norm_id/ao_id to MeshMapUsage.Normal/AO when they are already
                # in [WT] Base Normal / [WT] Base AO fill layers — Painter's default Normal Mixing
                # ('Combine') would Whiteout-combine the normal map with itself (2x strength!).

                # Remember default empty Layer 1, insert ours FIRST so stack is never empty
                old_nodes = list(sp_ls.get_root_layer_nodes(stack))

                # --- Bottom: Separate per-channel game base layers ---
                if norm_id is not None:
                    _add_single_channel_fill(stack, "[WT] Base Normal (WT _n G+A)", sp_ts.ChannelType.Normal, norm_id)
                if rough_id is not None:
                    _add_single_channel_fill(stack, "[WT] Base Roughness (WT _n R)", sp_ts.ChannelType.Roughness, rough_id)
                elif is_untextured_glass:
                    rf = max(0.0, min(1.0, float(info.get("roughness_factor", 0.05))))
                    _add_single_channel_fill(
                        stack,
                        "[WT] Glass Roughness",
                        sp_ts.ChannelType.Roughness,
                        sp_cm.Color(rf, rf, rf, sp_cm.GenericColorSpace.Raw),
                    )
                if metal_id is not None:
                    _add_single_channel_fill(stack, "[WT] Base Metallic (WT _n B)", sp_ts.ChannelType.Metallic, metal_id)
                elif is_untextured_glass:
                    mf = max(0.0, min(1.0, float(info.get("metallic_factor", 0.0))))
                    _add_single_channel_fill(
                        stack,
                        "[WT] Glass Metallic",
                        sp_ts.ChannelType.Metallic,
                        sp_cm.Color(mf, mf, mf, sp_cm.GenericColorSpace.Raw),
                    )
                if ao_id is not None:
                    _add_single_channel_fill(stack, "[WT] Base AO", sp_ts.ChannelType.AO, ao_id)
                if opac_id is not None:
                    _add_single_channel_fill(stack, "[WT] Base Opacity (WT _c A)", sp_ts.ChannelType.Opacity, opac_id)
                elif want_opacity:
                    af = max(0.0, min(1.0, alpha_factor))
                    _add_single_channel_fill(
                        stack,
                        "[WT] Glass Opacity",
                        sp_ts.ChannelType.Opacity,
                        sp_cm.Color(af, af, af, sp_cm.GenericColorSpace.Raw),
                    )
                if base_id is not None:
                    _add_single_channel_fill(
                        stack,
                        "[WT] Base Color (WT _c RGB - Hide to Paint)",
                        sp_ts.ChannelType.BaseColor,
                        base_id,
                    )
                elif is_untextured_glass:
                    r, g, b = info.get("base_color_srgb") or (0.7, 0.8, 0.85)
                    _add_single_channel_fill(
                        stack,
                        "[WT] Glass Tint Color",
                        sp_ts.ChannelType.BaseColor,
                        sp_cm.Color(float(r), float(g), float(b), sp_cm.GenericColorSpace.sRGB),
                    )

                # --- Top: Isolated per-channel Paint Layers (each affects ONLY its own channel!) ---
                _add_isolated_paint_layer(
                    stack,
                    "Paint - Custom Color (WT _c RGB)",
                    {sp_ts.ChannelType.BaseColor: sp_ls.BlendingMode.Normal},
                )
                _add_isolated_paint_layer(
                    stack,
                    "Paint - Roughness / Gloss (WT _n R)",
                    {sp_ts.ChannelType.Roughness: sp_ls.BlendingMode.Normal},
                )
                _add_isolated_paint_layer(
                    stack,
                    "Paint - Metallic (WT _n B)",
                    {sp_ts.ChannelType.Metallic: sp_ls.BlendingMode.Normal},
                )
                _add_isolated_paint_layer(
                    stack,
                    "Paint - Normal & Height (WT _n G+A)",
                    {
                        sp_ts.ChannelType.Normal: sp_ls.BlendingMode.NormalMapCombine,
                        sp_ts.ChannelType.Height: sp_ls.BlendingMode.Normal,
                    },
                )
                if want_opacity:
                    _add_isolated_paint_layer(
                        stack,
                        "Paint - Opacity (WT _c A)",
                        {sp_ts.ChannelType.Opacity: sp_ls.BlendingMode.Normal},
                    )

                # Clean up default Layer 1 now that our layers exist
                for node in old_nodes:
                    try:
                        sp_ls.delete_node(node)
                    except Exception:
                        pass

                _configure_safe_bakers(tset, has_game_normal=(norm_id is not None), has_game_ao=(ao_id is not None))

        global _LAST_GLASS_TSETS
        _LAST_GLASS_TSETS = (list(blend_tsets), list(mask_tsets))
        _assign_transparent_shaders(blend_tsets, mask_tsets)
        _load_animations_for_ui(mesh_path)
        _set_status(f"Loaded {mesh_path.name} ({wired_count}/{len(tsets)} texture sets wired).")

        if auto_bake_mesh_maps:
            sp_project.execute_when_not_busy(
                lambda: QtCore.QTimer.singleShot(250, _start_wt_bake) if QtCore else _start_wt_bake()
            )
    except Exception as e:
        traceback.print_exc()
        _set_status(f"Setup error: {e}")


def _on_project_edition_entered(_evt) -> None:
    """Fired by Substance Painter once sp_project.create() has completely finished importing the mesh."""
    global _PENDING_IMPORT
    if _PENDING_IMPORT is None:
        return
    job = _PENDING_IMPORT
    _PENDING_IMPORT = None

    def _run():
        if QtCore is not None:
            QtCore.QTimer.singleShot(150, lambda: _finalize_wt_import(job))
        else:
            _finalize_wt_import(job)

    sp_project.execute_when_not_busy(_run)


def import_wt_vehicle(
    mesh_path: str | Path,
    *,
    restore_raw_smoothness: bool = True,
    auto_bake_mesh_maps: bool = True,
    resolution: int = 2048,
) -> None:
    """Start async creation of a DirectX Substance Painter project from an exported WT .glb/.obj.
    Viewport, materials, layers, and optional baking run automatically once ProjectEditionEntered fires."""
    global _PENDING_IMPORT
    mesh_path = Path(mesh_path)
    mat_map = parse_export_materials(mesh_path)

    _PENDING_IMPORT = {
        "mesh_path": mesh_path,
        "mat_map": mat_map,
        "restore_raw_smoothness": restore_raw_smoothness,
        "auto_bake_mesh_maps": auto_bake_mesh_maps,
    }

    mesh_settings = (
        sp_project.GltfSettings(invert_normal_maps=False)
        if mesh_path.suffix.lower() in (".glb", ".gltf")
        else None
    )
    settings = sp_project.Settings(
        import_cameras=False,
        normal_map_format=sp_project.NormalMapFormat.DirectX,
        tangent_space_mode=sp_project.TangentSpace.PerFragment,
        default_texture_resolution=resolution,
        mesh_settings=mesh_settings,
    )

    def _do_create():
        global _PENDING_IMPORT
        try:
            _set_status(f"Importing {mesh_path.name}...")
            sp_project.create(mesh_file_path=str(mesh_path), settings=settings)
        except Exception as e:
            _PENDING_IMPORT = None
            traceback.print_exc()
            _set_status(f"Project creation failed: {e}")
            if QtWidgets is not None:
                QtWidgets.QMessageBox.critical(sp_ui.get_main_window(), "WT Import Failed", str(e))

    if sp_project.is_open():
        _set_status("Closing current project...")
        sp_project.close()
        if QtCore is not None:
            QtCore.QTimer.singleShot(100, _do_create)
        else:
            _do_create()
    else:
        _do_create()


def export_wt_userskin(export_dir: str | Path, fill_alpha_white: bool = True):
    """Export all texture sets directly as War Thunder UserSkin _c.tga + channel-packed _n.tga."""
    tset_names = [str(t.name) for t in sp_ts.all_texture_sets()]
    cfg = build_wt_export_config(export_dir, tset_names, fill_alpha_white=fill_alpha_white)
    return sp_export.export_project_textures(cfg)


# --------------------------------------------------------------------------- Qt Actions & Dock Panel
def _prompt_import_vehicle() -> None:
    if not HAS_SP or QtWidgets is None:
        return
    parent = sp_ui.get_main_window()
    mesh_file, _ = QtWidgets.QFileDialog.getOpenFileName(
        parent,
        "Import War Thunder Vehicle (.glb or .obj)",
        "",
        "War Thunder Exports (*.glb *.obj);;glTF Binary (*.glb);;Wavefront OBJ (*.obj)",
    )
    if not mesh_file:
        return

    restore_smooth = _safe_widget_get("cb_smooth", lambda w: bool(w.isChecked()), _OPT_RESTORE_SMOOTH)
    auto_bake = _safe_widget_get("cb_bake", lambda w: bool(w.isChecked()), _OPT_AUTO_BAKE)
    res = _safe_widget_get("cmb_res", lambda w: int(w.currentText()), _OPT_RESOLUTION)

    try:
        import_wt_vehicle(
            mesh_file,
            restore_raw_smoothness=restore_smooth,
            auto_bake_mesh_maps=auto_bake,
            resolution=res,
        )
    except Exception as e:
        traceback.print_exc()
        QtWidgets.QMessageBox.critical(parent, "WT Import Failed", str(e))


def _prompt_export_userskin() -> None:
    if not HAS_SP or QtWidgets is None:
        return
    parent = sp_ui.get_main_window()
    if not sp_project.is_open() or not sp_project.is_in_edition_state():
        QtWidgets.QMessageBox.warning(parent, "WT Export", "Open or import a vehicle project first.")
        return
    out_dir = QtWidgets.QFileDialog.getExistingDirectory(parent, "Select War Thunder UserSkins Folder")
    if not out_dir:
        return
    try:
        _set_status("Exporting War Thunder .tga textures...")
        res = export_wt_userskin(out_dir, fill_alpha_white=True)
        if res.status == sp_export.ExportStatus.Success:
            _set_status(f"Exported UserSkin .tga to {out_dir}")
            QtWidgets.QMessageBox.information(
                parent,
                "WT Export Complete",
                f"Exported War Thunder _c.tga and channel-packed _n.tga files to:\n{out_dir}",
            )
        else:
            _set_status(f"Export warning: {res.message}")
            QtWidgets.QMessageBox.warning(parent, "WT Export Warning", str(res.message))
    except Exception as e:
        traceback.print_exc()
        _set_status(f"Export failed: {e}")
        QtWidgets.QMessageBox.critical(parent, "WT Export Failed", str(e))


def _clear_anim_ui() -> None:
    _ANIM_SLIDER_WIDGETS.clear()
    lay = _UI_WIDGETS.get("anim_sliders_layout")
    if lay is None:
        return
    try:
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
    except RuntimeError:
        _UI_WIDGETS.pop("anim_sliders_layout", None)


def _populate_anim_ui() -> None:
    if QtWidgets is None or QtCore is None:
        return
    _clear_anim_ui()
    lay = _UI_WIDGETS.get("anim_sliders_layout")
    lbl_info = _UI_WIDGETS.get("anim_info_label")
    btn_apply = _UI_WIDGETS.get("btn_apply_pose")
    btn_reset = _UI_WIDGETS.get("btn_reset_pose")
    if lay is None:
        return
    try:
        if not _ANIM_DATA or not _ANIM_DATA.get("clips"):
            if lbl_info is not None:
                lbl_info.setText("No GLB animations loaded. Import a .glb vehicle.")
            if btn_apply is not None:
                btn_apply.setEnabled(False)
            if btn_reset is not None:
                btn_reset.setEnabled(False)
            return

        clips = _ANIM_DATA["clips"]
        if lbl_info is not None:
            lbl_info.setText(f"{len(clips)} animation(s) from {_ANIM_DATA['source_path'].name}")
        if btn_apply is not None:
            btn_apply.setEnabled(True)
        if btn_reset is not None:
            btn_reset.setEnabled(True)

        orient_h = QtCore.Qt.Orientation.Horizontal if hasattr(QtCore.Qt, "Orientation") else QtCore.Qt.Horizontal
        for clip in clips:
            key = clip["key"]
            label = clip["label"]
            val = _ANIM_SLIDER_VALUES.get(key, 0.0)
            row_w = QtWidgets.QWidget()
            row = QtWidgets.QHBoxLayout(row_w)
            row.setContentsMargins(0, 1, 0, 1)
            row.setSpacing(6)

            lbl = QtWidgets.QLabel(label)
            lbl.setMinimumWidth(115)
            lbl.setToolTip(f"Clip: {key}")

            sld = QtWidgets.QSlider(orient_h)
            sld.setRange(0, 100)
            sld.setValue(int(round(val * 100)))

            pct = QtWidgets.QLabel(f"{int(round(val * 100)):3d}%")
            pct.setMinimumWidth(34)

            def _on_change(iv: int, _k=key, _pct=pct):
                _ANIM_SLIDER_VALUES[_k] = iv / 100.0
                try:
                    _pct.setText(f"{iv:3d}%")
                except RuntimeError:
                    pass

            sld.valueChanged.connect(_on_change)
            row.addWidget(lbl)
            row.addWidget(sld, 1)
            row.addWidget(pct)
            lay.addWidget(row_w)
            _ANIM_SLIDER_WIDGETS[key] = (sld, pct)
    except RuntimeError:
        pass


def _load_animations_for_ui(glb_path: Path | None) -> None:
    global _ANIM_DATA
    _ANIM_SLIDER_VALUES.clear()
    _ANIM_DATA = None
    if glb_path is not None and Path(glb_path).suffix.lower() == ".glb" and Path(glb_path).is_file():
        try:
            _ANIM_DATA = parse_glb_animations(Path(glb_path))
        except Exception as e:
            print(f"[WT SP] Could not parse GLB animations from {glb_path}: {e}")
    _populate_anim_ui()


def _apply_animation_pose() -> None:
    global _ANIM_RELOAD_ACTIVE
    if not HAS_SP or not sp_project.is_open() or not sp_project.is_in_edition_state():
        _set_status("Open or import a vehicle project first.")
        return
    if not _ANIM_DATA:
        _set_status("No GLB animation data loaded.")
        return
    if _ANIM_RELOAD_ACTIVE or sp_project.is_busy():
        _set_status("Substance Painter is busy; try again in a moment.")
        return

    try:
        tmp_dir = tempfile.TemporaryDirectory(prefix="wt_sp_pose_")
        _TEMP_DIRS.append(tmp_dir)
        posed_p = Path(tmp_dir.name) / f"{_ANIM_DATA['source_path'].stem}_posed.glb"
        _set_status("Building posed mesh...")
        build_posed_glb(_ANIM_DATA, _ANIM_SLIDER_VALUES, posed_p)

        _ANIM_RELOAD_ACTIVE = True
        _set_status("Reloading posed mesh (preserving layers & strokes)...")
        settings = sp_project.MeshReloadingSettings(import_cameras=False, preserve_strokes=True)

        def _on_reload_done(status) -> None:
            global _ANIM_RELOAD_ACTIVE
            _ANIM_RELOAD_ACTIVE = False
            if status == sp_project.ReloadMeshStatus.SUCCESS:
                if _LAST_GLASS_TSETS[0] or _LAST_GLASS_TSETS[1]:
                    _assign_transparent_shaders(_LAST_GLASS_TSETS[0], _LAST_GLASS_TSETS[1])
                active = sum(1 for v in _ANIM_SLIDER_VALUES.values() if v > 1e-4)
                _set_status(f"Pose applied ({active} active slider(s))." if active else "Rest pose applied.")
            else:
                _set_status("Pose reload failed (check Painter log for details).")

        sp_project.reload_mesh(str(posed_p), settings, _on_reload_done)
    except Exception as e:
        _ANIM_RELOAD_ACTIVE = False
        traceback.print_exc()
        _set_status(f"Pose error: {e}")


def _reset_animation_pose() -> None:
    for key, (sld, pct) in list(_ANIM_SLIDER_WIDGETS.items()):
        _ANIM_SLIDER_VALUES[key] = 0.0
        try:
            sld.blockSignals(True)
            sld.setValue(0)
            sld.blockSignals(False)
            pct.setText("  0%")
        except RuntimeError:
            pass
    _apply_animation_pose()


def _prompt_load_anim_glb() -> None:
    if not HAS_SP or QtWidgets is None:
        return
    parent = sp_ui.get_main_window()
    mesh_file, _ = QtWidgets.QFileDialog.getOpenFileName(
        parent,
        "Select Original War Thunder Vehicle (.glb) for Animation Sliders",
        "",
        "glTF Binary (*.glb)",
    )
    if mesh_file:
        _load_animations_for_ui(Path(mesh_file))


def _on_project_opened(_evt) -> None:
    """When opening a saved .spp project, auto-load animation sliders if its source mesh is a .glb."""
    if _PENDING_IMPORT is not None:
        return
    try:
        lp = sp_project.last_imported_mesh_path()
        if lp and Path(lp).is_file() and Path(lp).suffix.lower() == ".glb" and "_posed.glb" not in lp:
            _load_animations_for_ui(Path(lp))
    except Exception:
        pass


def start_plugin():
    if not HAS_SP or QtWidgets is None:
        return

    sp_event.DISPATCHER.connect_strong(sp_event.ProjectEditionEntered, _on_project_edition_entered)
    sp_event.DISPATCHER.connect_strong(sp_event.ProjectOpened, _on_project_opened)
    sp_event.DISPATCHER.connect_strong(sp_event.BakingProcessEnded, _on_baking_ended)

    act_import = QtGui.QAction("Import War Thunder Vehicle (.glb / .obj)...", triggered=_prompt_import_vehicle)
    act_export = QtGui.QAction("Export War Thunder UserSkin (.tga)...", triggered=_prompt_export_userskin)
    sp_ui.add_action(sp_ui.ApplicationMenu.File, act_import)
    sp_ui.add_action(sp_ui.ApplicationMenu.File, act_export)
    _PLUGIN_UI_ELEMENTS.extend([act_import, act_export])

    panel = QtWidgets.QWidget()
    panel.setObjectName("wt_asset_explorer_panel")
    panel.setWindowTitle("WT Asset Explorer")
    lay = QtWidgets.QVBoxLayout(panel)

    btn_imp = QtWidgets.QPushButton("Import WT Vehicle (.glb / .obj)")
    btn_imp.clicked.connect(_prompt_import_vehicle)
    lay.addWidget(btn_imp)

    cb_smooth = QtWidgets.QCheckBox("Restore raw WT smoothness (undo 0.78)")
    cb_smooth.setChecked(_OPT_RESTORE_SMOOTH)
    cb_smooth.toggled.connect(lambda v: globals().__setitem__("_OPT_RESTORE_SMOOTH", bool(v)))
    lay.addWidget(cb_smooth)

    cb_bake = QtWidgets.QCheckBox("Auto-bake Curvature / AO after import")
    cb_bake.setChecked(_OPT_AUTO_BAKE)
    cb_bake.toggled.connect(lambda v: globals().__setitem__("_OPT_AUTO_BAKE", bool(v)))
    lay.addWidget(cb_bake)

    res_row = QtWidgets.QHBoxLayout()
    res_row.addWidget(QtWidgets.QLabel("Default Resolution:"))
    cmb_res = QtWidgets.QComboBox()
    cmb_res.addItems(["1024", "2048", "4096"])
    cmb_res.setCurrentText(str(_OPT_RESOLUTION))
    cmb_res.currentTextChanged.connect(lambda s: globals().__setitem__("_OPT_RESOLUTION", int(s)))
    res_row.addWidget(cmb_res)
    lay.addLayout(res_row)

    btn_vp = QtWidgets.QPushButton("Apply WT Hangar Lighting & LUT")
    btn_vp.clicked.connect(_apply_wt_viewport)
    lay.addWidget(btn_vp)

    btn_bake = QtWidgets.QPushButton("Bake Safe Mesh Maps (Keep WT Normal)")
    btn_bake.clicked.connect(_start_wt_bake)
    lay.addWidget(btn_bake)

    btn_exp = QtWidgets.QPushButton("Export WT UserSkin (.tga)")
    btn_exp.clicked.connect(_prompt_export_userskin)
    lay.addWidget(btn_exp)

    # --- Animation Pose Sliders (.glb) ---
    anim_box = QtWidgets.QGroupBox("Animation Pose (.glb)")
    anim_v = QtWidgets.QVBoxLayout(anim_box)
    anim_info = QtWidgets.QLabel("No GLB animations loaded. Import a .glb vehicle.")
    anim_info.setWordWrap(True)
    anim_v.addWidget(anim_info)

    scroll = QtWidgets.QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setMinimumHeight(130)
    scroll_inner = QtWidgets.QWidget()
    sliders_lay = QtWidgets.QVBoxLayout(scroll_inner)
    sliders_lay.setContentsMargins(2, 2, 2, 2)
    sliders_lay.setSpacing(3)
    scroll.setWidget(scroll_inner)
    anim_v.addWidget(scroll, 1)

    pose_btns = QtWidgets.QHBoxLayout()
    btn_apply_pose = QtWidgets.QPushButton("Apply Pose")
    btn_apply_pose.setEnabled(False)
    btn_apply_pose.clicked.connect(_apply_animation_pose)
    btn_reset_pose = QtWidgets.QPushButton("Reset Pose")
    btn_reset_pose.setEnabled(False)
    btn_reset_pose.clicked.connect(_reset_animation_pose)
    btn_pick_glb = QtWidgets.QPushButton("Load GLB...")
    btn_pick_glb.setToolTip("Load animation clips from a vehicle .glb for the open project")
    btn_pick_glb.clicked.connect(_prompt_load_anim_glb)
    pose_btns.addWidget(btn_apply_pose)
    pose_btns.addWidget(btn_reset_pose)
    pose_btns.addWidget(btn_pick_glb)
    anim_v.addLayout(pose_btns)
    lay.addWidget(anim_box, 1)

    lbl_status = QtWidgets.QLabel("Ready.")
    lbl_status.setWordWrap(True)
    lay.addWidget(lbl_status)

    _UI_WIDGETS["panel"] = panel
    _UI_WIDGETS["cb_smooth"] = cb_smooth
    _UI_WIDGETS["cb_bake"] = cb_bake
    _UI_WIDGETS["cmb_res"] = cmb_res
    _UI_WIDGETS["status_label"] = lbl_status
    _UI_WIDGETS["anim_info_label"] = anim_info
    _UI_WIDGETS["anim_sliders_layout"] = sliders_lay
    _UI_WIDGETS["btn_apply_pose"] = btn_apply_pose
    _UI_WIDGETS["btn_reset_pose"] = btn_reset_pose

    dock = sp_ui.add_dock_widget(panel)
    _PLUGIN_UI_ELEMENTS.append(dock)

    # If a project is already open when reloading plugins, pick up its GLB animations automatically
    if sp_project.is_open():
        _on_project_opened(None)


def close_plugin():
    global _PENDING_IMPORT, _WT_BAKING_ACTIVE, _ANIM_DATA, _ANIM_RELOAD_ACTIVE, _LAST_GLASS_TSETS
    _PENDING_IMPORT = None
    _WT_BAKING_ACTIVE = False
    _ANIM_DATA = None
    _ANIM_RELOAD_ACTIVE = False
    _LAST_GLASS_TSETS = ([], [])
    _ANIM_SLIDER_VALUES.clear()
    _ANIM_SLIDER_WIDGETS.clear()
    if not HAS_SP:
        return
    try:
        sp_event.DISPATCHER.disconnect(sp_event.ProjectEditionEntered, _on_project_edition_entered)
    except Exception:
        pass
    try:
        sp_event.DISPATCHER.disconnect(sp_event.ProjectOpened, _on_project_opened)
    except Exception:
        pass
    try:
        sp_event.DISPATCHER.disconnect(sp_event.BakingProcessEnded, _on_baking_ended)
    except Exception:
        pass
    for el in _PLUGIN_UI_ELEMENTS:
        try:
            sp_ui.delete_ui_element(el)
        except Exception:
            pass
    _PLUGIN_UI_ELEMENTS.clear()
    _UI_WIDGETS.clear()
    for tmp in _TEMP_DIRS:
        try:
            tmp.cleanup()
        except Exception:
            pass
    _TEMP_DIRS.clear()
