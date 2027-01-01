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
from concurrent.futures import ThreadPoolExecutor
import copy
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import tempfile
import threading
import traceback
from urllib.parse import unquote
import zlib

# Module-level thread locks for atomic file materialization / channel splitting
_PATH_LOCKS: dict[str, threading.Lock] = {}
_PATH_LOCKS_GUARD = threading.Lock()


def _global_lock_for(key: str) -> threading.Lock:
    with _PATH_LOCKS_GUARD:
        lk = _PATH_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _PATH_LOCKS[key] = lk
        return lk


def _atomic_write_bytes(dst: Path, data: bytes) -> None:
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f"{dst.name}.{threading.get_ident()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(str(tmp), str(dst))
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


# Module-level Windows Imaging Component (WIC) COM definitions & private ole32 handle
# (Configured ONCE to prevent global ctypes.windll.ole32.CoCreateInstance.argtypes races/ArgumentError)
if os.name == "nt":
    import ctypes as _ctypes
    import ctypes.wintypes as _wt
    import uuid as _uuid

    class _WICGuid(_ctypes.Structure):
        _fields_ = [
            ("Data1", _wt.DWORD),
            ("Data2", _wt.WORD),
            ("Data3", _wt.WORD),
            ("Data4", _ctypes.c_ubyte * 8),
        ]

        @classmethod
        def from_str(cls, s: str) -> "_WICGuid":
            return cls.from_buffer_copy(_uuid.UUID(s).bytes_le)

    class _WICDdsParameters(_ctypes.Structure):
        _fields_ = [
            ("Width", _ctypes.c_uint32),
            ("Height", _ctypes.c_uint32),
            ("Depth", _ctypes.c_uint32),
            ("MipLevels", _ctypes.c_uint32),
            ("ArraySize", _ctypes.c_uint32),
            ("DxgiFormat", _ctypes.c_uint32),
            ("Dimension", _ctypes.c_uint32),
            ("AlphaMode", _ctypes.c_uint32),
        ]

    _OLE32 = _ctypes.WinDLL("ole32")
    _OLE32.CoInitializeEx.argtypes = [_ctypes.c_void_p, _wt.DWORD]
    _OLE32.CoInitializeEx.restype = _wt.LONG
    _OLE32.CoUninitialize.argtypes = []
    _OLE32.CoUninitialize.restype = None
    _OLE32.CoCreateInstance.argtypes = [
        _ctypes.POINTER(_WICGuid),
        _ctypes.c_void_p,
        _wt.DWORD,
        _ctypes.POINTER(_WICGuid),
        _ctypes.POINTER(_ctypes.c_void_p),
    ]
    _OLE32.CoCreateInstance.restype = _wt.LONG

    _WIC_CLSID_FACTORY = _WICGuid.from_str("{CACAF262-9370-4615-A13B-9F5539DA4C0A}")
    _WIC_IID_FACTORY = _WICGuid.from_str("{EC5EC8A9-C395-4314-9C77-54D7A935FF70}")
    _WIC_GUID_DDS = _WICGuid.from_str("{9967CB95-2E85-4AC8-8CA2-83D7CCD425C9}")
    _WIC_IID_DDS_ENC = _WICGuid.from_str("{5CACDB4C-407E-41B3-B936-D0F010CD6732}")
    _WIC_FMT_RGBA32 = _WICGuid.from_str("{F5C7AD2D-6A8D-43DD-A7A8-A29935261AE9}")
else:
    _ctypes = None
    _wt = None
    _WICGuid = None
    _WICDdsParameters = None
    _OLE32 = None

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
_DX2_LUT = bytes(min(127, int(((v / 127.5 - 1.0) ** 2) * 127.0 + 0.5)) for v in range(256))
_NZ_FROM_SUM_LUT = bytes(
    max(128, min(255, int(math.sqrt(max(0.0, 1.0 - s / 127.0)) * 127.5 + 127.5 + 0.5)))
    for s in range(256)
)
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


def _parse_mtl_map_path(line: str) -> str:
    """Extract the texture path from an MTL map_*/bump line, stripping known options while preserving spaces."""
    s = line.strip()
    m = re.match(r"^\S+\s+(.*)$", s)
    if not m:
        return ""
    rest = m.group(1).strip()

    def _pop_token(txt: str) -> tuple[str, str]:
        m2 = re.match(r"^(\S+)(?:\s+(.*))?$", txt)
        if not m2:
            return "", ""
        return m2.group(1), (m2.group(2) or "").lstrip()

    def _is_float(t: str) -> bool:
        try:
            float(t)
            return True
        except ValueError:
            return False

    one_arg = {"-blendu", "-blendv", "-cc", "-clamp", "-bm", "-boost", "-texres", "-imfchan", "-type"}
    two_arg = {"-mm"}
    vec_arg = {"-o", "-s", "-t"}

    while rest.startswith("-"):
        opt, after = _pop_token(rest)
        low = opt.lower()
        if low in one_arg:
            _, rest = _pop_token(after)
        elif low in two_arg:
            _, after = _pop_token(after)
            _, rest = _pop_token(after)
        elif low in vec_arg:
            cur = after
            consumed = 0
            while consumed < 3 and cur:
                t, nxt = _pop_token(cur)
                if consumed == 0 or _is_float(t):
                    cur = nxt
                    consumed += 1
                else:
                    break
            rest = cur
        else:
            break

    if len(rest) >= 2 and rest[0] == rest[-1] and rest[0] in ('"', "'"):
        rest = rest[1:-1]
    return rest.strip()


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
                elif k in ("map_kd", "map_bump", "bump", "map_pr", "map_pm", "map_d"):
                    p = _resolve_tex_path(base_dir, _parse_mtl_map_path(ln))
                    if k == "map_kd":
                        out[cur]["baseColor"] = p
                    elif k in ("map_bump", "bump"):
                        # Prefer linear _gltf.png over OBJ's sRGB-preencoded _normal_s.png when available
                        if p and p.stem.lower().endswith("_normal_s"):
                            base_stem = p.stem[:-9]
                            gltf_alt = p.with_name(base_stem + "_gltf.png")
                            mr_alt = p.with_name(base_stem + "_mr.png")
                            if gltf_alt.is_file():
                                p = gltf_alt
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


def materialize_tex_ref(ref, work_dir: Path, lock_fn=None) -> Path | None:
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
        mime = str(ref.get("mime") or "").lower()
        safe_stem = re.sub(r"[^\w.-]+", "_", Path(str(ref.get("name") or f"emb_{off}")).stem) or f"emb_{off}"
        ext = None
        if "dds" in mime:
            ext = ".dds"
        elif "png" in mime:
            ext = ".png"
        elif "jpeg" in mime or "jpg" in mime:
            ext = ".jpg"

        raw: bytes | None = None
        if ext is None:
            with open(glb_path, "rb") as f:
                f.seek(off)
                raw = f.read(length)
            if len(raw) != length:
                return None
            if raw[:4] == b"DDS ":
                ext = ".dds"
            elif raw[:4] == b"\x89PNG":
                ext = ".png"
            elif raw[:2] == b"\xff\xd8":
                ext = ".jpg"
            else:
                ext = ".bin"

        dst = work_dir / f"{safe_stem}_{off}{ext}"
        get_lock = lock_fn if lock_fn is not None else _global_lock_for
        with get_lock(f"materialize|{dst}"):
            if not dst.exists():
                if raw is None:
                    with open(glb_path, "rb") as f:
                        f.seek(off)
                        raw = f.read(length)
                    if len(raw) != length:
                        return None
                _atomic_write_bytes(dst, raw)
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


def _write_fast_png(out_path: Path, w: int, h: int, color_type: int, data: bytes | bytearray, bpp: int) -> None:
    """Write a standard lossless PNG using zlib stored blocks (level=0) for scratch import textures.
    3x-5x faster than QImage/libpng zlib compression and releases the GIL across worker threads."""
    row_len = w * bpp
    stride = row_len + 1
    raw = bytearray(stride * h)
    mv = memoryview(data)
    rmv = memoryview(raw)
    for y in range(h):
        rmv[y * stride + 1 : (y + 1) * stride] = mv[y * row_len : (y + 1) * row_len]

    ihdr = struct.pack(">IIBBBBB", w, h, 8, color_type, 0, 0, 0)
    idat = zlib.compress(rmv, level=0)

    def _write_chunk(fh, tag: bytes, payload: bytes) -> None:
        crc = zlib.crc32(payload, zlib.crc32(tag)) & 0xFFFFFFFF
        fh.write(struct.pack(">I", len(payload)))
        fh.write(tag)
        if payload:
            fh.write(payload)
        fh.write(struct.pack(">I", crc))

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(f"{out_path.name}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(b"\x89PNG\r\n\x1a\n")
            _write_chunk(fh, b"IHDR", ihdr)
            _write_chunk(fh, b"IDAT", idat)
            _write_chunk(fh, b"IEND", b"")
        os.replace(str(tmp), str(out_path))
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _qimage_save_gray(data: bytes, w: int, h: int, out_path: Path) -> None:
    _write_fast_png(out_path, w, h, 0, data, 1)


def _qimage_save_rgb(data: bytes, w: int, h: int, out_path: Path) -> None:
    _write_fast_png(out_path, w, h, 2, data, 3)


def _reconstruct_normal_z(nx_b: bytes, ny_b: bytes) -> bytearray:
    """Reconstruct exact tangent-space normal Z (sqrt(1 - nx^2 - ny^2)) for all pixels in C-speed pure Python
    using zero-carry big-int byte addition (dx^2 <= 127, dy^2 <= 127 => sum <= 254 < 256, max error <= 1/255)."""
    n_px = len(nx_b)
    dx2 = nx_b.translate(_DX2_LUT)
    dy2 = ny_b.translate(_DX2_LUT)
    nz_out = bytearray(n_px)
    chunk = 262144
    mv_x = memoryview(dx2)
    mv_y = memoryview(dy2)
    for off in range(0, n_px, chunk):
        end = min(n_px, off + chunk)
        ln = end - off
        s = (int.from_bytes(mv_x[off:end], "little") + int.from_bytes(mv_y[off:end], "little")).to_bytes(ln, "little")
        nz_out[off:end] = s.translate(_NZ_FROM_SUM_LUT)
    return nz_out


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

        # Reconstruct DirectX normal Z in C-speed pure Python (constant O(N), zero per-pixel Python loop)
        n_px = w * h
        nz_b = _reconstruct_normal_z(nx_b, ny_b)

        rgb = bytearray(n_px * 3)
        rgb[0::3] = nx_b
        rgb[1::3] = ny_b
        rgb[2::3] = nz_b
        _qimage_save_rgb(rgb, w, h, norm_p)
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
    lock_fn=None,
) -> dict[str, Path | None]:
    """Split a glTF ORM PNG (R=AO, G=Roughness, B=Metalness) into separate grayscale PNGs so
    Substance Painter's single-channel Fill Layers read the exact right channel.
    Uses PySide6 QImage (native in Substance Painter) with Pillow fallback for CLI tests."""
    mr_path = Path(mr_path)
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    stem = mr_path.stem
    tag = "glass" if is_glass else ("raw" if restore_raw_smoothness else "damped")

    rough_p = work_dir / f"{stem}_{tag}_roughness.png"
    metal_p = work_dir / f"{stem}_{tag}_metallic.png"
    ao_cand = work_dir / f"{stem}_{tag}_ao.png"

    get_lock = lock_fn if lock_fn is not None else _global_lock_for
    with get_lock(f"orm_out|{rough_p}"):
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
                ao_p = ao_cand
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
            ao_p = ao_cand
            Image.fromarray(np.ascontiguousarray(ao_ch), "L").save(ao_p, compress_level=1)

        return {"ao": ao_p, "roughness": rough_p, "metallic": metal_p}


