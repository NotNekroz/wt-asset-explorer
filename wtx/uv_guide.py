"""uv_guide.py - UV island outlines of a model's textures, for painting custom skins.

One PNG per texture: the outline of every UV island of the meshes that use the texture (no inner triangle edges),
drawn at the texture's own size, white lines with a dark edge on a transparent background. Put it as a layer over the texture while painting.

Two steps, so the model is walked once:
  collect()     model -> {texture name: [triangle UVs]}
  draw_guide()  triangle UVs -> PNG

UV orientation: the game's V runs bottom to top (the glTF exporter flips it the same way), an image's rows run top to
bottom, so y = (1 - v) * height.
"""
from __future__ import annotations

import struct
from pathlib import Path

import numpy as np

GUIDE_DIR = "UV Guides"   # name of the folder (inside the skin folder) the guide PNGs go into
MAX_SIZE = 8192           # longest side of a guide; bigger textures are drawn scaled down
FALLBACK_SIZE = (2048, 2048)
OVERLAP_LIMIT = 10        # a giant junk sheet covering this many strictly smaller distinct islands is skipped
COVER_MIN_AREA = 0.15     # only islands covering >= 15% of the full UV sheet can be treated as junk covers
COVER_AREA_RATIO = 4.0    # a covering island must be at least 4x larger than each island it covers
OUTLINE_LIMIT = 600_000   # above this many edges the dark outline pass is skipped (speed)


def texture_size(dds_path) -> tuple[int, int] | None:
    """(width, height) from a .dds header, None when it cannot be read."""
    try:
        with open(dds_path, "rb") as f:
            head = f.read(20)
        if head[:4] == b"DDS ":
            h, w = struct.unpack("<II", head[12:20])
            if w > 0 and h > 0:
                return w, h
    except OSError:
        pass
    return None


def collect(mdl, materials, textures_of):
    """Walk a built Model.

    mdl: the Model (iterating gives objects with .name, .faces, .materials {start face: name}, .material_ids
         {start face: index into `materials`}; mdl.getUV(vertex id) gives the UV).
    materials: the model's material list (indices match material_ids).
    textures_of(material): the texture names of that material the guide is wanted for.
    Returns tris_by_tex: tris_by_tex[tex] is a list of (n, 3, 2) float32 arrays, one per mesh part."""
    mat_tex = []
    for m in materials or ():
        try:
            mat_tex.append(list(textures_of(m)))
        except Exception:                       # noqa: BLE001 - one odd material must not lose the rest
            mat_tex.append([])

    tris_by_tex: dict[str, list] = {}
    for obj in mdl:
        faces = obj.faces
        n = len(faces)
        if not n:
            continue
        starts = sorted(s for s in (set(obj.materials) | set(obj.material_ids)) if 0 <= s < n)
        for i, s in enumerate(starts):
            end = starts[i + 1] if i + 1 < len(starts) else n
            idx = obj.material_ids.get(s)
            if idx is None or not (0 <= idx < len(mat_tex)) or not mat_tex[idx] or end <= s:
                continue
            arr = np.asarray(faces[s:end], dtype=np.int64).reshape(-1, 3)
            uniq, inv = np.unique(arr, return_inverse=True)
            uv = np.array([mdl.getUV(int(v))[:2] for v in uniq], dtype=np.float32)
            tri = uv[inv.reshape(arr.shape)]                    # (n, 3, 2)
            for tex in mat_tex[idx]:
                tris_by_tex.setdefault(tex, []).append(tri)
    return tris_by_tex


def _island_labels(vid: np.ndarray, n_vert: int) -> np.ndarray:
    """Connected components of triangles that share UV vertices. vid: (n, 3) vertex ids -> (n,) island id."""
    lab = np.arange(n_vert, dtype=np.int64)
    while True:
        m = lab[vid].min(axis=1)
        new = lab.copy()
        for i in range(3):
            np.minimum.at(new, vid[:, i], m)
        while True:                                            # pointer jumping: follow the labels to their root
            jumped = new[new]
            if np.array_equal(jumped, new):
                break
            new = jumped
        if np.array_equal(new, lab):
            break
        lab = new
    return np.unique(lab[vid[:, 0]], return_inverse=True)[1].astype(np.int64)


