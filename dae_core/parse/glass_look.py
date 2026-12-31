"""Shared glass appearance solver and opaque OBJ diffuse helper for GLB and OBJ exporters.

Handles every Dagor glass class:
  1. Textured glass (dynamic_pbr_glass, dynamic_masked_glass_chrome, dynamic_simple_glass, glass_crack):
     uses real t0 diffuse + alpha (BLEND when alpha < 255, OPAQUE when opaque DXT1 / *_no_alpha) and t2 _n gloss/metal.
  2. Untextured glass with t3 coating LUT (dynamic_glass_chrome + golden_coating / brown_coating / rainbow_* / mirror_*):
     samples the 512x16 coating .dds LUT to derive tint, opacity, metallic sheen, and specular highlight colour.
  3. Untextured plain / tinted glass (dynamic_glass_chrome, dynamic_glass_tone, dynamic_opaque_glass):
     preserves diff colour and usable glass opacity.
"""

from os import path
from PIL import Image

try:
    from parse.dds_io import readDdsRgba, srgbToLinear
except ImportError:
    from dds_io import readDdsRgba, srgbToLinear

OBJ_GLASS_TINT = (0.72, 0.80, 0.86)
OBJ_GLASS_ALPHA_SCALE = 0.6
OBJ_GLASS_ALPHA_MIN = 0.16
OBJ_GLASS_CLEAR_ALPHA = 0.17
OBJ_GLASS_CLEAR_MIN = 0.55
OBJ_GLASS_NS = 900.0


def _cleanTexStem(raw) -> str | None:
    if not raw:
        return None
    s = str(raw).strip().replace("\\", "/").split("/")[-1].split("*")[0]
    if s.lower().endswith(".dds"):
        s = s[:-4]
    return s or None


def _readTexRgba(texDir: str, stem: str):
    """Read <texDir>/<stem>.dds (or .png) as uint8 (H, W, 4) array, or None."""
    if not texDir or not stem:
        return None
    for ext in (".dds", ".png"):
        p = path.join(texDir, stem + ext)
        if path.exists(p):
            if ext == ".dds":
                arr = readDdsRgba(p)
                if arr is not None:
                    return arr
            try:
                import numpy as np

                with Image.open(p) as im:
                    return np.asarray(im.convert("RGBA"))
            except Exception:
                return None
    return None


def inspectDiffuseAlpha(texDir: str, diffuseName: str) -> tuple[int, int] | None:
    """Return (min_alpha, max_alpha) in 0..255 of a diffuse texture, or None if unavailable."""
    arr = _readTexRgba(texDir, _cleanTexStem(diffuseName))
    if arr is None:
        return None
    a = arr[..., 3]
    return int(a.min()), int(a.max())


