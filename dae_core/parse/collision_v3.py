"""collision_v3.py - Dagor Engine v3 (0xace50003) CollisionResource parser & GLB/OBJ writer.

Decodes zstd-compressed (or uncompressed) Dagor CollisionResource v3 streams (header, bind records,
node records, authored transforms, and double-quad vert21 BLAS chunks) into real triangle meshes
in Dagor model space, and writes them to GLB or OBJ for merging under `internal_modules/collision_dm`.
"""
from __future__ import annotations

import struct
from pathlib import Path
from typing import Iterable, Optional

import numpy as np

try:
    from parse.smooth_normals import smooth_normals
except ImportError:
    from smooth_normals import smooth_normals

COLLRES_MAGIC_MASK = 0xFFFF0000
COLLRES_MAGIC = 0xACE50000
COLLRES_VERSION_MASK = 0x0000FFFF
COLLRES_V3 = 3
_BVH_IO_MAGIC = int.from_bytes(b"dBLi", "little")
_GEOMETRY_BAKED = 2


def _sx13(v: int) -> int:
    v &= 0x1FFF
    return v - 0x2000 if (v & 0x1000) else v


def is_collision_v3(raw: bytes) -> bool:
    if len(raw) < 8:
        return False
    magic = struct.unpack_from("<I", raw, 0)[0]
    return (magic & COLLRES_MAGIC_MASK) == COLLRES_MAGIC and (magic & COLLRES_VERSION_MASK) == COLLRES_V3


