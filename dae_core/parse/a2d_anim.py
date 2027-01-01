"""
a2d_anim.py - Dagor Anim2Data (.a2d) -> glTF animation.

Pipeline (all verified on fa_18e_block_2_anim.a2d):
  GRP resource bytes  ->  CompressedData (3-byte size + method 0x80 = Oodle; the app's own daKernel Oodle)
                      ->  'ANIM' v3 container: 16-byte header, ACL 2.1 buffer, then one name per ACL track
                      ->  acl_decode.decode()  (pure numpy port of ACL's decompressor)
                      ->  per-frame TRS written as glTF animation channels on the already-exported GLB nodes

Conventions (checked against the exported GLB, every one of the 312 bones matches at frame 0):
  * a2d keys are absolute LOCAL transforms in the same space as the exporter's node.tm; no axis conversion
  * tracks are matched to GLB nodes by name
  * gltf_conv decomposes tm with "flip X scale if det < 0"; keys are composed to a matrix and decomposed with
    that same rule, otherwise mirrored bones (a2d scale (1,1,-1), GLB scale (-1,1,1)) would rotate wrongly
"""
from __future__ import annotations

import json
import os
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import numpy as np

try:
    from parse.acl_decode import decode as acl_decode
    from parse import anm_clips
except ImportError:                      # running outside the app (tests)
    from acl_decode import decode as acl_decode
    import anm_clips

Say = Callable[[str], None]

# Blender's timeline starts at frame 1 while glTF times start at 0 s, so the clip's first key (the rest pose)
# would sit on frame 0, one frame before the visible range. Shifting every key time by this many frames puts the
# rest pose on Blender's start frame. Set to 0 for no shift (keys then start at t = 0 s).
TIME_OFFSET_FRAMES = 1

# With an animtree available the a2d is also split into one glTF animation per mechanism (gear, flaps, hook ...).
# True: the full, unsplit clip is written as well (it is the original export and plays everything at once; costs
# about the size of the a2d again). False: only the named clips.
KEEP_FULL_CLIP = True

# Whole-track maths instead of one tiny numpy call per bone and frame, and one ACL decode per a2d instead of two.
# Same result up to float rounding in the last bits of float64 (the glTF stores float32). WTX_FAST_MATH=0 switches it off.
FAST_MATH = os.environ.get("WTX_FAST_MATH", "1") != "0"


# ----------------------------------------------------------------------------------------------------------------
# container
# ----------------------------------------------------------------------------------------------------------------
@dataclass
class A2d:
    version: int
    track_names: list
    label_names: list
    acl_blob: bytes = field(repr=False, default=b"")


def unwrap(raw: bytes) -> bytes:
    """GRP bytes -> plain 'ANIM' container. Uses the app's CompressedData (Oodle via daKernel)."""
    if raw[:4] == b"ANIM":
        return raw
    from util.decompression import CompressedData
    from util.fileread import BinFile
    out = CompressedData(BinFile(raw)).decompress()
    if not out or out[:4] != b"ANIM":
        raise ValueError("a2d did not unpack to an ANIM container (compression method unsupported?)")
    return bytes(out)


def parse_container(data: bytes) -> A2d:
    label, version, hdr_size, _unk = struct.unpack_from("<4sIII", data, 0)
    if label != b"ANIM":
        raise ValueError("not an ANIM container")
    if version >> 8 != 3:
        raise ValueError(f"unsupported ANIM version {version:#x} (only v3 / ACL is supported)")
    acl_size = struct.unpack_from("<I", data, hdr_size)[0]
    blob = bytes(data[hdr_size:hdr_size + acl_size])
    num_tracks = struct.unpack_from("<I", blob, 16)[0]          # tracks_header.num_tracks

    pos, names = hdr_size + acl_size, []
    while pos < len(data):
        end = data.index(0, pos)
        s = data[pos:end]
        if not s or not all(32 <= c < 127 for c in s):
            break
        names.append(s.decode("ascii"))
        pos = end + 1
    if len(names) < num_tracks:
        raise ValueError(f"only {len(names)} names for {num_tracks} tracks")
    return A2d(version, names[:num_tracks], names[num_tracks:], blob)


# ----------------------------------------------------------------------------------------------------------------
# math (mirrors gltf_conv's node decomposition)
# ----------------------------------------------------------------------------------------------------------------
def _quat_to_mat(q):
    x, y, z, w = q
    return np.array([[1 - 2*(y*y + z*z), 2*(x*y - z*w), 2*(x*z + y*w)],
                     [2*(x*y + z*w), 1 - 2*(x*x + z*z), 2*(y*z - x*w)],
                     [2*(x*z - y*w), 2*(y*z + x*w), 1 - 2*(x*x + y*y)]])


