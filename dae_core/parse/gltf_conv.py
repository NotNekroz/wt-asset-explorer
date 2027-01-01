"""glTF 2.0 / GLB converter for War Thunder models."""

from __future__ import annotations

from itertools import chain
import math
import os
from pathlib import Path
from urllib.parse import quote

import numpy as np
from pygltflib import (
    ARRAY_BUFFER,
    ELEMENT_ARRAY_BUFFER,
    FLOAT,
    GLTF2,
    UNSIGNED_INT,
    UNSIGNED_SHORT,
    Accessor,
    Attributes,
    Buffer,
    BufferView,
    Image,
    Material,
    Mesh,
    Node,
    OcclusionTextureInfo,
    PbrMetallicRoughness,
    Primitive,
    Scene,
    Skin,
    Texture,
    TextureInfo,
    NormalMaterialTexture,
)

from parse.dds_io import readRgbaImage
from parse.glass_look import computeGlassLook
from parse.smooth_normals import smooth_normals
from parse.tex_bake import (
    CONVERTED_SUBDIR,
    NET_ALPHA_CUTOFF,
    NET_MASK_RES,
    NET_NODES,
    _normalRgbFromArr,
    alphaTestCutoff,
    bakeCamoPairs,
    bakedDiffuseName,
    convertedRelPath,
    convertedTexDir,
    getCamoPair,
    getMaterialAoTex,
    getMaterialDetailMaps,
    glossMetalMaps,
    setNetPaintedMasks,
)


def _say(msg: str) -> None:
    """Console line in the app's own log format when available, plain print otherwise."""
    try:
        import util.log as _log

        _log.log(msg)
    except Exception:
        print(msg)


# Skinned meshes whose vertices are already stored in model-root space.
# They must NOT be multiplied by any bone matrix and must NOT hang under a bone.
ROOT_SPACE_SKINNED_MESHES = ("track_l", "track_r")

# Texture lookup configuration
IMAGE_EXTS = (".png", ".dds", ".tga")
NORMAL_FLIP_G = False
MIRROR_Z_ROOT = True
BASE_COLOR_SUFFIXES = ("", "_c", "_d", "_albedo")
NORMAL_SUFFIXES = ("_n", "_normal")
KNOWN_SUFFIXES = ("_albedo", "_normal", "_c", "_d", "_n", "_ao")


def normalize_tex_name(raw) -> str:
    """'camo/tank_tex.tga' -> 'tank_tex'; also drops WT's trailing '*' marker."""
    name = str(raw).strip().replace("\\", "/").rstrip("*")
    name = name.split("/")[-1]
    stem, ext = os.path.splitext(name)
    return stem if ext.lower() in IMAGE_EXTS + (".jpg", ".jpeg", ".bmp") else name


def strip_known_suffix(stem: str) -> str:
    low = stem.lower()
    for suf in KNOWN_SUFFIXES:
        if low.endswith(suf):
            return stem[: -len(suf)]
    return stem


def make_gltf_normal(src: Path) -> str | None:
    """Decode War Thunder DXT5nm-style _n normal (X in alpha, Y in green) into RGB converted/<n>_gltf.png."""
    try:
        from PIL import Image as PILImage

        dst = convertedTexDir(src.parent) / (src.stem + "_gltf.png")
        if dst.exists():
            return convertedRelPath(dst.name)
        arr = readRgbaImage(str(src))
        out = _normalRgbFromArr(arr, flip_g=NORMAL_FLIP_G)
        PILImage.fromarray(out, "RGB").save(dst, compress_level=1)
        return convertedRelPath(dst.name)
    except Exception:
        return None


def make_gltf_mr(src: Path, is_glass: bool = False) -> str | None:
    """Build glTF metallic-roughness texture converted/<n>_mr.png (or _glass_mr.png) from a War Thunder _n map."""
    try:
        from PIL import Image as PILImage

        suffix = "_glass_mr.png" if is_glass else "_mr.png"
        dst = convertedTexDir(src.parent) / (src.stem + suffix)
        if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
            return convertedRelPath(dst.name)
        arr = readRgbaImage(str(src))
        out = np.empty(arr.shape[:2] + (3,), dtype=np.uint8)
        out[..., 0] = 255  # occlusion slot, unused
        out[..., 1], out[..., 2] = glossMetalMaps(arr, src.stem, smoothScale=(1.0 if is_glass else None))
        PILImage.fromarray(out, "RGB").save(dst, compress_level=1)
        return convertedRelPath(dst.name)
    except Exception as e:
        _say(f"[skin] WARNING gloss / metal map of {src.name} not built: {type(e).__name__}: {e}")
        return None


def index_texture_dir(tex_dir: Path) -> dict:
    """{(lowercase stem, lowercase ext): relative POSIX path under textures/} for textures/ and textures/converted/."""
    index = {}
    if tex_dir.is_dir():
        for p in tex_dir.iterdir():
            if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
                index[(p.stem.lower(), p.suffix.lower())] = p.name
        conv_dir = tex_dir / CONVERTED_SUBDIR
        if conv_dir.is_dir():
            for p in conv_dir.iterdir():
                if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
                    index[(p.stem.lower(), p.suffix.lower())] = convertedRelPath(p.name)
    return index


def find_texture(index: dict, stems) -> str | None:
    """First existing file for the given candidate stems, honouring candidate then extension priority."""
    for stem in stems:
        for ext in IMAGE_EXTS:
            hit = index.get((stem.lower(), ext))
            if hit:
                return hit
    return None