def parse_collision_v3(raw: bytes) -> list[dict]:
    """Decode a Dagor v3 CollisionResource binary blob into a list of node dicts:
    {name, matName, verts (Nx3 float64 in Dagor model space) or None, tris (list of 3-int tuples)}.
    """
    if len(raw) < 8:
        raise ValueError("CollisionResource v3 too short")
    magic, flags_sz = struct.unpack_from("<2I", raw, 0)
    if (magic & COLLRES_MAGIC_MASK) != COLLRES_MAGIC or (magic & COLLRES_VERSION_MASK) != COLLRES_V3:
        raise ValueError(f"Not a CollisionResource v3 stream: magic=0x{magic:08x}")

    btag = (flags_sz >> 30) & 3
    csz = flags_sz & 0x3FFFFFFF
    payload = raw[8 : 8 + csz]
    if btag == 1:  # btag_compr::ZSTD
        import zstandard as zstd
        buf = zstd.ZstdDecompressor().decompress(payload, max_output_size=128 * 1024 * 1024)
    elif btag == 0:
        buf = payload
    else:
        raise ValueError(f"Unsupported CollisionResource v3 compression btag={btag}")

    # CollResStreamHeader = 108 bytes:
    # boundingSphere[4], bindTraceSphere[4], boundingBox[6], boundingSphereRad, collisionFlags, counts[11]
    hdr = struct.unpack_from("<4f4f6ffI11I", buf, 0)
    counts = hdr[16:27]
    # Array order: NODES, AUTHORED_TM, AUTHORED_ITM, REL_GEOM_TMS, NODE_BLAS, TLAS,
    #              PHYS_MAT_POOL, CAPSULES, CONVEX_PLANES, NAMES, MAT_NAMES
    n_nodes = counts[0]
    pos = 108

    # CollResBindRec = 8 bytes * N
    binds = [struct.unpack_from("<fBBH", buf, pos + 8 * i) for i in range(n_nodes)]
    pos += 8 * n_nodes

    # Array 0: NODES (CollResNodeRec = 48 bytes * N)
    nodes: list[dict] = []
    for _ in range(n_nodes):
        (
            name_ofs, idx_cnt, _beh, phys_mat_id, _inside_of, _cap_ofs, _planes_cnt,
            _nflags, ntype, _bx0, _by0, _bz0, _bx1, _by1, _bz1, _rad,
        ) = struct.unpack_from("<IIHhHHHBB6ff", buf, pos)
        nodes.append({
            "nameOfs": name_ofs,
            "idxCnt": idx_cnt,
            "physMatId": phys_mat_id,
            "type": ntype,
            "verts": None,
            "tris": [],
        })
        pos += 48

    # Array 1: AUTHORED_TM (TMatrix = 4x3 column-major floats = 48 bytes each)
    tms: list[np.ndarray] = []
    for _ in range(counts[1]):
        m = struct.unpack_from("<12f", buf, pos)
        tms.append(np.array([
            [m[0], m[3], m[6], m[9]],
            [m[1], m[4], m[7], m[10]],
            [m[2], m[5], m[8], m[11]],
            [0.0,  0.0,  0.0,  1.0],
        ], dtype=np.float64))
        pos += 48

    # Skip Array 2 (AUTHORED_ITM) & Array 3 (REL_GEOM_TMS)
    pos += 48 * counts[2] + 48 * counts[3]

    # Array 4: NODE_BLAS (per-node chunk frame + bvhIO QuadBLAS stream)
    for nd in nodes:
        if nd["idxCnt"] == 0:
            continue
        frame = struct.unpack_from("<9f", buf, pos)
        pos += 36
        inv_scale = np.array(frame[3:6], dtype=np.float64)
        bmin = np.array(frame[6:9], dtype=np.float64)

        bmagic, bver, vstride, lsize, tree_bytes, vert_count = struct.unpack_from("<IHBBII", buf, pos)
        pos += 40
        if bmagic != _BVH_IO_MAGIC or vstride != 8 or lsize != 28:
            raise ValueError(f"Unexpected BLAS header: magic=0x{bmagic:08x} stride={vstride} leaf={lsize}")
        io_flags = 0
        if bver >= 2:
            io_flags = struct.unpack_from("<I", buf, pos)[0]
            pos += 4

        raw_v = np.frombuffer(buf, dtype="<u8", count=vert_count, offset=pos)
        pos += vert_count * 8
        vx = (raw_v & 0x1FFFFF).astype(np.float64) * (1.0 / 32.0)
        vy = ((raw_v >> 21) & 0x1FFFFF).astype(np.float64) * (1.0 / 32.0)
        vz = ((raw_v >> 42) & 0x1FFFFF).astype(np.float64) * (1.0 / 32.0)
        verts = np.stack([vx, vy, vz], axis=1) * inv_scale + bmin

        tris: list[tuple[int, int, int]] = []
        leaf_count = 0
        stackless_ofs = 0

        def walk() -> None:
            nonlocal pos, stackless_ofs, leaf_count
            cc = buf[pos]
            pos += 1
            if cc in (0, 0xFF, 0xFE, 0xFD):
                if cc in (0xFE, 0xFD):
                    w0, w1 = struct.unpack_from("<2I", buf, pos)
                    pos += 8
                    w2 = (1 << 29) if cc == 0xFD else 0
                    w3 = 0
                else:
                    w0, w1, w2, w3 = struct.unpack_from("<4I", buf, pos)
                    pos += 16
                stackless_ofs += 28
                leaf_count += 1
                if cc == 0xFF:
                    return
                base = w1 & 0xFFFFFF
                o1 = _sx13(w0)
                o2 = _sx13(w0 >> 13)
                o3 = _sx13(((w0 >> 26) & 0x1F) | ((w1 >> 24) << 5))
                flip_a = bool(w2 & (1 << 29))
                tris.append((base, base + o1, base + o2))
                if o3 != o2:
                    if flip_a:
                        tris.append((base + o2, base + o1, base + o3))
                    else:
                        tris.append((base + o1, base + o2, base + o3))
                o1b = _sx13(w2 >> 16)
                o2b = _sx13(w3)
                if o1b != o2b:
                    base_b = base + (w2 & 0xFFFF)
                    o3b = _sx13(w3 >> 13)
                    flip_b = bool(w2 & (1 << 30))
                    tris.append((base_b, base_b + o1b, base_b + o2b))
                    if o3b != o2b:
                        if flip_b:
                            tris.append((base_b + o2b, base_b + o1b, base_b + o3b))
                        else:
                            tris.append((base_b + o1b, base_b + o2b, base_b + o3b))
            else:
                stackless_ofs += 16
                for _ in range(cc):
                    walk()

        while stackless_ofs < tree_bytes:
            walk()
        if io_flags & 1:
            pos += leaf_count * 2
        nd["verts"] = verts
        nd["tris"] = tris

    # Skip Array 6 (PHYS_MAT_POOL), Array 7 (CAPSULES), Array 8 (CONVEX_PLANES)
    pos += 2 * counts[6]
    tail_known = 16 * counts[8] + counts[9] + counts[10]
    cap_bytes = max(0, (len(buf) - pos) - tail_known)
    pos += cap_bytes + 16 * counts[8]

    names_buf = buf[pos : pos + counts[9]]
    pos += counts[9]
    mat_names_buf = buf[pos : pos + counts[10]]
    mat_names = [s.decode("utf-8", "replace") for s in mat_names_buf.split(b"\x00") if s]

    out: list[dict] = []
    for i, nd in enumerate(nodes):
        ofs = nd["nameOfs"]
        if ofs and ofs < len(names_buf):
            end = names_buf.find(b"\x00", ofs)
            name = names_buf[ofs : end if end != -1 else len(names_buf)].decode("utf-8", "replace")
        else:
            name = f"node_{i}"
        pm = nd["physMatId"]
        mat_name = mat_names[pm] if (0 <= pm < len(mat_names)) else "unknown"
        verts = nd["verts"]
        baked = bool(binds[i][2] & _GEOMETRY_BAKED) if i < len(binds) else False
        if verts is not None and not baked and i < len(tms):
            tm = tms[i]
            verts = verts @ tm[:3, :3].T + tm[:3, 3]
        out.append({
            "name": name,
            "matName": mat_name,
            "verts": verts,
            "tris": nd["tris"],
        })
    return out