def _covering_islands(T, isl, n_isl, limit):
    """Ids of giant full-sheet proxy islands that lie on top of at least `limit` strictly smaller islands.

    Never skips normal/duplicated/mirrored UV islands of similar size: only an island with UV area
    >= COVER_MIN_AREA whose shape covers >= `limit` islands each at least COVER_AREA_RATIO times smaller.
    """
    from PIL import Image, ImageDraw

    if n_isl <= limit:
        return set()

    tri_area = 0.5 * np.abs(
        (T[:, 1, 0] - T[:, 0, 0]) * (T[:, 2, 1] - T[:, 0, 1])
        - (T[:, 1, 1] - T[:, 0, 1]) * (T[:, 2, 0] - T[:, 0, 0])
    )
    isl_area = np.bincount(isl, weights=tri_area, minlength=n_isl)
    big_ids = np.flatnonzero(isl_area >= COVER_MIN_AREA)
    if len(big_ids) == 0:
        return set()

    order = np.lexsort((-tri_area, isl))                           # by island, biggest triangle first
    first = order[np.r_[0, np.flatnonzero(np.diff(isl[order])) + 1]]
    pts = T[first].mean(axis=1)                                    # (n_isl, 2) one point inside every island
    tmin, tmax = T.min(axis=1), T.max(axis=1)
    by_isl = np.argsort(isl, kind="stable")
    cuts = np.r_[0, np.flatnonzero(np.diff(isl[by_isl])) + 1]
    bmin = np.minimum.reduceat(tmin[by_isl], cuts, axis=0)
    bmax = np.maximum.reduceat(tmax[by_isl], cuts, axis=0)

    candidates = []
    for A in big_ids.tolist():
        smaller = isl_area < (isl_area[A] / COVER_AREA_RATIO)
        smaller[A] = False
        inside = (
            smaller
            & (pts[:, 0] >= bmin[A, 0])
            & (pts[:, 0] <= bmax[A, 0])
            & (pts[:, 1] >= bmin[A, 1])
            & (pts[:, 1] <= bmax[A, 1])
        )
        others = np.flatnonzero(inside)
        if len(others) >= limit:
            candidates.append((A, others))

    if not candidates:
        return set()

    R = 1024
    covering = set()
    for A, others in candidates:
        mask = Image.new("L", (R, R), 0)
        d = ImageDraw.Draw(mask)
        sel = by_isl[cuts[A]: (cuts[A + 1] if A + 1 < n_isl else len(by_isl))]
        px = np.empty((len(sel), 3, 2), dtype=np.float64)
        px[..., 0] = T[sel][..., 0] * (R - 1)
        px[..., 1] = (1.0 - T[sel][..., 1]) * (R - 1)
        for tri in px.tolist():
            d.polygon([tuple(p) for p in tri], fill=255)
        m = np.asarray(mask)
        xs = np.clip(np.rint(pts[others, 0] * (R - 1)).astype(int), 0, R - 1)
        ys = np.clip(np.rint((1.0 - pts[others, 1]) * (R - 1)).astype(int), 0, R - 1)
        if int((m[ys, xs] > 0).sum()) >= limit:
            covering.add(A)
    return covering


