"""
glb_merge.py - hang other .glb models (missiles, bombs, racks, tanks) on named nodes of a vehicle .glb.

The game does not store weapons inside the vehicle model: a Weapon{} block names an `emitter` node of the vehicle and the
weapon's own model is placed on that node (a rack model carries its own emitter nodes for what it holds). This module
does that placement on exported files, with plain json + the binary chunk (no glTF library):

    m = GlbMerger("vehicle.glb")
    mdl = m.load_model("aim9.glb", name="us_aim_9m")        # resources are copied once per model
    nodes = m.instance(mdl, parent=m.find_node("aim_9e_006"), label="slot11/aim9")
    m.save()

Every instance gets its own wrapper node (child of the emitter), the model's nodes below it, and shares the copied meshes /
materials / textures with the other instances of the same model. Animations and skins of the added model are dropped (the
weapon is rigid), and the vehicle's own nodes, meshes and animations are never touched: the file only grows.
Textures given as files (uri) next to the model are embedded, so the result is one self-contained .glb.
"""
from __future__ import annotations

import copy
import filecmp
import math
import mimetypes
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import quote, unquote

import numpy as np

try:
    from parse.a2d_anim import read_glb, write_glb
except ImportError:                      # running outside the app (tests)
    from a2d_anim import read_glb, write_glb

Say = Callable[[str], None]

_TEX_KEYS = ("baseColorTexture", "metallicRoughnessTexture", "normalTexture", "occlusionTexture", "emissiveTexture")


@dataclass
class _Model:
    name: str
    nodes: list                                   # child nodes, already remapped: mesh -> base mesh index, no skin
    roots: list[int]                              # indices into `nodes` of the scene roots
    names: dict[str, int] = field(default_factory=dict)   # lower node name -> index into `nodes`
    unwrapped_roots: list[int] = field(default_factory=list)
    has_mirror_root: bool = False
    uses: int = 0