def _mat_to_quat(R):
    t = np.trace(R)
    if t > 0:
        s = np.sqrt(t + 1) * 2; w = .25 * s
        x = (R[2, 1] - R[1, 2]) / s; y = (R[0, 2] - R[2, 0]) / s; z = (R[1, 0] - R[0, 1]) / s
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = np.sqrt(1 + R[0, 0] - R[1, 1] - R[2, 2]) * 2; w = (R[2, 1] - R[1, 2]) / s; x = .25 * s
        y = (R[0, 1] + R[1, 0]) / s; z = (R[0, 2] + R[2, 0]) / s
    elif R[1, 1] > R[2, 2]:
        s = np.sqrt(1 + R[1, 1] - R[0, 0] - R[2, 2]) * 2; w = (R[0, 2] - R[2, 0]) / s; x = (R[0, 1] + R[1, 0]) / s
        y = .25 * s; z = (R[1, 2] + R[2, 1]) / s
    else:
        s = np.sqrt(1 + R[2, 2] - R[0, 0] - R[1, 1]) * 2; w = (R[1, 0] - R[0, 1]) / s; x = (R[0, 2] + R[2, 0]) / s
        y = (R[1, 2] + R[2, 1]) / s; z = .25 * s
    q = np.array([x, y, z, w]); return q / np.linalg.norm(q)


def _decompose_mat3(M):
    """3x3 linear matrix -> (quat xyzw, scale) using gltf_conv's negative-det X-flip rule."""
    cols = [M[:, i].copy() for i in range(3)]
    sc = [float(np.linalg.norm(c)) for c in cols]
    for i in range(3):
        if sc[i] > 1e-6:
            cols[i] /= sc[i]
    R = np.column_stack(cols)
    if np.linalg.det(R) < 0:
        R[:, 0] *= -1; sc[0] *= -1
    return _mat_to_quat(R), np.array(sc)


def _decompose_mat3_batch(M):
    """Vectorized _decompose_mat3 over (n, 3, 3) -> (quats (n, 4) float64, scales (n, 3))."""
    sc = np.linalg.norm(M, axis=1)                         # column norms, (n, 3)
    R = M / np.where(sc > 1e-6, sc, 1.0)[:, None, :]
    neg = np.linalg.det(R) < 0
    R[neg, :, 0] *= -1
    sc[neg, 0] *= -1
    with np.errstate(all="ignore"):
        r00, r01, r02 = R[:, 0, 0], R[:, 0, 1], R[:, 0, 2]
        r10, r11, r12 = R[:, 1, 0], R[:, 1, 1], R[:, 1, 2]
        r20, r21, r22 = R[:, 2, 0], R[:, 2, 1], R[:, 2, 2]
        t = r00 + r11 + r22
        s0 = np.sqrt(t + 1) * 2
        q0 = np.stack([(r21 - r12) / s0, (r02 - r20) / s0, (r10 - r01) / s0, .25 * s0], 1)
        s1 = np.sqrt(1 + r00 - r11 - r22) * 2
        q1 = np.stack([.25 * s1, (r01 + r10) / s1, (r02 + r20) / s1, (r21 - r12) / s1], 1)
        s2 = np.sqrt(1 + r11 - r00 - r22) * 2
        q2 = np.stack([(r01 + r10) / s2, .25 * s2, (r12 + r21) / s2, (r02 - r20) / s2], 1)
        s3 = np.sqrt(1 + r22 - r00 - r11) * 2
        q3 = np.stack([(r02 + r20) / s3, (r12 + r21) / s3, .25 * s3, (r10 - r01) / s3], 1)
        c0 = t > 0
        c1 = (r00 > r11) & (r00 > r22)
        c2 = r11 > r22
        q = np.select([c0[:, None], c1[:, None], c2[:, None]], [q0, q1, q2], q3)
        q = q / np.linalg.norm(q, axis=1)[:, None]
    return q, sc


def _decompose(q, s):
    """rotation+scale as stored in the a2d -> (quat, scale) the way gltf_conv writes node TRS"""
    M = _quat_to_mat(q) * np.asarray(s, float)[None, :]
    return _decompose_mat3(M)


def _decompose_batch(Q, S):
    """_decompose() for all frames of one track at once. Q (n, 4) xyzw, S (n, 3) -> (quats (n, 4) float64, scales (n, 3))"""
    Q = np.asarray(Q)
    x, y, z, w = Q[:, 0], Q[:, 1], Q[:, 2], Q[:, 3]
    n = len(Q)
    M = np.empty((n, 3, 3), Q.dtype)                       # in the quaternion's own dtype, like _quat_to_mat
    M[:, 0, 0] = 1 - 2*(y*y + z*z); M[:, 0, 1] = 2*(x*y - z*w); M[:, 0, 2] = 2*(x*z + y*w)
    M[:, 1, 0] = 2*(x*y + z*w); M[:, 1, 1] = 1 - 2*(x*x + z*z); M[:, 1, 2] = 2*(y*z - x*w)
    M[:, 2, 0] = 2*(x*z - y*w); M[:, 2, 1] = 2*(y*z + x*w); M[:, 2, 2] = 1 - 2*(x*x + y*y)
    M = M * np.asarray(S, float)[:, None, :]
    return _decompose_mat3_batch(M)