def _wrap_and_clip_uv_edges(e: np.ndarray) -> np.ndarray:
    """Wrap tile-straddling / out-of-range UV edges into [0, 1]^2 and clip geometrically (Liang-Barsky)."""
    import math

    if not len(e):
        return e
    in_unit = (
        (e[:, 0] >= 0.0) & (e[:, 0] <= 1.0)
        & (e[:, 2] >= 0.0) & (e[:, 2] <= 1.0)
        & (e[:, 1] >= 0.0) & (e[:, 1] <= 1.0)
        & (e[:, 3] >= 0.0) & (e[:, 3] <= 1.0)
    )
    if in_unit.all():
        return e

    eps = 1e-9
    clipped: list[tuple[float, float, float, float]] = []
    for u0, v0, u1, v1 in e[~in_unit].tolist():
        umin, umax = (u0, u1) if u0 <= u1 else (u1, u0)
        vmin, vmax = (v0, v1) if v0 <= v1 else (v1, v0)
        if umin >= 0.0 and umax <= 1.0:
            tu0, tu1 = 0, 0
        else:
            tu0 = math.floor(umin + eps)
            tu1 = max(tu0, math.ceil(umax - eps) - 1)
        if vmin >= 0.0 and vmax <= 1.0:
            tv0, tv1 = 0, 0
        else:
            tv0 = math.floor(vmin + eps)
            tv1 = max(tv0, math.ceil(vmax - eps) - 1)
        du = u1 - u0
        dv = v1 - v0
        for tu in range(tu0, tu1 + 1):
            x0 = u0 - tu
            for tv in range(tv0, tv1 + 1):
                y0 = v0 - tv
                t0, t1 = 0.0, 1.0
                for p, q_val in ((-du, x0), (du, 1.0 - x0), (-dv, y0), (dv, 1.0 - y0)):
                    if p == 0.0:
                        if q_val < -eps:
                            t0 = 2.0
                            break
                    else:
                        r = q_val / p
                        if p < 0.0:
                            if r > t0:
                                t0 = r
                        else:
                            if r < t1:
                                t1 = r
                if t0 < t1 - eps:
                    clipped.append((x0 + t0 * du, y0 + t0 * dv, x0 + t1 * du, y0 + t1 * dv))

    parts = []
    if in_unit.any():
        parts.append(e[in_unit])
    if clipped:
        parts.append(np.asarray(clipped, dtype=np.float64))
    return np.concatenate(parts, axis=0) if parts else np.empty((0, 4), dtype=np.float64)


