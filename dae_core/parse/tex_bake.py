"""Normal/gloss/metal decoding, camo/net baking, and per-export texture override state."""

import math
import os
from os import path
from pathlib import Path
import shutil
import subprocess
import tempfile

from PIL import Image

try:
    from parse.dds_io import (
        _findTexconv,
        _loadDdsArray,
        linearF32ToSrgbU8,
        readRgbaImage,
        srgbDecodeU8ToLinearF32,
        srgbEncodeU8,
    )
except ImportError:
    from dds_io import (
        _findTexconv,
        _loadDdsArray,
        linearF32ToSrgbU8,
        readRgbaImage,
        srgbDecodeU8ToLinearF32,
        srgbEncodeU8,
    )

# --- Normal, gloss, and metal decoding ---

CONVERTED_SUBDIR = "converted"

NORMAL_FLIP_G = False
OBJ_NORMAL_GLTF_PNG = True
OBJ_BUMP_STRENGTH = 1.0
OBJ_SRGB_PREENCODE = True

GLOSS_SMOOTH_SCALE = 0.78
GLOSS_METAL_SCALE = 1.0


def convertedTexDir(texturesDir) -> Path:
    """Return <texturesDir>/converted (creating it if needed) for software-specific derived maps."""
    d = Path(texturesDir) / CONVERTED_SUBDIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def convertedRelPath(filename: str) -> str:
    """Relative path under textures/ for a software-converted image (forward slashes)."""
    return f"{CONVERTED_SUBDIR}/{filename}"


def objRoughSuffix() -> str:
    return "_rough_s.png" if OBJ_SRGB_PREENCODE else "_rough.png"


def objMetalSuffix() -> str:
    return "_metal_s.png" if OBJ_SRGB_PREENCODE else "_metal.png"


def objNormalFile(normName: str) -> str:
    if OBJ_SRGB_PREENCODE:
        return normName + "_normal_s.png"
    return normName + ("_gltf.png" if OBJ_NORMAL_GLTF_PNG else "_obj.dds")


def _normalRgbFromArr(arr, flip_g: bool = None):
    """War Thunder packed _n array (X in alpha, Y in green) -> (h, w, 3) uint8 RGB tangent-space normal."""
    import numpy as np

    do_flip = NORMAL_FLIP_G if flip_g is None else flip_g
    nx = arr[..., 3].astype(np.float32)
    ny = arr[..., 1].astype(np.float32)
    nx *= 2.0 / 255.0
    nx -= 1.0
    ny *= 2.0 / 255.0
    ny -= 1.0

    if do_flip:
        np.negative(ny, out=ny)

    nz = 1.0 - nx * nx - ny * ny
    np.clip(nz, 0.0, 1.0, out=nz)
    np.sqrt(nz, out=nz)

    out = np.empty(arr.shape[:2] + (3,), dtype=np.uint8)
    out[..., 0] = (nx * 127.5 + 127.5 + 0.5).astype(np.uint8)
    out[..., 1] = (ny * 127.5 + 127.5 + 0.5).astype(np.uint8)
    out[..., 2] = (nz * 127.5 + 127.5 + 0.5).astype(np.uint8)
    return out