class GlbMerger:
    def __init__(self, base_path, say: Say = print):
        self.path = Path(base_path)
        self.js, self.bin = read_glb(self.path)
        self.say = say
        for k in ("nodes", "meshes", "materials", "textures", "images", "samplers", "accessors", "bufferViews"):
            self.js.setdefault(k, [])
        self._names: dict[str, int] = {}
        for i, n in enumerate(self.js["nodes"]):
            nm = (n.get("name") or "").lower()
            if nm and nm not in self._names:
                self._names[nm] = i
        self._mirrored_meshes: dict[int, int] = {}
        self.added = 0

    # ------------------------------------------------------------------ transform & handedness helpers
    @staticmethod
    def _node_det(nd: dict) -> float:
        if "matrix" in nd:
            m = np.asarray(nd["matrix"], dtype=np.float64).reshape(4, 4).T
            return float(np.linalg.det(m[:3, :3]))
        if "scale" in nd:
            sx, sy, sz = nd["scale"]
            return float(sx * sy * sz)
        return 1.0

    @staticmethod
    def _node_mat(nd: dict) -> np.ndarray:
        if "matrix" in nd:
            return np.asarray(nd["matrix"], dtype=np.float64).reshape(4, 4).T.copy()
        M = np.eye(4, dtype=np.float64)
        if "scale" in nd:
            M[:3, :3] *= np.asarray(nd["scale"], dtype=np.float64)
        if "rotation" in nd:
            x, y, z, w = (float(v) for v in nd["rotation"])
            R = np.array(
                [
                    [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                    [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                    [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
                ],
                dtype=np.float64,
            )
            M[:3, :3] = R @ M[:3, :3]
        if "translation" in nd:
            M[:3, 3] = np.asarray(nd["translation"], dtype=np.float64)
        return M

    @staticmethod
    def _mat3_to_quat(R: np.ndarray) -> list[float]:
        tr = float(R[0, 0] + R[1, 1] + R[2, 2])
        if tr > 0.0:
            s = 0.5 / math.sqrt(tr + 1.0)
            w = 0.25 / s
            x = (R[2, 1] - R[1, 2]) * s
            y = (R[0, 2] - R[2, 0]) * s
            z = (R[1, 0] - R[0, 1]) * s
        elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
            s = 2.0 * math.sqrt(max(1e-12, 1.0 + R[0, 0] - R[1, 1] - R[2, 2]))
            w = (R[2, 1] - R[1, 2]) / s
            x = 0.25 * s
            y = (R[0, 1] + R[1, 0]) / s
            z = (R[0, 2] + R[2, 0]) / s
        elif R[1, 1] > R[2, 2]:
            s = 2.0 * math.sqrt(max(1e-12, 1.0 + R[1, 1] - R[0, 0] - R[2, 2]))
            w = (R[0, 2] - R[2, 0]) / s
            x = (R[0, 1] + R[1, 0]) / s
            y = 0.25 * s
            z = (R[1, 2] + R[2, 1]) / s
        else:
            s = 2.0 * math.sqrt(max(1e-12, 1.0 + R[2, 2] - R[0, 0] - R[1, 1]))
            w = (R[1, 0] - R[0, 1]) / s
            x = (R[0, 2] + R[2, 0]) / s
            y = (R[1, 2] + R[2, 1]) / s
            z = 0.25 * s
        n = math.sqrt(x * x + y * y + z * z + w * w)
        return [float(x / n), float(y / n), float(z / n), float(w / n)] if n > 1e-12 else [0.0, 0.0, 0.0, 1.0]

    @classmethod
    def _set_node_trs(cls, nd: dict, M: np.ndarray) -> None:
        """Replace a node's transform with TRS decomposed from 4x4 matrix `M`."""
        nd.pop("matrix", None)
        c0, c1, c2 = M[:3, 0].copy(), M[:3, 1].copy(), M[:3, 2].copy()
        sx, sy, sz = float(np.linalg.norm(c0)), float(np.linalg.norm(c1)), float(np.linalg.norm(c2))
        if sx > 1e-8:
            c0 /= sx
        if sy > 1e-8:
            c1 /= sy
        if sz > 1e-8:
            c2 /= sz
        R = np.column_stack((c0, c1, c2))
        if float(np.linalg.det(R)) < 0.0:
            R[:, 0] *= -1.0
            sx *= -1.0
        nd["translation"] = [float(M[0, 3]), float(M[1, 3]), float(M[2, 3])]
        nd["rotation"] = cls._mat3_to_quat(R)
        nd["scale"] = [sx, sy, sz]

    @staticmethod
    def _conjugate_node_mirror_z(nd: dict) -> None:
        """Apply similarity transform S @ M @ S (S = diag(1, 1, -1)) to a node's local transform."""
        if "matrix" in nd:
            S = np.diag([1.0, 1.0, -1.0, 1.0])
            M = np.asarray(nd["matrix"], dtype=np.float64).reshape(4, 4).T
            nd["matrix"] = (S @ M @ S).T.reshape(-1).tolist()
            return
        if "translation" in nd:
            tx, ty, tz = nd["translation"]
            nd["translation"] = [float(tx), float(ty), float(-tz)]
        if "rotation" in nd:
            qx, qy, qz, qw = nd["rotation"]
            nd["rotation"] = [float(-qx), float(-qy), float(qz), float(qw)]

    def _world_det(self, node_idx: int) -> float:
        """Compute accumulated 3x3 determinant from the glTF scene root down to `node_idx`."""
        nodes = self.js["nodes"]
        parent: dict[int, int] = {}
        for i, n in enumerate(nodes):
            for c in n.get("children") or ():
                parent[c] = i
        det = 1.0
        cur: Optional[int] = node_idx
        seen: set[int] = set()
        while cur is not None and cur not in seen and 0 <= cur < len(nodes):
            seen.add(cur)
            det *= self._node_det(nodes[cur])
            cur = parent.get(cur)
        return det

    def _mirror_z_accessor(self, acc_i: int, mode: str = "pos") -> int:
        """Duplicate a FLOAT VEC3/VEC4 accessor transformed by S = diag(1, 1, -1).

        mode:
          - 'pos':     (x, y, z) -> (x, y, -z)
          - 'normal':  det(S) * S^-T = (-nx, -ny, +nz) so local CW-derived smooth normals become
                       outward CCW normals matching the Z-reflected triangle winding
          - 'tangent': (tx, ty, tz, tw) -> (tx, ty, -tz, -tw)
        """
        js = self.js
        acc = js["accessors"][acc_i]
        if acc.get("componentType") != 5126:  # FLOAT
            return acc_i
        typ = acc.get("type")
        comps = 3 if typ == "VEC3" else (4 if typ == "VEC4" else 0)
        if comps == 0:
            return acc_i
        bv = js["bufferViews"][acc["bufferView"]]
        cnt = int(acc["count"])
        stride = int(bv.get("byteStride") or (comps * 4))
        base_off = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
        if stride == comps * 4:
            raw = bytes(self.bin[base_off : base_off + cnt * stride])
            if len(raw) != cnt * stride:
                return acc_i
            arr = np.frombuffer(raw, dtype="<f4").reshape(cnt, comps).copy()
        else:
            arr = np.empty((cnt, comps), dtype="<f4")
            for k in range(cnt):
                o = base_off + k * stride
                arr[k] = np.frombuffer(self.bin[o : o + comps * 4], dtype="<f4")
        if mode == "normal":
            arr[:, 0] = -arr[:, 0]
            arr[:, 1] = -arr[:, 1]
        elif mode == "tangent" and comps == 4:
            arr[:, 2] = -arr[:, 2]
            arr[:, 3] = -arr[:, 3]
        else:
            arr[:, 2] = -arr[:, 2]
        new_off = self._append(arr.tobytes())
        new_bv = {"buffer": 0, "byteOffset": new_off, "byteLength": arr.nbytes, "target": 34962}
        new_bv_i = len(js["bufferViews"])
        js["bufferViews"].append(new_bv)
        new_acc = copy.deepcopy(acc)
        new_acc["bufferView"] = new_bv_i
        new_acc.pop("byteOffset", None)
        if "min" in new_acc and "max" in new_acc and len(new_acc["min"]) == comps:
            new_acc["min"] = arr.min(axis=0).tolist()
            new_acc["max"] = arr.max(axis=0).tolist()
        new_acc_i = len(js["accessors"])
        js["accessors"].append(new_acc)
        return new_acc_i

    def _mirror_z_mesh(self, mesh_idx: int) -> int:
        """Return a cached copy of `mesh_idx` with Z baked-reflected into POSITION/NORMAL/TANGENT.

        Baking S = diag(1, 1, -1) into raw Dagor LH vertices converts them to right-handed glTF geometry
        with outward CCW winding (using the original indices), outward normals (det(S)*S^-T), unmirrored
        UVs/text, and positive world determinant (+1) once the parent wt_mirror_z node is removed.
        """
        if mesh_idx in self._mirrored_meshes:
            return self._mirrored_meshes[mesh_idx]
        js = self.js
        orig = js["meshes"][mesh_idx]
        dup = copy.deepcopy(orig)
        acc_remap: dict[tuple[int, str], int] = {}
        changed = False
        for pr in dup.get("primitives") or ():
            attrs = pr.get("attributes") or {}
            for attr_name, mode in (("POSITION", "pos"), ("NORMAL", "normal"), ("TANGENT", "tangent")):
                if attr_name not in attrs:
                    continue
                src_i = attrs[attr_name]
                key = (src_i, mode)
                if key not in acc_remap:
                    acc_remap[key] = self._mirror_z_accessor(src_i, mode=mode)
                if acc_remap[key] != src_i:
                    attrs[attr_name] = acc_remap[key]
                    changed = True
        if not changed:
            self._mirrored_meshes[mesh_idx] = mesh_idx
            return mesh_idx
        new_mesh_i = len(js["meshes"])
        js["meshes"].append(dup)
        self._mirrored_meshes[mesh_idx] = new_mesh_i
        return new_mesh_i

    # ------------------------------------------------------------------ lookup
    def find_node(self, name: str) -> Optional[int]:
        return self._names.get((name or "").lower())

    # ------------------------------------------------------------------ binary helpers
    def _append(self, data: bytes) -> int:
        while len(self.bin) % 4:
            self.bin.append(0)
        off = len(self.bin)
        self.bin += data
        return off

    # ------------------------------------------------------------------ importing a model
    def load_model(self, path, name: str = "") -> Optional[_Model]:
        """Copy the resources of a .glb into the base file once. Returns None when the file cannot be used."""
        path = Path(path)
        try:
            cj, cb = read_glb(path)
        except Exception as e:                    # noqa: BLE001
            self.say(f"  [weapons] cannot read {path.name}: {type(e).__name__}: {e}")
            return None
        js = self.js
        base = self._append(bytes(cb))
        bv0 = len(js["bufferViews"])
        for bv in cj.get("bufferViews", []):
            nb = dict(bv)
            nb["buffer"] = 0
            nb["byteOffset"] = bv.get("byteOffset", 0) + base
            js["bufferViews"].append(nb)

        acc0 = len(js["accessors"])
        for a in cj.get("accessors", []):
            na = copy.deepcopy(a)
            if "bufferView" in na:
                na["bufferView"] += bv0
            if "sparse" in na:                    # the exporter never writes sparse accessors
                na.pop("sparse")
            js["accessors"].append(na)

        smp0 = len(js["samplers"])
        js["samplers"] += copy.deepcopy(cj.get("samplers", []))

        def _copy_weapon_tex(src_file: Path, rel_uri: str, model_tag: str) -> str:
            """Copy a weapon's external texture (and its raw WT *.dds sibling) into the vehicle's textures/ dir."""
            rel_norm = rel_uri.replace("\\", "/")
            dst = self.path.parent / rel_norm
            if dst.exists() and not filecmp.cmp(src_file, dst, shallow=False):
                p_rel = Path(rel_norm)
                rel_norm = str(p_rel.with_name(f"wpn_{model_tag}_{p_rel.name}")).replace("\\", "/")
                dst = self.path.parent / rel_norm
            if not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dst)
            # Also copy untouched raw WT *_n.dds / *_c.dds / *_ao.dds next to converted/ files so
            # Substance Painter & UserSkin editors have the original 1:1 weapon textures on disk.
            src_tex_root = path.parent / "textures"
            dst_tex_root = self.path.parent / "textures"
            if src_tex_root.is_dir():
                stem = src_file.stem
                low = stem.lower()
                for suf in ("_gltf", "_normal_s", "_glass_mr", "_mr", "_opaque", "_obj"):
                    if low.endswith(suf):
                        stem = stem[: -len(suf)]
                        break
                if "__" in stem:
                    stem = stem.split("__", 1)[0]
                raw_cand = src_tex_root / f"{stem}.dds"
                if raw_cand.is_file():
                    raw_dst = dst_tex_root / raw_cand.name
                    if not raw_dst.exists():
                        raw_dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(raw_cand, raw_dst)
            return rel_norm

        model_tag = "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in (name or path.stem))
        img_remap: dict[int, int] = {}
        for local_ii, im in enumerate(cj.get("images", [])):
            ni = {k: v for k, v in im.items() if k not in ("uri", "bufferView")}
            if "bufferView" in im:
                ni["bufferView"] = im["bufferView"] + bv0
            elif "uri" in im:
                raw_uri = im["uri"]
                if isinstance(raw_uri, str) and raw_uri.startswith("data:"):
                    ni["uri"] = raw_uri
                else:
                    rel_raw = unquote(raw_uri)
                    f = path.parent / rel_raw
                    if f.is_file():
                        copied_uri = _copy_weapon_tex(f, rel_raw, model_tag)
                        ni["uri"] = quote(copied_uri, safe="/")
                        ni.setdefault("name", f.name)
            if "bufferView" in ni or "uri" in ni:
                img_remap[local_ii] = len(js["images"])
                js["images"].append(ni)

        tex_remap: dict[int, int] = {}
        for local_ti, t in enumerate(cj.get("textures", [])):
            nt = copy.deepcopy(t)
            if "source" in nt:
                if nt["source"] not in img_remap:
                    continue
                nt["source"] = img_remap[nt["source"]]
            if "sampler" in nt:
                nt["sampler"] += smp0
            tex_remap[local_ti] = len(js["textures"])
            js["textures"].append(nt)

        def _mat_signature(mat: dict) -> str:
            import json as _json
            body = {k: v for k, v in mat.items() if k != "name"}
            return _json.dumps(body, sort_keys=True, separators=(",", ":"))

        existing_sigs = {_mat_signature(m): idx for idx, m in enumerate(js["materials"])}
        taken_mat_names = {m.get("name") for m in js["materials"] if m.get("name")}
        mat_remap: dict[int, int] = {}
        for local_mi, m in enumerate(cj.get("materials", [])):
            nm = copy.deepcopy(m)
            self._shift_textures(nm, tex_remap)
            sig = _mat_signature(nm)
            if sig in existing_sigs:
                mat_remap[local_mi] = existing_sigs[sig]
                continue
            mname = nm.get("name")
            if mname and mname in taken_mat_names:
                base_nm = mname
                cand = f"{base_nm}__{model_tag}"
                n_suf = 2
                while cand in taken_mat_names:
                    cand, n_suf = f"{base_nm}__{model_tag}_{n_suf}", n_suf + 1
                nm["name"] = cand
            if nm.get("name"):
                taken_mat_names.add(nm["name"])
            new_mi = len(js["materials"])
            js["materials"].append(nm)
            existing_sigs[sig] = new_mi
            mat_remap[local_mi] = new_mi

        mesh0 = len(js["meshes"])
        for me in cj.get("meshes", []):
            nme = copy.deepcopy(me)
            if not nme.get("name") or nme["name"].startswith("@root"):
                nme["name"] = name or path.stem          # Blender names an unnamed node after its mesh: '@root', '@root.001', ...
            for pr in nme.get("primitives", []):
                pr["attributes"] = {k: v + acc0 for k, v in pr.get("attributes", {}).items()}
                if "indices" in pr:
                    pr["indices"] += acc0
                if "material" in pr:
                    pr["material"] = mat_remap.get(pr["material"], pr["material"])
                pr.pop("targets", None)
            js["meshes"].append(nme)

        used = set(cj.get("extensionsUsed", []))
        if used:
            js["extensionsUsed"] = sorted(set(js.get("extensionsUsed", [])) | used)

        nodes = []
        for n in cj.get("nodes", []):
            nn = copy.deepcopy(n)
            nn.pop("skin", None)
            nn.pop("camera", None)
            if "mesh" in nn:
                nn["mesh"] += mesh0
            nodes.append(nn)
        scenes = cj.get("scenes") or [{}]
        roots = list(scenes[cj.get("scene", 0)].get("nodes", [])) if scenes else []
        if not roots and nodes:                   # no scene: every node that is nobody's child
            kids = {c for n in nodes for c in n.get("children", [])}
            roots = [i for i in range(len(nodes)) if i not in kids]
        names: dict[str, int] = {}
        for i, n in enumerate(nodes):
            nm = (n.get("name") or "").lower()
            if nm and nm not in names:
                names[nm] = i
        # Detect redundant wt_mirror_z root (scale [1, 1, -1]) so instance() won't double-mirror inside a vehicle
        has_mirror_root = False
        unwrapped_roots = list(roots)
        if len(roots) == 1:
            rn = nodes[roots[0]]
            if rn.get("name") == "wt_mirror_z" and self._node_det(rn) < 0.0 and rn.get("children"):
                has_mirror_root = True
                unwrapped_roots = list(rn["children"])
        return _Model(name or path.stem, nodes, roots, names, unwrapped_roots, has_mirror_root)

    @staticmethod
    def _shift_textures(obj, tex_remap: dict[int, int]) -> None:
        if isinstance(obj, dict):
            drop_keys = []
            for k, v in obj.items():
                if k in _TEX_KEYS and isinstance(v, dict) and "index" in v:
                    new_idx = tex_remap.get(v["index"])
                    if new_idx is None:
                        drop_keys.append(k)
                    else:
                        v["index"] = new_idx
                else:
                    GlbMerger._shift_textures(v, tex_remap)
            for k in drop_keys:
                obj.pop(k, None)
        elif isinstance(obj, list):
            for v in obj:
                GlbMerger._shift_textures(v, tex_remap)

    # ------------------------------------------------------------------ placing an instance
    def instance(self, model: _Model, parent: int, label: str) -> dict[str, int]:
        """Add the model under node `parent`. Returns {lower original node name: node index in the base file}."""
        nodes = self.js["nodes"]
        parent_det = self._world_det(parent)
        # Unwrap the weapon's own wt_mirror_z when mounting inside a vehicle so weapon nodes never carry a
        # negative-scale transform (det = -1). When parent_det > 0, bake S = diag(1, 1, -1) into the weapon's
        # node transforms & vertex/normal Z coordinates so geometry stays right-handed, CCW-outward, and unmirrored.
        use_roots = model.unwrapped_roots if model.has_mirror_root else model.roots
        bake_mirror_z = bool(model.has_mirror_root and parent_det > 0.0)

        cloned = [copy.deepcopy(n) for n in model.nodes]
        if model.has_mirror_root:
            for r in model.roots:
                if 0 <= r < len(cloned):
                    cloned[r].pop("children", None)
        if bake_mirror_z:
            S = np.diag([1.0, 1.0, -1.0, 1.0])
            visited: set[int] = set()

            def _propagate_mirror_z(idx: int) -> None:
                if idx in visited or idx < 0 or idx >= len(cloned):
                    return
                visited.add(idx)
                nd = cloned[idx]
                if self._node_det(nd) < 0.0:
                    # A det < 0 bone (3dsMax-style root) cancels S directly via M' = S @ M -> det(M') > 0;
                    # its mesh and children are already in right-handed CCW space.
                    self._set_node_trs(nd, S @ self._node_mat(nd))
                    return
                self._conjugate_node_mirror_z(nd)
                if "mesh" in nd:
                    nd["mesh"] = self._mirror_z_mesh(nd["mesh"])
                for child_i in nd.get("children") or ():
                    _propagate_mirror_z(child_i)

            for r in use_roots:
                _propagate_mirror_z(r)

        first = len(nodes)
        unnamed = 0
        for nn in cloned:
            if nn.get("children"):
                nn["children"] = [c + first for c in nn["children"]]
            if nn.get("name"):
                nn["name"] = f"{label}/{nn['name']}"       # prefixed: the vehicle's animation tracks match by name
            elif "mesh" in nn:
                # the weapon's mesh node has no name in its own file; without one every weapon imports as '@root'
                unnamed += 1
                nn["name"] = f"{label}/mesh" if unnamed == 1 else f"{label}/mesh_{unnamed}"
            nodes.append(nn)
        wrapper = len(nodes)
        nodes.append({"name": label, "children": [r + first for r in use_roots]})
        p = nodes[parent]
        p.setdefault("children", []).append(wrapper)
        model.uses += 1
        self.added += 1
        return {nm: i + first for nm, i in model.names.items()}

    # ------------------------------------------------------------------ output
    def save(self, path=None) -> None:
        js = self.js
        for k in ("samplers", "textures", "images", "materials"):
            if not js.get(k):
                js.pop(k, None)
        js["buffers"] = [{"byteLength": len(self.bin)}]
        write_glb(path or self.path, js, self.bin)