def draw_guide(tris_list, size, out_path, on_skip=None) -> bool:
    """Draw the UV island outlines of the given triangle arrays to out_path (PNG). Returns False when nothing was drawable.

    Islands are wrapped per connected component (never torn per-triangle across UV tile borders),
    border edges are extracted per winding sign so mirrored overlapping halves never cancel each other's
    outlines, and exact GPU texel-center coordinates are used for pixel-accurate alignment.
    """
    from PIL import Image, ImageDraw

    if not tris_list:
        return False
    w, h = size or FALLBACK_SIZE
    scale = min(1.0, MAX_SIZE / max(w, h))
    w, h = max(16, int(w * scale)), max(16, int(h * scale))

    q = 100_000                                                    # UVs compared at 1e-5, absorbs float noise
    edge_chunks, owner_chunks, tri_chunks, isl_chunks = [], [], [], []
    n_isl = 0
    for tris in tris_list:
        tris = tris[np.isfinite(tris).all(axis=(1, 2))]
        if not len(tris):
            continue

        # Quantize raw UVs FIRST, drop degenerate slivers, and find connected islands BEFORE tile wrapping
        # so an island straddling u=1 or v=1 stays intact instead of tearing along the tile boundary.
        k = np.rint(tris.astype(np.float64) * q).astype(np.int64)
        a, b, c = k[:, 0], k[:, 1], k[:, 2]
        area = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
        keep = np.abs(area) > 20                                   # (UV area < 1e-9) slivers have no inside
        k = k[keep]
        area = area[keep]
        if not len(k):
            continue

        n = len(k)
        pts_u, vid = np.unique(k.reshape(-1, 2), axis=0, return_inverse=True)
        local_lab = _island_labels(vid.reshape(n, 3), len(pts_u))
        n_local = int(local_lab.max()) + 1

        # Shift any island whose entire bounding box sits outside [0, 1] rigidly back into [0, 1].
        by_l = np.argsort(local_lab, kind="stable")
        cuts = np.r_[0, np.flatnonzero(np.diff(local_lab[by_l])) + 1]
        tmin = k.min(axis=1)[by_l]
        tmax = k.max(axis=1)[by_l]
        bmin = np.minimum.reduceat(tmin, cuts, axis=0)
        bmax = np.maximum.reduceat(tmax, cuts, axis=0)
        tol = 10                                                   # 1e-4 in q-space
        out_u = (bmin[:, 0] >= q - tol) | (bmax[:, 0] <= tol)
        out_v = (bmin[:, 1] >= q - tol) | (bmax[:, 1] <= tol)
        if out_u.any() or out_v.any():
            center = (bmin + bmax) // 2
            shift = np.zeros((n_local, 2), dtype=np.int64)
            shift[out_u, 0] = (center[out_u, 0] // q) * q
            shift[out_v, 1] = (center[out_v, 1] // q) * q
            k = k - shift[local_lab][:, None, :]

        lab = local_lab + n_isl
        n_isl += n_local

        # Extract border edges separately for +winding and -winding triangles so left/right mirrored
        # UV halves sitting on identical coordinates never cancel each other's shared boundary edges.
        for winding_mask in (area > 0, area < 0):
            if not winding_mask.any():
                continue
            kw = k[winding_mask]
            lw = lab[winding_mask]
            nw = len(kw)
            aw, bw, cw = kw[:, 0], kw[:, 1], kw[:, 2]
            e0 = np.concatenate([aw, bw, cw])
            e1 = np.concatenate([bw, cw, aw])
            third = np.concatenate([cw, aw, bw])
            tri_of = np.tile(np.arange(nw), 3)
            swap = (e0[:, 0] > e1[:, 0]) | ((e0[:, 0] == e1[:, 0]) & (e0[:, 1] > e1[:, 1]))
            lo = np.where(swap[:, None], e1, e0)
            hi = np.where(swap[:, None], e0, e1)
            side = np.sign(
                (hi[:, 0] - lo[:, 0]) * (third[:, 1] - lo[:, 1])
                - (hi[:, 1] - lo[:, 1]) * (third[:, 0] - lo[:, 0])
            )
            edges = np.concatenate([lo, hi], axis=1)
            uniq, first, inv = np.unique(edges, axis=0, return_index=True, return_inverse=True)
            balance = np.bincount(inv.reshape(-1), weights=side, minlength=len(uniq))
            border = balance != 0
            if border.any():
                edge_chunks.append(uniq[border])
                owner_chunks.append(lw[tri_of[first[border]]])

        tri_chunks.append(k.astype(np.float64) / q)
        isl_chunks.append(lab)

    if not edge_chunks:
        return False
    E = np.concatenate(edge_chunks)
    owner = np.concatenate(owner_chunks)

    skipped = _covering_islands(np.concatenate(tri_chunks), np.concatenate(isl_chunks), n_isl, OVERLAP_LIMIT)
    if skipped:
        E = E[~np.isin(owner, list(skipped))]
        if on_skip:
            on_skip(len(skipped))

    e = np.unique(E, axis=0).astype(np.float64) / q                # (m, 4): u0 v0 u1 v1
    e = e[(e[:, 0] != e[:, 2]) | (e[:, 1] != e[:, 3])]
    # An edge longer than a whole texture is a tiling seam; drawing it would only put a diagonal across the picture.
    e = e[(np.abs(e[:, 0] - e[:, 2]) <= 1.001) & (np.abs(e[:, 1] - e[:, 3]) <= 1.001)]
    e = _wrap_and_clip_uv_edges(e)
    if not len(e):
        return False

    # Exact GPU texel-center coordinates: pixel center x sits at u = (x + 0.5) / w.
    px = np.empty_like(e)
    px[:, [0, 2]] = np.clip(e[:, [0, 2]] * w - 0.5, 0.0, w - 1.0)
    px[:, [1, 3]] = np.clip((1.0 - e[:, [1, 3]]) * h - 0.5, 0.0, h - 1.0)
    segs = np.rint(px).astype(np.int32).tolist()

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    if len(segs) <= OUTLINE_LIMIT:
        for x0, y0, x1, y1 in segs:
            draw.line((x0, y0, x1, y1), fill=(0, 0, 0, 175), width=3)
    for x0, y0, x1, y1 in segs:
        draw.line((x0, y0, x1, y1), fill=(255, 255, 255, 255), width=1)
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    img.save(str(out_path), format="PNG", compress_level=3)
    return True