def _qimage_save_rgba(data: bytes, w: int, h: int, out_path: Path) -> None:
    _write_fast_png(out_path, w, h, 6, data, 4)


def _encode_bgra_mips_to_wt_dxt5_dds(mips_bgra: list[tuple[int, int, bytes]], dst_dds: Path) -> Path:
    """Encode a list of `(width, height, bgra_bytes)` mip levels into a War Thunder-compatible
    legacy DX9 DXT5 (BC3) `.dds` file using native Windows Imaging Component (zero external tools)."""
    if os.name != "nt" or _OLE32 is None or _ctypes is None or _wt is None:
        raise RuntimeError("Native WIC DXT5 DDS encoding requires Windows.")

    ctypes = _ctypes
    wt = _wt

    def _vtbl(ptr, idx, restype, *argtypes):
        vt = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]
        fn = ctypes.cast(vt, ctypes.POINTER(ctypes.c_void_p))[idx]
        return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(fn)

    def _release(ptr):
        if ptr and ptr.value:
            try:
                _vtbl(ptr, 2, ctypes.c_ulong)(ptr)
            except Exception:
                pass

    def _check(hr: int, step: str) -> None:
        if hr < 0:
            raise OSError(f"WIC {step} failed: 0x{hr & 0xFFFFFFFF:08X}")

    w0, h0, _ = mips_bgra[0]
    n_mips = len(mips_bgra)
    dst_dds = Path(dst_dds)
    dst_dds.parent.mkdir(parents=True, exist_ok=True)
    tmp_dx10 = dst_dds.with_name(dst_dds.name + f".__wic_{threading.get_ident()}.tmp")

    try:
        hr_init = _OLE32.CoInitializeEx(None, 2)
        factory = stream = encoder = dds_enc = None
        try:
            factory = ctypes.c_void_p()
            _check(
                _OLE32.CoCreateInstance(
                    ctypes.byref(_WIC_CLSID_FACTORY),
                    None,
                    1,
                    ctypes.byref(_WIC_IID_FACTORY),
                    ctypes.byref(factory),
                ),
                "CoCreateInstance",
            )

            stream = ctypes.c_void_p()
            _check(
                _vtbl(factory, 14, wt.LONG, ctypes.POINTER(ctypes.c_void_p))(factory, ctypes.byref(stream)),
                "CreateStream",
            )
            _check(
                _vtbl(stream, 15, wt.LONG, wt.LPCWSTR, wt.DWORD)(stream, str(tmp_dx10), 0x40000000),
                "InitializeFromFilename",
            )

            encoder = ctypes.c_void_p()
            _check(
                _vtbl(factory, 8, wt.LONG, ctypes.POINTER(_WICGuid), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
                    factory, ctypes.byref(_WIC_GUID_DDS), None, ctypes.byref(encoder)
                ),
                "CreateEncoder(DDS)",
            )
            _check(
                _vtbl(encoder, 3, wt.LONG, ctypes.c_void_p, ctypes.c_uint32)(encoder, stream, 2),
                "Encoder.Initialize",
            )

            dds_enc = ctypes.c_void_p()
            _check(
                _vtbl(encoder, 0, wt.LONG, ctypes.POINTER(_WICGuid), ctypes.POINTER(ctypes.c_void_p))(
                    encoder, ctypes.byref(_WIC_IID_DDS_ENC), ctypes.byref(dds_enc)
                ),
                "QI(IWICDdsEncoder)",
            )

            params = _WICDdsParameters(
                Width=w0, Height=h0, Depth=1, MipLevels=n_mips, ArraySize=1,
                DxgiFormat=77,  # DXGI_FORMAT_BC3_UNORM (DXT5)
                Dimension=1,    # WICDdsTexture2D
                AlphaMode=2,    # WICDdsAlphaModeStraight
            )
            _check(
                _vtbl(dds_enc, 3, wt.LONG, ctypes.POINTER(_WICDdsParameters))(dds_enc, ctypes.byref(params)),
                "DdsEncoder.SetParameters(BC3)",
            )

            for mw, mh, buf in mips_bgra:
                frame = ctypes.c_void_p()
                a_i, m_i, s_i = ctypes.c_uint32(), ctypes.c_uint32(), ctypes.c_uint32()
                _check(
                    _vtbl(
                        dds_enc, 5, wt.LONG,
                        ctypes.POINTER(ctypes.c_void_p),
                        ctypes.POINTER(ctypes.c_uint32),
                        ctypes.POINTER(ctypes.c_uint32),
                        ctypes.POINTER(ctypes.c_uint32),
                    )(dds_enc, ctypes.byref(frame), ctypes.byref(a_i), ctypes.byref(m_i), ctypes.byref(s_i)),
                    "DdsEncoder.CreateNewFrame",
                )
                try:
                    _check(_vtbl(frame, 3, wt.LONG, ctypes.c_void_p)(frame, None), "Frame.Initialize")
                    _check(_vtbl(frame, 4, wt.LONG, ctypes.c_uint32, ctypes.c_uint32)(frame, mw, mh), "Frame.SetSize")
                    pf = _WICGuid.from_str("{6FDDC324-4E03-4BFE-B185-3D77768DC90F}")
                    _check(_vtbl(frame, 6, wt.LONG, ctypes.POINTER(_WICGuid))(frame, ctypes.byref(pf)), "Frame.SetPixelFormat")
                    _check(
                        _vtbl(
                            frame, 10, wt.LONG, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_char_p
                        )(frame, mh, mw * 4, len(buf), buf),
                        "Frame.WritePixels",
                    )
                    _check(_vtbl(frame, 12, wt.LONG)(frame), "Frame.Commit")
                finally:
                    _release(frame)

            _check(_vtbl(encoder, 11, wt.LONG)(encoder), "Encoder.Commit")
        finally:
            _release(dds_enc)
            _release(encoder)
            _release(stream)
            _release(factory)
            if hr_init in (0, 1):
                try:
                    _OLE32.CoUninitialize()
                except Exception:
                    pass

        # Convert WIC's 148-byte DX10 header into a standard 128-byte legacy DX9 DXT5 header
        # (exact same BC3 block payload, 100% compatible with War Thunder's Dagor Engine UserSkins!)
        raw = tmp_dx10.read_bytes()
        if len(raw) < 148 or raw[:4] != b"DDS ":
            raise RuntimeError(f"Invalid WIC DDS output: {tmp_dx10}")
        payload = raw[148:] if raw[84:88] == b"DX10" else raw[128:]
        lin_sz = max(1, (w0 + 3) // 4) * max(1, (h0 + 3) // 4) * 16
        dw_flags = 0x00081007 | (0x00020000 if n_mips > 1 else 0)
        dw_caps = 0x00001000 | (0x00400008 if n_mips > 1 else 0)
        hdr = struct.pack(
            "<4s7I11I2I4s5I5I",
            b"DDS ", 124, dw_flags, h0, w0, lin_sz, 0, n_mips,
            *([0] * 11),
            32, 0x4, b"DXT5", 0, 0, 0, 0, 0,
            dw_caps, 0, 0, 0, 0,
        )
        _atomic_write_bytes(dst_dds, hdr + payload)
    finally:
        try:
            tmp_dx10.unlink()
        except OSError:
            pass
    return dst_dds


def convert_image_to_wt_dds(src_path: str | Path, dst_dds: str | Path, generate_mipmaps: bool = True) -> Path:
    """Convert an exported `.tga` / `.png` texture into a War Thunder-compatible DXT5/BC3 `.dds` with mipmaps."""
    src_path = Path(src_path)
    dst_dds = Path(dst_dds)
    mips_bgra: list[tuple[int, int, bytes]] = []

    if QtGui is not None and QtCore is not None:
        img = QtGui.QImage(str(src_path))
        if img.isNull():
            raise RuntimeError(f"QImage failed to load: {src_path}")
        argb_fmt = (
            QtGui.QImage.Format.Format_ARGB32
            if hasattr(QtGui.QImage, "Format")
            else QtGui.QImage.Format_ARGB32
        )
        ignore_ar = (
            QtCore.Qt.AspectRatioMode.IgnoreAspectRatio
            if hasattr(QtCore.Qt, "AspectRatioMode")
            else QtCore.Qt.IgnoreAspectRatio
        )
        smooth_tf = (
            QtCore.Qt.TransformationMode.SmoothTransformation
            if hasattr(QtCore.Qt, "TransformationMode")
            else QtCore.Qt.SmoothTransformation
        )
        cur = img.convertToFormat(argb_fmt)
        w, h = cur.width(), cur.height()
        n_mips = int(math.floor(math.log2(max(w, h)))) + 1 if generate_mipmaps else 1
        for lvl in range(n_mips):
            if lvl > 0:
                cur = cur.scaled(w, h, ignore_ar, smooth_tf).convertToFormat(argb_fmt)
            stride = cur.bytesPerLine()
            raw = memoryview(cur.constBits())
            row_b = w * 4
            if stride == row_b:
                bgra = bytes(raw[: h * row_b])
            else:
                buf = bytearray(h * row_b)
                for y in range(h):
                    buf[y * row_b : (y + 1) * row_b] = raw[y * stride : y * stride + row_b]
                bgra = bytes(buf)
            mips_bgra.append((w, h, bgra))
            w = max(1, w // 2)
            h = max(1, h // 2)
    else:
        from PIL import Image

        with Image.open(src_path) as im:
            cur = im.convert("RGBA")
            w, h = cur.size
            n_mips = int(math.floor(math.log2(max(w, h)))) + 1 if generate_mipmaps else 1
            for lvl in range(n_mips):
                if lvl > 0:
                    cur = cur.resize((w, h), Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS)
                r, g, b, a = cur.split()
                mips_bgra.append((w, h, Image.merge("RGBA", (b, g, r, a)).tobytes()))
                w = max(1, w // 2)
                h = max(1, h // 2)

    return _encode_bgra_mips_to_wt_dxt5_dds(mips_bgra, dst_dds)


def _decode_uncompressed_dds(dds_path: Path) -> tuple[int, int, bytes] | None:
    """Fast pure-Python decoder for uncompressed legacy DX9 DDS files (DDPF_RGB / DDPF_LUMINANCE),
    which Windows WIC's DDS codec rejects with WINCODEC_ERR_BADHEADER (0x88982F61)."""
    with open(dds_path, "rb") as fh:
        hdr = fh.read(128)
        if len(hdr) < 128 or hdr[:4] != b"DDS ":
            return None
        h, w = struct.unpack_from("<II", hdr, 12)
        _pf_size, pf_flags, _fourcc, rgb_bits, r_m, g_m, b_m, a_m = struct.unpack_from("<II4sIIIII", hdr, 76)
        if (pf_flags & 0x4) != 0 or w <= 0 or h <= 0:
            return None  # Compressed FourCC (DXT1/3/5/DX10) -> let WIC decode it
        n_px = w * h
        if (pf_flags & 0x40) and rgb_bits == 32:
            raw = fh.read(n_px * 4)
            if len(raw) < n_px * 4:
                return None
            # Common 32-bit byte-aligned layouts (BGRA8 / RGBA8 / BGRX8 / RGBX8)
            def _byte_idx(mask: int) -> int:
                if mask == 0x000000FF:
                    return 0
                if mask == 0x0000FF00:
                    return 1
                if mask == 0x00FF0000:
                    return 2
                if mask == 0xFF000000:
                    return 3
                return -1

            ri, gi, bi = _byte_idx(r_m), _byte_idx(g_m), _byte_idx(b_m)
            ai = _byte_idx(a_m) if (pf_flags & 0x1) else -1
            if ri >= 0 and gi >= 0 and bi >= 0:
                if (ri, gi, bi, ai) == (0, 1, 2, 3):
                    return w, h, raw
                out = bytearray(n_px * 4)
                out[0::4] = raw[ri::4]
                out[1::4] = raw[gi::4]
                out[2::4] = raw[bi::4]
                out[3::4] = raw[ai::4] if ai >= 0 else (b"\xff" * n_px)
                return w, h, bytes(out)
        elif (pf_flags & 0x40) and rgb_bits == 24:
            raw = fh.read(n_px * 3)
            if len(raw) < n_px * 3:
                return None
            out = bytearray(n_px * 4)
            if r_m == 0x00FF0000 and g_m == 0x0000FF00 and b_m == 0x000000FF:
                out[0::4] = raw[2::3]
                out[1::4] = raw[1::3]
                out[2::4] = raw[0::3]
            else:
                out[0::4] = raw[0::3]
                out[1::4] = raw[1::3]
                out[2::4] = raw[2::3]
            out[3::4] = b"\xff" * n_px
            return w, h, bytes(out)
        elif (pf_flags & 0x20000) and rgb_bits == 8:
            raw = fh.read(n_px)
            if len(raw) < n_px:
                return None
            out = bytearray(n_px * 4)
            out[0::4] = raw
            out[1::4] = raw
            out[2::4] = raw
            out[3::4] = b"\xff" * n_px
            return w, h, bytes(out)
    return None


def _decode_dds_via_wic(dds_path: Path) -> tuple[int, int, bytes]:
    """Decode any Windows-supported DDS (DXT1/DXT3/DXT5/BC4/BC5/BC7/DX10/RGBA) into RGBA8888 bytes
    using pure-Python uncompressed fallback + Windows Imaging Component with zero third-party Python deps."""
    dds_path = Path(dds_path)
    uncomp = _decode_uncompressed_dds(dds_path)
    if uncomp is not None:
        return uncomp

    if os.name != "nt" or _OLE32 is None or _ctypes is None or _wt is None:
        raise RuntimeError("Native WIC DDS decoding requires Windows.")

    ctypes = _ctypes
    wt = _wt

    hr_init = _OLE32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED; RPC_E_CHANGED_MODE is fine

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
            _OLE32.CoCreateInstance(
                ctypes.byref(_WIC_CLSID_FACTORY),
                None,
                1,
                ctypes.byref(_WIC_IID_FACTORY),
                ctypes.byref(factory),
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
                conv, 8, wt.LONG, ctypes.c_void_p, ctypes.POINTER(_WICGuid), wt.DWORD, ctypes.c_void_p, ctypes.c_double, wt.DWORD
            )(frame, ctypes.byref(_WIC_FMT_RGBA32), 0, None, 0.0, 0),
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
                _OLE32.CoUninitialize()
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


_WT_META_MTL_PREFIX = "# wt_asset_explorer_meta "
_LAST_EXPORT_DIR = ""
_LAST_EXPORT_FMT = "tga"  # "tga" or "dds"


def parse_wt_skin_metadata(mesh_path: str | Path) -> dict | None:
    """Read embedded WT Asset Explorer skin metadata from a .glb, .gltf, or .obj/.mtl export."""
    p = Path(mesh_path)
    if not p.is_file():
        return None
    suf = p.suffix.lower()
    try:
        if suf == ".glb":
            with open(p, "rb") as f:
                head = f.read(20)
                if len(head) < 20 or head[:4] != b"glTF":
                    return None
                jl = struct.unpack_from("<I", head, 12)[0]
                js = json.loads(f.read(jl).decode("utf-8"))
            meta = ((js.get("asset") or {}).get("extras") or {}).get("wt_asset_explorer")
            return meta if isinstance(meta, dict) else None
        if suf == ".gltf":
            js = json.loads(p.read_text(encoding="utf-8"))
            meta = ((js.get("asset") or {}).get("extras") or {}).get("wt_asset_explorer")
            return meta if isinstance(meta, dict) else None
        if suf in (".obj", ".mtl"):
            mtl_paths = [p] if suf == ".mtl" else []
            if suf == ".obj":
                with open(p, "r", encoding="utf-8", errors="replace") as f:
                    for ln in f:
                        s = ln.strip()
                        if s.lower().startswith("mtllib "):
                            mtl_paths.append(p.parent / s.split(None, 1)[1].strip())
                if not mtl_paths and p.with_suffix(".mtl").is_file():
                    mtl_paths.append(p.with_suffix(".mtl"))
            for mf in mtl_paths:
                if not mf.is_file():
                    continue
                with open(mf, "r", encoding="utf-8", errors="replace") as f:
                    for _ in range(16):
                        ln = f.readline()
                        if not ln:
                            break
                        if ln.startswith(_WT_META_MTL_PREFIX):
                            data = json.loads(ln[len(_WT_META_MTL_PREFIX):].strip())
                            if isinstance(data, dict):
                                return data
    except Exception:
        return None
    return None


def _is_dynamic_or_glass_tset(tset_name: str) -> bool:
    low = (tset_name or "").lower()
    return (
        low.startswith("dynamic_")
        or "dynamic_glass" in low
        or low in ("glass", "canopy_glass", "default", "default_mat", "internal_xray_mat", "internal_x-ray", "collision_dm")
    )


def resolve_tset_skin_info(
    tset_name: str | tuple[str, str],
    meta: dict | None = None,
    original_name: str = "",
) -> dict:
    """Resolve `{c, n, out_c, out_n, from_meta}` for one Substance TextureSet."""
    if isinstance(tset_name, tuple):
        name_str = str(tset_name[0] or "")
        orig_str = str(tset_name[1] or "") if len(tset_name) > 1 else ""
        if not orig_str and original_name:
            orig_str = str(original_name)
    else:
        name_str = str(tset_name or "")
        orig_str = str(original_name or "")

    candidates = [name_str]
    if orig_str and orig_str not in candidates:
        candidates.append(orig_str)

    mats = (meta or {}).get("materials") if isinstance(meta, dict) else None
    rec = None
    if isinstance(mats, dict):
        for nm in candidates:
            if nm in mats:
                rec = mats[nm]
                break
        if rec is None:
            lower_map = {str(k).lower(): v for k, v in mats.items()}
            for nm in candidates:
                low = nm.lower()
                hit = lower_map.get(low)
                if hit is not None:
                    rec = hit
                    break
                for alt in (f"{low}_c", low[:-2] if low.endswith("_c") else ""):
                    if alt and alt in lower_map:
                        rec = lower_map[alt]
                        break
                if rec is not None:
                    break
                for suf in ("_aircraft_normal_detail", "_normal_detail"):
                    if low.endswith(suf):
                        stem = low[: -len(suf)]
                        for alt in (stem, f"{stem}_c"):
                            if alt in lower_map:
                                rec = lower_map[alt]
                                break
                    if rec is not None:
                        break
                if rec is not None:
                    break

    if isinstance(rec, dict) and (rec.get("c") or rec.get("n")):
        c_game = rec.get("c") or ""
        n_game = rec.get("n") or ""
        out_c = rec.get("out_c") or (f"{name_str}_c" if not name_str.lower().endswith("_c") else name_str)
        out_n = rec.get("out_n") or (f"{name_str[:-2]}_n" if name_str.lower().endswith("_c") else f"{name_str}_n")
        return {"c": c_game, "n": n_game, "out_c": out_c, "out_n": out_n, "from_meta": True}

    # Fallback for older exports without embedded metadata (avoid _c_c.tga doubling)
    base = name_str[:-2] if name_str.lower().endswith(("_c", "_a")) and len(name_str) > 2 else name_str
    return {
        "c": f"{base}_c",
        "n": f"{base}_n",
        "out_c": f"{base}_c",
        "out_n": f"{base}_n",
        "from_meta": False,
    }


def _infer_vehicle_id(meta: dict | None = None, mesh_path: Path | None = None) -> str:
    if isinstance(meta, dict) and meta.get("vehicle_id"):
        return str(meta["vehicle_id"]).strip()
    if mesh_path is not None:
        stem = mesh_path.stem.lower()
        stem = re.sub(r"(_cockpit(_dynmodel)?|_dynmodel|_\d+)$", "", stem)
        if stem:
            return stem
    return "custom_skin"


def build_wt_userskin_blk_text(selections: list[dict], ext: str = ".tga") -> str:
    """Build a valid War Thunder UserSkin `.blk` from exported TextureSet selections (deduplicating shared _n)."""
    lines = ['name:t="user"', ""]
    seen_from: set[str] = set()
    for sel in selections:
        if sel.get("export_c") and sel.get("from_c") and sel.get("out_c"):
            frm = str(sel["from_c"]).strip()
            if frm.lower() not in seen_from:
                seen_from.add(frm.lower())
                lines.extend([
                    "replace_tex {",
                    f'  from:t="{frm}*"',
                    f'  to:t="{sel["out_c"]}{ext}"',
                    "}",
                    "",
                ])
        if sel.get("export_n") and sel.get("from_n") and sel.get("out_n"):
            frm = str(sel["from_n"]).strip()
            if frm.lower() not in seen_from:
                seen_from.add(frm.lower())
                lines.extend([
                    "replace_tex {",
                    f'  from:t="{frm}*"',
                    f'  to:t="{sel["out_n"]}{ext}"',
                    "}",
                    "",
                ])
    return "\n".join(lines)


def write_wt_userskin_blk_if_missing(
    export_dir: str | Path,
    selections: list[dict],
    vehicle_id: str,
    ext: str = ".tga",
) -> tuple[Path | None, bool]:
    """Write `<vehicle_id>.blk` inside `export_dir` ONLY if no `.blk` file is already present.

    Returns `(blk_path, created_bool)`.
    """
    out = Path(export_dir)
    out.mkdir(parents=True, exist_ok=True)
    existing = sorted(out.glob("*.blk"))
    if existing:
        return existing[0], False
    vid = re.sub(r"[^\w.-]+", "_", (vehicle_id or "custom_skin").strip()) or "custom_skin"
    blk_path = out / f"{vid}.blk"
    blk_path.write_text(build_wt_userskin_blk_text(selections, ext=ext), encoding="utf-8", newline="\n")
    return blk_path, True


def build_wt_export_config(
    export_dir: str | Path,
    texture_set_names: list[str] | list[dict],
    fill_alpha_white: bool = True,
) -> dict:
    """Build the Substance 3D Painter JSON export config for War Thunder UserSkins (.tga):
      - <out_c>.tga : RGB = BaseColor, A = white (or Opacity)
      - <out_n>.tga : R = Glossiness (1-Roughness), G = Normal DirectX Y, B = Metallic, A = Normal DirectX X

    `texture_set_names` accepts either plain TextureSet names (`list[str]`) or selection dicts:
      `{"tset": str, "export_c": bool, "export_n": bool, "out_c": str, "out_n": str}`.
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

    # Legacy list[str] path (keeps backward compatibility)
    if texture_set_names and isinstance(texture_set_names[0], str):
        norm_sels = []
        for nm in texture_set_names:
            info = resolve_tset_skin_info(str(nm), None)
            norm_sels.append({
                "tset": str(nm),
                "export_c": True,
                "export_n": True,
                "out_c": info["out_c"],
                "out_n": info["out_n"],
            })
    else:
        norm_sels = list(texture_set_names)

    presets: list[dict] = []
    export_list: list[dict] = []
    for idx, sel in enumerate(norm_sels):
        maps = []
        if sel.get("export_c"):
            out_c = str(sel.get("out_c") or "$textureSet_c")
            maps.append({"fileName": out_c, "channels": c_channels})
        if sel.get("export_n"):
            out_n = str(sel.get("out_n") or "$textureSet_n")
            maps.append({"fileName": out_n, "channels": n_channels})
        if not maps:
            continue
        pname = f"WarThunder_UserSkin_{idx}"
        presets.append({"name": pname, "maps": maps})
        export_list.append({"rootPath": str(sel["tset"]), "exportPreset": pname})

    default_preset = presets[0]["name"] if presets else "WarThunder_UserSkin"
    if not presets:
        presets.append({
            "name": default_preset,
            "maps": [
                {"fileName": "$textureSet_c", "channels": c_channels},
                {"fileName": "$textureSet_n", "channels": n_channels},
            ],
        })

    return {
        "exportPath": str(Path(export_dir).resolve()).replace("\\", "/"),
        "exportShaderParams": False,
        "defaultExportPreset": default_preset,
        "exportPresets": presets,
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
        "exportList": export_list,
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


def _decompose_gltf_matrix(m: list[float]) -> tuple[list[float], list[float], list[float]]:
    """Decompose a glTF 4x4 column-major matrix into (translation, rotation_xyzw, scale) in pure Python."""
    t = [float(m[12]), float(m[13]), float(m[14])]
    c0 = (float(m[0]), float(m[1]), float(m[2]))
    c1 = (float(m[4]), float(m[5]), float(m[6]))
    c2 = (float(m[8]), float(m[9]), float(m[10]))

    sx = math.sqrt(c0[0] * c0[0] + c0[1] * c0[1] + c0[2] * c0[2])
    sy = math.sqrt(c1[0] * c1[0] + c1[1] * c1[1] + c1[2] * c1[2])
    sz = math.sqrt(c2[0] * c2[0] + c2[1] * c2[1] + c2[2] * c2[2])

    # Determinant of upper 3x3: c0 . (c1 x c2)
    det = (
        c0[0] * (c1[1] * c2[2] - c1[2] * c2[1])
        - c0[1] * (c1[0] * c2[2] - c1[2] * c2[0])
        + c0[2] * (c1[0] * c2[1] - c1[1] * c2[0])
    )
    if det < 0.0:
        sx = -sx

    r00, r10, r20 = (c0[0] / sx, c0[1] / sx, c0[2] / sx) if abs(sx) > 1e-12 else (1.0, 0.0, 0.0)
    r01, r11, r21 = (c1[0] / sy, c1[1] / sy, c1[2] / sy) if abs(sy) > 1e-12 else (0.0, 1.0, 0.0)
    r02, r12, r22 = (c2[0] / sz, c2[1] / sz, c2[2] / sz) if abs(sz) > 1e-12 else (0.0, 0.0, 1.0)

    # Convert 3x3 rotation matrix to unit quaternion [x, y, z, w]
    trace = r00 + r11 + r22
    if trace > 0.0:
        s = math.sqrt(trace + 1.0) * 2.0
        qw = 0.25 * s
        qx = (r21 - r12) / s
        qy = (r02 - r20) / s
        qz = (r10 - r01) / s
    elif r00 > r11 and r00 > r22:
        s = math.sqrt(max(1e-12, 1.0 + r00 - r11 - r22)) * 2.0
        qw = (r21 - r12) / s
        qx = 0.25 * s
        qy = (r01 + r10) / s
        qz = (r02 + r20) / s
    elif r11 > r22:
        s = math.sqrt(max(1e-12, 1.0 + r11 - r00 - r22)) * 2.0
        qw = (r02 - r20) / s
        qx = (r01 + r10) / s
        qy = 0.25 * s
        qz = (r12 + r21) / s
    else:
        s = math.sqrt(max(1e-12, 1.0 + r22 - r00 - r11)) * 2.0
        qw = (r10 - r01) / s
        qx = (r02 + r20) / s
        qy = (r12 + r21) / s
        qz = 0.25 * s

    qn = math.sqrt(qx * qx + qy * qy + qz * qz + qw * qw)
    q = [qx / qn, qy / qn, qz / qn, qw / qn] if qn > 1e-12 else [0.0, 0.0, 0.0, 1.0]
    return t, q, [sx, sy, sz]


def _eval_anim_channel(
    times: list[float],
    values: list,
    frac: float,
    path: str,
    interp: str,
    t_min: float | None = None,
    t_max: float | None = None,
) -> list[float]:
    if not times or not values:
        return []
    n = min(len(times), len(values))
    if n == 1:
        return list(values[0])
    frac = max(0.0, min(1.0, float(frac)))
    lo = times[0] if t_min is None else float(t_min)
    hi = times[n - 1] if t_max is None else float(t_max)
    t = lo + frac * (hi - lo)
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
        t_min = min(ch[2][0] for ch in chs if ch[2])
        t_max = max(ch[2][-1] for ch in chs if ch[2])
        clips.append({
            "key": key,
            "label": label,
            "priority": prio,
            "t_min": float(t_min),
            "t_max": float(t_max),
            "channels": chs,
        })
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
        clip_t0 = clip.get("t_min")
        clip_t1 = clip.get("t_max")
        for ni, path, times, vals, interp in clip["channels"]:
            if not (0 <= ni < len(nodes)):
                continue
            prev = applied.get((ni, path))
            if prev is not None and prev[0] >= val:
                continue
            ev = _eval_anim_channel(times, vals, val, path, interp, t_min=clip_t0, t_max=clip_t1)
            if ev:
                applied[(ni, path)] = (val, ev)

    for (ni, path), (_v, ev) in applied.items():
        nd = nodes[ni]
        raw_mat = nd.get("matrix")
        if isinstance(raw_mat, list) and len(raw_mat) == 16:
            t_vec, r_quat, s_vec = _decompose_gltf_matrix(raw_mat)
            nd.pop("matrix", None)
            nd.setdefault("translation", t_vec)
            nd.setdefault("rotation", r_quat)
            nd.setdefault("scale", s_vec)
        else:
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
_POSE_TEMP_DIR: tempfile.TemporaryDirectory | None = None
_PENDING_IMPORT: dict | None = None
_PENDING_CREATE_AFTER_CLOSE: tuple[int, object] | None = None
_IMPORT_GEN: int = 0
_IMPORT_CANCEL_EVT: threading.Event | None = None
_ACTIVE_IMPORT_WORKER: threading.Thread | None = None
_ACTIVE_IMPORT_TIMER = None
_CLOSE_POLL_TIMER = None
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


def _stop_qt_timer(timer) -> None:
    if timer is not None:
        try:
            timer.stop()
        except Exception:
            pass


def _cancel_active_import(wait_worker: bool = False, clear_pending_create: bool = True) -> int:
    """Increment import generation, signal background workers to stop, and stop active timers."""
    global _IMPORT_GEN, _IMPORT_CANCEL_EVT, _ACTIVE_IMPORT_TIMER, _CLOSE_POLL_TIMER
    global _ACTIVE_IMPORT_WORKER, _PENDING_CREATE_AFTER_CLOSE
    _IMPORT_GEN += 1
    if _IMPORT_CANCEL_EVT is not None:
        _IMPORT_CANCEL_EVT.set()
    _stop_qt_timer(_ACTIVE_IMPORT_TIMER)
    _ACTIVE_IMPORT_TIMER = None
    _stop_qt_timer(_CLOSE_POLL_TIMER)
    _CLOSE_POLL_TIMER = None
    if clear_pending_create:
        _PENDING_CREATE_AFTER_CLOSE = None
    if wait_worker and _ACTIVE_IMPORT_WORKER is not None:
        try:
            if _ACTIVE_IMPORT_WORKER.is_alive():
                _ACTIVE_IMPORT_WORKER.join(timeout=5.0)
        except Exception:
            pass
        _ACTIVE_IMPORT_WORKER = None
    return _IMPORT_GEN


def _cleanup_temp_dirs() -> None:
    global _POSE_TEMP_DIR
    for tmp in list(_TEMP_DIRS):
        try:
            tmp.cleanup()
        except Exception:
            pass
    _TEMP_DIRS.clear()
    if _POSE_TEMP_DIR is not None:
        try:
            _POSE_TEMP_DIR.cleanup()
        except Exception:
            pass
        _POSE_TEMP_DIR = None


def _get_pose_temp_dir() -> Path:
    global _POSE_TEMP_DIR
    if _POSE_TEMP_DIR is None or not Path(_POSE_TEMP_DIR.name).is_dir():
        _POSE_TEMP_DIR = tempfile.TemporaryDirectory(prefix="wt_sp_pose_")
    return Path(_POSE_TEMP_DIR.name)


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
            params = inst.get("parameters") if isinstance(inst.get("parameters"), dict) else {}
            has_asm_opacity = shader_name == "asm-metal-rough" or "Geometry/Opacity" in params
            # Check if an OpenPBR / modern shader exposes alphaBlendEnabled or alpha_test_enabled in any param group
            opac_group_key = None
            if not has_asm_opacity and isinstance(params, dict):
                for gk, gv in params.items():
                    if isinstance(gv, dict) and any(
                        pk in gv for pk in ("alphaBlendEnabled", "alpha_test_enabled", "alphaBlend", "alphaTest")
                    ):
                        opac_group_key = gk
                        break

            if has_asm_opacity:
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
            elif opac_group_key is not None:
                opac = params[opac_group_key]
                if "alphaBlendEnabled" in opac:
                    opac["alphaBlendEnabled"] = not is_mask
                if "alpha_test_enabled" in opac:
                    opac["alpha_test_enabled"] = is_mask
                if "alphaBlend" in opac:
                    opac["alphaBlend"] = not is_mask
                if "alphaTest" in opac:
                    opac["alphaTest"] = is_mask
                if isinstance(params.get("Geometry"), dict):
                    params["Geometry"]["doubleSided"] = True
            else:
                # Clean legacy PBR Metal/Rough alpha shader (do NOT leak stale open-pbr keys/parameters)
                target_shader = "pbr-metal-rough-with-alpha-test" if is_mask else "pbr-metal-rough-with-alpha-blending"
                inst = {
                    "shaderInstance": label,
                    "shader": target_shader,
                    "url": _find_shader_url(target_shader),
                    "parameters": {},
                }
            return inst

        # Locate the TextureSet -> shader-instance mapping (MUST skip "shaders" and "format"!)
        tset_map_key = None
        for top_k, top_v in cur.items():
            if top_k in ("shaders", "format"):
                continue
            if isinstance(top_v, dict) and any(k in all_tsets for k in top_v.keys()):
                tset_map_key = top_k
                break

        def _get_mapped_label(mapping: dict, m: str) -> str:
            existing = mapping.get(m)
            if isinstance(existing, dict):
                return str(existing.get("shaderInstance") or existing.get("shader") or "")
            return str(existing or "")

        # Painter 12+ (open-pbr) creates a dedicated shader instance per TextureSet.
        # Updating those dedicated instances in-place via alg.shaders.setParameters (undoable: false)
        # avoids calling shaderInstancesFromObject(), which triggers 30+ shader/MDL recompiles and
        # destabilizes Painter 12's DataController during subsequent project.reload_mesh() pose reloads.
        if tset_map_key is not None:
            mapping = cur[tset_map_key]
            # Fast no-op check: if all glass/cutout TextureSets already point to our shaders, skip!
            already_ok = (
                all(_get_mapped_label(mapping, m) == blend_label for m in blend_tsets)
                and all(_get_mapped_label(mapping, m) == mask_label for m in mask_tsets)
                and (not blend_tsets or blend_label in shaders_dict)
                and (not mask_tsets or mask_label in shaders_dict)
            )
            if already_ok:
                return
            lbl_to_tsets: dict[str, set[str]] = {}
            for ts_nm in mapping.keys():
                lbl = _get_mapped_label(mapping, ts_nm)
                if lbl:
                    lbl_to_tsets.setdefault(lbl, set()).add(ts_nm)

            def _is_dedicated_group(ts_list: list[str], allowed_set: set[str]) -> bool:
                if not ts_list:
                    return True
                for m in ts_list:
                    lbl = _get_mapped_label(mapping, m)
                    if not lbl or not lbl_to_tsets.get(lbl, set()).issubset(allowed_set):
                        return False
                return True

            if _is_dedicated_group(blend_tsets, blend_set) and _is_dedicated_group(mask_tsets, mask_set):
                inst_list = sp_js.evaluate("alg.shaders.instances()")
                if isinstance(inst_list, list) and inst_list:
                    by_label = {str(it.get("label") or ""): it for it in inst_list if isinstance(it, dict)}
                    updated_ids: set[int] = set()
                    logged_sample = False

                    def _patch_dedicated(ts_list: list[str], is_mask: bool) -> int:
                        nonlocal logged_sample
                        count = 0
                        for m in ts_list:
                            lbl = _get_mapped_label(mapping, m)
                            meta_it = by_label.get(lbl)
                            if not meta_it or "id" not in meta_it:
                                continue
                            sid = int(meta_it["id"])
                            if sid in updated_ids:
                                count += 1
                                continue
                            raw_params = sp_js.evaluate(f"alg.shaders.parameters({sid})")
                            if not logged_sample:
                                logged_sample = True
                                pkeys = sorted(raw_params.keys()) if isinstance(raw_params, dict) else []
                                opac_keys = [
                                    k for k in pkeys
                                    if any(w in k.lower() for w in ("alpha", "opac", "double", "side", "trans", "cutout"))
                                ]
                                print(
                                    f"[WT SP] Dedicated shader sample '{lbl}' (shader={meta_it.get('shader')!r}): "
                                    f"opacity/geom params={opac_keys}"
                                )
                            patch: dict = {}
                            has_alpha_param = False
                            if isinstance(raw_params, dict):
                                if "alphaBlendEnabled" in raw_params:
                                    patch["alphaBlendEnabled"] = not is_mask
                                    has_alpha_param = True
                                if "alpha_test_enabled" in raw_params:
                                    patch["alpha_test_enabled"] = is_mask
                                    has_alpha_param = True
                                if "alphaBlend" in raw_params:
                                    patch["alphaBlend"] = not is_mask
                                    has_alpha_param = True
                                if "alphaTest" in raw_params:
                                    patch["alphaTest"] = is_mask
                                    has_alpha_param = True
                                if "doubleSided" in raw_params:
                                    patch["doubleSided"] = True
                                elif "double_sided" in raw_params:
                                    patch["double_sided"] = True
                            if has_alpha_param:
                                sp_js.evaluate(
                                    f"alg.shaders.setParameters({sid}, {json.dumps(patch)}, {{undoable: false}})"
                                )
                            else:
                                target_shader = (
                                    "pbr-metal-rough-with-alpha-test"
                                    if is_mask
                                    else "pbr-metal-rough-with-alpha-blending"
                                )
                                if str(meta_it.get("shader") or "") != target_shader:
                                    turl = _find_shader_url(target_shader)
                                    sp_js.evaluate(
                                        f"alg.shaders.updateShaderInstance({sid}, {json.dumps(turl)})"
                                    )
                            updated_ids.add(sid)
                            count += 1
                        return count

                    n_blend = _patch_dedicated(blend_tsets, is_mask=False)
                    n_mask = _patch_dedicated(mask_tsets, is_mask=True)
                    if n_blend == len(blend_tsets) and n_mask == len(mask_tsets):
                        print(
                            f"[WT SP] Updated {n_blend} glass + {n_mask} cutout dedicated shader(s) in-place "
                            "(skipped shaderInstancesFromObject)."
                        )
                        return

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
            # Fast no-op check: if all glass/cutout TextureSets already point to our shaders, skip re-importing!
            already_ok = (
                all(_get_mapped_label(mapping, m) == blend_label for m in blend_tsets)
                and all(_get_mapped_label(mapping, m) == mask_label for m in mask_tsets)
                and (not blend_tsets or blend_label in shaders_dict)
                and (not mask_tsets or mask_label in shaders_dict)
            )
            if already_ok:
                return
            if blend_tsets:
                shaders_dict[blend_label] = _make_transparent_shader_inst(blend_label, is_mask=False)
                _assign_in_mapping(mapping, blend_tsets, blend_label)
            if mask_tsets:
                shaders_dict[mask_label] = _make_transparent_shader_inst(mask_label, is_mask=True)
                _assign_in_mapping(mapping, mask_tsets, mask_label)
            # Prune per-TextureSet shaders in Painter 12+ (open-pbr) that were orphaned by reassignment
            referenced = {_get_mapped_label(mapping, ts) for ts in mapping.keys()}
            for dead_k in list(moved):
                if dead_k in shaders_dict and dead_k not in referenced:
                    shaders_dict.pop(dead_k, None)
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


def _prepare_tset_textures_worker(
    tset_name: str,
    info: dict,
    work_dir: Path,
    restore_raw_smoothness: bool,
    path_locks: dict[str, threading.Lock],
    locks_guard: threading.Lock,
    cancel_evt: threading.Event | None = None,
) -> dict:
    """Heavy CPU/disk texture decode & channel split for one TextureSet (runs on background thread pool)."""
    if cancel_evt is not None and cancel_evt.is_set():
        return {}

    def _lock_for(key: str) -> threading.Lock:
        with locks_guard:
            lk = path_locks.get(key)
            if lk is None:
                lk = threading.Lock()
                path_locks[key] = lk
            return lk

    def _safe_mat(slot_name: str, ref) -> Path | None:
        if ref is None or (cancel_evt is not None and cancel_evt.is_set()):
            return None
        try:
            return materialize_tex_ref(ref, work_dir, lock_fn=_lock_for)
        except Exception as e:
            print(f"[WT SP] Materialize {slot_name} failed for {tset_name}: {e}")
            return None

    def _prep_readable(slot_name: str, p: Path | None, linearize_obj_srgb: bool = False) -> Path | None:
        if p is None or not p.is_file() or (cancel_evt is not None and cancel_evt.is_set()):
            return None
        try:
            with _lock_for(f"read|{p}|{int(linearize_obj_srgb)}"):
                return ensure_painter_readable_image(p, work_dir, linearize_obj_srgb=linearize_obj_srgb)
        except Exception as e:
            print(f"[WT SP] Prepare {slot_name} failed for {tset_name} ({p.name}): {e}")
            return None

    base_p = _safe_mat("baseColor", info.get("baseColor"))
    norm_p = _safe_mat("normal", info.get("normal"))
    mr_p = _safe_mat("mr", info.get("mr"))
    ao_p = _safe_mat("ao", info.get("ao"))
    rough_p = _safe_mat("roughness", info.get("roughness"))
    metal_p = _safe_mat("metallic", info.get("metallic"))
    opac_src = _safe_mat("opacity", info.get("opacity"))

    if cancel_evt is not None and cancel_evt.is_set():
        return {}

    raw_n_dds = _find_raw_n_dds({"normal": norm_p, "mr": mr_p})
    if raw_n_dds is not None:
        try:
            with _lock_for(f"raw_n|{raw_n_dds}|{int(restore_raw_smoothness)}|{int(bool(info.get('is_glass')))}"):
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
            print(f"[WT SP] Raw _n.dds unpack failed for {tset_name} ({raw_n_dds.name}): {e}")
            raw_n_dds = None

    if cancel_evt is not None and cancel_evt.is_set():
        return {}

    orm_has_ao = bool(info.get("has_ao")) and (ao_p is None or ao_p == mr_p)
    if mr_p is not None and (raw_n_dds is None or orm_has_ao):
        is_glass = bool(info.get("is_glass"))
        try:
            split = split_orm_channels(
                mr_p,
                work_dir,
                has_ao=orm_has_ao,
                restore_raw_smoothness=restore_raw_smoothness,
                is_glass=is_glass,
                lock_fn=_lock_for,
            )
            if raw_n_dds is None:
                rough_p = split["roughness"] or rough_p
                metal_p = split["metallic"] or metal_p
            if ao_p == mr_p:
                ao_p = split["ao"]
            elif ao_p is None:
                ao_p = split["ao"]
        except Exception as e:
            print(f"[WT SP] ORM split failed for {tset_name}: {e}")
            if ao_p == mr_p:
                ao_p = None

    if cancel_evt is not None and cancel_evt.is_set():
        return {}

    opac_p = None
    if opac_src is not None:
        if info.get("opacity_from_alpha"):
            try:
                with _lock_for(f"alpha|{opac_src}"):
                    opac_p = extract_alpha_channel_png(opac_src, work_dir)
            except Exception as e:
                print(f"[WT SP] Alpha extraction failed for {tset_name}: {e}")
        else:
            opac_p = opac_src

    lin_obj = raw_n_dds is None
    return {
        "base": _prep_readable("baseColor", base_p),
        "normal": _prep_readable("normal", norm_p, linearize_obj_srgb=lin_obj),
        "roughness": _prep_readable("roughness", rough_p, linearize_obj_srgb=lin_obj),
        "metallic": _prep_readable("metallic", metal_p, linearize_obj_srgb=lin_obj),
        "ao": _prep_readable("ao", ao_p),
        "opacity": _prep_readable("opacity", opac_p),
    }


def _finalize_wt_import(job: dict) -> None:
    """Runs strictly AFTER ProjectEditionEntered (once Assimp & scene creation have 100% finished).

    Decodes/unpacks all DDS & PNG textures in parallel on a background thread pool, then wires
    TextureSets in responsive Qt event-loop ticks so Substance Painter never freezes or grays out."""
    global _ACTIVE_IMPORT_TIMER, _IMPORT_CANCEL_EVT, _ACTIVE_IMPORT_WORKER
    job_gen = job.get("gen")
    if job_gen is not None and job_gen != _IMPORT_GEN:
        return
    if not HAS_SP or not sp_project.is_open() or not sp_project.is_in_edition_state():
        _set_status("Import aborted: project not in edition state.")
        return

    my_gen = _IMPORT_GEN
    cancel_evt = threading.Event()
    _IMPORT_CANCEL_EVT = cancel_evt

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

        # Persist original GLB path & embedded WT skin metadata inside the .spp project
        if mesh_path.suffix.lower() == ".glb" and "_posed.glb" not in mesh_path.name.lower():
            _save_project_meta_value("source_glb", str(mesh_path.resolve()))
        skin_meta = parse_wt_skin_metadata(mesh_path)
        if skin_meta:
            _save_project_skin_metadata(skin_meta)

        tmp_obj = tempfile.TemporaryDirectory(prefix="wt_sp_ch_")
        _TEMP_DIRS.append(tmp_obj)
        work_dir = Path(tmp_obj.name)

        tsets = list(sp_ts.all_texture_sets())
        matched: list[tuple[object, str, dict]] = []
        for tset in tsets:
            info = _find_matching_material(tset, mat_map, mesh_path=mesh_path)
            if info is None:
                print(f"[WT SP] No material mapping for TextureSet '{tset.name}'")
                continue
            matched.append((tset, str(tset.name), info))

        if not matched:
            _load_animations_for_ui(mesh_path)
            _set_status(f"Loaded {mesh_path.name} (0/{len(tsets)} texture sets wired).")
            return

        # Pre-warm 64 KB normal-Z table once on main thread before spawning worker threads
        _get_nz_table()

        prep_results: dict[str, dict] = {}
        prep_state = {"done": False, "count": 0, "error": None}
        path_locks: dict[str, threading.Lock] = {}
        locks_guard = threading.Lock()
        count_lock = threading.Lock()

        def _bg_prepare_all():
            try:
                max_w = max(1, min(4, len(matched), os.cpu_count() or 4))

                def _one(entry):
                    if cancel_evt.is_set() or my_gen != _IMPORT_GEN:
                        return
                    _ts, nm, inf = entry
                    try:
                        res = _prepare_tset_textures_worker(
                            nm, inf, work_dir, restore_raw_smoothness, path_locks, locks_guard, cancel_evt=cancel_evt
                        )
                    except Exception as exc:
                        print(f"[WT SP] Texture prep failed for {nm}: {exc}")
                        traceback.print_exc()
                        res = {}
                    if cancel_evt.is_set() or my_gen != _IMPORT_GEN:
                        return
                    with count_lock:
                        prep_results[nm] = res
                        prep_state["count"] += 1

                with ThreadPoolExecutor(max_workers=max_w) as pool:
                    list(pool.map(_one, matched))
            except Exception as exc:
                prep_state["error"] = exc
                traceback.print_exc()
            finally:
                prep_state["done"] = True

        res_cache: dict[Path, object] = {}

        def _import_tex(readable: Path | None):
            if readable is None or not readable.is_file():
                return None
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

        blend_tsets: list[str] = []
        mask_tsets: list[str] = []
        wire_state = {"idx": 0}

        def _wire_one_tset(tset, tset_name: str, info: dict, prepped: dict) -> None:
            stack = tset.get_stack()
            base_id = _import_tex(prepped.get("base"))
            norm_id = _import_tex(prepped.get("normal"))
            rough_id = _import_tex(prepped.get("roughness"))
            metal_id = _import_tex(prepped.get("metallic"))
            ao_id = _import_tex(prepped.get("ao"))
            opac_id = _import_tex(prepped.get("opacity"))

            alpha_mode = str(info.get("alpha_mode") or "OPAQUE").upper()
            alpha_factor = float(info.get("alpha_factor", 1.0))
            is_untextured_glass = bool(base_id is None and (info.get("is_glass") or alpha_mode == "BLEND"))
            want_blend = bool(alpha_mode == "BLEND" and (opac_id is not None or alpha_factor < 0.99 or is_untextured_glass))
            want_mask = bool(alpha_mode == "MASK" and opac_id is not None)
            want_opacity = bool(opac_id is not None or want_blend or want_mask)
            if want_blend:
                blend_tsets.append(tset_name)
            elif want_mask:
                mask_tsets.append(tset_name)

            # Keep channel additions & baker configuration OUTSIDE layerstack.ScopedModification
            # so non-layerstack mutations never nest inside a DataController layerstack macro.
            _ensure_stack_channels(stack, want_ao=(ao_id is not None), want_opacity=want_opacity)

            with sp_ls.ScopedModification(f"Setup WT Layers - {tset_name}"):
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

        def _finish_wiring() -> None:
            global _LAST_GLASS_TSETS
            if cancel_evt.is_set() or my_gen != _IMPORT_GEN:
                return
            if not HAS_SP or not sp_project.is_open() or not sp_project.is_in_edition_state():
                return
            _LAST_GLASS_TSETS = (list(blend_tsets), list(mask_tsets))
            _save_project_meta_value(
                "glass_tsets",
                json.dumps({"blend": list(blend_tsets), "mask": list(mask_tsets)}, ensure_ascii=False),
            )
            _assign_transparent_shaders(blend_tsets, mask_tsets)
            _load_animations_for_ui(mesh_path)
            _set_status(f"Loaded {mesh_path.name} ({len(matched)}/{len(tsets)} texture sets wired).")

            if auto_bake_mesh_maps:
                def _maybe_bake():
                    if cancel_evt.is_set() or my_gen != _IMPORT_GEN:
                        return
                    _start_wt_bake()

                sp_project.execute_when_not_busy(
                    lambda: QtCore.QTimer.singleShot(250, _maybe_bake) if QtCore else _maybe_bake()
                )

        def _wire_next_tick() -> None:
            if cancel_evt.is_set() or my_gen != _IMPORT_GEN:
                return
            if not HAS_SP or not sp_project.is_open() or not sp_project.is_in_edition_state():
                return
            i = wire_state["idx"]
            if i >= len(matched):
                _finish_wiring()
                return
            tset, nm, inf = matched[i]
            _set_status(f"Wiring {nm} ({i + 1}/{len(matched)})...")
            try:
                _wire_one_tset(tset, nm, inf, prep_results.get(nm) or {})
            except Exception as exc:
                print(f"[WT SP] Wiring error for {nm}: {exc}")
                traceback.print_exc()
            wire_state["idx"] = i + 1
            if QtCore is not None:
                QtCore.QTimer.singleShot(0, _wire_next_tick)
            else:
                _wire_next_tick()

        if QtCore is not None:
            _set_status(f"Preparing {len(matched)} texture set(s) in background...")
            worker = threading.Thread(target=_bg_prepare_all, daemon=True)
            _ACTIVE_IMPORT_WORKER = worker
            worker.start()

            _stop_qt_timer(_ACTIVE_IMPORT_TIMER)
            timer = QtCore.QTimer()
            timer.setInterval(80)
            _ACTIVE_IMPORT_TIMER = timer

            def _poll_bg():
                if cancel_evt.is_set() or my_gen != _IMPORT_GEN:
                    timer.stop()
                    return
                if not prep_state["done"]:
                    _set_status(f"Preparing textures ({prep_state['count']}/{len(matched)})...")
                    return
                timer.stop()
                if not HAS_SP or not sp_project.is_open() or not sp_project.is_in_edition_state():
                    return
                if prep_state["error"] is not None:
                    _set_status(f"Texture preparation error: {prep_state['error']}")
                    return
                QtCore.QTimer.singleShot(0, _wire_next_tick)

            timer.timeout.connect(_poll_bg)
            timer.start()
        else:
            _bg_prepare_all()
            while wire_state["idx"] < len(matched) and not cancel_evt.is_set() and my_gen == _IMPORT_GEN:
                _wire_next_tick()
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
        if job.get("gen") is not None and job["gen"] != _IMPORT_GEN:
            return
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
    global _PENDING_IMPORT, _PENDING_CREATE_AFTER_CLOSE, _CLOSE_POLL_TIMER
    mesh_path = Path(mesh_path)
    mat_map = parse_export_materials(mesh_path)

    gen = _cancel_active_import(wait_worker=False, clear_pending_create=True)
    _PENDING_IMPORT = {
        "mesh_path": mesh_path,
        "mat_map": mat_map,
        "restore_raw_smoothness": restore_raw_smoothness,
        "auto_bake_mesh_maps": auto_bake_mesh_maps,
        "gen": gen,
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
        if gen != _IMPORT_GEN:
            return
        if sp_project.is_open():
            return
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
        _PENDING_CREATE_AFTER_CLOSE = (gen, _do_create)
        sp_project.close()
        # If close completed synchronously without firing ProjectClosed yet, proceed now
        if not sp_project.is_open():
            if _PENDING_CREATE_AFTER_CLOSE is not None and _PENDING_CREATE_AFTER_CLOSE[0] == gen:
                _PENDING_CREATE_AFTER_CLOSE = None
                if QtCore is not None:
                    QtCore.QTimer.singleShot(0, _do_create)
                else:
                    _do_create()
        elif QtCore is not None:
            # Project remained open: either closing asynchronously (ProjectClosed will fire)
            # or user cancelled the Save prompt. Poll cleanly without blindly calling create().
            idle_ticks = {"n": 0}
            poll = QtCore.QTimer()
            poll.setInterval(100)
            _CLOSE_POLL_TIMER = poll

            def _check_close():
                global _PENDING_IMPORT, _PENDING_CREATE_AFTER_CLOSE
                if gen != _IMPORT_GEN or _PENDING_CREATE_AFTER_CLOSE is None or _PENDING_CREATE_AFTER_CLOSE[0] != gen:
                    poll.stop()
                    return
                if not sp_project.is_open():
                    poll.stop()
                    cb = _PENDING_CREATE_AFTER_CLOSE[1]
                    _PENDING_CREATE_AFTER_CLOSE = None
                    QtCore.QTimer.singleShot(0, cb)
                    return
                if not sp_project.is_busy():
                    idle_ticks["n"] += 1
                    # After ~1.5s of project remaining open & idle, user cancelled save prompt
                    if idle_ticks["n"] >= 15:
                        poll.stop()
                        _PENDING_CREATE_AFTER_CLOSE = None
                        if _PENDING_IMPORT is not None and _PENDING_IMPORT.get("gen") == gen:
                            _PENDING_IMPORT = None
                        _set_status("Import cancelled (current project remained open).")
                else:
                    idle_ticks["n"] = 0

            poll.timeout.connect(_check_close)
            poll.start()
    else:
        _do_create()


def _save_project_meta_value(key: str, value: str) -> None:
    if not HAS_SP or not sp_project.is_open():
        return
    try:
        md = sp_project.Metadata("wt_asset_explorer")
        md.set(key, value)
    except Exception as e:
        print(f"[WT SP] Could not save .spp metadata '{key}': {e}")


def _load_project_meta_value(key: str):
    if not HAS_SP or not sp_project.is_open():
        return None
    try:
        md = sp_project.Metadata("wt_asset_explorer")
        return md.get(key)
    except Exception:
        return None


def _save_project_skin_metadata(meta: dict) -> None:
    """Persist WT skin mapping metadata inside the open Substance Painter .spp project."""
    _save_project_meta_value("skin_map", json.dumps(meta, ensure_ascii=False))


def _load_project_skin_metadata() -> tuple[dict | None, Path | None]:
    """Load WT skin metadata from the open .spp project, falling back to the imported mesh file."""
    mesh_path: Path | None = None
    if HAS_SP and sp_project.is_open():
        saved_glb = _load_project_meta_value("source_glb")
        if isinstance(saved_glb, str) and saved_glb.strip():
            cand = Path(saved_glb)
            if cand.is_file():
                mesh_path = cand
        if mesh_path is None:
            try:
                lp = sp_project.last_imported_mesh_path()
                if lp:
                    cand = Path(lp)
                    if cand.is_file():
                        mesh_path = cand
            except Exception:
                pass
        try:
            raw = _load_project_meta_value("skin_map")
            if isinstance(raw, str) and raw.strip():
                data = json.loads(raw)
                if isinstance(data, dict):
                    return data, mesh_path
        except Exception:
            pass
        if mesh_path is not None:
            meta = parse_wt_skin_metadata(mesh_path)
            if meta:
                _save_project_skin_metadata(meta)
                return meta, mesh_path
    return None, mesh_path


def export_wt_userskin(
    export_dir: str | Path,
    fill_alpha_white: bool = True,
    selections: list[dict] | None = None,
    vehicle_id: str | None = None,
    create_blk_if_missing: bool = True,
    file_format: str = "tga",
):
    """Export selected (or all) texture sets as War Thunder UserSkin `.tga` or DXT5 `.dds` + optional `.blk`."""
    fmt = (file_format or "tga").strip().lower().lstrip(".")
    if fmt not in ("tga", "dds"):
        fmt = "tga"
    out_dir = Path(export_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    meta, mesh_path = _load_project_skin_metadata()
    if selections is None:
        selections = []
        for t in sp_ts.all_texture_sets():
            nm = str(t.name)
            orig_nm = str(getattr(t, "original_name", "") or "")
            info = resolve_tset_skin_info((nm, orig_nm), meta)
            selections.append({
                "tset": nm,
                "export_c": True,
                "export_n": True,
                "from_c": info["c"],
                "from_n": info["n"],
                "out_c": info["out_c"],
                "out_n": info["out_n"],
            })

    if fmt == "dds":
        stage_dir = Path(tempfile.mkdtemp(prefix="wt_sp_dds_stage_"))
        try:
            cfg = build_wt_export_config(stage_dir, selections, fill_alpha_white=fill_alpha_white)
            res = sp_export.export_project_textures(cfg)
            if res.status == sp_export.ExportStatus.Success:
                tga_files = sorted(stage_dir.glob("*.tga"))
                if tga_files:
                    _set_status(f"Encoding {len(tga_files)} War Thunder DXT5 .dds file(s)...")
                    max_w = max(1, min(4, len(tga_files), os.cpu_count() or 4))

                    def _conv_one(tga_p: Path):
                        convert_image_to_wt_dds(tga_p, out_dir / f"{tga_p.stem}.dds", generate_mipmaps=True)

                    with ThreadPoolExecutor(max_workers=max_w) as pool:
                        list(pool.map(_conv_one, tga_files))
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)
    else:
        cfg = build_wt_export_config(out_dir, selections, fill_alpha_white=fill_alpha_white)
        res = sp_export.export_project_textures(cfg)

    if create_blk_if_missing and res.status == sp_export.ExportStatus.Success:
        vid = vehicle_id or _infer_vehicle_id(meta, mesh_path)
        write_wt_userskin_blk_if_missing(out_dir, selections, vid, ext=f".{fmt}")
    return res


def _build_export_dialog_class():
    """Lazily define the Qt UserSkin export selection dialog (works on both PySide6 & PySide2)."""
    if QtWidgets is None:
        return None

    class _WTExportUserSkinDialog(QtWidgets.QDialog):
        def __init__(
            self,
            parent,
            tset_names: list[str],
            meta: dict | None,
            default_vid: str,
            default_dir: str = "",
            default_fmt: str = "tga",
        ):
            super().__init__(parent)
            self.setWindowTitle("Export War Thunder UserSkin (.tga / .dds)")
            self.setMinimumSize(580, 500)
            self.resize(640, 580)
            self._meta = meta
            self._rows: list[dict] = []

            lay = QtWidgets.QVBoxLayout(self)
            lay.setContentsMargins(14, 14, 14, 14)
            lay.setSpacing(10)

            # Output folder picker
            dir_row = QtWidgets.QHBoxLayout()
            dir_row.addWidget(QtWidgets.QLabel("Export folder:"))
            self.ed_dir = QtWidgets.QLineEdit(default_dir)
            self.ed_dir.setPlaceholderText("Select War Thunder UserSkins folder...")
            self.ed_dir.textChanged.connect(self._update_status)
            dir_row.addWidget(self.ed_dir, 1)
            btn_browse = QtWidgets.QPushButton("Browse...")
            btn_browse.clicked.connect(self._browse_dir)
            dir_row.addWidget(btn_browse)
            lay.addLayout(dir_row)

            # Vehicle ID + Format selector (TGA or War Thunder DXT5 DDS)
            vid_row = QtWidgets.QHBoxLayout()
            vid_row.addWidget(QtWidgets.QLabel("Vehicle ID (.blk):"))
            self.ed_vid = QtWidgets.QLineEdit(default_vid)
            self.ed_vid.setPlaceholderText("e.g. mig_35, f_15ex")
            self.ed_vid.textChanged.connect(self._update_status)
            vid_row.addWidget(self.ed_vid, 1)

            vid_row.addWidget(QtWidgets.QLabel("Format:"))
            self.cmb_fmt = QtWidgets.QComboBox()
            self.cmb_fmt.addItem("TGA (32-bit Uncompressed)", "tga")
            if os.name == "nt":
                self.cmb_fmt.addItem("DDS (DXT5 / BC3 + Mipmaps)", "dds")
            idx_fmt = self.cmb_fmt.findData((default_fmt or "tga").lower())
            if idx_fmt >= 0:
                self.cmb_fmt.setCurrentIndex(idx_fmt)
            self.cmb_fmt.currentIndexChanged.connect(self._update_status)
            vid_row.addWidget(self.cmb_fmt)
            lay.addLayout(vid_row)

            meta_lbl = QtWidgets.QLabel(
                "Embedded WT texture map loaded — .blk will map localized names to internal War Thunder textures."
                if (meta and meta.get("materials"))
                else "No embedded map found — .blk will use TextureSet names (re-export model from WT Asset Explorer for full mapping)."
            )
            meta_lbl.setStyleSheet("color:#9aa2ad; font-size:11px;")
            lay.addWidget(meta_lbl)

            # Preset buttons
            pre_row = QtWidgets.QHBoxLayout()
            btn_all = QtWidgets.QPushButton("All")
            btn_skin = QtWidgets.QPushButton("Skinnable only")
            btn_none = QtWidgets.QPushButton("None")
            btn_all.clicked.connect(lambda: self._apply_preset("all"))
            btn_skin.clicked.connect(lambda: self._apply_preset("skinnable"))
            btn_none.clicked.connect(lambda: self._apply_preset("none"))
            pre_row.addWidget(btn_all)
            pre_row.addWidget(btn_skin)
            pre_row.addWidget(btn_none)
            pre_row.addStretch(1)
            lay.addLayout(pre_row)

            # Scrollable TextureSet list
            scroll = QtWidgets.QScrollArea()
            scroll.setWidgetResizable(True)
            host = QtWidgets.QWidget()
            vlay = QtWidgets.QVBoxLayout(host)
            vlay.setContentsMargins(6, 6, 6, 6)
            vlay.setSpacing(4)

            for entry in tset_names:
                if isinstance(entry, tuple):
                    nm = str(entry[0])
                    orig_nm = str(entry[1]) if len(entry) > 1 else ""
                else:
                    nm = str(entry)
                    orig_nm = ""
                info = resolve_tset_skin_info((nm, orig_nm), meta)
                is_dyn = _is_dynamic_or_glass_tset(nm)
                has_c = bool(info.get("c")) if info.get("from_meta") else (not is_dyn)
                has_n = bool(info.get("n")) if info.get("from_meta") else (not is_dyn)

                row_w = QtWidgets.QFrame()
                row_w.setStyleSheet("QFrame { border-bottom: 1px solid #2e3238; padding: 2px 0; }")
                hl = QtWidgets.QHBoxLayout(row_w)
                hl.setContentsMargins(4, 3, 4, 3)
                hl.setSpacing(8)

                cb_row = QtWidgets.QCheckBox(nm)
                cb_row.setChecked(not is_dyn and (has_c or has_n))
                hl.addWidget(cb_row, 1)

                if info.get("from_meta"):
                    parts = [p for p in (info.get("c"), info.get("n")) if p]
                    hint_txt = " -> " + " / ".join(parts)
                else:
                    hint_txt = "(dynamic/glass)" if is_dyn else f" -> {info['out_c']} / {info['out_n']}"
                lbl_hint = QtWidgets.QLabel(hint_txt)
                lbl_hint.setStyleSheet("color:#8a9099; font-family:Consolas, monospace; font-size:11px;")
                hl.addWidget(lbl_hint)

                cb_c = QtWidgets.QCheckBox("_c")
                cb_c.setChecked(cb_row.isChecked() and has_c)
                cb_c.setEnabled(has_c or not info.get("from_meta"))
                hl.addWidget(cb_c)

                cb_n = QtWidgets.QCheckBox("_n")
                cb_n.setChecked(cb_row.isChecked() and has_n)
                cb_n.setEnabled(has_n or not info.get("from_meta"))
                hl.addWidget(cb_n)

                rec = {
                    "tset": nm,
                    "info": info,
                    "is_dyn": is_dyn,
                    "has_c": has_c,
                    "has_n": has_n,
                    "cb_row": cb_row,
                    "cb_c": cb_c,
                    "cb_n": cb_n,
                }
                self._rows.append(rec)

                def _on_master(checked, r=rec):
                    r["cb_c"].blockSignals(True)
                    r["cb_n"].blockSignals(True)
                    r["cb_c"].setChecked(bool(checked) and (r["has_c"] or not r["info"].get("from_meta")))
                    r["cb_n"].setChecked(bool(checked) and (r["has_n"] or not r["info"].get("from_meta")))
                    r["cb_c"].blockSignals(False)
                    r["cb_n"].blockSignals(False)
                    self._update_status()

                def _on_chan(_checked, r=rec):
                    r["cb_row"].blockSignals(True)
                    r["cb_row"].setChecked(r["cb_c"].isChecked() or r["cb_n"].isChecked())
                    r["cb_row"].blockSignals(False)
                    self._update_status()

                cb_row.toggled.connect(_on_master)
                cb_c.toggled.connect(_on_chan)
                cb_n.toggled.connect(_on_chan)
                vlay.addWidget(row_w)

            vlay.addStretch(1)
            scroll.setWidget(host)
            lay.addWidget(scroll, 1)

            # Auto-.blk checkbox + status
            self.cb_blk = QtWidgets.QCheckBox("Create .blk automatically if no .blk exists in the export folder")
            self.cb_blk.setChecked(True)
            self.cb_blk.toggled.connect(self._update_status)
            lay.addWidget(self.cb_blk)

            self.lbl_blk_status = QtWidgets.QLabel("")
            self.lbl_blk_status.setStyleSheet("color:#9aa2ad; font-family:Consolas, monospace; font-size:11px;")
            lay.addWidget(self.lbl_blk_status)

            # Actions
            act = QtWidgets.QHBoxLayout()
            act.addStretch(1)
            btn_cancel = QtWidgets.QPushButton("Cancel")
            btn_cancel.clicked.connect(self.reject)
            self.btn_export = QtWidgets.QPushButton("Export Selected")
            self.btn_export.setDefault(True)
            self.btn_export.clicked.connect(self._on_accept)
            act.addWidget(btn_cancel)
            act.addWidget(self.btn_export)
            lay.addLayout(act)

            self._update_status()

        def _browse_dir(self):
            d = QtWidgets.QFileDialog.getExistingDirectory(
                self, "Select War Thunder UserSkins Folder", self.ed_dir.text().strip()
            )
            if d:
                self.ed_dir.setText(d)

        def _apply_preset(self, mode: str):
            for r in self._rows:
                if mode == "all":
                    on = True
                elif mode == "skinnable":
                    on = not r["is_dyn"] and (r["has_c"] or r["has_n"])
                else:
                    on = False
                r["cb_row"].setChecked(on)
            self._update_status()

        def _update_status(self):
            sels = self.selected_entries()
            n_maps = sum(int(s["export_c"]) + int(s["export_n"]) for s in sels)
            fmt = self.file_format()
            self.btn_export.setEnabled(n_maps > 0)
            self.btn_export.setText(
                f"Export ({len(sels)} set / {n_maps} .{fmt})" if n_maps else "Export Selected"
            )

            d = self.ed_dir.text().strip()
            vid = self.ed_vid.text().strip() or "custom_skin"
            if not d:
                self.lbl_blk_status.setText("Pick an export folder (or click Export to browse).")
            else:
                p = Path(d)
                existing = sorted(p.glob("*.blk")) if p.is_dir() else []
                if existing:
                    self.lbl_blk_status.setText(f"Existing .blk found ({existing[0].name}) — will keep it untouched.")
                elif self.cb_blk.isChecked():
                    self.lbl_blk_status.setText(f"No .blk in folder — will create {vid}.blk pointing to .{fmt} files.")
                else:
                    self.lbl_blk_status.setText("No .blk in folder — .blk creation unchecked.")

        def _on_accept(self):
            if not self.ed_dir.text().strip():
                self._browse_dir()
                if not self.ed_dir.text().strip():
                    return
            self.accept()

        def export_dir(self) -> str:
            return self.ed_dir.text().strip()

        def vehicle_id(self) -> str:
            return self.ed_vid.text().strip() or "custom_skin"

        def file_format(self) -> str:
            return str(self.cmb_fmt.currentData() or "tga").lower()

        def create_blk_if_missing(self) -> bool:
            return self.cb_blk.isChecked()

        def selected_entries(self) -> list[dict]:
            out = []
            for r in self._rows:
                ec = r["cb_c"].isChecked()
                en = r["cb_n"].isChecked()
                if not (ec or en):
                    continue
                info = r["info"]
                out.append({
                    "tset": r["tset"],
                    "export_c": ec,
                    "export_n": en,
                    "from_c": info.get("c") or info["out_c"],
                    "from_n": info.get("n") or info["out_n"],
                    "out_c": info["out_c"],
                    "out_n": info["out_n"],
                })
            return out

    return _WTExportUserSkinDialog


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
    global _LAST_EXPORT_DIR, _LAST_EXPORT_FMT
    if not HAS_SP or QtWidgets is None:
        return
    parent = sp_ui.get_main_window()
    if not sp_project.is_open() or not sp_project.is_in_edition_state():
        QtWidgets.QMessageBox.warning(parent, "WT Export", "Open or import a vehicle project first.")
        return

    tset_names = [(str(t.name), str(getattr(t, "original_name", "") or "")) for t in sp_ts.all_texture_sets()]
    if not tset_names:
        QtWidgets.QMessageBox.warning(parent, "WT Export", "This project has no texture sets to export.")
        return

    meta, mesh_path = _load_project_skin_metadata()
    default_vid = _infer_vehicle_id(meta, mesh_path)
    dlg_cls = _build_export_dialog_class()
    dlg = dlg_cls(
        parent,
        tset_names,
        meta,
        default_vid,
        default_dir=_LAST_EXPORT_DIR,
        default_fmt=_LAST_EXPORT_FMT,
    )
    accepted_val = getattr(QtWidgets.QDialog, "Accepted", None)
    if accepted_val is None:
        accepted_val = QtWidgets.QDialog.DialogCode.Accepted
    if dlg.exec() != accepted_val:
        return

    out_dir = dlg.export_dir()
    selections = dlg.selected_entries()
    if not out_dir or not selections:
        return
    _LAST_EXPORT_DIR = out_dir
    fmt = dlg.file_format()
    _LAST_EXPORT_FMT = fmt
    vid = dlg.vehicle_id()
    want_blk = dlg.create_blk_if_missing()

    try:
        _set_status(f"Exporting {len(selections)} texture set(s) as .{fmt} to {out_dir}...")
        res = export_wt_userskin(
            out_dir,
            fill_alpha_white=True,
            selections=selections,
            vehicle_id=vid,
            create_blk_if_missing=False,
            file_format=fmt,
        )
        if res.status == sp_export.ExportStatus.Success:
            blk_note = ""
            if want_blk:
                blk_path, created = write_wt_userskin_blk_if_missing(out_dir, selections, vid, ext=f".{fmt}")
                if created and blk_path is not None:
                    blk_note = f"\nCreated {blk_path.name} with {len(selections)} texture set mapping(s)."
                elif blk_path is not None:
                    blk_note = f"\nKept existing {blk_path.name}."
            _set_status(f"Exported UserSkin .{fmt} to {out_dir}")
            QtWidgets.QMessageBox.information(
                parent,
                "WT Export Complete",
                f"Exported {len(selections)} texture set(s) (.{fmt}) to:\n{out_dir}{blk_note}",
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


def _set_pose_buttons_enabled(enabled: bool) -> None:
    for key in ("btn_apply_pose", "btn_reset_pose"):
        btn = _UI_WIDGETS.get(key)
        if btn is not None:
            try:
                btn.setEnabled(bool(enabled and _ANIM_DATA and _ANIM_DATA.get("clips")))
            except RuntimeError:
                _UI_WIDGETS.pop(key, None)
            except Exception:
                pass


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
        pose_dir = _get_pose_temp_dir()
        posed_p = pose_dir / f"{_ANIM_DATA['source_path'].stem}_posed.glb"
        _set_status("Building posed mesh...")
        build_posed_glb(_ANIM_DATA, _ANIM_SLIDER_VALUES, posed_p)

        _ANIM_RELOAD_ACTIVE = True
        _set_pose_buttons_enabled(False)
        _set_status("Reloading posed mesh (keeping layers & UVs)...")
        # UVs are unchanged when posing a vehicle; preserve_strokes=True triggers heavy 3D stroke
        # reprojection across every paint layer inside a DataController macro, which breaks strokes on
        # moving parts and crashes Substance Painter 12+ on multi-textureset aircraft projects.
        settings = sp_project.MeshReloadingSettings(import_cameras=False, preserve_strokes=False)

        def _on_reload_done(status) -> None:
            global _ANIM_RELOAD_ACTIVE
            _ANIM_RELOAD_ACTIVE = False
            _set_pose_buttons_enabled(True)
            if status == sp_project.ReloadMeshStatus.SUCCESS:
                active = sum(1 for v in _ANIM_SLIDER_VALUES.values() if v > 1e-4)
                _set_status(f"Pose applied ({active} active slider(s))." if active else "Rest pose applied.")
                if _LAST_GLASS_TSETS[0] or _LAST_GLASS_TSETS[1]:
                    blend_copy = list(_LAST_GLASS_TSETS[0])
                    mask_copy = list(_LAST_GLASS_TSETS[1])

                    def _deferred_glass_check() -> None:
                        if not HAS_SP or not sp_project.is_open() or not sp_project.is_in_edition_state():
                            return
                        if sp_project.is_busy():
                            return
                        _assign_transparent_shaders(blend_copy, mask_copy)

                    # Never mutate shaders synchronously inside reload_mesh's callback (DataController macro safety)
                    if QtCore is not None:
                        sp_project.execute_when_not_busy(
                            lambda: QtCore.QTimer.singleShot(250, _deferred_glass_check)
                        )
                    else:
                        sp_project.execute_when_not_busy(_deferred_glass_check)
            else:
                _set_status("Pose reload failed (check Painter log for details).")

        sp_project.reload_mesh(str(posed_p), settings, _on_reload_done)
    except Exception as e:
        _ANIM_RELOAD_ACTIVE = False
        _set_pose_buttons_enabled(True)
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
        p = Path(mesh_file)
        _load_animations_for_ui(p)
        if p.is_file() and p.suffix.lower() == ".glb" and "_posed.glb" not in p.name.lower():
            _save_project_meta_value("source_glb", str(p.resolve()))


def _on_project_opened(_evt) -> None:
    """When opening a saved .spp project, restore saved glass shaders & animation sliders."""
    global _LAST_GLASS_TSETS
    if _PENDING_IMPORT is not None:
        return
    try:
        raw_glass = _load_project_meta_value("glass_tsets")
        if isinstance(raw_glass, str) and raw_glass.strip():
            gd = json.loads(raw_glass)
            if isinstance(gd, dict):
                _LAST_GLASS_TSETS = (list(gd.get("blend") or []), list(gd.get("mask") or []))
    except Exception:
        pass
    try:
        glb_cand: Path | None = None
        saved_glb = _load_project_meta_value("source_glb")
        if isinstance(saved_glb, str) and saved_glb.strip():
            p = Path(saved_glb)
            if p.is_file() and p.suffix.lower() == ".glb":
                glb_cand = p
        if glb_cand is None:
            lp = sp_project.last_imported_mesh_path()
            if lp and Path(lp).is_file() and Path(lp).suffix.lower() == ".glb" and "_posed.glb" not in lp:
                glb_cand = Path(lp)
        if glb_cand is not None:
            _load_animations_for_ui(glb_cand)
    except Exception:
        pass


def _on_project_closed(_evt) -> None:
    """Reset cross-project state, cancel running import workers, clean temp dirs, and resume pending import create."""
    global _PENDING_IMPORT, _PENDING_CREATE_AFTER_CLOSE, _WT_BAKING_ACTIVE
    global _ANIM_DATA, _ANIM_RELOAD_ACTIVE, _LAST_GLASS_TSETS
    global _ACTIVE_IMPORT_TIMER, _CLOSE_POLL_TIMER, _ACTIVE_IMPORT_WORKER

    pending_create = _PENDING_CREATE_AFTER_CLOSE
    _PENDING_CREATE_AFTER_CLOSE = None

    if pending_create is not None and pending_create[0] == _IMPORT_GEN:
        # Cancel only any prior import workers/timers without bumping _IMPORT_GEN for the queued new import
        if _IMPORT_CANCEL_EVT is not None:
            _IMPORT_CANCEL_EVT.set()
        _stop_qt_timer(_ACTIVE_IMPORT_TIMER)
        _ACTIVE_IMPORT_TIMER = None
        _stop_qt_timer(_CLOSE_POLL_TIMER)
        _CLOSE_POLL_TIMER = None
        if _ACTIVE_IMPORT_WORKER is not None and _ACTIVE_IMPORT_WORKER.is_alive():
            try:
                _ACTIVE_IMPORT_WORKER.join(timeout=5.0)
            except Exception:
                pass
        _ACTIVE_IMPORT_WORKER = None
    else:
        _cancel_active_import(wait_worker=True, clear_pending_create=True)
        _PENDING_IMPORT = None

    _WT_BAKING_ACTIVE = False
    _ANIM_RELOAD_ACTIVE = False
    _ANIM_DATA = None
    _ANIM_SLIDER_VALUES.clear()
    _LAST_GLASS_TSETS = ([], [])
    _populate_anim_ui()
    _cleanup_temp_dirs()

    if pending_create is not None and pending_create[0] == _IMPORT_GEN:
        cb = pending_create[1]
        if QtCore is not None:
            QtCore.QTimer.singleShot(0, cb)
        else:
            cb()


def start_plugin():
    if not HAS_SP or QtWidgets is None:
        return

    sp_event.DISPATCHER.connect_strong(sp_event.ProjectEditionEntered, _on_project_edition_entered)
    sp_event.DISPATCHER.connect_strong(sp_event.ProjectOpened, _on_project_opened)
    sp_event.DISPATCHER.connect_strong(sp_event.ProjectClosed, _on_project_closed)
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

    btn_exp = QtWidgets.QPushButton("Export WT UserSkin (.tga / .dds)")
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
    _cancel_active_import(wait_worker=True, clear_pending_create=True)
    _PENDING_IMPORT = None
    _WT_BAKING_ACTIVE = False
    _ANIM_DATA = None
    _ANIM_RELOAD_ACTIVE = False
    _LAST_GLASS_TSETS = ([], [])
    _ANIM_SLIDER_VALUES.clear()
    _ANIM_SLIDER_WIDGETS.clear()
    if HAS_SP:
        for evt_cls, handler in (
            (sp_event.ProjectEditionEntered, _on_project_edition_entered),
            (sp_event.ProjectOpened, _on_project_opened),
            (sp_event.ProjectClosed, _on_project_closed),
            (sp_event.BakingProcessEnded, _on_baking_ended),
        ):
            try:
                sp_event.DISPATCHER.disconnect(evt_cls, handler)
            except Exception:
                pass
        for el in _PLUGIN_UI_ELEMENTS:
            try:
                sp_ui.delete_ui_element(el)
            except Exception:
                pass
        _PLUGIN_UI_ELEMENTS.clear()
        _UI_WIDGETS.clear()
    _cleanup_temp_dirs()
