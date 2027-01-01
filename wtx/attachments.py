"""Internal module (X-Ray + collision DM) and loadout weapon attachment logic for GLB and OBJ exports."""

from __future__ import annotations

import copy
from pathlib import Path
import re
import shutil
from time import perf_counter as _pc
from typing import Optional

from parse.material import DDSx
from util.assetcacher import AssetCacher

from wtx.asset_index import AssetRef, Status


class AttachmentsMixin:
    """Attaches internal X-Ray/collision models and loadout weapons to GLB and OBJ exports."""

    @staticmethod
    def _expand_hide_dm(hide_dm) -> set[str]:
        """Expand HideDmParts names so hiding `tank8_dm` hides both `tank8_dm` and `tank8_xray`."""
        out: set[str] = set()
        for n in (hide_dm or ()):
            low = str(n).lower()
            if not low:
                continue
            out.add(low)
            if low.endswith("_dm"):
                out.add(low[:-3] + "_xray")
            elif low.endswith("_xray"):
                out.add(low[:-5] + "_dm")
        return out

    def _resolve_weapon_ref(self, level, refs_cache: dict[str, Optional[AssetRef]], problems: list[str]) -> Optional[AssetRef]:
        """Look up and cache the AssetRef for one weapon MountLevel."""
        key = "|".join((level.stem, *level.hints)).lower()
        if key not in refs_cache:
            found = self.find_weapon_models(level.stem, list(level.hints))
            refs_cache[key] = found[0] if found else None
        ref = refs_cache[key]
        if ref is None:
            problems.append(
                f"no 3D model for '{level.stem}'" + (f" (BLK names {', '.join(level.hints)})" if level.hints else "")
            )
        return ref

    # ------------------------------------------------------------------ internal modules (X-Ray & Collision)
    def attach_internals_glb(
        self,
        glb_file: Path,
        base_ref: AssetRef,
        out_dir: Path,
        status: Status,
        hide_dm=None,
        separate: bool = False,
    ) -> tuple[int, int]:
        """Export `<model>_xray` and `<model>_collision` filtered by `hide_dm` for GLB."""
        from parse.a2d_anim import read_glb, write_glb
        from parse.collision_v3 import write_collision_glb
        from parse.glb_merge import GlbMerger

        glb_file, out_dir = Path(glb_file), Path(out_dir)
        hide_set = self._expand_hide_dm(hide_dm)
        tmp_root = out_dir / "_internals_tmp"
        n_xray = n_col = 0
        sub_groups: list[tuple[str, Path]] = []

        try:
            xray_ref = self.find_xray_model(base_ref)
            if xray_ref is not None:
                status(f"  [internals] exporting X-Ray '{xray_ref.name}' ({xray_ref.grp_file})")
                try:
                    xp = self._export_gltf_impl(
                        xray_ref,
                        tmp_root / "xray",
                        status,
                        textures=False,
                        animations=False,
                        strip_fx=False,
                        hide_nodes=hide_set or None,
                        prune_unused=False,
                        organize=False,
                    )
                    xjs, xbin = read_glb(xp)
                    for m in xjs.get("materials", []):
                        m["name"] = "internal_xray_mat"
                        m.setdefault("pbrMetallicRoughness", {})["baseColorFactor"] = [0.95, 0.55, 0.15, 1.0]
                    write_glb(xp, xjs, xbin)
                    n_xray = sum(1 for n in xjs.get("nodes", []) if "mesh" in n)
                    if n_xray:
                        if separate:
                            dst = out_dir / f"{xray_ref.name}.glb"
                            shutil.copy2(xp, dst)
                            status(f"  [internals] saved separate X-Ray: {dst.name}")
                        else:
                            sub_groups.append(("xray", xp))
                except Exception as e:  # noqa: BLE001
                    status(f"  [internals] ! X-Ray skipped: {type(e).__name__}: {e}")
            else:
                status("  [internals] no _xray model for this vehicle")

            col_hit = self.find_collision_asset(base_ref)
            if col_hit is not None:
                cname, cgrp, centry = col_hit
                status(f"  [internals] exporting collision '{cname}' ({cgrp.rsplit('/', 1)[-1]})")
                try:
                    cnodes = self._load_collision_nodes(cname, cgrp, centry)
                    cp = (out_dir / f"{cname}.glb") if separate else (tmp_root / "collision" / f"{cname}.glb")
                    n_col = write_collision_glb(cnodes, cp, hide_names=hide_set)
                    if n_col:
                        if separate:
                            status(f"  [internals] saved separate collision: {cp.name}")
                        else:
                            sub_groups.append(("collision_dm", cp))
                except Exception as e:  # noqa: BLE001
                    status(f"  [internals] ! collision skipped: {type(e).__name__}: {e}")
            else:
                status("  [internals] no _collision model for this vehicle")

            if sub_groups and not separate:
                merger = GlbMerger(glb_file, status)
                children = []
                for label, sp in sub_groups:
                    mdl = merger.load_model(sp, name=label)
                    if mdl is None:
                        continue
                    nodes_list = merger.js["nodes"]
                    first = len(nodes_list)
                    for n in mdl.nodes:
                        nn = copy.deepcopy(n)
                        if nn.get("children"):
                            nn["children"] = [c + first for c in nn["children"]]
                        nodes_list.append(nn)
                    w_idx = len(nodes_list)
                    nodes_list.append({"name": label, "children": [r + first for r in mdl.roots]})
                    children.append(w_idx)
                if children:
                    im_idx = len(merger.js["nodes"])
                    merger.js["nodes"].append({"name": "internal_modules", "children": children})
                    merger.js["scenes"][merger.js.get("scene", 0)]["nodes"].append(im_idx)
                    merger.save()
        finally:
            shutil.rmtree(tmp_root, ignore_errors=True)

        verb = "exported separately" if separate else "added"
        status(f"  [internals] {verb}: {n_xray} X-Ray mesh(es) and {n_col} collision mesh(es)")
        return n_xray, n_col

    def attach_internals_obj(
        self,
        obj_file: Path,
        base_ref: AssetRef,
        out_dir: Path,
        status: Status,
        hide_dm=None,
        separate: bool = False,
    ) -> tuple[int, int]:
        """OBJ twin of attach_internals_glb."""
        import numpy as np
        from parse.collision_v3 import write_collision_obj
        from parse.obj_merge import ObjMerger, _fmt, face_text, load_obj_model

        obj_file, out_dir = Path(obj_file), Path(out_dir)
        hide_set = self._expand_hide_dm(hide_dm)
        tmp_root = out_dir / "_internals_tmp"
        n_xray = n_col = 0
        eye = np.eye(4, dtype=float)

        try:
            merger = None if separate else ObjMerger(obj_file, status)
            xray_ref = self.find_xray_model(base_ref)
            if xray_ref is not None:
                status(f"  [internals] exporting X-Ray '{xray_ref.name}' ({xray_ref.grp_file})")
                try:
                    xp = self._export_obj_impl(
                        xray_ref,
                        tmp_root / "xray",
                        status,
                        textures=False,
                        strip_fx=False,
                        hide_nodes=hide_set or None,
                        prune_unused=False,
                        organize=False,
                    )
                    xmdl = load_obj_model(xp, "xray")
                    if xmdl is not None:
                        clean_body = []
                        cur_g = None
                        cur_faces = []

                        def _flush_g():
                            if cur_faces:
                                if cur_g is not None:
                                    clean_body.append(("g", cur_g))
                                clean_body.append(("usemtl", "internal_xray_mat"))
                                clean_body.extend(cur_faces)

                        for k, v in xmdl.body:
                            if k == "g":
                                _flush_g()
                                cur_g, cur_faces = v, []
                            elif k == "f":
                                cur_faces.append((k, v))
                        _flush_g()

                        if clean_body:
                            xray_mtl = [
                                "newmtl internal_xray_mat",
                                "Kd 0.9500 0.5500 0.1500",
                                "Ks 0.1500 0.1500 0.1500",
                            ]
                            n_xray = sum(1 for k, _ in clean_body if k == "g") or 1
                            if separate:
                                dst_obj = out_dir / f"{xray_ref.name}.obj"
                                dst_mtl = dst_obj.with_suffix(".mtl")
                                dst_mtl.write_text("\n".join(xray_mtl) + "\n", encoding="utf-8")
                                lines = [f"mtllib {dst_mtl.name}"]
                                for x, y, z in xmdl.verts:
                                    lines.append(f"v {_fmt(x)} {_fmt(y)} {_fmt(z)}")
                                lines.extend(xmdl.uvs)
                                for nx, ny, nz in xmdl.normals:
                                    lines.append(f"vn {_fmt(nx)} {_fmt(ny)} {_fmt(nz)}")
                                for k, val in clean_body:
                                    if k == "g":
                                        lines.append(f"g {val}")
                                    elif k == "usemtl":
                                        lines.append(f"usemtl {val}")
                                    elif k == "f":
                                        lines.append(face_text(val))
                                dst_obj.write_text("\n".join(lines) + "\n", encoding="utf-8")
                                status(f"  [internals] saved separate X-Ray: {dst_obj.name}")
                            else:
                                xmdl.materials = {"internal_xray_mat": xray_mtl}
                                xmdl.body = clean_body
                                merger.instance(xmdl, eye, "internal_modules/xray")
                except Exception as e:  # noqa: BLE001
                    status(f"  [internals] ! X-Ray skipped: {type(e).__name__}: {e}")
            else:
                status("  [internals] no _xray model for this vehicle")

            col_hit = self.find_collision_asset(base_ref)
            if col_hit is not None:
                cname, cgrp, centry = col_hit
                status(f"  [internals] exporting collision '{cname}' ({cgrp.rsplit('/', 1)[-1]})")
                try:
                    cnodes = self._load_collision_nodes(cname, cgrp, centry)
                    cp = (out_dir / f"{cname}.obj") if separate else (tmp_root / "collision" / f"{cname}.obj")
                    n_col = write_collision_obj(cnodes, cp, hide_names=hide_set)
                    if n_col:
                        if separate:
                            status(f"  [internals] saved separate collision: {cp.name}")
                        else:
                            cmdl = load_obj_model(cp, "collision_dm")
                            if cmdl is not None:
                                merger.instance(cmdl, eye, "internal_modules/collision_dm")
                except Exception as e:  # noqa: BLE001
                    status(f"  [internals] ! collision skipped: {type(e).__name__}: {e}")
            else:
                status("  [internals] no _collision model for this vehicle")

            if merger is not None and merger.added:
                merger.save()
        finally:
            shutil.rmtree(tmp_root, ignore_errors=True)

        verb = "exported separately" if separate else "added"
        status(f"  [internals] {verb}: {n_xray} X-Ray group(s) and {n_col} collision group(s)")
        return n_xray, n_col

    # ------------------------------------------------------------------ loadout weapon models
    def attach_mounts(
        self,
        glb_file: Path,
        mounts,
        out_dir: Path,
        status: Status,
        textures: bool = True,
        weapon_model_stems: dict[str, str] | None = None,
        weapon_materials: list | None = None,
    ) -> int:
        """Hang the weapon models of a loadout on the vehicle .glb. Returns models placed."""
        from parse.glb_merge import GlbMerger

        glb_file, out_dir = Path(glb_file), Path(out_dir)
        tmp_root = out_dir / "_weapon_models_tmp"
        merger = GlbMerger(glb_file, status)
        models: dict[str, object] = {}
        refs_cache: dict[str, Optional[AssetRef]] = {}
        placed, problems = 0, []

        def model_for(level) -> object:
            key = "|".join((level.stem, *level.hints)).lower()
            if key in models:
                return models[key]
            ref = self._resolve_weapon_ref(level, refs_cache, problems)
            mdl = None
            if ref is not None:
                if weapon_model_stems is not None and getattr(level, "stem", ""):
                    weapon_model_stems.setdefault(ref.name.lower(), level.stem)
                dest = tmp_root / re.sub(r"[^\w.-]+", "_", ref.name)
                status(f"  [weapons] exporting {ref.name} ({ref.grp_file})")
                try:
                    p = self._export_gltf_impl(
                        ref,
                        dest,
                        status,
                        textures=textures,
                        animations=False,
                        strip_fx=True,
                        prune_unused=False,
                        organize=False,
                        collected_materials=weapon_materials,
                    )
                    mdl = merger.load_model(p, ref.name)
                except Exception as e:  # noqa: BLE001
                    problems.append(f"'{ref.name}' could not be exported: {type(e).__name__}: {e}")
            models[key] = mdl
            return mdl

        def place(levels, depth: int, parent: int, label: str) -> None:
            nonlocal placed
            lv = levels[depth]
            mdl = model_for(lv)
            if mdl is None:
                if depth + 1 < len(levels):
                    place(levels, depth + 1, parent, label)
                return
            names = merger.instance(mdl, parent, f"{label}/{lv.stem}")
            names_root = len(merger.js["nodes"]) - 1
            placed += 1
            if depth + 1 >= len(levels):
                return
            slots = [e.lower() for e in lv.emitters]
            if not slots:
                return
            for i in range(max(1, lv.count)):
                node = names.get(slots[i % len(slots)])
                if node is None:
                    problems.append(f"'{lv.stem}' has no node '{slots[i % len(slots)]}' (placed at its origin)")
                    node = names_root
                place(levels, depth + 1, node, f"{label}/{i + 1}")

        self._pack_batch = set()
        try:
            for slot, preset, m in mounts:
                parent = merger.find_node(m.emitter)
                if parent is None:
                    problems.append(f"vehicle has no node '{m.emitter}' (slot {slot} / {preset})")
                    continue
                place(m.levels, 0, parent, f"wpn_s{slot}_{m.emitter}")
            if merger.added:
                merger.save()
        finally:
            self._pack_batch = None
            AssetCacher.clearCache(DDSx)
            shutil.rmtree(tmp_root, ignore_errors=True)

        status(f"  [weapons] {placed} weapon model(s) placed for {len(mounts)} mount(s)")
        for msg in dict.fromkeys(problems):
            status(f"  [weapons] ! {msg}")
        return placed

    def attach_mounts_obj(
        self,
        obj_file: Path,
        mounts,
        vehicle_world: dict,
        out_dir: Path,
        status: Status,
        textures: bool = True,
        weapon_model_stems: dict[str, str] | None = None,
        weapon_materials: list | None = None,
    ) -> int:
        """OBJ twin of attach_mounts: append loadout weapon models to the vehicle .obj."""
        import numpy as np
        from parse.obj_merge import ObjMerger, load_obj_model, to_obj_space

        obj_file, out_dir = Path(obj_file), Path(out_dir)
        tmp_root = out_dir / "_weapon_models_tmp"
        merger = ObjMerger(obj_file, status)
        models: dict[str, object] = {}
        refs_cache: dict[str, Optional[AssetRef]] = {}
        placed, problems = 0, []

        def model_for(level):
            key = "|".join((level.stem, *level.hints)).lower()
            if key in models:
                return models[key]
            ref = self._resolve_weapon_ref(level, refs_cache, problems)
            entry = None
            if ref is not None:
                if weapon_model_stems is not None and getattr(level, "stem", ""):
                    weapon_model_stems.setdefault(ref.name.lower(), level.stem)
                dest = tmp_root / re.sub(r"[^\w.-]+", "_", ref.name)
                status(f"  [weapons] exporting {ref.name} ({ref.grp_file})")
                try:
                    _w0 = _pc()
                    p = self._export_obj_impl(
                        ref,
                        dest,
                        status,
                        textures=textures,
                        strip_fx=True,
                        prune_unused=False,
                        organize=False,
                        collected_materials=weapon_materials,
                    )
                    _w1 = _pc()
                    nodes = dict(self.last_node_world)
                    mdl = load_obj_model(p, re.sub(r"[^\w.-]+", "_", ref.name))
                    status(f"  [timing] weapon {ref.name}: export {_w1 - _w0:.1f} s | read back {_pc() - _w1:.1f} s")
                    if mdl is None:
                        problems.append(f"'{ref.name}' exported no geometry")
                    else:
                        entry = (mdl, nodes)
                except Exception as e:  # noqa: BLE001
                    problems.append(f"'{ref.name}' could not be exported: {type(e).__name__}: {e}")
            models[key] = entry
            return entry

        def place(levels, depth: int, G: np.ndarray, label: str) -> None:
            nonlocal placed
            lv = levels[depth]
            entry = model_for(lv)
            if entry is None:
                if depth + 1 < len(levels):
                    place(levels, depth + 1, G, label)
                return
            mdl, nodes = entry
            merger.instance(mdl, to_obj_space(G), f"{label}/{lv.stem}")
            placed += 1
            if depth + 1 >= len(levels):
                return
            slots = [e.lower() for e in lv.emitters]
            if not slots:
                return
            for i in range(max(1, lv.count)):
                name = slots[i % len(slots)]
                local = nodes.get(name)
                if local is None:
                    problems.append(f"'{lv.stem}' has no node '{name}' (placed at its origin)")
                    local = np.eye(4)
                place(levels, depth + 1, G @ local, f"{label}/{i + 1}")

        self._pack_batch = set()
        try:
            for slot, preset, m in mounts:
                E = vehicle_world.get(m.emitter.lower())
                if E is None:
                    problems.append(f"vehicle has no node '{m.emitter}' (slot {slot} / {preset})")
                    continue
                place(m.levels, 0, E, f"wpn_s{slot}_{m.emitter}")
            if merger.added:
                _s0 = _pc()
                merger.save()
                status(f"  [timing] merged .obj written in {_pc() - _s0:.1f} s")
        finally:
            self._pack_batch = None
            AssetCacher.clearCache(DDSx)
            shutil.rmtree(tmp_root, ignore_errors=True)

        status(f"  [weapons] {placed} weapon model(s) placed for {len(mounts)} mount(s)")
        for msg in dict.fromkeys(problems):
            status(f"  [weapons] ! {msg}")
        return placed
