"""Parallel texture extraction, glTF normal+MR single-pass decoding, and multi-pair camo baking.

One shared parallel engine used by both OBJ and GLB export paths so thread-pool sizing,
deduplication, and error reporting live in one place.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from os import makedirs, path
from pathlib import Path
import threading

from PIL import Image

try:
    from parse.dds_io import readRgbaImage
    from parse.tex_bake import _normalRgbFromArr, glossMetalMaps, swapVehicleTex
except ImportError:
    from dds_io import readRgbaImage
    from tex_bake import _normalRgbFromArr, glossMetalMaps, swapVehicleTex

_EXPORT_LOCK = threading.Lock()


def _worker_count(cap: int = 6) -> int:
    return max(1, min(cap, os.cpu_count() or 4))


def export_model_textures_parallel(
    materials,
    output: str,
    force_convert: bool = False,
    texture_paths=None,
    skip_fx: bool = False,
    derive_mode: str | None = None,
) -> None:
    """Extract & convert all unique textures across `materials` in parallel.

    When `derive_mode` is 'gltf' or 'obj', each worker immediately derives normal + gloss/metal PNGs
    for *_n textures right after extracting the .dds, overlapping PNG encoding with both sibling
    textures and main-thread LOD geometry building.
    """
    if not materials:
        return

    outpath = path.join(output, "textures")
    makedirs(outpath, exist_ok=True)

    fx_re = None
    if skip_fx:
        try:
            from parse.fx_strip import FX_MAT_RE

            fx_re = FX_MAT_RE
        except Exception:
            fx_re = None

    # Track per-_n texture glass vs standard gloss requirements so shared _n maps get both variants
    norm_flags: dict[str, tuple[bool, bool]] = {}  # lower stem -> (need_std, need_glass)
    if derive_mode in ("gltf", "obj"):
        for mat in materials:
            if fx_re is not None and fx_re.search(str(mat.getName() if hasattr(mat, "getName") else "")):
                continue
            raw_n = getattr(mat, "normal", None)
            if not raw_n:
                continue
            n_stem = str(raw_n).split("*")[0]
            if n_stem.lower().endswith(".dds"):
                n_stem = n_stem[:-4]
            if not n_stem:
                continue
            is_glass = "glass" in str(getattr(mat, "cls", "") or "").lower()
            is_n_pack = n_stem.lower().endswith("_n")
            prev_std, prev_glass = norm_flags.get(n_stem.lower(), (False, False))
            norm_flags[n_stem.lower()] = (
                prev_std or (is_n_pack and not is_glass),
                prev_glass or (is_n_pack and is_glass),
            )

    # Deduplicate work items up front on the calling thread (deterministic, no race on material state)
    tasks: list[tuple[object, str, str | None]] = []
    seen: set[str] = set()

    for mat in materials:
        if fx_re is not None and fx_re.search(str(mat.getName() if hasattr(mat, "getName") else "")):
            continue
        all_texs = list(mat.textures)
        for slot in (mat.getTextureSlots() if hasattr(mat, "getTextureSlots") else ()):
            if slot and slot not in all_texs:
                all_texs.append(slot)
        params = mat.getParams()
        for key in ("t0", "t1", "t2", "t3", "camo_tex"):
            val = swapVehicleTex(params.get(key))
            if isinstance(val, str) and val and val not in all_texs:
                all_texs.append(val)

        for tex in all_texs:
            if mat.skipsCamoTexture(tex):
                continue

            for i in range(2):
                if i == 0:
                    texN = mat.checkModifiedName(mat.getTexFileName(tex), texture_paths)
                    if texN == tex:
                        continue
                else:
                    texN = None

                dedupe_key = texN or mat.getTexFileName(tex)
                if dedupe_key in seen:
                    continue
                seen.add(dedupe_key)
                tasks.append((mat, tex, texN))

    if not tasks:
        return

    # Sort largest / _n textures first so 4096x4096 normal maps start immediately instead of trailing at the end
    from parse.dds_io import DDSx
    from util.assetcacher import AssetCacher

    def _task_priority(item):
        stem = str(item[1]).split("*")[0]
        ddsx = AssetCacher.getCachedAsset(DDSx, stem)
        px = max((d.getPixelCnt() for d in ddsx), default=0) if ddsx else 0
        return (-px, 0 if stem.lower().endswith("_n") else 1)

    tasks.sort(key=_task_priority)

    def _run_one(item):
        mat, tex, texN = item
        try:
            mat.exportTexture(tex, output, force_convert, texture_paths, texN)
            if derive_mode:
                stem = str(tex).split("*")[0]
                if stem.lower().endswith(".dds"):
                    stem = stem[:-4]
                if texN not in (None, stem):
                    return
                flags = norm_flags.get(stem.lower())
                if flags is not None:
                    dds_p = Path(outpath) / f"{stem}.dds"
                    if dds_p.exists():
                        need_std, need_glass = flags
                        if derive_mode == "gltf":
                            build_gltf_normal_and_mr(dds_p, True, need_std, need_glass)
                        elif derive_mode == "obj":
                            try:
                                from parse.tex_bake import OBJ_SRGB_PREENCODE, buildObjNormalMaps
                            except ImportError:
                                from tex_bake import OBJ_SRGB_PREENCODE, buildObjNormalMaps
                            if OBJ_SRGB_PREENCODE:
                                buildObjNormalMaps(str(dds_p), need_std, need_glass)
        except Exception as e:
            print(f"[WARNING] Failed to export texture {tex}: {e}")

    if len(tasks) == 1:
        _run_one(tasks[0])
        return

    with ThreadPoolExecutor(max_workers=_worker_count(4)) as pool:
        list(pool.map(_run_one, tasks))


def build_gltf_normal_and_mr(
    src: Path,
    need_normal: bool,
    need_mr: bool,
    need_glass_mr: bool,
    flip_g: bool = False,
) -> tuple[str | None, str | None, str | None]:
    """Read a War Thunder _n.dds ONCE and write <n>_gltf.png, <n>_mr.png, and/or <n>_glass_mr.png."""
    import numpy as np

    if not src.exists():
        return None, None, None

    src_mtime = src.stat().st_mtime
    n_dst = src.with_name(src.stem + "_gltf.png")
    mr_dst = src.with_name(src.stem + "_mr.png")
    gmr_dst = src.with_name(src.stem + "_glass_mr.png")

    do_n = need_normal and not n_dst.exists()
    do_mr = need_mr and not (mr_dst.exists() and mr_dst.stat().st_mtime >= src_mtime)
    do_gmr = need_glass_mr and not (gmr_dst.exists() and gmr_dst.stat().st_mtime >= src_mtime)

    if do_n or do_mr or do_gmr:
        try:
            arr = readRgbaImage(str(src))
        except Exception:
            arr = None

        if arr is not None:
            if do_n:
                try:
                    rgb = _normalRgbFromArr(arr, flip_g=flip_g)
                    Image.fromarray(rgb, "RGB").save(n_dst, compress_level=1)
                except Exception:
                    pass
            if do_mr:
                try:
                    out = np.empty(arr.shape[:2] + (3,), dtype=np.uint8)
                    out[..., 0] = 255
                    out[..., 1], out[..., 2] = glossMetalMaps(arr, src.stem, smoothScale=None)
                    Image.fromarray(out, "RGB").save(mr_dst, compress_level=1)
                except Exception as e:
                    print(f"[skin] WARNING gloss / metal map of {src.name} not built: {type(e).__name__}: {e}")
            if do_gmr:
                try:
                    out = np.empty(arr.shape[:2] + (3,), dtype=np.uint8)
                    out[..., 0] = 255
                    out[..., 1], out[..., 2] = glossMetalMaps(arr, src.stem, smoothScale=1.0)
                    Image.fromarray(out, "RGB").save(gmr_dst, compress_level=1)
                except Exception as e:
                    print(f"[skin] WARNING glass gloss / metal map of {src.name} not built: {type(e).__name__}: {e}")

    return (
        n_dst.name if (need_normal and n_dst.exists()) else None,
        mr_dst.name if (need_mr and mr_dst.exists()) else None,
        gmr_dst.name if (need_glass_mr and gmr_dst.exists()) else None,
    )


def build_gltf_maps_parallel(
    jobs: dict[Path, tuple[bool, bool, bool]],
    flip_g: bool = False,
) -> dict[Path, tuple[str | None, str | None, str | None]]:
    """Build glTF normal + metallicRoughness PNGs across all unique _n maps concurrently."""
    if not jobs:
        return {}
    items = list(jobs.items())
    if len(items) == 1:
        p, flags = items[0]
        return {p: build_gltf_normal_and_mr(p, flags[0], flags[1], flags[2], flip_g=flip_g)}

    def _work(kv):
        p, (need_n, need_mr, need_gmr) = kv
        return p, build_gltf_normal_and_mr(p, need_n, need_mr, need_gmr, flip_g=flip_g)

    with ThreadPoolExecutor(max_workers=_worker_count(4)) as pool:
        return dict(pool.map(_work, items))