def sampleCoatingLut(texDir: str, slotName: str) -> dict | None:
    """Sample a War Thunder 1D Fresnel glass coating LUT (slot t3, e.g. golden_coating.dds).

    Computes the alpha-weighted mean RGB across the full LUT directly from pixel values (no
    name-based band guessing), so single-hue coatings (golden/brown/black) keep their exact
    tint while thin-film rainbow LUTs naturally integrate to their real neutral-cool appearance.
    """
    stem = _cleanTexStem(slotName)
    arr = _readTexRgba(texDir, stem)
    if arr is None:
        return None
    import numpy as np

    h, w = arr.shape[:2]
    row = arr[h // 2].astype(np.float32) / 255.0
    a = row[:, 3]
    a_min = float(a.min())
    a_front = float(a[0])
    a_mid = float(a[int(w * 0.33):max(int(w * 0.33) + 1, int(w * 0.67))].mean())
    a_edge = float(a[-1])

    w_sum = float(a.sum())
    if w_sum > 1e-6:
        rgb = (row[:, :3] * a[:, None]).sum(axis=0) / w_sum
    else:
        rgb = row[:, :3].mean(axis=0)
    return {
        "stem": stem,
        "rgb": (float(rgb[0]), float(rgb[1]), float(rgb[2])),
        "a_min": a_min,
        "a_front": a_front,
        "a_mid": a_mid,
        "a_edge": a_edge,
    }


def computeGlassLook(mat, texDir: str = None) -> dict:
    """Unified glass descriptor used by both GLB and OBJ exporters."""
    cls = str(getattr(mat, "cls", "") or "").lower()
    params = mat.getParams() if hasattr(mat, "getParams") else {}
    slots = (
        list(mat.getTextureSlots())
        if hasattr(mat, "getTextureSlots")
        else list(getattr(mat, "textures", None) or [])
    )
    diffuse = getattr(mat, "diffuse", None) or (slots[0] if slots and slots[0] else None)
    diff_stem = _cleanTexStem(diffuse)

    # 1. Textured glass
    if diff_stem:
        is_opaque = "no_alpha" in diff_stem.lower()
        if not is_opaque and texDir:
            ar = inspectDiffuseAlpha(texDir, diff_stem)
            if ar is not None and ar[0] >= 250:
                is_opaque = True
        return {
            "textured": True,
            "alpha_mode": "OPAQUE" if is_opaque else "BLEND",
            "srgb": (1.0, 1.0, 1.0),
            "linear": (1.0, 1.0, 1.0),
            "alpha": 1.0,
            "metallic": 0.0,
            "roughness": 0.06,
            "ior": 1.5,
            "specular_linear": None,
            "has_coating": False,
        }

    # 2. Untextured opaque glass
    if "opaque_glass" in cls:
        srgb = (0.10, 0.12, 0.14)
        return {
            "textured": False,
            "alpha_mode": "OPAQUE",
            "srgb": srgb,
            "linear": tuple(srgbToLinear(c) for c in srgb),
            "alpha": 1.0,
            "metallic": 0.15,
            "roughness": 0.05,
            "ior": 1.52,
            "specular_linear": None,
            "has_coating": False,
        }

    try:
        has_op = "opacity" in params
        opacity = float(params.get("opacity", 0.5))
    except (TypeError, ValueError):
        has_op = False
        opacity = 0.5

    diff = tuple(getattr(mat, "diff", None) or (0.0, 0.0, 0.0, 1.0))
    has_diff = sum(diff[:3]) > 1e-6
    t3 = slots[3] if len(slots) > 3 and slots[3] else None
    coat = sampleCoatingLut(texDir, t3) if (t3 and texDir) else None

    # 2a. Coated glass (slot t3 = *_coating.dds)
    if coat is not None:
        cr, cg, cb = coat["rgb"]
        if has_diff:
            dr, dg, db = float(diff[0]), float(diff[1]), float(diff[2])
            cr, cg, cb = 0.5 * (cr + dr), 0.5 * (cg + dg), 0.5 * (cb + db)
        is_mirror = (coat["a_min"] >= 0.85) or ("mirror" in (coat["stem"] or "").lower())
        is_clear_coat = min(cr, cg, cb) >= 0.90 and coat["a_front"] < 0.06

        if is_mirror:
            srgb = (cr, cg, cb)
            opaque = (coat["a_min"] >= 0.85) or (opacity >= 0.90)
            return {
                "textured": False,
                "alpha_mode": "OPAQUE" if opaque else "BLEND",
                "srgb": srgb,
                "linear": tuple(srgbToLinear(c) for c in srgb),
                "alpha": 1.0 if opaque else max(opacity, 0.75),
                "metallic": 0.85,
                "roughness": 0.05,
                "ior": 1.52,
                "specular_linear": tuple(srgbToLinear(c) for c in srgb),
                "has_coating": True,
            }

        if is_clear_coat:
            srgb = OBJ_GLASS_TINT
            alpha = max(min(opacity, 0.35), 0.16)
            return {
                "textured": False,
                "alpha_mode": "BLEND",
                "srgb": srgb,
                "linear": tuple(srgbToLinear(c) for c in srgb),
                "alpha": alpha,
                "metallic": 0.05,
                "roughness": 0.04,
                "ior": 1.52,
                "specular_linear": None,
                "has_coating": True,
            }

        spec_lin = (srgbToLinear(cr), srgbToLinear(cg), srgbToLinear(cb))
        base_srgb = (cr * 0.46, cg * 0.43, cb * 0.36)
        base_lin = (srgbToLinear(base_srgb[0]), srgbToLinear(base_srgb[1]), srgbToLinear(base_srgb[2]))
        coat_alpha = coat["a_mid"] * 0.85 + coat["a_edge"] * 0.20
        alpha = max(opacity, min(0.85, max(0.20, coat_alpha)))
        metallic = min(0.40, max(0.15, coat["a_edge"] * 0.35))
        return {
            "textured": False,
            "alpha_mode": "BLEND",
            "srgb": base_srgb,
            "linear": base_lin,
            "alpha": alpha,
            "metallic": metallic,
            "roughness": 0.04,
            "ior": 1.52,
            "specular_linear": spec_lin,
            "has_coating": True,
        }

    # 2b. Plain untextured glass
    if has_diff:
        srgb = (float(diff[0]), float(diff[1]), float(diff[2]))
        if "glass_tone" in cls and not has_op:
            alpha = 0.28
        elif min(srgb) >= OBJ_GLASS_CLEAR_MIN:
            alpha = max(opacity, 0.16)
        else:
            alpha = max(opacity, 0.28)
        metallic = 0.05
    else:
        srgb = OBJ_GLASS_TINT
        alpha = max(min(opacity, 0.35), 0.16)
        metallic = 0.05

    return {
        "textured": False,
        "alpha_mode": "BLEND",
        "srgb": srgb,
        "linear": tuple(srgbToLinear(c) for c in srgb),
        "alpha": alpha,
        "metallic": metallic,
        "roughness": 0.04,
        "ior": 1.52,
        "specular_linear": None,
        "has_coating": False,
    }


def makeOpaqueDiffuseForObj(ddsPath: str) -> str | None:
    """For an opaque OBJ material whose unbaked diffuse .dds has alpha < 255, write an RGB-only
    PNG (converted/<stem>_opaque.png) so Blender's Straight-alpha loader never multiplies alpha==0
    reflector pixels to pitch black. Returns relative path under textures/ or None if already opaque."""
    try:
        if not ddsPath or not path.exists(ddsPath):
            return None
        try:
            from parse.tex_bake import CONVERTED_SUBDIR, convertedTexDir
        except ImportError:
            from tex_bake import CONVERTED_SUBDIR, convertedTexDir

        stem = path.splitext(path.basename(ddsPath))[0]
        dst = str(convertedTexDir(path.dirname(ddsPath)) / (stem + "_opaque.png"))
        rel = f"{CONVERTED_SUBDIR}/{stem}_opaque.png"
        if path.exists(dst) and path.getmtime(dst) >= path.getmtime(ddsPath):
            return rel

        import numpy as np

        arr = readDdsRgba(ddsPath)
        if arr is None:
            with Image.open(ddsPath) as im:
                arr = np.asarray(im.convert("RGBA"))
        if int(arr[..., 3].min()) >= 255:
            return None
        Image.fromarray(np.ascontiguousarray(arr[..., :3]), "RGB").save(dst, compress_level=1)
        return rel
    except Exception as e:
        print(f"[WARNING] Could not build opaque OBJ diffuse for {ddsPath}: {e}")
        return None