def _mats_trs(M):
    """Decompose (nf, 3, 3) matrices into continuous-hemisphere (quat (nf, 4), scale (nf, 3))."""
    nf = len(M)
    if FAST_MATH:
        try:
            q, s = _decompose_mat3_batch(M)
            q = _one_hemisphere(q)
            if q is not None:
                return q, s
        except Exception:
            pass
    dec = [_decompose_mat3(M[f]) for f in range(nf)]
    q = np.array([d[0] for d in dec]); s = np.array([d[1] for d in dec])
    for f in range(1, nf):
        if np.dot(q[f], q[f - 1]) < 0:
            q[f] = -q[f]
    return q, s


def _trs_to_mat4(t, r, s):
    M = np.eye(4, dtype=float)
    M[:3, :3] = _quat_to_mat(r) * np.asarray(s, float)[None, :]
    M[:3, 3] = t
    return M


def _trs_to_mat4_batch(T, R, S):
    """(nf, 3), (nf, 4), (nf, 3) -> (nf, 4, 4) float64."""
    R = np.asarray(R, float)
    x, y, z, w = R[:, 0], R[:, 1], R[:, 2], R[:, 3]
    n = len(R)
    M = np.zeros((n, 4, 4), float)
    M[:, 0, 0] = 1 - 2*(y*y + z*z); M[:, 0, 1] = 2*(x*y - z*w); M[:, 0, 2] = 2*(x*z + y*w)
    M[:, 1, 0] = 2*(x*y + z*w); M[:, 1, 1] = 1 - 2*(x*x + z*z); M[:, 1, 2] = 2*(y*z - x*w)
    M[:, 2, 0] = 2*(x*z - y*w); M[:, 2, 1] = 2*(y*z + x*w); M[:, 2, 2] = 1 - 2*(x*x + y*y)
    M[:, :3, :3] *= np.asarray(S, float)[:, None, :]
    M[:, :3, 3] = T
    M[:, 3, 3] = 1.0
    return M


def _build_rest_pose(nodes: list):
    """Extract parent map, rest TRS, rest local 4x4, and rest world 4x4 for all glTF nodes."""
    n = len(nodes)
    parent = [None] * n
    for i, nd in enumerate(nodes):
        for ch in nd.get("children") or ():
            if 0 <= ch < n:
                parent[ch] = i
    rest_t = [None] * n
    rest_r = [None] * n
    rest_s = [None] * n
    local_m = [None] * n
    for i, nd in enumerate(nodes):
        if "matrix" in nd:
            M = np.array(nd["matrix"], float).reshape(4, 4).T
            local_m[i] = M
            rest_t[i] = M[:3, 3].copy()
            q, s = _decompose_mat3(M[:3, :3])
            rest_r[i], rest_s[i] = q, s
        else:
            t = np.array(nd.get("translation", (0.0, 0.0, 0.0)), float)
            r = np.array(nd.get("rotation", (0.0, 0.0, 0.0, 1.0)), float)
            s = np.array(nd.get("scale", (1.0, 1.0, 1.0)), float)
            rest_t[i], rest_r[i], rest_s[i] = t, r, s
            local_m[i] = _trs_to_mat4(t, r, s)
    world_m = [None] * n
    visiting = set()

    def get_w(idx):
        if world_m[idx] is not None:
            return world_m[idx]
        if idx in visiting:
            return local_m[idx]
        visiting.add(idx)
        p = parent[idx]
        w = local_m[idx] if p is None else (get_w(p) @ local_m[idx])
        visiting.discard(idx)
        world_m[idx] = w
        return w

    for i in range(n):
        get_w(i)
    return parent, rest_t, rest_r, rest_s, local_m, world_m


def _one_hemisphere(q):
    """Same sign choice as the frame-by-frame loop (each key against the already flipped previous one), without the loop.
    None when two neighbouring keys are (almost) perpendicular: there the loop's choice hangs on a rounding error."""
    if len(q) < 2:
        return q.copy()
    d = np.einsum("ij,ij->i", q[1:], q[:-1])
    if (np.abs(d) < 1e-9).any():
        return None
    sign = np.concatenate(([1.0], np.cumprod(np.where(d < 0, -1.0, 1.0))))
    return q * sign[:, None]


def _track_trs(R, S, nf, cache=None, key=None):
    """(quat (nf, 4), scale (nf, 3)) of one track the way gltf_conv writes node TRS. Cached per key: the full clip and the
    named clips ask for the same tracks again."""
    if cache is not None and key in cache:
        return cache[key]
    res = None
    if FAST_MATH:
        try:
            q, s = _decompose_batch(R, S)
            q = _one_hemisphere(q)
            if q is not None:
                res = (q, s)
        except Exception:
            res = None
    if res is None:
        dec = [_decompose(R[f], S[f]) for f in range(nf)]
        q = np.array([d[0] for d in dec]); s = np.array([d[1] for d in dec])
        for f in range(1, nf):                       # one hemisphere -> shortest-path slerp
            if np.dot(q[f], q[f - 1]) < 0:
                q[f] = -q[f]
        res = (q, s)
    elif cache is not None:
        cache[key] = res
    return res