def _filtered_nodes(nodes: list[dict], hide_names: Optional[Iterable[str]] = None) -> list[dict]:
    hide = {h.lower() for h in (hide_names or ())}
    out = []
    for nd in nodes:
        if nd["verts"] is None or not nd["tris"]:
            continue
        if nd["name"].lower() in hide:
            continue
        out.append(nd)
    return out


def write_collision_glb(nodes: list[dict], out_path: Path, hide_names: Optional[Iterable[str]] = None) -> int:
    """Write decoded collision nodes into a standalone Z-mirrored .glb (for merging into a vehicle GLB).
    Returns the number of mesh nodes written."""
    from pygltflib import (
        GLTF2, Scene, Node, Mesh, Primitive, Attributes, Buffer, BufferView, Accessor,
        Material, PbrMetallicRoughness, FLOAT, UNSIGNED_INT, ELEMENT_ARRAY_BUFFER, ARRAY_BUFFER,
    )

    kept = _filtered_nodes(nodes, hide_names)
    if not kept:
        return 0

    gltf = GLTF2(
        scene=0,
        scenes=[Scene(nodes=[])],
        nodes=[],
        meshes=[],
        materials=[Material(
            name="collision_dm_mat",
            pbrMetallicRoughness=PbrMetallicRoughness(
                baseColorFactor=[0.2, 0.75, 1.0, 0.35],
                metallicFactor=0.0,
                roughnessFactor=0.8,
            ),
            alphaMode="BLEND",
            doubleSided=True,
        )],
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

    def add_acc(arr: np.ndarray, target: int, ctype: int, atype: str, with_bounds: bool = True) -> int:
        bv = add_view(arr, target)
        kw = {"min": arr.min(axis=0).astype(float).tolist(), "max": arr.max(axis=0).astype(float).tolist()} if with_bounds else {}
        gltf.accessors.append(Accessor(bufferView=bv, componentType=ctype, count=len(arr), type=atype, **kw))
        return len(gltf.accessors) - 1

    child_indices: list[int] = []
    for nd in kept:
        v = np.ascontiguousarray(nd["verts"], dtype="<f4")
        if not np.isfinite(v).all():
            v = np.ascontiguousarray(np.nan_to_num(v, nan=0.0, posinf=0.0, neginf=0.0), dtype="<f4")
        idx = np.ascontiguousarray(np.asarray(nd["tris"], dtype="<u4").reshape(-1))
        pos_acc = add_acc(v, ARRAY_BUFFER, FLOAT, "VEC3", True)
        nrm_acc = add_acc(smooth_normals(v, idx), ARRAY_BUFFER, FLOAT, "VEC3", False)
        idx_bv = add_view(idx, ELEMENT_ARRAY_BUFFER)
        gltf.accessors.append(Accessor(
            bufferView=idx_bv, componentType=UNSIGNED_INT, count=len(idx), type="SCALAR",
            min=[int(idx.min())], max=[int(idx.max())],
        ))
        idx_acc = len(gltf.accessors) - 1
        mesh_idx = len(gltf.meshes)
        gltf.meshes.append(Mesh(name=nd["name"], primitives=[
            Primitive(attributes=Attributes(POSITION=pos_acc, NORMAL=nrm_acc), indices=idx_acc, material=0)
        ]))
        node_idx = len(gltf.nodes)
        gltf.nodes.append(Node(name=nd["name"], mesh=mesh_idx))
        child_indices.append(node_idx)

    # Mirror Z identically to gltf_conv.py (Dagor left-handed -> glTF right-handed)
    root_idx = len(gltf.nodes)
    gltf.nodes.append(Node(name="collision_dm_root", scale=[1.0, 1.0, -1.0], children=child_indices))
    gltf.scenes[0].nodes = [root_idx]
    blob = b"".join(chunks)
    gltf.buffers[0].byteLength = len(blob)
    gltf.set_binary_blob(blob)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    gltf.save(str(out_path))
    return len(kept)


def write_collision_obj(nodes: list[dict], out_path: Path, hide_names: Optional[Iterable[str]] = None) -> int:
    """Write decoded collision nodes into an OBJ + MTL in OBJ space (Z negated, matching Model.getOBJ).
    Returns the number of mesh nodes written."""
    kept = _filtered_nodes(nodes, hide_names)
    if not kept:
        return 0

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    mtl_path = out_path.with_suffix(".mtl")
    mtl_path.write_text(
        "newmtl collision_dm_mat\n"
        "Kd 0.2000 0.7500 1.0000\n"
        "Ks 0.1000 0.1000 0.1000\n"
        "d 0.3500\n",
        encoding="utf-8",
    )

    lines = [f"mtllib {mtl_path.name}"]
    v_ofs = 0
    for nd in kept:
        v = np.asarray(nd["verts"], dtype=np.float64).copy()
        if not np.isfinite(v).all():
            v = np.nan_to_num(v, nan=0.0, posinf=0.0, neginf=0.0)
        v[:, 2] = -v[:, 2]  # Dagor model space -> OBJ space (matches Model.getOBJ)
        idx = np.asarray(nd["tris"], dtype=np.uint32).reshape(-1)
        nrm = smooth_normals(v.astype(np.float32), idx)
        for x, y, z in v:
            lines.append(f"v {x:.4f} {y:.4f} {z:.4f}")
        for nx, ny, nz in nrm:
            lines.append(f"vn {nx:.4f} {ny:.4f} {nz:.4f}")
        lines.append(f"g {nd['name']}")
        lines.append("usemtl collision_dm_mat")
        for a, b, c in nd["tris"]:
            ia, ib, ic = a + v_ofs + 1, b + v_ofs + 1, c + v_ofs + 1
            lines.append(f"f {ia}//{ia} {ib}//{ib} {ic}//{ic}")
        v_ofs += len(v)

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(kept)