def matrix_to_quaternion(R: np.ndarray) -> list[float]:
    """Convert a 3x3 rotation matrix to a glTF-compatible [x, y, z, w] quaternion."""
    if not np.isfinite(R).all():
        return [0.0, 0.0, 0.0, 1.0]
    trace = np.trace(R)
    if trace > 0.0:
        s = np.sqrt(max(trace + 1.0, 0.0)) * 2.0
        if s < 1e-12:
            return [0.0, 0.0, 0.0, 1.0]
        w = 0.25 * s
        x = (R[2, 1] - R[1, 2]) / s
        y = (R[0, 2] - R[2, 0]) / s
        z = (R[1, 0] - R[0, 1]) / s
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = np.sqrt(max(1.0 + R[0, 0] - R[1, 1] - R[2, 2], 0.0)) * 2.0
        if s < 1e-12:
            return [0.0, 0.0, 0.0, 1.0]
        w = (R[2, 1] - R[1, 2]) / s
        x = 0.25 * s
        y = (R[0, 1] + R[1, 0]) / s
        z = (R[0, 2] + R[2, 0]) / s
    elif R[1, 1] > R[2, 2]:
        s = np.sqrt(max(1.0 + R[1, 1] - R[0, 0] - R[2, 2], 0.0)) * 2.0
        if s < 1e-12:
            return [0.0, 0.0, 0.0, 1.0]
        w = (R[0, 2] - R[2, 0]) / s
        x = (R[0, 1] + R[1, 0]) / s
        y = 0.25 * s
        z = (R[1, 2] + R[2, 1]) / s
    else:
        s = np.sqrt(max(1.0 + R[2, 2] - R[0, 0] - R[1, 1], 0.0)) * 2.0
        if s < 1e-12:
            return [0.0, 0.0, 0.0, 1.0]
        w = (R[1, 0] - R[0, 1]) / s
        x = (R[0, 2] + R[2, 0]) / s
        y = (R[1, 2] + R[2, 1]) / s
        z = 0.25 * s

    quat = np.array([x, y, z, w], dtype=float)
    norm = float(np.linalg.norm(quat))
    if not np.isfinite(norm) or norm < 1e-12:
        return [0.0, 0.0, 0.0, 1.0]
    quat /= norm
    return quat.tolist()


def _slot_list(mat) -> list:
    """Texture slots by real slot index (t0..t10), matching OBJ/MTL."""
    getter = getattr(mat, "getTextureSlots", None)
    if callable(getter):
        return list(getter())
    return list(getattr(mat, "textures", None) or [])


def _diffuse_camo(mat):
    """(diffuse, camo) as clean names, matching the OBJ/MTL exporter."""
    try:
        d, c = getCamoPair(mat)
        return (normalize_tex_name(d) if d else None), (normalize_tex_name(c) if c else None)
    except Exception:
        slots = _slot_list(mat)
        diffuse = normalize_tex_name(slots[0]) if slots and slots[0] else None
        camo = next((normalize_tex_name(t) for t in slots[1:] if t and "camo" in str(t).lower()), None)
        return diffuse, camo


def normalize_uv_islands(uvs: np.ndarray, tris: np.ndarray) -> np.ndarray:
    """Shift out-of-tile connected UV islands by pure integers into [0, 1] x [0, 1].

    Preserves exact REPEAT texture sampling and never tears seams, while making off-tile
    islands (such as War Thunder canopy glass at V in [-1, 0] or interiors at U in [1, 2])
    visible and paintable inside Substance 3D Painter's [0, 1] UV work area.
    """
    if uvs is None or len(uvs) == 0 or tris is None or len(tris) == 0:
        return uvs
    if float(uvs.min()) >= -1e-3 and float(uvs.max()) <= 1.0 + 1e-3:
        return uvs

    n = len(uvs)
    parent = list(range(n))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b, c in tris.tolist():
        ra, rb, rc = _find(a), _find(b), _find(c)
        if ra != rb:
            parent[rb] = ra
        if ra != rc:
            parent[rc] = ra

    comps: dict[int, list[int]] = {}
    for v in np.unique(tris).tolist():
        r = _find(v)
        comps.setdefault(r, []).append(v)

    out = uvs.copy()
    for vs in comps.values():
        pts = out[vs]
        for ax in (0, 1):
            lo = float(pts[:, ax].min())
            hi = float(pts[:, ax].max())
            if lo < -1e-3 or hi > 1.0 + 1e-3:
                d = -math.floor(0.5 * (lo + hi))
                if d != 0:
                    out[vs, ax] += float(d)
    return out


def material_ranges(starts, n_faces, resolve):
    """Split one object's faces into [(first_face, end_face, material)] runs, merging adjacent matches."""
    runs = []
    order = sorted(starts)
    for i, s in enumerate(order):
        e = min(order[i + 1] if i + 1 < len(order) else n_faces, n_faces)
        if e <= s:
            continue
        m = resolve(s)
        if runs and runs[-1][2] == m and runs[-1][1] == s:
            runs[-1] = (runs[-1][0], e, m)
        else:
            runs.append((s, e, m))
    return runs