# ----------------------------------------------------------------------------------------------------------------
# GLB
# ----------------------------------------------------------------------------------------------------------------
def read_glb(path):
    d = Path(path).read_bytes()
    jl, _ = struct.unpack_from("<II", d, 12)
    js = json.loads(d[20:20 + jl])
    off = 20 + jl
    bl, _ = struct.unpack_from("<II", d, off)
    return js, bytearray(d[off + 8:off + 8 + bl])


def write_glb(path, js, binb):
    while len(binb) % 4:
        binb.append(0)
    jb = json.dumps(js, separators=(",", ":")).encode()
    jb += b" " * ((4 - len(jb) % 4) % 4)
    total = 12 + 8 + len(jb) + 8 + len(binb)
    with open(path, "wb") as f:
        f.write(struct.pack("<4sII", b"glTF", 2, total))
        f.write(struct.pack("<II", len(jb), 0x4E4F534A)); f.write(jb)
        f.write(struct.pack("<II", len(binb), 0x004E4942)); f.write(bytes(binb))


def _find_ref_node(M0, ni, parent, world_m, world_inv):
    """If M0 disagrees with local_m[ni], find a node ci != parent[ni], ni (and not a descendant of ni)
    such that inv(W[ci]) @ W[ni] matches M0 within 0.015 (preferring ancestors of ni on ties)."""
    pi = parent[ni]
    anc = set()
    c = pi
    while c is not None and c not in anc:
        anc.add(c)
        c = parent[c]

    W_ni = world_m[ni]
    best_err, best_ci, best_anc = 0.015, None, False
    for ci, W_inv in enumerate(world_inv):
        if W_inv is None or ci == ni or ci == pi:
            continue
        # exclude descendants of ni to prevent cycles
        x = parent[ci]
        is_desc = False
        seen = 0
        while x is not None and seen < len(parent):
            if x == ni:
                is_desc = True
                break
            x = parent[x]
            seen += 1
        if is_desc:
            continue
        e = float(np.max(np.abs(M0 - (W_inv @ W_ni))))
        is_a = ci in anc
        if e < best_err - 1e-4 or (abs(e - best_err) <= 1e-4 and is_a and not best_anc):
            best_err, best_ci, best_anc = e, ci, is_a
    return best_ci