def _tileArrayToShape(arr, h: int, w: int, scale_x: float, scale_y: float):
    """Resize a tileable (th, tw, C) uint8 array to (h/scale_y, w/scale_x) and tile cleanly across (h, w)."""
    import numpy as np

    sx = max(1.0, min(32.0, float(scale_x)))
    sy = max(1.0, min(32.0, float(scale_y)))
    tw = max(1, int(round(w / sx)))
    th = max(1, int(round(h / sy)))
    if arr.shape[0] != th or arr.shape[1] != tw:
        mode = "RGBA" if arr.ndim == 3 and arr.shape[2] == 4 else ("RGB" if arr.ndim == 3 else "L")
        tile = np.asarray(Image.fromarray(np.ascontiguousarray(arr), mode).resize((tw, th), Image.BILINEAR))
    else:
        tile = arr
    reps = (-(-h // th), -(-w // tw), 1) if tile.ndim == 3 else (-(-h // th), -(-w // tw))
    return np.tile(tile, reps)[:h, :w]


def blendNormalWithDetail(
    base_arr,
    detail_arr,
    scale_x: float = 4.0,
    scale_y: float = 4.0,
    strength: float = 0.85,
    flip_g: bool = None,
):
    """Blend a tiled War Thunder detail _n map into a base _n map via Whiteout normal blending -> (h, w, 3) uint8."""
    import numpy as np

    do_flip = NORMAL_FLIP_G if flip_g is None else flip_g
    h, w = base_arr.shape[:2]

    nx1 = base_arr[..., 3].astype(np.float32) * (2.0 / 255.0) - 1.0
    ny1 = base_arr[..., 1].astype(np.float32) * (2.0 / 255.0) - 1.0
    if do_flip:
        np.negative(ny1, out=ny1)
    nz1 = np.sqrt(np.clip(1.0 - nx1 * nx1 - ny1 * ny1, 0.0, 1.0))

    det_tiled = _tileArrayToShape(detail_arr, h, w, scale_x, scale_y)
    nx2 = det_tiled[..., 3].astype(np.float32) * (2.0 / 255.0) - 1.0
    ny2 = det_tiled[..., 1].astype(np.float32) * (2.0 / 255.0) - 1.0
    if do_flip:
        np.negative(ny2, out=ny2)
    nz2 = np.sqrt(np.clip(1.0 - nx2 * nx2 - ny2 * ny2, 0.0, 1.0))

    s = float(strength)
    nx = nx1 + nx2 * s
    ny = ny1 + ny2 * s
    nz = nz1 * nz2
    inv_len = 1.0 / np.maximum(np.sqrt(nx * nx + ny * ny + nz * nz), 1e-6)
    nx *= inv_len
    ny *= inv_len
    nz *= inv_len

    out = np.empty((h, w, 3), dtype=np.uint8)
    out[..., 0] = np.clip(nx * 127.5 + 127.5 + 0.5, 0, 255).astype(np.uint8)
    out[..., 1] = np.clip(ny * 127.5 + 127.5 + 0.5, 0, 255).astype(np.uint8)
    out[..., 2] = np.clip(nz * 127.5 + 127.5 + 0.5, 0, 255).astype(np.uint8)
    return out


def _cleanTexStem(tex) -> str | None:
    if not tex or not isinstance(tex, str):
        return None
    s = tex.strip().replace("\\", "/").split("/")[-1].split("*")[0]
    if s.lower().endswith(".dds"):
        s = s[:-4]
    return s or None


def getMaterialAoTex(material) -> str | None:
    """Return the clean ambient-occlusion texture stem (slot t3 *_ao) for a material, or None."""
    slots = (
        material.getTextureSlots()
        if hasattr(material, "getTextureSlots")
        else (getattr(material, "textures", None) or [])
    )
    cand = None
    if len(slots) > 3 and slots[3]:
        cand = _cleanTexStem(slots[3])
    if not cand and hasattr(material, "getParams"):
        t3 = swapVehicleTex(material.getParams().get("t3"))
        if t3:
            cand = _cleanTexStem(t3)
    if not cand:
        return None
    low = cand.lower()
    if not low.endswith("_ao") or low in ("white_ao", "_white_ao", "default_ao"):
        return None
    return cand


def getMaterialDetailMaps(material) -> tuple[str | None, str | None, float, float, float]:
    """Return (detail_c, detail_n, scale_x, scale_y, normal_strength) for a material's micro-detail slots."""
    slots = (
        material.getTextureSlots()
        if hasattr(material, "getTextureSlots")
        else (getattr(material, "textures", None) or [])
    )
    t4 = _cleanTexStem(slots[4]) if len(slots) > 4 and slots[4] else None
    t5 = _cleanTexStem(slots[5]) if len(slots) > 5 and slots[5] else None
    if not t4 and hasattr(material, "getParams"):
        t4 = _cleanTexStem(swapVehicleTex(material.getParams().get("t4")))
    if not t5 and hasattr(material, "getParams"):
        t5 = _cleanTexStem(swapVehicleTex(material.getParams().get("t5")))

    if t4 and "detail" in t4.lower():
        if t4.lower().endswith("_n") and not t5:
            # Aircraft / helicopter t4 micro-detail (e.g. aircraft_normal_detail_lo_n) is a subtle
            # runtime shader overlay with no UV tile scale in material params — baking it at low
            # tiling creates artificial crumpled-foil wrinkles on smooth composite/metal airframes.
            return None, None, 4.0, 4.0, 0.0
        params = material.getParams() if hasattr(material, "getParams") else {}
        try:
            sx = max(1.0, min(32.0, float(params.get("detail_scale_x", 4.0))))
        except (TypeError, ValueError):
            sx = 4.0
        try:
            sy = max(1.0, min(32.0, float(params.get("detail_scale_y", sx))))
        except (TypeError, ValueError):
            sy = sx
        det_n = t5 if (t5 and "detail" in t5.lower()) else None
        return t4, det_n, sx, sy, 0.85

    return None, None, 4.0, 4.0, 0.85


def decodeNormalForGltf(ddsPath: str):
    """Decode packed _n .dds into standard RGB tangent-space normal converted/<name>_gltf.png."""
    try:
        stem = path.splitext(path.basename(ddsPath))[0]
        dst = str(convertedTexDir(path.dirname(ddsPath)) / (stem + "_gltf.png"))
        if not path.exists(ddsPath):
            return None
        if path.exists(dst) and path.getmtime(dst) >= path.getmtime(ddsPath):
            return dst

        arr = readRgbaImage(ddsPath)
        out = _normalRgbFromArr(arr)
        Image.fromarray(out, "RGB").save(dst, compress_level=1)
        return dst
    except Exception as e:
        print(f"[WARNING] Could not decode normal map {ddsPath}: {e}")
        return None


def decodeNormalForObjSrgb(ddsPath: str):
    """converted/<n>_normal_s.png: <n>_gltf.png pre-encoded for Blender's sRGB reading of OBJ map_Bump."""
    try:
        import numpy as np

        stem = path.splitext(path.basename(ddsPath))[0]
        dst = str(convertedTexDir(path.dirname(ddsPath)) / (stem + "_normal_s.png"))
        src = decodeNormalForGltf(ddsPath)
        if src is None or not path.exists(src):
            return None
        if path.exists(dst) and path.getmtime(dst) >= path.getmtime(src):
            return dst

        with Image.open(src) as img:
            arr = np.asarray(img.convert("RGB"))
        Image.fromarray(np.ascontiguousarray(srgbEncodeU8(arr)), "RGB").save(dst, compress_level=1)
        return dst
    except Exception as e:
        print(f"[WARNING] Could not build the sRGB-encoded normal map of {ddsPath} for the OBJ: {e}")
        return None


def decodeNormalForObj(ddsPath: str):
    """Decode packed _n .dds into uncompressed RGBA converted/<name>_obj.dds for legacy OBJ path."""
    try:
        import numpy as np

        stem = path.splitext(path.basename(ddsPath))[0]
        dst = str(convertedTexDir(path.dirname(ddsPath)) / (stem + "_obj.dds"))
        if not path.exists(ddsPath):
            return None
        if path.exists(dst) and path.getmtime(dst) >= path.getmtime(ddsPath):
            return dst

        arr = readRgbaImage(ddsPath)
        rgb = _normalRgbFromArr(arr)
        out = np.empty(rgb.shape[:2] + (4,), dtype=np.uint8)
        out[..., :3] = rgb
        out[..., 3] = 255

        tmp = dst + ".part"
        Image.fromarray(out, "RGBA").save(tmp, format="DDS")
        os.replace(tmp, dst)
        return dst
    except Exception as e:
        print(f"[WARNING] Could not decode normal map for OBJ {ddsPath}: {e}")
        return None


def glossMetalMaps(arr, label: str = "", smoothScale: float = None):
    """_n texture RGBA array -> (roughness, metalness) uint8 arrays."""
    import numpy as np

    red, blue = arr[..., 0], arr[..., 2]
    scale = GLOSS_SMOOTH_SCALE if smoothScale is None else smoothScale
    smooth = np.clip(red.astype(np.float32) * scale, 0, 255)
    metal = np.clip(blue.astype(np.float32) * GLOSS_METAL_SCALE, 0, 255)
    return (255.0 - smooth + 0.5).astype(np.uint8), (metal + 0.5).astype(np.uint8)


def decodeGlossMetalForObj(ddsPath: str, isGlass: bool = False):
    try:
        import numpy as np

        stem = path.splitext(path.basename(ddsPath))[0]
        outDir = convertedTexDir(path.dirname(ddsPath))
        tag = "_glass" if isGlass else ""
        rough = str(outDir / (stem + tag + objRoughSuffix()))
        metal = str(outDir / (stem + tag + objMetalSuffix()))
        if not path.exists(ddsPath):
            return None

        srcTime = path.getmtime(ddsPath)
        if all(path.exists(p) and path.getmtime(p) >= srcTime for p in (rough, metal)):
            return rough, metal

        arr = readRgbaImage(ddsPath)
        roughArr, metalArr = glossMetalMaps(arr, stem, smoothScale=(1.0 if isGlass else None))
        if OBJ_SRGB_PREENCODE:
            roughArr, metalArr = srgbEncodeU8(roughArr), srgbEncodeU8(metalArr)

        Image.fromarray(np.ascontiguousarray(roughArr), "L").save(rough, compress_level=1)
        Image.fromarray(np.ascontiguousarray(metalArr), "L").save(metal, compress_level=1)
        return rough, metal
    except Exception as e:
        print(f"[WARNING] Could not build the gloss / metal maps of {ddsPath} for the OBJ: {e}")
        return None


def buildObjNormalMaps(
    ddsPath: str,
    withGlossMetal: bool,
    withGlassGloss: bool = False,
    detailNormalPath: str = None,
    detailScale: tuple[float, float] = (4.0, 4.0),
    detailStrength: float = 0.85,
    normalOutStem: str = None,
):
    """Single-read builder for OBJ_SRGB_PREENCODE: writes converted/_normal_s, _rough_s, _metal_s (and optional _glass)."""
    try:
        import numpy as np

        stem = path.splitext(path.basename(ddsPath))[0]
        outDir = convertedTexDir(path.dirname(ddsPath))
        nStem = normalOutStem or stem
        nDst = str(outDir / (nStem + "_normal_s.png"))
        rDst = str(outDir / (stem + objRoughSuffix()))
        mDst = str(outDir / (stem + objMetalSuffix()))
        grDst = str(outDir / (stem + "_glass" + objRoughSuffix()))
        gmDst = str(outDir / (stem + "_glass" + objMetalSuffix()))

        if not path.exists(ddsPath):
            return None

        srcTime = path.getmtime(ddsPath)
        if detailNormalPath and path.exists(detailNormalPath):
            srcTime = max(srcTime, path.getmtime(detailNormalPath))
        needNormal = not (path.exists(nDst) and path.getmtime(nDst) >= srcTime)
        needGloss = withGlossMetal and not all(path.exists(p) and path.getmtime(p) >= srcTime for p in (rDst, mDst))
        needGlassGloss = withGlassGloss and not all(path.exists(p) and path.getmtime(p) >= srcTime for p in (grDst, gmDst))

        if not needNormal and not needGloss and not needGlassGloss:
            return nDst

        arr = readRgbaImage(ddsPath)

        if needNormal:
            if detailNormalPath and path.exists(detailNormalPath):
                detArr = readRgbaImage(detailNormalPath)
                rgb = blendNormalWithDetail(arr, detArr, detailScale[0], detailScale[1], strength=detailStrength)
            else:
                rgb = _normalRgbFromArr(arr)
            Image.fromarray(np.ascontiguousarray(srgbEncodeU8(rgb)), "RGB").save(nDst, compress_level=1)

        if needGloss:
            roughArr, metalArr = glossMetalMaps(arr, stem)
            Image.fromarray(np.ascontiguousarray(srgbEncodeU8(roughArr)), "L").save(rDst, compress_level=1)
            Image.fromarray(np.ascontiguousarray(srgbEncodeU8(metalArr)), "L").save(mDst, compress_level=1)

        if needGlassGloss:
            roughArr, metalArr = glossMetalMaps(arr, stem, smoothScale=1.0)
            Image.fromarray(np.ascontiguousarray(srgbEncodeU8(roughArr)), "L").save(grDst, compress_level=1)
            Image.fromarray(np.ascontiguousarray(srgbEncodeU8(metalArr)), "L").save(gmDst, compress_level=1)

        return nDst
    except Exception as e:
        print(f"[WARNING] Could not build the normal / gloss / metal maps of {ddsPath} for the OBJ: {e}")
        return None


def hasGlossMetal(normalName, cls) -> bool:
    """True when a material's normal map is a War Thunder *_n packed normal+gloss+metal texture."""
    if not normalName:
        return False
    name = str(normalName).split("*")[0].lower()
    if name.endswith(".dds"):
        name = name[:-4]
    return name.endswith("_n")


# --- Multi-camo, net masks, vehicle swaps, and custom skin override state ---

CAMO_CLASS_KEYS = ("tank", "ground", "ship", "boat", "dynamic_masked", "dynamic_painted", "dynamic_camo")
NET_CAMO_BAKE = True
NET_CLASS_KEY = "_net_"
CAMO_CLASS_EXCLUDED = ("aircraft", "cockpit", "building")
OPAQUE_BAKE_FOR_MASK_ALPHA = True

_NET_DIFFUSES = set()
_ALPHA_DIFFUSES = set()
DIAG_LINES = []
NET_NODES = set()
NET_PAINTED_MASKS = {}
NET_ALPHA_CUTOFF = 0.25
NET_MASK_RES = 2048

VEHICLE_TEX_SWAPS = {}
VEHICLE_SWAPS_USED = set()
FIXED_SKIN_OVERLAYS = {}

SKIN_OVERRIDES = {}
SKIN_USED = set()
SKIN_GLTF = [False]
_skinWritten = set()
_ON_SKIN_OVERRIDES_CHANGED = []


def registerSkinOverrideResetHook(fn):
    if fn not in _ON_SKIN_OVERRIDES_CHANGED:
        _ON_SKIN_OVERRIDES_CHANGED.append(fn)


def clearCamoBakeState():
    _NET_DIFFUSES.clear()
    _ALPHA_DIFFUSES.clear()
    NET_PAINTED_MASKS.clear()


def diag(msg):
    DIAG_LINES.append(str(msg))


def setNetNodes(nodes):
    NET_NODES.clear()
    NET_NODES.update({str(n).lower() for n in (nodes or [])})


def setNetPaintedMasks(masks: dict):
    NET_PAINTED_MASKS.clear()
    NET_PAINTED_MASKS.update({str(k).lower(): v for k, v in (masks or {}).items()})


def alphaTestCutoff(material):
    """Alpha-test reference for *atest* materials, or None when not alpha-tested."""
    cls = str(getattr(material, "cls", "") or "").lower()
    if "atest" not in cls:
        return None

    has_explicit = False
    cutoff = 127.0 / 255.0
    try:
        ref = material.getParams().get("atest")
        if ref is not None:
            v = float(ref)
            v = v / 255.0 if v > 1.0 else v
            cutoff = min(max(v, 0.0), 1.0)
            has_explicit = True
    except Exception:
        pass

    # Only fall back to NET_ALPHA_CUTOFF when the material did not specify an explicit `atest` threshold
    # (otherwise e.g. Barracuda nets with atest=128 leak A=64..127 backing grid strings, and atest=20 gets clipped).
    if NET_CLASS_KEY in cls and not has_explicit:
        cutoff = NET_ALPHA_CUTOFF

    return cutoff


def setVehicleTexSwaps(mapping: dict):
    VEHICLE_TEX_SWAPS.clear()
    VEHICLE_SWAPS_USED.clear()
    VEHICLE_TEX_SWAPS.update({str(k).split("*")[0].lower(): str(v) for k, v in (mapping or {}).items() if k and v})


def clearVehicleTexSwaps():
    VEHICLE_TEX_SWAPS.clear()


def setFixedSkinOverlays(mapping: dict):
    FIXED_SKIN_OVERLAYS.clear()
    FIXED_SKIN_OVERLAYS.update({str(k).split("*")[0].lower(): str(v) for k, v in (mapping or {}).items() if k and v})


def swapVehicleTex(tex):
    """Texture the game loads for `tex` on the current vehicle (unchanged when not swapped)."""
    if not VEHICLE_TEX_SWAPS or not tex or not isinstance(tex, str):
        return tex

    base = tex.split("*")[0]
    new = VEHICLE_TEX_SWAPS.get(base.lower())
    if new is None:
        return tex

    VEHICLE_SWAPS_USED.add((base, new.split("*")[0]))
    return new if ("*" in new or "*" not in tex) else new + "*"


def setSkinOverrides(mapping: dict, gltf: bool = False):
    SKIN_GLTF[0] = bool(gltf)
    SKIN_OVERRIDES.clear()
    SKIN_USED.clear()
    _skinWritten.clear()
    SKIN_OVERRIDES.update({str(k).lower(): str(v) for k, v in (mapping or {}).items()})
    for _fn in _ON_SKIN_OVERRIDES_CHANGED:
        try:
            _fn()
        except Exception:
            pass


def clearSkinOverrides():
    SKIN_OVERRIDES.clear()
    _skinWritten.clear()
    for _fn in _ON_SKIN_OVERRIDES_CHANGED:
        try:
            _fn()
        except Exception:
            pass


def skinOverride(name):
    if not SKIN_OVERRIDES or not name:
        return None
    return SKIN_OVERRIDES.get(str(name).split("*")[0].lower())


def _loadSkinRgba(src: str):
    """Load a custom skin picture (.tga/.png/.dds/...) as an (h, w, 4) uint8 RGBA ndarray."""
    import numpy as np

    if str(src).lower().endswith(".dds"):
        tmp = tempfile.mkdtemp(prefix="wtskin_")
        try:
            arr = _loadDdsArray(str(src), tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        if arr is None:
            raise RuntimeError(f"could not decode {path.basename(src)}")
        return np.array(arr, dtype=np.uint8)

    with Image.open(src) as im:
        return np.array(im.convert("RGBA"), dtype=np.uint8)


_NON_CAMO_TEX_SUFFIXES = (
    "_n",
    "_n_dmg",
    "_dmg_n",
    "_normal",
    "_bump",
    "_ao",
    "_ao_dmg",
    "_dmg_ao",
    "_m",
    "_r",
    "_s",
)


def _isNonCamoTexture(tex_name: str, mat_normal_low: str | None = None) -> bool:
    """True when `tex_name` is a normal/bump/AO/mask/roughness/specular map and never a diffuse camo."""
    stem = _cleanTexStem(tex_name)
    if not stem:
        return True
    low = stem.lower()
    if mat_normal_low and low == mat_normal_low:
        return True
    return low.endswith(_NON_CAMO_TEX_SUFFIXES)


def isCamoClass(cls) -> bool:
    cls = str(cls).lower()
    if NET_CLASS_KEY in cls and not NET_CAMO_BAKE:
        return False
    return any(k in cls for k in CAMO_CLASS_KEYS) and not any(x in cls for x in CAMO_CLASS_EXCLUDED)


def getCamoPair(material):
    """(diffuse, camo) as clean texture names; camo is None when the material has no camo texture."""
    diffuse = material.diffuse
    if diffuse is None:
        return None, None

    diffuse = str(diffuse).split("*")[0]
    camo = None
    _cls = str(getattr(material, "cls", "") or "").lower()

    if "atest" in _cls or "alpha_blend" in _cls:
        _ALPHA_DIFFUSES.add(diffuse.lower())

    if skinOverride(diffuse) is not None:
        return diffuse, None

    if isCamoClass(material.cls):
        raw_norm = getattr(material, "normal", None)
        norm_low = (_cleanTexStem(raw_norm) or "").lower() or None
        is_chrome_bump = "chrome_bump" in _cls
        for idx, slot in enumerate(material.getTextureSlots()):
            if idx == 0 or not slot:
                continue
            if idx == 2 or (is_chrome_bump and idx == 4):
                continue
            clean_slot = _cleanTexStem(slot)
            if not clean_slot or "camo" not in clean_slot.lower():
                continue
            if _isNonCamoTexture(clean_slot, norm_low):
                continue
            camo = clean_slot
            break
        if camo and NET_CLASS_KEY in _cls:
            _NET_DIFFUSES.add(diffuse.lower())

    return diffuse, camo


def bakedDiffuseName(diffuse: str, camo: str = None, detail_c: str = None) -> str:
    name = f"{diffuse}__{camo}" if camo else diffuse
    return f"{name}__{detail_c}" if detail_c else name


def buildNetPaintedMasks(mdl):
    """{lower-case net diffuse: bool mask} of UV texels used only by ordinary (non-net) meshes."""
    import numpy as np
    from PIL import ImageDraw

    pairs, byName = {}, {}
    for idx, m in enumerate(getattr(mdl, "materials", None) or []):
        if NET_CLASS_KEY not in str(getattr(m, "cls", "") or "").lower():
            continue
        diffuse, camo = getCamoPair(m)
        if diffuse and camo:
            pairs[idx] = diffuse
            byName.setdefault(m.getName(), diffuse)

    if not pairs:
        return {}

    layers = {}
    for obj in mdl:
        faces = obj.faces
        nFaces = len(faces)
        if nFaces == 0 or not obj.materials:
            continue

        name = obj.name.lower()
        isNet = (name in NET_NODES) if NET_NODES else (bool(getattr(obj, "skinned", False)) or "net" in name)
        starts = sorted(obj.materials.keys())
        ids = getattr(obj, "material_ids", {})

        for i, first in enumerate(starts):
            end = min(starts[i + 1] if i + 1 < len(starts) else nFaces, nFaces)
            if end <= first:
                continue

            mid = ids.get(first)
            diffuse = pairs.get(mid) if mid is not None else None
            if diffuse is None:
                diffuse = byName.get(obj.materials.get(first))
            if diffuse is None:
                continue

            key = str(diffuse).lower()
            if key not in layers:
                ni = Image.new("L", (NET_MASK_RES, NET_MASK_RES), 0)
                oi = Image.new("L", (NET_MASK_RES, NET_MASK_RES), 0)
                layers[key] = [ni, oi, ImageDraw.Draw(ni), ImageDraw.Draw(oi)]

            draw = layers[key][2 if isNet else 3]
            for f in faces[first:end]:
                pts = []
                for vId in f:
                    uv = mdl.getUV(int(vId))
                    pts.append((float(uv[0]), 1.0 - float(uv[1])))
                ou = math.floor(min(p[0] for p in pts) + 1e-6)
                ov = math.floor(min(p[1] for p in pts) + 1e-6)
                draw.polygon(
                    [((p[0] - ou) * (NET_MASK_RES - 1), (p[1] - ov) * (NET_MASK_RES - 1)) for p in pts],
                    fill=255,
                    outline=255,
                )

    masks = {}
    for key, (ni, oi, _a, _b) in layers.items():
        net = np.asarray(ni) > 0
        ordinary = (np.asarray(oi) > 0) & ~net
        if ordinary.any():
            masks[key] = ordinary
    return masks


def _bakeNetColour(baseRgb, alpha, camoTiled):
    """Shade a camouflage net using the vehicle camo gently modulated by the fabric's relative luminance.
    Normalizes against the visible-pixel 75th percentile with soft square-root compression so bright
    highlights/cords in the source atlas never blow out to white and dark creases keep natural contrast."""
    import numpy as np

    h, w = alpha.shape
    lum = (
        baseRgb[..., 0].astype(np.float32) * 0.299
        + baseRgb[..., 1].astype(np.float32) * 0.587
        + baseRgb[..., 2].astype(np.float32) * 0.114
    )
    vis = alpha >= 64
    if vis.any():
        ref = float(np.percentile(lum[vis], 75))
    else:
        ref = float(lum.mean())
    inv_ref = 1.0 / max(ref, 1.0)

    out = np.empty((h, w, 3), np.uint8)
    step = 512

    for y in range(0, h, step):
        camo = camoTiled[y:y + step].astype(np.float32)
        rel = np.clip(lum[y:y + step] * inv_ref, 0.0, 2.0)
        factor = np.clip(0.42 + 0.58 * np.sqrt(rel), 0.35, 1.20)[..., None]
        out[y:y + step] = np.clip(camo * factor + 0.5, 0, 255).astype(np.uint8)

    return out


def _linearBlendRgbU8(fg_rgb, bg_rgb, alpha_u8):
    """Linear-space alpha blend of two sRGB uint8 RGB images: fg * a + bg * (1 - a) -> sRGB uint8."""
    import numpy as np

    a = alpha_u8.astype(np.float32)[..., None] * (1.0 / 255.0)
    out_lin = srgbDecodeU8ToLinearF32(fg_rgb) * a + srgbDecodeU8ToLinearF32(bg_rgb) * (1.0 - a)
    return linearF32ToSrgbU8(out_lin)


def bakeCamoPairs(texturesDir: str, pairs: dict, detailSpecs: dict = None, outExt: str = ".png", outDir: str = None):
    """pairs = {bakedName: (diffuse, camo)}. Writes <outDir or textures/converted>/<bakedName><outExt> (linear-space blend, parallel)."""
    from concurrent.futures import ThreadPoolExecutor
    import threading
    import numpy as np

    detailSpecs = detailSpecs or {}
    targetDir = Path(outDir) if outDir else convertedTexDir(texturesDir)
    targetDir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        cacheLock = threading.Lock()
        baseCache = {}
        camoCache = {}
        tileCache = {}
        detailCache = {}

        def _load_dds_isolated(dds_path: str):
            call_tmp = tempfile.mkdtemp(dir=tmp)
            try:
                return _loadDdsArray(dds_path, call_tmp)
            finally:
                shutil.rmtree(call_tmp, ignore_errors=True)

        def _bake_one(item):
            bakedName, (diffuse, camo) = item
            baseDds = path.join(texturesDir, diffuse + ".dds")
            camoDds = path.join(texturesDir, camo + ".dds")

            if not path.exists(baseDds) or not path.exists(camoDds):
                print(f"[WARNING] Camo bake skipped for {bakedName}: missing {diffuse}.dds or {camo}.dds")
                return

            with cacheLock:
                base = baseCache.get(diffuse, False)
            if base is False:
                arr = _load_dds_isolated(baseDds)
                base = None if arr is None else (arr[..., :3], arr[..., 3])
                with cacheLock:
                    baseCache[diffuse] = base

            with cacheLock:
                camoArr = camoCache.get(camo, False)
            if camoArr is False:
                arr = _load_dds_isolated(camoDds)
                camoArr = None if arr is None else np.ascontiguousarray(arr[..., :3])
                with cacheLock:
                    camoCache[camo] = camoArr

            if base is None or camoArr is None:
                print(f"[WARNING] Camo bake skipped for {bakedName}: could not decode textures")
                return

            baseRgb, alpha = base
            h, w = alpha.shape
            ch, cw = camoArr.shape[:2]

            key = (camo, w, h)
            with cacheLock:
                tiled = tileCache.get(key)
            if tiled is None:
                reps = (-(-h // ch), -(-w // cw), 1)
                tiled = np.tile(camoArr, reps)[:h, :w]
                with cacheLock:
                    tileCache[key] = tiled

            if NET_CAMO_BAKE and diffuse.lower() in _NET_DIFFUSES:
                out = _bakeNetColour(baseRgb, alpha, tiled)
                ordinary = NET_PAINTED_MASKS.get(diffuse.lower())
                if ordinary is not None:
                    sel = np.asarray(Image.fromarray(ordinary.astype(np.uint8) * 255).resize((w, h), Image.NEAREST)) > 0
                    painted = _linearBlendRgbU8(tiled, baseRgb, alpha)
                    out[sel] = painted[sel]
            else:
                a = alpha.astype(np.float32)[..., None] * (1.0 / 255.0)
                out_lin = srgbDecodeU8ToLinearF32(tiled) * a + srgbDecodeU8ToLinearF32(baseRgb) * (1.0 - a)

                skinName = FIXED_SKIN_OVERLAYS.get(diffuse.lower())
                if skinName:
                    skinName = skinName.split("*")[0]
                    skinDds = path.join(texturesDir, skinName + ".dds")
                    skinArr = _load_dds_isolated(skinDds) if path.exists(skinDds) else None
                    if skinArr is None:
                        print(f"[WARNING] Fixed skin {skinName} not available for {bakedName}: the normal camo bake is kept")
                    else:
                        if skinArr.shape[0] != h or skinArr.shape[1] != w:
                            skinArr = np.asarray(Image.fromarray(np.ascontiguousarray(skinArr), "RGBA").resize((w, h), Image.BILINEAR))
                        sa = skinArr[..., 3:4].astype(np.float32) * (1.0 / 255.0)
                        out_lin = srgbDecodeU8ToLinearF32(skinArr[..., :3]) * sa + out_lin * (1.0 - sa)

                detSpec = detailSpecs.get(bakedName)
                if detSpec:
                    detName, dsx, dsy = detSpec
                    detDds = path.join(texturesDir, detName + ".dds")
                    with cacheLock:
                        detRgb = detailCache.get(detName, False)
                    if detRgb is False:
                        dArr = _load_dds_isolated(detDds) if path.exists(detDds) else None
                        detRgb = None if dArr is None else np.ascontiguousarray(dArr[..., :3])
                        with cacheLock:
                            detailCache[detName] = detRgb
                    if detRgb is not None:
                        detTiled = _tileArrayToShape(detRgb, h, w, dsx, dsy)
                        factor = np.clip(detTiled.astype(np.float32) * (2.0 / 255.0), 0.5, 1.5)
                        out_lin = np.clip(out_lin * factor, 0.0, 1.0)

                out = linearF32ToSrgbU8(out_lin)

            keepAlpha = int(alpha.min()) < 255
            if keepAlpha and OPAQUE_BAKE_FOR_MASK_ALPHA and diffuse.lower() not in _ALPHA_DIFFUSES and diffuse.lower() not in _NET_DIFFUSES:
                keepAlpha = False

            composite = Image.fromarray(np.dstack((out, alpha)), "RGBA") if keepAlpha else Image.fromarray(out, "RGB")

            ext = outExt.lower() if outExt.startswith(".") else "." + outExt.lower()
            outPath = str(targetDir / (bakedName + ext))
            # Clean any stale counterpart (.dds vs .png) in both targetDir and legacy root texturesDir
            for d_clean in (targetDir, Path(texturesDir)):
                for stale_ext in (".dds", ".png"):
                    stale = d_clean / (bakedName + stale_ext)
                    if stale.exists():
                        try:
                            stale.unlink()
                        except OSError:
                            pass

            if ext == ".png":
                composite.save(outPath, format="PNG", compress_level=1)
            else:
                composite.save(outPath, format="DDS")

        items = list(pairs.items())
        if len(items) <= 1:
            for it in items:
                _bake_one(it)
        else:
            workers = max(1, min(4, os.cpu_count() or 2))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(_bake_one, items))