def export_model_to_gltf(
    mdl,
    out_dir: str | Path,
    export_textures: bool = True,
    animated_bones: set[str] | None = None,
) -> Path:
    """Convert a loaded Model instance into a binary .glb file."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    glb_path = out_dir / f"{mdl.exportName}.glb"
    tex_dir = out_dir / "textures"

    gltf = GLTF2(
        scene=0,
        scenes=[Scene(nodes=[])],
        nodes=[],
        meshes=[],
        materials=[],
        textures=[],
        images=[],
        buffers=[Buffer(byteLength=0)],
        bufferViews=[],
        accessors=[],
    )

    chunks: list[bytes] = []
    blob_len = 0

    def add_view(arr: np.ndarray, target: int) -> int:
        nonlocal blob_len
        data = arr.tobytes()
        pad = (-blob_len) % 4
        if pad:
            chunks.append(b"\x00" * pad)
            blob_len += pad
        gltf.bufferViews.append(BufferView(buffer=0, byteOffset=blob_len, byteLength=len(data), target=target))
        chunks.append(data)
        blob_len += len(data)
        return len(gltf.bufferViews) - 1

    def add_accessor(arr, target, comp, typ, with_bounds=True) -> int:
        view = add_view(arr, target)
        acc = Accessor(bufferView=view, componentType=comp, count=len(arr), type=typ)
        if with_bounds:
            acc.min = np.atleast_1d(arr.min(axis=0)).tolist()
            acc.max = np.atleast_1d(arr.max(axis=0)).tolist()
        gltf.accessors.append(acc)
        return len(gltf.accessors) - 1

    # =========================================================================
    # 1. SKELETON & NODE HIERARCHY
    # =========================================================================
    skeleton = mdl.skeleton
    node_map = {}
    node_world = {}
    node_parent: dict[str, str | None] = {}

    if skeleton is not None:
        nodes_list = skeleton.getNodes()

        for node in nodes_list:
            tm = np.array([[float(node.tm[r][c]) for c in range(4)] for r in range(4)], dtype=float)
            r0, r1, r2 = tm[:3, 0].copy(), tm[:3, 1].copy(), tm[:3, 2].copy()
            scale = [float(np.linalg.norm(r0)), float(np.linalg.norm(r1)), float(np.linalg.norm(r2))]
            if scale[0] > 1e-6:
                r0 /= scale[0]
            if scale[1] > 1e-6:
                r1 /= scale[1]
            if scale[2] > 1e-6:
                r2 /= scale[2]

            rot = np.column_stack((r0, r1, r2))
            if np.linalg.det(rot) < 0:
                rot[:, 0] *= -1
                scale[0] *= -1

            node_map[node.name] = len(gltf.nodes)
            gltf.nodes.append(
                Node(
                    name=node.name,
                    translation=tm[:3, 3].tolist(),
                    rotation=matrix_to_quaternion(rot),
                    scale=scale,
                )
            )
            node_world[node.name] = np.array(node.wtm, dtype=float)

        for node in nodes_list:
            if node.parent is not None and node.parent.name in node_map:
                parent = gltf.nodes[node_map[node.parent.name]]
                if parent.children is None:
                    parent.children = []
                parent.children.append(node_map[node.name])
                node_parent[node.name] = node.parent.name
            else:
                gltf.scenes[0].nodes.append(node_map[node.name])
                node_parent[node.name] = None
    else:
        gltf.nodes.append(Node(name="Root"))
        gltf.scenes[0].nodes.append(0)
        node_map["Root"] = 0
        node_world["Root"] = np.eye(4)
        node_parent["Root"] = None

    # =========================================================================
    # 2. MATERIALS & CAMO BAKING
    # =========================================================================
    mat_index_map = {}
    mat_index_map_ci = {}
    model_mat_to_gltf = {}

    mats_list = list(getattr(mdl, "materials", None) or [])

    # Detect when two materials share the same (diffuse, camo) with different detail_c maps, or
    # share the same base normal with different detail_n / AO maps, so clean names stay simple in
    # the 99% case while distinct variants never overwrite each other.
    _dc_variants: dict[tuple[str, str], set[str | None]] = {}
    _dn_variants: dict[str, set[str | None]] = {}
    _ao_variants: dict[str, set[str | None]] = {}
    for mat in mats_list:
        try:
            d, c = getCamoPair(mat)
        except Exception:
            d, c = None, None
        det_c, det_n, _, _, _ = getMaterialDetailMaps(mat)
        ao_s = getMaterialAoTex(mat)
        if d and c:
            _dc_variants.setdefault((d.lower(), c.lower()), set()).add(det_c.lower() if det_c else None)
        slots = _slot_list(mat)
        raw_n = getattr(mat, "normal", None)
        n_stem = normalize_tex_name(raw_n) if raw_n else (
            normalize_tex_name(slots[2]) if len(slots) > 2 and slots[2] else None
        )
        if n_stem:
            _dn_variants.setdefault(n_stem.lower(), set()).add(det_n.lower() if det_n else None)
            _ao_variants.setdefault(n_stem.lower(), set()).add(ao_s.lower() if ao_s else None)

    def _mat_baked_stem(d: str, c: str, det_c: str | None) -> str:
        multi = len(_dc_variants.get((d.lower(), c.lower()), ())) > 1
        return bakedDiffuseName(d, c, det_c if multi else None)

    def _mat_normal_out_name(n_stem: str, det_n: str | None) -> str:
        if det_n and len(_dn_variants.get(n_stem.lower(), ())) > 1:
            return f"{n_stem}__{det_n}_gltf.png"
        return f"{n_stem}_gltf.png"

    def _mat_mr_out_name(n_stem: str, ao_s: str | None, is_glass: bool) -> str:
        suf = "_glass_mr.png" if is_glass else "_mr.png"
        if ao_s and len(_ao_variants.get(n_stem.lower(), ())) > 1:
            return f"{n_stem}__{ao_s}{suf}"
        return f"{n_stem}{suf}"

    if export_textures:
        setNetPaintedMasks({})
        pairs = {}
        detail_specs = {}
        for mat in mats_list:
            try:
                d, c = getCamoPair(mat)
            except Exception:
                continue
            if d and c:
                det_c, _, dsx, dsy, _ = getMaterialDetailMaps(mat)
                bname = _mat_baked_stem(d, c, det_c)
                baked = tex_dir / CONVERTED_SUBDIR / (bname + ".png")
                src_files = [tex_dir / (n + ".dds") for n in (d, c)]
                if det_c and (tex_dir / (det_c + ".dds")).exists():
                    src_files.append(tex_dir / (det_c + ".dds"))
                src_times = [p.stat().st_mtime for p in src_files[:2] if p.exists()]
                if len(src_times) == 2:
                    max_mt = max(p.stat().st_mtime for p in src_files if p.exists())
                    if not baked.exists() or baked.stat().st_mtime < max_mt:
                        pairs[bname] = (d, c)
                        if det_c:
                            detail_specs[bname] = (det_c, dsx, dsy)
        _say(f"glTF: {len(pairs)} camo combination(s) to bake")
        if pairs:
            try:
                bakeCamoPairs(str(tex_dir), pairs, detailSpecs=detail_specs, outExt=".png")
            except Exception as e:
                _say(f"[WARNING] glTF: camo bake failed: {type(e).__name__}: {e}")

    tex_index = index_texture_dir(tex_dir) if export_textures else {}
    image_cache = {}

    def get_texture_index(file_name: str) -> int:
        idx = image_cache.get(file_name)
        if idx is None:
            gltf.images.append(Image(uri="textures/" + quote(file_name.replace("\\", "/"), safe="/")))
            gltf.textures.append(Texture(source=len(gltf.images) - 1))
            idx = image_cache[file_name] = len(gltf.textures) - 1
        return idx

    default_mat_idx = None

    def get_default_material() -> int:
        nonlocal default_mat_idx
        if default_mat_idx is None:
            default_mat_idx = len(gltf.materials)
            gltf.materials.append(
                Material(
                    name="default_mat",
                    pbrMetallicRoughness=PbrMetallicRoughness(
                        baseColorFactor=[0.8, 0.8, 0.8, 1.0],
                        metallicFactor=0.0,
                        roughnessFactor=0.9,
                    ),
                )
            )
        return default_mat_idx

    net_mat_by_name = {}
    net_mat_pair = {}
    glass_mat_ids: set[int] = set()
    extensions_used: set[str] = set()

    # Pre-build all glTF normal (_gltf.png, with optional baked detail normal) and ORM
    # (_mr.png / _glass_mr.png, R=AO, G=Roughness, B=Metalness) maps in parallel with ONE read per job.
    mat_built_maps: dict[tuple, tuple[str | None, str | None, str | None]] = {}
    if tex_index and mats_list:
        from parse.tex_pipeline import build_gltf_maps_parallel

        norm_jobs: dict[tuple, dict] = {}
        for mat in mats_list:
            slots = _slot_list(mat)
            cls_name = str(getattr(mat, "cls", "") or "").lower()
            is_glass = "glass" in cls_name
            raw_normal = getattr(mat, "normal", None)
            normal_stem = normalize_tex_name(raw_normal) if raw_normal else (
                normalize_tex_name(slots[2]) if len(slots) > 2 and slots[2] else None
            )
            if not normal_stem:
                continue
            src = find_texture(tex_index, [normal_stem])
            if src is None:
                root = strip_known_suffix(normal_stem)
                src = find_texture(
                    tex_index,
                    [normal_stem + s for s in NORMAL_SUFFIXES] + [root + s for s in NORMAL_SUFFIXES],
                )
            if src and src.lower().endswith(".dds"):
                p = tex_dir / src
                is_n_pack = normal_stem.lower().endswith("_n")
                ao_stem = getMaterialAoTex(mat)
                _, det_n, dsx, dsy, dstr = getMaterialDetailMaps(mat)
                ao_file = find_texture(tex_index, [ao_stem]) if ao_stem else None
                det_n_file = find_texture(tex_index, [det_n]) if det_n else None
                ao_p = (tex_dir / ao_file) if ao_file else None
                det_n_p = (tex_dir / det_n_file) if det_n_file else None

                n_out = _mat_normal_out_name(normal_stem, det_n if det_n_p else None)
                mr_out = _mat_mr_out_name(normal_stem, ao_stem if ao_p else None, False)
                gmr_out = _mat_mr_out_name(normal_stem, ao_stem if ao_p else None, True)
                job_key = (p, det_n_p, ao_p, dsx, dsy)

                prev = norm_jobs.get(job_key)
                if prev is None:
                    norm_jobs[job_key] = {
                        "src": p,
                        "need_normal": True,
                        "need_mr": is_n_pack and not is_glass,
                        "need_glass_mr": is_n_pack and is_glass,
                        "ao_path": ao_p,
                        "detail_n_path": det_n_p,
                        "detail_scale": (dsx, dsy),
                        "detail_strength": dstr,
                        "n_out_name": n_out,
                        "mr_out_name": mr_out,
                        "gmr_out_name": gmr_out,
                    }
                else:
                    prev["need_mr"] = prev["need_mr"] or (is_n_pack and not is_glass)
                    prev["need_glass_mr"] = prev["need_glass_mr"] or (is_n_pack and is_glass)
        if norm_jobs:
            mat_built_maps = build_gltf_maps_parallel(norm_jobs, flip_g=NORMAL_FLIP_G)
            tex_index = index_texture_dir(tex_dir)

    for idx, mat in enumerate(mats_list):
        diffuse_for_net = None
        mat_name = mat.getName() if hasattr(mat, "getName") else f"mat_{idx}"
        pbr = PbrMetallicRoughness(baseColorFactor=[1.0, 1.0, 1.0, 1.0], metallicFactor=0.0, roughnessFactor=0.9)
        gltf_mat = Material(name=mat_name, pbrMetallicRoughness=pbr)
        cls_name = str(getattr(mat, "cls", "") or "").lower()
        is_glass = "glass" in cls_name

        if tex_index:
            slots = _slot_list(mat)
            diffuse, camo = _diffuse_camo(mat)
            det_c, det_n, dsx, dsy, _ = getMaterialDetailMaps(mat)
            ao_stem = getMaterialAoTex(mat)
            diffuse_for_net = (diffuse, camo) if diffuse and camo else None

            color_cands = []
            if diffuse:
                if camo:
                    color_cands.append(_mat_baked_stem(diffuse, camo, det_c))
                    color_cands.append(bakedDiffuseName(diffuse, camo))
                root = strip_known_suffix(diffuse)
                for base in dict.fromkeys((diffuse, root)):
                    color_cands += [base + suf for suf in BASE_COLOR_SUFFIXES]
            color_file = find_texture(tex_index, color_cands)

            normal_stem = None
            raw_normal = getattr(mat, "normal", None)
            if raw_normal:
                normal_stem = normalize_tex_name(raw_normal)
            elif len(slots) > 2 and slots[2]:
                normal_stem = normalize_tex_name(slots[2])

            normal_file = None
            mr_file = None
            has_ao_packed = False
            if normal_stem:
                src = find_texture(tex_index, [normal_stem])
                if src is None:
                    root = strip_known_suffix(normal_stem)
                    src = find_texture(
                        tex_index,
                        [normal_stem + s for s in NORMAL_SUFFIXES] + [root + s for s in NORMAL_SUFFIXES],
                    )
                ao_file = find_texture(tex_index, [ao_stem]) if ao_stem else None
                det_n_file = find_texture(tex_index, [det_n]) if det_n else None
                ao_p = (tex_dir / ao_file) if ao_file else None
                det_n_p = (tex_dir / det_n_file) if det_n_file else None

                built = mat_built_maps.get((tex_dir / src, det_n_p, ao_p, dsx, dsy)) if src else None
                if built is not None:
                    normal_file = built[0]
                    mr_file = built[2] if is_glass else built[1]
                    has_ao_packed = (ao_p is not None) and (mr_file is not None)
                else:
                    n_out_stem = _mat_normal_out_name(normal_stem, det_n if det_n_p else None)[:-4]
                    normal_file = find_texture(tex_index, [n_out_stem, normal_stem + "_gltf"])
                    if normal_file is None and src:
                        normal_file = make_gltf_normal(tex_dir / src) or src
                    if normal_stem.lower().endswith("_n") and src and src.lower().endswith(".dds"):
                        mr_file = make_gltf_mr(tex_dir / src, is_glass=is_glass)

            if color_file:
                pbr.baseColorTexture = TextureInfo(index=get_texture_index(color_file))
            if normal_file:
                gltf_mat.normalTexture = NormalMaterialTexture(index=get_texture_index(normal_file), scale=1.0)
            if mr_file:
                mr_tex_idx = get_texture_index(mr_file)
                pbr.metallicRoughnessTexture = TextureInfo(index=mr_tex_idx)
                pbr.metallicFactor = 1.0
                pbr.roughnessFactor = 1.0
                if has_ao_packed:
                    gltf_mat.occlusionTexture = OcclusionTextureInfo(index=mr_tex_idx, strength=1.0)

        cutoff = alphaTestCutoff(mat)
        if cutoff is not None:
            gltf_mat.alphaMode = "MASK"
            gltf_mat.alphaCutoff = cutoff
        elif is_glass:
            gl = computeGlassLook(mat, str(tex_dir) if export_textures else None)
            gltf_mat.alphaMode = gl["alpha_mode"]
            if gl["textured"]:
                pbr.baseColorFactor = [1.0, 1.0, 1.0, 1.0]
                if pbr.metallicRoughnessTexture is None:
                    pbr.metallicFactor = gl["metallic"]
                    pbr.roughnessFactor = gl["roughness"]
            else:
                r, g, b = gl["linear"]
                pbr.baseColorFactor = [r, g, b, gl["alpha"]]
                pbr.metallicFactor = gl["metallic"]
                pbr.roughnessFactor = gl["roughness"]
            mat_ext = {"KHR_materials_ior": {"ior": gl["ior"]}}
            extensions_used.add("KHR_materials_ior")
            if gl.get("specular_linear") is not None:
                mat_ext["KHR_materials_specular"] = {
                    "specularFactor": 1.0,
                    "specularColorFactor": list(gl["specular_linear"]),
                }
                extensions_used.add("KHR_materials_specular")
            gltf_mat.extensions = mat_ext
        elif "alpha_blend" in cls_name:
            gltf_mat.alphaMode = "BLEND"
        else:
            gltf_mat.alphaMode = "OPAQUE"
        gltf_mat.doubleSided = True

        mat_idx_val = len(gltf.materials)
        if is_glass:
            glass_mat_ids.add(mat_idx_val)
        if "_net_" in cls_name and diffuse_for_net:
            net_mat_pair[mat_idx_val] = diffuse_for_net
            net_mat_by_name.setdefault(mat_name, diffuse_for_net)

        gltf.materials.append(gltf_mat)
        model_mat_to_gltf[idx] = mat_idx_val
        mat_index_map.setdefault(mat_name, mat_idx_val)
        mat_index_map_ci.setdefault(mat_name.lower(), mat_idx_val)

    if extensions_used:
        gltf.extensionsUsed = sorted(extensions_used)

    # =========================================================================
    # 3. MESH GEOMETRY
    # =========================================================================
    skeleton_nodes = dict(node_map)
    root_nodes = gltf.scenes[0].nodes
    root_bone = gltf.nodes[root_nodes[0]].name if root_nodes else None
    root_bone_taken = root_bone is not None and gltf.nodes[skeleton_nodes[root_bone]].mesh is not None

    def inv_or_pinv(m):
        try:
            return np.linalg.inv(m)
        except np.linalg.LinAlgError:
            return np.linalg.pinv(m)

    net_nodes = set(NET_NODES)
    net_layers = {}
    rebased_names = []
    skinned_names = []
    get_skin_for_verts = getattr(mdl, "getSkinDataForVerts", None)

    def _bone_ancestors(bname: str) -> list[str]:
        chain_up = []
        cur = bname
        seen = set()
        while cur is not None and cur not in seen:
            seen.add(cur)
            chain_up.append(cur)
            cur = node_parent.get(cur)
        chain_up.reverse()
        return chain_up

    def _bones_lca(bnames: list[str]) -> str | None:
        if not bnames:
            return None
        common = _bone_ancestors(bnames[0])
        for bn in bnames[1:]:
            anc = _bone_ancestors(bn)
            k = 0
            lim = min(len(common), len(anc))
            while k < lim and common[k] == anc[k]:
                k += 1
            common = common[:k]
            if not common:
                return root_bone
        return common[-1] if common else root_bone

    def _build_skin(obj, uniq):
        """Analyze a skinned mesh's weighted bones.
        Returns:
          ("skin", skin_idx, joints_acc, weights_acc, lca) when >= 2 weighted bones move relative to each other
          under `animated_bones` (so real glTF skinning is required, e.g. MMPM telescoping rails / cables),
          ("rigid", lca) when all weighted bones are static or move rigidly together under `lca` (avoids spawning
          an unnecessary Blender Armature and keeps Object-Mode turret/gun parenting intact!), or None."""
        if not bool(getattr(obj, "skinned", False)) or get_skin_for_verts is None:
            return None
        skin_bones = getattr(obj, "skin_bones", None)
        if not skin_bones:
            return None
        raw_j, raw_w = get_skin_for_verts(uniq)
        if raw_j is None or raw_w is None:
            return None
        w_f = raw_w.astype(np.float32)
        w_sum = w_f.sum(axis=1, keepdims=True)
        valid_mask = w_f > 0
        used_local = sorted({int(b) for b in np.unique(raw_j[valid_mask])})
        if not used_local:
            return None
        # Every referenced bone index must resolve to a real skeleton node in the glTF
        local_to_compact = {}
        joint_names = []
        joint_nodes = []
        joint_ibms = []
        for b in used_local:
            if b < 0 or b >= len(skin_bones):
                return None
            bn = skin_bones[b]
            if not bn or bn not in skeleton_nodes or bn not in node_world:
                return None
            local_to_compact[b] = len(joint_nodes)
            joint_names.append(bn)
            joint_nodes.append(skeleton_nodes[bn])
            # glTF 2.0 MAT4 is column-major; node_world[bn] is rest-pose model-root -> bone matrix
            joint_ibms.append(inv_or_pinv(node_world[bn]).T)

        lca = _bones_lca(joint_names)
        # Only emit a glTF Skin when >= 2 weighted bones actually deform relative to each other during animation:
        # i.e. some bone strictly below `lca` on the path (lca, b] is animated.
        needs_skin = False
        if animated_bones and len(joint_names) >= 2:
            for bn in joint_names:
                cur = bn
                seen = set()
                while cur is not None and cur != lca and cur not in seen:
                    seen.add(cur)
                    if cur in animated_bones:
                        needs_skin = True
                        break
                    cur = node_parent.get(cur)
                if needs_skin:
                    break
        if not needs_skin:
            return ("rigid", lca)

        remap = np.zeros(max(used_local) + 1, dtype=np.uint16)
        for old_i, new_i in local_to_compact.items():
            remap[old_i] = new_i

        # Zero out unused joint slots so JOINTS_0 never points out of bounds
        j_out = np.where(valid_mask, remap[np.minimum(raw_j, len(remap) - 1)], 0).astype("<u2")
        # Normalize weights to sum = 1.0 (zero-weight vertices fall back to joint 0 with weight 1.0)
        zero_rows = (w_sum[:, 0] <= 1e-6)
        w_norm = np.divide(w_f, np.where(w_sum > 1e-6, w_sum, 1.0))
        if zero_rows.any():
            w_norm[zero_rows] = (1.0, 0.0, 0.0, 0.0)
            j_out[zero_rows] = 0
        w_out = np.ascontiguousarray(w_norm, dtype="<f4")
        j_out = np.ascontiguousarray(j_out, dtype="<u2")
        ibms = np.ascontiguousarray(np.stack(joint_ibms, axis=0), dtype="<f4")

        joints_acc = add_accessor(j_out, ARRAY_BUFFER, UNSIGNED_SHORT, "VEC4", with_bounds=False)
        weights_acc = add_accessor(w_out, ARRAY_BUFFER, FLOAT, "VEC4", with_bounds=False)
        ibm_view = add_view(ibms, None)
        gltf.accessors.append(
            Accessor(bufferView=ibm_view, componentType=FLOAT, count=len(joint_nodes), type="MAT4")
        )
        ibm_acc = len(gltf.accessors) - 1
        skin_idx = len(gltf.skins)
        skel_root_name = lca if (lca and lca in skeleton_nodes) else root_bone
        gltf.skins.append(
            Skin(
                name=f"{mdl.name}_rig",
                joints=joint_nodes,
                inverseBindMatrices=ibm_acc,
                skeleton=skeleton_nodes[skel_root_name] if skel_root_name is not None else None,
            )
        )
        ibm_neg = sum(
            1 if float(np.linalg.det(node_world[bn][:3, :3])) < 0.0 else -1
            for bn in joint_names
        ) > 0
        return ("skin", skin_idx, joints_acc, weights_acc, skel_root_name, ibm_neg)

    # Bulk-convert model vertex & UV arrays ONCE instead of calling getVertex/getUV per-vertex in Python
    _raw_v = getattr(mdl, "_Model__vertices", None)
    _raw_uv = getattr(mdl, "_Model__uvs", None)
    _all_verts = np.asarray(_raw_v, dtype=np.float64)[:, :3] if (_raw_v is not None and len(_raw_v) > 0) else None
    _all_uvs = np.asarray(_raw_uv, dtype=np.float32)[:, :2] if (_raw_uv is not None and len(_raw_uv) > 0) else None

    for obj in mdl:
        faces = obj.faces
        if len(faces) == 0:
            continue

        flat = np.fromiter(chain.from_iterable(faces), dtype=np.int64)
        if flat.size == 0:
            continue
        uniq, inverse = np.unique(flat, return_inverse=True)
        if _all_verts is not None:
            raw = _all_verts[uniq]
        else:
            raw = np.array([mdl.getVertex(int(i))[:3] for i in uniq], dtype=np.float64)
        if _all_uvs is not None:
            uvs = _all_uvs[uniq].copy()
        else:
            uvs = np.array([mdl.getUV(int(i))[:2] for i in uniq], dtype=np.float32)
        uvs[:, 1] = 1.0 - uvs[:, 1]
        indices = inverse.astype("<u4")

        base_bone_name = f"bone_{obj.name}"
        is_skinned = bool(getattr(obj, "skinned", False))
        skin_res = _build_skin(obj, uniq) if is_skinned else None
        skin_pack = skin_res[1:4] if (skin_res is not None and skin_res[0] == "skin") else None
        skin_ibm_neg = bool(skin_res[5]) if (skin_res is not None and skin_res[0] == "skin") else False
        rigid_lca = skin_res[1] if (skin_res is not None and skin_res[0] == "rigid") else None
        target_name = None
        reuse_existing_node = False
        force_world = False
        if skin_pack is not None:
            # Real glTF skin: keep vertices in model-root space (matching IBMs = inv(node_world[joint]))
            # and hang the skinned mesh node under root_bone with identity TRS.
            target_name, force_world = root_bone, False
            skinned_names.append(obj.name)
        elif obj.name in ROOT_SPACE_SKINNED_MESHES:
            target_name, force_world = root_bone, True
        elif rigid_lca is not None and rigid_lca in skeleton_nodes:
            # Static/co-moving skinned mesh (e.g. turret camo net, whip antenna): parent rigidly under its
            # bone LCA so Object-Mode turret/gun rotation carries it along with zero Blender Armature clutter.
            target_name, force_world = rigid_lca, True
        elif obj.name in skeleton_nodes:
            target_name = obj.name
            reuse_existing_node = gltf.nodes[skeleton_nodes[target_name]].mesh is None
            force_world = is_skinned
        elif base_bone_name in skeleton_nodes:
            target_name, force_world = base_bone_name, True
        elif root_bone is not None:
            target_name, force_world = root_bone, True
            if not root_bone_taken and gltf.nodes[skeleton_nodes[root_bone]].mesh is None:
                reuse_existing_node = True

        # For un-skinned meshes whose target node has det > 0 under wt_mirror_z (det = -1),
        # keep target_name untouched and emit a leaf child node with scale [1, 1, -1] and Z-negated
        # vertices so det_world == +1, lvol > 0, and outward smooth_normals (zero red backfacing).
        local_mirror_z = (
            MIRROR_Z_ROOT
            and skin_pack is None
            and (target_name is None or float(np.linalg.det(node_world[target_name][:3, :3])) > 0.0)
        )
        if local_mirror_z:
            reuse_existing_node = False

        verts = raw
        if target_name is not None and force_world:
            Wi = inv_or_pinv(node_world[target_name])
            verts = raw @ Wi[:3, :3].T + Wi[:3, 3]
            rebased_names.append(obj.name)

        verts = np.ascontiguousarray(verts, dtype="<f4")
        uvs = np.ascontiguousarray(uvs, dtype="<f4")
        if not np.isfinite(verts).all():
            bad = int((~np.isfinite(verts).all(axis=1)).sum())
            _say(f"[WARNING] glTF: mesh '{obj.name}' has {bad} non-finite vertex position(s); clamping to 0")
            verts = np.ascontiguousarray(np.nan_to_num(verts, nan=0.0, posinf=0.0, neginf=0.0), dtype="<f4")
        if local_mirror_z:
            verts[:, 2] *= -1.0
        if not np.isfinite(uvs).all():
            bad = int((~np.isfinite(uvs).all(axis=1)).sum())
            _say(f"[WARNING] glTF: mesh '{obj.name}' has {bad} non-finite UV coordinate(s); clamping to 0")
            uvs = np.ascontiguousarray(np.nan_to_num(uvs, nan=0.0, posinf=0.0, neginf=0.0), dtype="<f4")
        uvs = np.ascontiguousarray(normalize_uv_islands(uvs, indices.reshape(-1, 3)), dtype="<f4")

        pos_acc = add_accessor(verts, ARRAY_BUFFER, FLOAT, "VEC3")
        uv_acc = add_accessor(uvs, ARRAY_BUFFER, FLOAT, "VEC2")
        norms = smooth_normals(verts, indices)
        # Skinned meshes whose joints live under a reflected skeleton root (det(IBM) < 0) stay in CW model-root
        # space, so both glTF skinning (under wt_mirror_z) and Blender's skin_into_bind_pose (det(bind@IBM) < 0)
        # flip triangle winding without flipping the stored vertex normals; negate here so shaded normals face outward.
        if skin_pack is not None and skin_ibm_neg:
            norms = -norms
        normal_acc = add_accessor(norms, ARRAY_BUFFER, FLOAT, "VEC3", with_bounds=False)

        def resolve_range(start):
            mid = getattr(obj, "material_ids", {}).get(start)
            mat_id = model_mat_to_gltf.get(mid) if mid is not None else None
            if mat_id is None:
                cand = obj.materials.get(start)
                if cand in mat_index_map:
                    mat_id = mat_index_map[cand]
                elif cand is not None and str(cand).lower() in mat_index_map_ci:
                    mat_id = mat_index_map_ci[str(cand).lower()]
            if mat_id is None or (
                export_textures
                and gltf.materials[mat_id].pbrMetallicRoughness.baseColorTexture is None
                and gltf.materials[mat_id].alphaMode != "BLEND"
                and mat_id not in glass_mat_ids
            ):
                mat_id = get_default_material()
            return mat_id

        n_faces = len(faces)
        runs = material_ranges(obj.materials.keys(), n_faces, resolve_range) or [(0, n_faces, get_default_material())]
        primitives = []
        for first, end, mat_id in runs:
            sub = np.ascontiguousarray(indices[3 * first : 3 * end])
            sub_view = add_view(sub, ELEMENT_ARRAY_BUFFER)
            gltf.accessors.append(
                Accessor(
                    bufferView=sub_view,
                    componentType=UNSIGNED_INT,
                    count=len(sub),
                    type="SCALAR",
                    min=[int(sub.min())],
                    max=[int(sub.max())],
                )
            )
            attrs_kw = {"POSITION": pos_acc, "NORMAL": normal_acc, "TEXCOORD_0": uv_acc}
            if skin_pack is not None:
                attrs_kw["JOINTS_0"] = skin_pack[1]
                attrs_kw["WEIGHTS_0"] = skin_pack[2]
            primitives.append(
                Primitive(
                    attributes=Attributes(**attrs_kw),
                    indices=len(gltf.accessors) - 1,
                    material=mat_id,
                )
            )

        if net_mat_pair:
            from PIL import Image as _PImg, ImageDraw as _PDraw

            _is_net = (obj.name.lower() in net_nodes) if net_nodes else (is_skinned or "net" in obj.name.lower())
            for first, end, mat_id in runs:
                _pair = net_mat_pair.get(mat_id) or net_mat_by_name.get(gltf.materials[mat_id].name)
                if not _pair:
                    continue
                _key = str(_pair[0]).lower()
                if _key not in net_layers:
                    _ni = _PImg.new("L", (NET_MASK_RES, NET_MASK_RES), 0)
                    _oi = _PImg.new("L", (NET_MASK_RES, NET_MASK_RES), 0)
                    net_layers[_key] = (_ni, _oi, _PDraw.Draw(_ni), _PDraw.Draw(_oi))
                _draw = net_layers[_key][2] if _is_net else net_layers[_key][3]
                _tri = indices[3 * first : 3 * end].reshape(-1, 3)
                for _t in _tri:
                    _pts = [(float(uvs[int(k)][0]), float(uvs[int(k)][1])) for k in _t]
                    _ou = math.floor(min(p[0] for p in _pts) + 1e-6)
                    _ov = math.floor(min(p[1] for p in _pts) + 1e-6)
                    _draw.polygon(
                        [((p[0] - _ou) * (NET_MASK_RES - 1), (p[1] - _ov) * (NET_MASK_RES - 1)) for p in _pts],
                        fill=255,
                        outline=255,
                    )

        mesh_idx = len(gltf.meshes)
        gltf.meshes.append(Mesh(name=obj.name, primitives=primitives))

        if reuse_existing_node and target_name is not None and gltf.nodes[skeleton_nodes[target_name]].mesh is None:
            gltf.nodes[skeleton_nodes[target_name]].mesh = mesh_idx
            node_idx = skeleton_nodes[target_name]
            if target_name == root_bone:
                root_bone_taken = True
        else:
            node_idx = len(gltf.nodes)
            node_name = f"{obj.name}_mesh" if obj.name in skeleton_nodes else obj.name
            node_kw = {"name": node_name, "mesh": mesh_idx}
            if local_mirror_z:
                node_kw["scale"] = [1.0, 1.0, -1.0]
            if skin_pack is not None:
                node_kw["skin"] = skin_pack[0]
            gltf.nodes.append(Node(**node_kw))
            if target_name is not None:
                parent = gltf.nodes[skeleton_nodes[target_name]]
                if parent.children is None:
                    parent.children = []
                parent.children.append(node_idx)
            else:
                root_nodes.append(node_idx)
        node_map.setdefault(obj.name, node_idx)

    if net_layers and export_textures:
        _masks, _repairs = {}, {}
        for _key, (_ni, _oi, _a, _b) in net_layers.items():
            _net = np.asarray(_ni) > 0
            _ord = (np.asarray(_oi) > 0) & ~_net
            if _ord.any():
                _masks[_key] = _ord
        if _masks:
            for _p in net_mat_pair.values():
                if str(_p[0]).lower() in _masks:
                    _repairs[bakedDiffuseName(*_p)] = _p
            try:
                setNetPaintedMasks(_masks)
                bakeCamoPairs(str(tex_dir), _repairs)
            except Exception as e:
                _say(f"[WARNING] glTF: net re-bake with the ordinary-part mask failed: {type(e).__name__}: {e}")
            finally:
                setNetPaintedMasks({})

    _say(
        f"glTF: {len(rebased_names)} model-space mesh(es) re-based under their node"
        + (f", {len(skinned_names)} skinned mesh(es) exported with glTF skins" if skinned_names else "")
        + ": "
        + ", ".join((rebased_names + skinned_names)[:40])
        + (" ..." if len(rebased_names) + len(skinned_names) > 40 else "")
    )

    if MIRROR_Z_ROOT and gltf.scenes[0].nodes:
        wrapper = len(gltf.nodes)
        gltf.nodes.append(Node(name="wt_mirror_z", scale=[1.0, 1.0, -1.0], children=list(gltf.scenes[0].nodes)))
        gltf.scenes[0].nodes = [wrapper]

    blob = b"".join(chunks)
    gltf.buffers[0].byteLength = len(blob)
    gltf.set_binary_blob(blob)
    gltf.save(str(glb_path))
    return Path(glb_path)