def add_animation(js: dict, binb: bytearray, a2d: A2d, name: str, say: Say = print,
                  only_animated: bool = True, frame_range: Optional[tuple] = None,
                  track_filter: Optional[Callable[[str], bool]] = None, extras: Optional[dict] = None,
                  decoded: Optional[dict] = None) -> int:
    """Decode `a2d` and append one animation to the glTF dict / binary chunk. Returns the channel count.

    track_filter: keep only the tracks whose name it accepts (used to cut one mechanism out of the whole a2d).
    extras:       stored as the glTF animation's "extras" (the Blender side reads it to know what a clip is).
    decoded:      acl_decode() result of this a2d, so splitting into many clips decodes it once.
    A clip without any channel is not written (returns 0)."""
    tr = decoded if decoded is not None else acl_decode(a2d.acl_blob)
    rot, trans, scale, rate = tr["rot"], tr["trans"], tr["scale"], tr["rate"]
    f0, f1 = frame_range if frame_range else (0, rot.shape[0] - 1)
    nf = f1 - f0 + 1
    times = ((np.arange(nf) + TIME_OFFSET_FRAMES) / rate).astype("<f4")

    nodes = js["nodes"]
    names = {}
    for i, n in enumerate(nodes):
        names.setdefault(n.get("name"), i)

    parent, rest_t, rest_r, rest_s, local_m, world_m = _build_rest_pose(nodes)
    world_inv = None                                 # computed lazily only if a track disagrees with local_m

    def add_acc(arr, typ):
        while len(binb) % 4:
            binb.append(0)
        start = len(binb)
        raw = np.ascontiguousarray(arr, "<f4")
        binb.extend(raw.tobytes())
        js.setdefault("bufferViews", []).append({"buffer": 0, "byteOffset": start, "byteLength": int(raw.nbytes)})
        acc = {"bufferView": len(js["bufferViews"]) - 1, "componentType": 5126, "count": int(len(raw)), "type": typ}
        if typ == "SCALAR":
            acc["min"], acc["max"] = [float(raw.min())], [float(raw.max())]
        js.setdefault("accessors", []).append(acc)
        return len(js["accessors"]) - 1

    # Pass 1: collect active tracks and detect mirrored-Z sign drops or stale parent-space tracks
    entries = []
    by_node = {}
    missing = 0
    rebased_count = 0
    zflip_count = 0
    cache = tr.setdefault("_trs_cache", {}) if FAST_MATH else None

    for k, nm in enumerate(a2d.track_names):
        if track_filter is not None and not track_filter(nm):
            continue
        ni = names.get(nm)
        if ni is None:
            missing += 1
            continue
        R, T, S = rot[f0:f1 + 1, k], trans[f0:f1 + 1, k], scale[f0:f1 + 1, k]
        anim = [bool(np.ptp(R, 0).max() > 1e-6), bool(np.ptp(T, 0).max() > 1e-6), bool(np.ptp(S, 0).max() > 1e-6)]
        if only_animated and not any(anim):
            continue

        ref_ci = None
        zflip = False
        S_use = S
        M0 = _trs_to_mat4(T[0], R[0], S[0])
        loc = local_m[ni]
        err_loc = float(np.max(np.abs(M0 - loc)))
        if err_loc > 0.05:
            # Case A: mirrored bone whose a2d scale dropped the negative Z sign (Mf * diag(1,1,-1) == loc)
            if float(np.linalg.det(loc[:3, :3])) < 0.0:
                for fi in (0, nf // 2, -1):
                    Mf = M0 if fi == 0 else _trs_to_mat4(T[fi], R[fi], S[fi])
                    if (float(np.linalg.det(Mf[:3, :3])) > 0.0
                            and float(np.max(np.abs(T[fi] - loc[:3, 3]))) < 0.015):
                        Mf_z = Mf[:3, :3].copy()
                        Mf_z[:, 2] *= -1.0
                        if float(np.max(np.abs(Mf_z - loc[:3, :3]))) < 0.015:
                            zflip = True
                            S_use = S.copy()
                            S_use[:, 2] *= -1.0
                            zflip_count += 1
                            break
            # Case B: track was authored in another bone's space (skeleton reparented without re-exporting a2d)
            if not zflip:
                mid_err = min(
                    float(np.max(np.abs(_trs_to_mat4(T[nf // 2], R[nf // 2], S[nf // 2]) - loc))),
                    float(np.max(np.abs(_trs_to_mat4(T[-1], R[-1], S[-1]) - loc))),
                )
                if mid_err > 0.02:
                    if world_inv is None:
                        world_inv = []
                        for W in world_m:
                            try:
                                world_inv.append(np.linalg.inv(W) if abs(float(np.linalg.det(W[:3, :3]))) > 1e-9 else None)
                            except np.linalg.LinAlgError:
                                world_inv.append(None)
                    ref_ci = _find_ref_node(M0, ni, parent, world_m, world_inv)
                    if ref_ci is not None:
                        rebased_count += 1

        entry = {"k": k, "nm": nm, "ni": ni, "R": R, "T": T, "S": S_use, "anim": anim, "ref_ci": ref_ci, "zflip": zflip}
        entries.append(entry)
        by_node[ni] = entry

    # Precompute normal/zflip TRS so world_anim() matches what glTF viewers evaluate for every parent/ref node
    for e in entries:
        if e["ref_ci"] is None:
            ckey = (e["k"], f0, f1, e["zflip"]) if e["zflip"] else (e["k"], f0, f1)
            q, s = _track_trs(e["R"], e["S"], nf, cache, ckey)
            e["q"], e["s"] = q, s
            e["anim"] = [
                bool(np.ptp(q, 0).max() > 1e-6),
                bool(np.ptp(e["T"], 0).max() > 1e-6),
                bool(np.ptp(s, 0).max() > 1e-6),
            ]

    # Pass 2: re-base any track whose authored reference bone differs from its current skeleton parent
    if rebased_count:
        world_anim_cache = {}
        visiting = set()

        def world_anim(idx):
            if idx in world_anim_cache:
                return world_anim_cache[idx]
            if idx in visiting:
                return np.broadcast_to(world_m[idx], (nf, 4, 4)).copy()
            visiting.add(idx)
            e = by_node.get(idx)
            if e is not None and e["ref_ci"] is not None:
                W_ref = world_anim(e["ref_ci"])
                M_loc = _trs_to_mat4_batch(e["T"], e["R"], e["S"])
                W = W_ref @ M_loc
            else:
                p = parent[idx]
                W_p = world_anim(p) if p is not None else None
                if e is not None:
                    a = e["anim"]
                    T_eff = e["T"] if (a[1] or not only_animated) else np.broadcast_to(rest_t[idx], (nf, 3))
                    Q_eff = e["q"] if (a[0] or not only_animated) else np.broadcast_to(rest_r[idx], (nf, 4))
                    S_eff = e["s"] if (a[2] or not only_animated) else np.broadcast_to(rest_s[idx], (nf, 3))
                    M_loc = _trs_to_mat4_batch(T_eff, Q_eff, S_eff)
                    W = M_loc if W_p is None else (W_p @ M_loc)
                else:
                    L = local_m[idx]
                    W = np.broadcast_to(L, (nf, 4, 4)) if W_p is None else (W_p @ L)
            visiting.discard(idx)
            world_anim_cache[idx] = W
            return W

        rebased_updates = []
        for e in entries:
            if e["ref_ci"] is None:
                continue
            ni = e["ni"]
            pi = parent[ni]
            W_ref = world_anim(e["ref_ci"])
            M_a2d = _trs_to_mat4_batch(e["T"], e["R"], e["S"])
            W_target = W_ref @ M_a2d
            world_anim_cache[ni] = W_target
            if pi is not None:
                W_p = world_anim(pi)
                dets = np.abs(np.linalg.det(W_p[:, :3, :3]))
                if np.all(dets > 1e-12):
                    W_p_inv = np.linalg.inv(W_p)
                else:
                    W_p_inv = np.empty_like(W_p)
                    for fi in range(len(W_p)):
                        try:
                            W_p_inv[fi] = np.linalg.inv(W_p[fi]) if dets[fi] > 1e-12 else np.linalg.pinv(W_p[fi])
                        except np.linalg.LinAlgError:
                            W_p_inv[fi] = np.eye(4, dtype=W_p.dtype)
                M_new = W_p_inv @ W_target
            else:
                M_new = W_target
            T_new = M_new[:, :3, 3]
            q_new, s_new = _mats_trs(M_new[:, :3, :3])
            rebased_updates.append((e, T_new, q_new, s_new))

        for e, T_new, q_new, s_new in rebased_updates:
            e["T"], e["q"], e["s"] = T_new, q_new, s_new
            e["anim"] = [
                bool(np.ptp(q_new, 0).max() > 1e-6),
                bool(np.ptp(T_new, 0).max() > 1e-6),
                bool(np.ptp(s_new, 0).max() > 1e-6),
            ]

    t_acc = None                                     # created with the first channel, so an empty clip adds nothing
    samplers, channels = [], []
    for e in entries:
        anim = e["anim"]
        if only_animated and not any(anim):
            continue
        if t_acc is None:
            t_acc = add_acc(times, "SCALAR")
        ni, q, T, s = e["ni"], e["q"], e["T"], e["s"]
        for flag, path, arr, typ in ((anim[0], "rotation", q, "VEC4"), (anim[1], "translation", T, "VEC3"),
                                     (anim[2], "scale", s, "VEC3")):
            if flag or not only_animated:
                samplers.append({"input": t_acc, "output": add_acc(arr, typ), "interpolation": "LINEAR"})
                channels.append({"sampler": len(samplers) - 1, "target": {"node": ni, "path": path}})
    if not channels:
        return 0
    anim = {"name": name, "samplers": samplers, "channels": channels}
    if extras:
        anim["extras"] = extras
    js.setdefault("animations", []).append(anim)
    if js.get("buffers"):
        js["buffers"][0]["byteLength"] = len(binb)
    notes = []
    if missing:
        notes.append(f"{missing} track(s) without a matching node")
    if rebased_count:
        notes.append(f"{rebased_count} rebased")
    if zflip_count:
        notes.append(f"{zflip_count} mirror-aligned")
    say(f"  animation '{name}': {len(channels)} channels, {nf} frames @ {rate:g} fps"
        + (f", {', '.join(notes)}" if notes else ""))
    return len(channels)


def add_named_clips(js: dict, binb: bytearray, a2d: A2d, graph: dict, res_name: str, say: Say = print,
                    suffix: str = "", decoded: Optional[dict] = None) -> int:
    """Split `a2d` into one animation per mechanism of the animtree `graph` (anm_graph.extract output).
    Returns the number of clips written. Clip names: 'gear', 'flaps', 'hook', ... (+ suffix when several a2d)."""
    groups = anm_clips.build_groups(graph)
    hits, unclaimed = anm_clips.match_tracks(groups, a2d.track_names)
    if decoded is None:
        decoded = acl_decode(a2d.acl_blob)
    written = 0
    for gname, tracks in hits.items():
        g = groups[gname]
        keep = set(tracks)
        n = add_animation(js, binb, a2d, gname + suffix, say, track_filter=keep.__contains__, decoded=decoded,
                          extras={"wt_group": gname, "wt_params": g.params, "wt_source": res_name})
        written += bool(n)
    skipped = [g for g in groups if g not in hits]
    say(f"  named clips: {written} written from {len(groups)} mechanisms in the animtree"
        f" ({len(skipped)} matched no track in this a2d, {len(unclaimed)} track(s) belong to no mechanism)")
    return written


def _axis_angle_mats(axis, angles_rad):
    """Rodrigues rotation matrices (nf, 3, 3) for unit `axis` and array `angles_rad`."""
    ax = np.asarray(axis, float)
    nrm = float(np.linalg.norm(ax))
    if nrm < 1e-8:
        return np.broadcast_to(np.eye(3), (len(angles_rad), 3, 3)).copy()
    kx, ky, kz = ax / nrm
    c = np.cos(angles_rad)
    s = np.sin(angles_rad)
    v = 1.0 - c
    M = np.empty((len(angles_rad), 3, 3), float)
    M[:, 0, 0] = kx * kx * v + c
    M[:, 0, 1] = kx * ky * v - kz * s
    M[:, 0, 2] = kx * kz * v + ky * s
    M[:, 1, 0] = ky * kx * v + kz * s
    M[:, 1, 1] = ky * ky * v + c
    M[:, 1, 2] = ky * kz * v - kx * s
    M[:, 2, 0] = kz * kx * v - ky * s
    M[:, 2, 1] = kz * ky * v + kx * s
    M[:, 2, 2] = kz * kz * v + c
    return M


def _proc_sweep(proc: dict):
    """Return (kind, values) for one procedural animtree controller, or None to skip.
    kind == 'rot': values are angles in degrees (nf,); kind == 'trans': signed displacements in meters (nf,)."""
    nm = (proc.get("name") or "").lower()
    pm = (proc.get("param") or "").lower()
    # Skip generic gameplay turret/gun aiming controllers (not fold/spin animations)
    if nm.endswith(("_yaw", "_pitch")) and ("turret" in nm or "gun" in nm):
        return None

    is_rot = bool(proc.get("is_rot"))
    bounds = [float(b) for b in (proc.get("bounds") or ()) if abs(float(b)) > 1e-5]
    mul = proc.get("mul")
    mod = proc.get("mod")
    rate = proc.get("change_rate")
    alias = (proc.get("alias") or "").lower()
    kmul = float(proc.get("k_mul") or 1.0)

    if not is_rot:
        # Linear translation controller (e.g. gun_shutter_move: dirAxis + mod=0.15)
        dist = None
        if mod is not None and 0.005 <= abs(float(mod)) <= 10.0:
            dist = float(mod) * kmul
        elif bounds:
            dist = bounds[0] * kmul
        if dist is None or abs(dist) < 1e-4:
            return None
        nf = 31
        return "trans", np.linspace(0.0, dist, nf)

    # Continuous spinner: radar dish spin, amphibious propellers, rotary cannon barrels
    is_spinner = (
        "radar_drive" in alias
        or "radar_b_rotate" in pm
        or "screw" in nm
        or "screw" in pm
        or "gun_rotate" in nm
        or "gun_rotate" in pm
        or (rate is not None and abs(float(rate)) >= 360.0 and not bounds)
    )
    if is_spinner:
        nf = 61
        sign = -1.0 if (rate is not None and float(rate) < 0) else 1.0
        return "rot", np.linspace(0.0, sign * 360.0, nf) * kmul

    # Explicit clamp bound from animtree rules (e.g. radar_deploy -> -90 or -65, hatch_toggle -> 20)
    if bounds:
        # Pick the bound with the largest magnitude <= 360 deg (avoids tiny 1.0 flag thresholds)
        ang_bounds = [b for b in bounds if 2.0 <= abs(b) <= 360.0]
        if ang_bounds:
            target = max(ang_bounds, key=abs)
            nf = 46
            return "rot", np.linspace(0.0, target * kmul, nf)

    # Symmetric steering/rudder multiplier (e.g. p_rudder_angle = steering_param * 20.0)
    if mul is not None and 2.0 <= abs(float(mul)) <= 180.0:
        amp = float(mul) * kmul
        a1 = np.linspace(0.0, amp, 16)
        a2 = np.linspace(amp, -amp, 31)[1:]
        a3 = np.linspace(-amp, 0.0, 16)[1:]
        return "rot", np.concatenate([a1, a2, a3])

    # Hatch / deploy / tracking-radar fallbacks when animtree omits explicit clamp bounds
    if "hatch" in nm or "hatch" in pm:
        sign = -1.0 if (rate is not None and float(rate) < 0) else 1.0
        return "rot", np.linspace(0.0, sign * 90.0 * kmul, 46)
    if "deploy" in nm or "deploy" in pm or "fold" in nm:
        sign = -1.0 if (rate is None or float(rate) <= 0) else 1.0
        return "rot", np.linspace(0.0, sign * 90.0 * kmul, 46)
    if "radar" in nm or "radar" in pm:
        return "rot", np.linspace(0.0, 45.0 * kmul, 46)
    return None


def add_procedural_clips(js: dict, binb: bytearray, graph: dict, say: Say = print) -> int:
    """Synthesize glTF animation clips from procedural animtree controllers (spinning/folding radars, hatches,
    amphibious propellers, rotary barrels, shutters)."""
    procs = graph.get("procedural") or []
    if not procs:
        return 0

    nodes = js["nodes"]
    names = {}
    for i, n in enumerate(nodes):
        names.setdefault(n.get("name"), i)
    _, rest_t, rest_r, rest_s, local_m, _ = _build_rest_pose(nodes)

    existing_names = {a.get("name") for a in js.get("animations") or ()}
    rate = 30.0

    def add_acc(arr, typ):
        while len(binb) % 4:
            binb.append(0)
        start = len(binb)
        raw = np.ascontiguousarray(arr, "<f4")
        binb.extend(raw.tobytes())
        js.setdefault("bufferViews", []).append({"buffer": 0, "byteOffset": start, "byteLength": int(raw.nbytes)})
        acc = {"bufferView": len(js["bufferViews"]) - 1, "componentType": 5126, "count": int(len(raw)), "type": typ}
        if typ == "SCALAR":
            acc["min"], acc["max"] = [float(raw.min())], [float(raw.max())]
        js.setdefault("accessors", []).append(acc)
        return len(js["accessors"]) - 1

    written = 0
    seen_sig = set()
    for proc in procs:
        sweep = _proc_sweep(proc)
        if sweep is None:
            continue
        kind, vals = sweep
        targets = proc.get("targets") or []
        axis = proc.get("dir_axis") or [0.0, 1.0, 0.0]
        wt2 = float(proc.get("target_wt2", 1.0))

        # Deduplicate identical (targets, param) controllers
        sig = (tuple(targets), proc.get("param"), kind)
        if sig in seen_sig:
            continue
        seen_sig.add(sig)

        nf = len(vals)
        times = ((np.arange(nf) + TIME_OFFSET_FRAMES) / rate).astype("<f4")
        t_acc = None
        samplers, channels = [], []

        for ti, tname in enumerate(targets):
            ni = names.get(tname)
            if ni is None or tname == "root":
                continue
            mult = wt2 if ti == 1 else 1.0
            if t_acc is None:
                t_acc = add_acc(times, "SCALAR")
            if kind == "rot":
                R_delta = _axis_angle_mats(axis, np.deg2rad(vals * mult))
                L_rot = local_m[ni][:3, :3]
                M_all = L_rot[None, :, :] @ R_delta
                q, s_all = _mats_trs(M_all)
                samplers.append({"input": t_acc, "output": add_acc(q, "VEC4"), "interpolation": "LINEAR"})
                channels.append({"sampler": len(samplers) - 1, "target": {"node": ni, "path": "rotation"}})
                if len(s_all) > 1 and float(np.max(np.abs(s_all - s_all[0]))) > 1e-4:
                    samplers.append({"input": t_acc, "output": add_acc(s_all, "VEC3"), "interpolation": "LINEAR"})
                    channels.append({"sampler": len(samplers) - 1, "target": {"node": ni, "path": "scale"}})
            else:
                ax = np.asarray(axis, float)
                nrm = float(np.linalg.norm(ax))
                if nrm < 1e-8:
                    continue
                ax = ax / nrm
                T_all = rest_t[ni][None, :] + (vals * mult)[:, None] * ax[None, :]
                samplers.append({"input": t_acc, "output": add_acc(T_all, "VEC3"), "interpolation": "LINEAR"})
                channels.append({"sampler": len(samplers) - 1, "target": {"node": ni, "path": "translation"}})

        if not channels:
            continue
        clip = proc.get("name") or proc.get("param") or "procedural"
        if clip in existing_names:
            clip = f"{clip}_proc"
        existing_names.add(clip)
        js.setdefault("animations", []).append({
            "name": clip,
            "samplers": samplers,
            "channels": channels,
            "extras": {"wt_procedural": True, "wt_param": proc.get("param")},
        })
        if js.get("buffers"):
            js["buffers"][0]["byteLength"] = len(binb)
        say(f"  procedural animation '{clip}': {len(channels)} channel(s), {nf} frames @ {rate:g} fps")
        written += 1
    return written


def add_a2d_to_glb(glb_path, resources, say: Say = print, graph: Optional[dict] = None) -> int:
    """resources: [(name, raw_bytes_from_grp), ...]. Rewrites the GLB in place; returns animations added.
    graph: optional animtree (anm_graph.extract output); with it the a2d is also split into named clips
    and procedural animtree controllers (radars, hatches, propellers, shutters) are synthesized."""
    js, binb = read_glb(glb_path)
    added = 0
    for name, raw in resources:
        try:
            a2d = parse_container(unwrap(raw))
            decoded = acl_decode(a2d.acl_blob) if FAST_MATH else None     # once for the full clip and the named clips
            if graph is None or KEEP_FULL_CLIP:
                if add_animation(js, binb, a2d, name, say, decoded=decoded):
                    added += 1
            if graph is not None:
                suffix = f"@{name}" if len(resources) > 1 else ""
                added += add_named_clips(js, binb, a2d, graph, name, say, suffix, decoded=decoded)
        except Exception as e:                       # one bad clip must not lose the model
            say(f"  [WARNING] a2d '{name}' skipped: {type(e).__name__}: {e}")
    if graph is not None:
        added += add_procedural_clips(js, binb, graph, say)
    if added:
        write_glb(glb_path, js, binb)
    return added