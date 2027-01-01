"""Model, companion skeleton/collision, direct byte-offset texture, and animation loading."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import util.log as log
from parse.gameres import GameResDesc, GameResourcePack
from parse.material import DDSx
from parse.realres import Anim2Data, AnimChar, CollisionGeom, DynModel, REALRES_CLASSES_DICT, RendInst
from util.assetcacher import AssetCacher

from wtx.asset_index import AssetRef, MODEL_CLASS_IDS, RENDINST_ID, Status, _CACHED_TYPES, _clean_tex_name


class ModelLoaderMixin:
    """Loads models, companion resources, byte-offset DDSx textures, animtrees, and collision geometry."""

    _COMPANION_SUFFIXES = ("_skeleton", "_collision", "_char", "_dmg_skeleton", "_dmg", "_xray", "_xray_skeleton")

    @classmethod
    def _companion_names(cls, base_name: str) -> set[str]:
        """Lower-case names of the side files belonging to one model."""
        name = base_name.lower()
        stem = name[:-9] if name.endswith("_dynmodel") else name
        return {b + suf for b in {name, stem} for suf in cls._COMPANION_SUFFIXES}

    def _preload_companions(self, base_name: str, status: Status) -> None:
        """Cache the skeleton / collision files of this one model directly by indexed byte offset."""
        n = 0
        seen: set[str] = set()
        for name, grp_rel, cid, ofs, sz in self.store.find_by_names(self._companion_names(base_name)):
            lname = name.lower()
            if lname in seen:
                continue
            cls_type = REALRES_CLASSES_DICT.get(cid)
            if cls_type in _CACHED_TYPES:
                try:
                    AssetCacher.cacheAsset(
                        cls_type(filePath=str(self.game_dir / grp_rel), name=name, size=sz, offset=ofs)
                    )
                    seen.add(lname)
                    n += 1
                except Exception:
                    pass
        status(f"  cached {n} companion file(s) of {base_name}")

    def _ensure_descs(self, grp_rel: str, status: Status, need_ri: bool = False) -> None:
        parts = grp_rel.split("/")
        pkg_name = parts[1] if len(parts) > 1 else ""
        for rel in self.desc_files:
            rel_parts = rel.split("/")
            rel_pkg = rel_parts[1] if len(rel_parts) > 1 else ""
            fname = rel_parts[-1].lower()
            # Lazy-load riDesc.bin only when actually opening a RendInst model
            if fname == "ridesc.bin" and not need_ri:
                continue
            if rel_pkg in ("base", pkg_name):
                if rel in self._descs_loaded:
                    continue
                status(f"Loading {rel} ...")
                self._descs_loaded.add(rel)
                try:
                    desc = GameResDesc(str(self.game_dir / rel))
                    desc.loadDataBlock()
                    AssetCacher.appendGameResDesc(desc)
                except Exception as e:
                    status(f"[warning] could not read {rel}: {e}. Materials may be unnamed.")

    def preload_base_descs(self, status: Status) -> None:
        """Preload base DynModel material descriptions (riDesc.bin is lazy-loaded only for RendInst)."""
        self._ensure_descs("content/base/res/x.grp", status, need_ri=False)

    @staticmethod
    def _collect_all_materials(target) -> list:
        """Return both rigid and skinned materials of `target` (with vehicle swaps applied) so texture
        indexing and parallel extraction never miss skinned-only textures (e.g. camo nets, tracks)."""
        from parse.material import computeMaterialNames

        mats = list(getattr(target, "materials", None) or [])
        smr = getattr(target, "skinnedMeshRes", None)
        if smr is not None:
            try:
                sm_mvd = smr.mvd
                if sm_mvd is not None and sm_mvd.hasMaterials:
                    sk_mats = sm_mvd.getMaterials()
                else:
                    sk_mats = AssetCacher.getSkinnedMaterials(target.name)
                if sk_mats:
                    computeMaterialNames(sk_mats, target)
                    mats.extend(sk_mats)
            except Exception:
                pass
        return mats

    def _load_texture_packs(self, mdl_or_mats, status: Status) -> None:
        """Cache ONLY the model's required DDSx entries directly from SQLite byte offsets (zero full-pack parsing)."""
        mat_list = mdl_or_mats if isinstance(mdl_or_mats, (list, tuple)) else (getattr(mdl_or_mats, "materials", None) or [])
        wanted: set[str] = set()
        for mat in mat_list:
            for tex in (getattr(mat, "textures", None) or []):
                if tex:
                    cleaned = _clean_tex_name(tex)
                    if cleaned:
                        wanted.add(cleaned)

            try:
                mat_params = mat.getParams() if hasattr(mat, "getParams") else {}
                for p_key in ("camo_tex", "t1", "t0", "t2", "t3", "t4", "t5"):
                    p_val = mat_params.get(p_key)
                    if p_val:
                        cleaned = _clean_tex_name(p_val)
                        if cleaned:
                            wanted.add(cleaned)
            except Exception:
                pass

        batch = self._pack_batch
        if batch is not None:
            to_fetch = wanted - batch
            if not to_fetch:
                status(f"Model uses {len(wanted)} textures -> all already cached")
                return
        else:
            AssetCacher.clearCache(DDSx)
            to_fetch = wanted

        found_map = self.store.find_textures(to_fetch)
        missing = len(to_fetch) - len(found_map)

        def _pack_rank(dxp_rel: str) -> int:
            low = dxp_rel.lower()
            if "/uhq_" in low:
                return 2
            return 1 if "content.hq" in low else 0

        loaded_count = 0
        packs_touched: set[str] = set()
        for tkey, hits in found_map.items():
            chosen = hits
            if not self.use_hq:
                base_only = [h for h in hits if "content.hq" not in h[0].lower()]
                non_uhq = [h for h in hits if "/uhq_" not in h[0].lower()]
                chosen = base_only or non_uhq or hits

            # Sort standard -> hq_tex -> uhq_* so highest resolution entries are always cached and picked by getBestTex
            for dxp_rel, raw_name, offset, hdr_bytes in sorted(chosen, key=lambda h: _pack_rank(h[0])):
                try:
                    hdr = DDSx.Header(hdr_bytes)
                    ddsx = DDSx(str(self.game_dir / dxp_rel), raw_name, hdr.memSz, offset, hdr)
                    AssetCacher.cacheAsset(ddsx)
                    loaded_count += 1
                    packs_touched.add(dxp_rel)
                except Exception:
                    pass
            if batch is not None:
                batch.add(tkey)

        status(
            f"Model uses {len(wanted)} textures -> indexed {loaded_count} DDSx entry(s) across "
            f"{len(packs_touched)} pack(s)"
            + (f" ({missing} not found in any pack)" if missing else "")
        )

    @staticmethod
    def _skeleton_world(mdl) -> dict:
        """lower node name -> 4x4 world matrix (game model space) of every skeleton node; {} without skeleton."""
        import numpy as np

        out: dict = {}
        sk = getattr(mdl, "skeleton", None)
        if sk is None:
            return out
        try:
            for node in sk.getNodes():
                m = np.array([[float(node.wtm[r][c]) for c in range(4)] for r in range(4)], dtype=float)
                out.setdefault(str(node.name).lower(), m)
        except Exception:  # noqa: BLE001
            return {}
        return out

    def _open_model(self, ref: AssetRef, status: Status, lod: int = 0, geometry: bool = True):
        """Load one model from its .grp (skeleton/collision cached by offset, LOD built) and return the Model."""
        log.subLevel(log.curLevel)
        grp_path = self.game_dir / ref.grp
        if not grp_path.exists():
            raise FileNotFoundError(f"GRP file not found: {grp_path}")

        self._ensure_descs(ref.grp, status, need_ri=(ref.class_id == RENDINST_ID))
        status(f"Loading {ref.grp_file} ...")

        for cls in _CACHED_TYPES:
            AssetCacher.clearCache(cls)

        self._preload_companions(ref.name, status)

        target = None
        ref_name_lower = ref.name.lower()
        entries = self.store.grp_entries_for(ref.grp)
        cached_meta = None
        wanted = self._companion_names(ref.name)

        for item in entries:
            item_name = item["name"]
            item_cid = item["class_id"]

            if item_cid in REALRES_CLASSES_DICT:
                cls_type = REALRES_CLASSES_DICT[item_cid]
                if cls_type in _CACHED_TYPES and item_name.lower() in wanted:
                    try:
                        AssetCacher.cacheAsset(
                            cls_type(
                                filePath=str(grp_path),
                                name=item_name,
                                size=item["size"],
                                offset=item["offset"],
                            )
                        )
                    except Exception:
                        pass

            if item_name.lower() == ref_name_lower and (item_cid == ref.class_id or item_cid in MODEL_CLASS_IDS):
                if cached_meta is None or item_cid == ref.class_id:
                    cached_meta = item

        if cached_meta:
            cid = cached_meta["class_id"]
            if cid in REALRES_CLASSES_DICT:
                try:
                    cls_type = REALRES_CLASSES_DICT[cid]
                    target = cls_type(
                        filePath=str(grp_path),
                        name=cached_meta["name"],
                        size=cached_meta["size"],
                        offset=cached_meta["offset"],
                    )
                except Exception:
                    target = None

        if target is None:
            pack = GameResourcePack(str(grp_path))
            assets = pack.getPackedFiles()

            for a in assets:
                if type(a) in _CACHED_TYPES:
                    AssetCacher.cacheAsset(a)
                if not isinstance(a, (DynModel, RendInst)):
                    continue
                a_name = getattr(a, "name", None) or getattr(a, "resName", None)
                if a_name and str(a_name).lower() == ref_name_lower:
                    target = a

            if target is None:
                for a in assets:
                    if not isinstance(a, (DynModel, RendInst)):
                        continue
                    a_name = getattr(a, "name", None) or getattr(a, "resName", None)
                    if a_name and (ref_name_lower in str(a_name).lower() or str(a_name).lower() in ref_name_lower):
                        target = a
                        break

            if target is None:
                models_in_grp = [a for a in assets if isinstance(a, (DynModel, RendInst))]
                if len(models_in_grp) == 1:
                    target = models_in_grp[0]
                else:
                    raise LookupError(f"'{ref.name}' is not a model in {ref.grp_file}")

        status(f"Reading {target.__class__.__name__} '{getattr(target, 'name', ref.name)}' ...")
        target.computeData()
        if not geometry:
            target.generateMaterials()
            return target
        if lod >= target.lodCount:
            lod = 0
        status(f"Building LOD {lod} of {target.lodCount} ...")
        return target.getModel(lod)

    def _open_model_with_textures(
        self,
        ref: AssetRef,
        status: Status,
        lod: int,
        out_dir: Path,
        textures: bool,
        strip_fx: bool = True,
        derive_mode: str | None = None,
    ):
        """Open model and overlap LOD mesh building with parallel texture extraction & normal/MR derivation."""
        from concurrent.futures import ThreadPoolExecutor
        from parse.tex_pipeline import export_model_textures_parallel

        target = self._open_model(ref, status, lod, geometry=False)
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        mats = self._collect_all_materials(target)
        if not textures:
            if lod >= target.lodCount:
                lod = 0
            status(f"Building LOD {lod} of {target.lodCount} ...")
            mdl = target.getModel(lod)
            mdl._all_materials = mats
            return mdl

        self._load_texture_packs(mats, status)

        with ThreadPoolExecutor(max_workers=1) as bg:
            tex_fut = bg.submit(
                export_model_textures_parallel, mats, str(out_dir), True, None, strip_fx, derive_mode
            )
            if lod >= target.lodCount:
                lod = 0
            status(f"Building LOD {lod} of {target.lodCount} ...")
            mdl = target.getModel(lod)
            tex_fut.result()
        mdl._all_materials = mats
        return mdl

    def _load_animtree(self, ref: AssetRef, status: Status) -> Optional[dict]:
        """Parsed animtree (anm_graph.extract_bytes output) of the model, or None."""
        try:
            hit = self.find_animtree(ref)
            if not hit:
                near = [
                    i["name"]
                    for i in self.store.grp_entries_for(ref.grp)
                    if i["class_id"] == AnimChar.staticClassId
                ]
                status(
                    "  No animtree '" + ref.name + "_animtree' found, animations stay one unsplit clip."
                    + (f" (AnimChar resources in this GRP: {', '.join(near[:6])})" if near else "")
                )
                return None
            from parse import anm_graph

            name, grp_rel, item = hit
            res = AnimChar(filePath=str(self.game_dir / grp_rel), name=name, size=item["size"], offset=item["offset"])
            graph = anm_graph.extract_bytes(anm_graph.unwrap(res.getBin().read()), name)
            status(f"  Animtree '{name}': {len(graph['bindings'])} parameter bindings")
            return graph
        except Exception as e:
            status(f"  [WARNING] animtree unreadable, keeping one unsplit clip: {type(e).__name__}: {e}")
            return None

    def _prepare_animations(self, ref: AssetRef, status: Status):
        """Read `.a2d` resources + `_animtree` graph once and return `(resources, graph, animated_bones)`.
        `animated_bones` is the set of bone/node names referenced by any a2d track or procedural controller."""
        from parse import a2d_anim

        hits = self.find_a2d(ref)
        resources = []
        animated_bones: set[str] = set()
        for name, grp_rel, item in hits:
            try:
                res = Anim2Data(
                    filePath=str(self.game_dir / grp_rel), name=name, size=item["size"], offset=item["offset"]
                )
                raw = res.getBin().read()
                resources.append((name, raw))
                try:
                    a2d = a2d_anim.parse_container(a2d_anim.unwrap(raw))
                    animated_bones.update(a2d.track_names)
                except Exception:
                    pass
            except Exception as e:
                status(f"  [WARNING] could not read a2d '{name}': {type(e).__name__}: {e}")
        graph = self._load_animtree(ref, status)
        if graph:
            for proc in graph.get("procedural") or ():
                if a2d_anim._proc_sweep(proc) is not None:
                    animated_bones.update(proc.get("targets") or ())
        return resources, graph, animated_bones

    def _add_animations(self, ref: AssetRef, glb_file: Path, status: Status, prepared=None) -> int:
        from parse.a2d_anim import add_a2d_to_glb

        if prepared is not None:
            resources, graph, _ = prepared
        else:
            resources, graph, _ = self._prepare_animations(ref, status)
        has_proc = bool(graph and graph.get("procedural"))
        if not resources and not has_proc:
            status("No .a2d or procedural animation found for this model (skipping animations).")
            return 0
        if resources:
            status(f"Adding {len(resources)} animation(s) to the GLB ...")
        else:
            status("Adding procedural animtree animation(s) to the GLB ...")
        return add_a2d_to_glb(glb_file, resources, status, graph=graph)

    def _load_collision_nodes(self, name: str, grp_rel: str, entry: dict) -> list[dict]:
        """Decode a CollisionGeom asset (Dagor v3 0xace50003 or legacy 0xace50000) into node dicts."""
        import numpy as np
        from parse.collision_v3 import is_collision_v3, parse_collision_v3

        grp_path = self.game_dir / grp_rel
        with open(grp_path, "rb") as f:
            f.seek(entry["offset"])
            raw = f.read(entry["size"])
        if is_collision_v3(raw):
            return parse_collision_v3(raw)

        cg = CollisionGeom(str(grp_path), name, entry["size"], entry["offset"])
        mdl = cg.getModel()
        verts_all = np.asarray(mdl._Model__vertices, dtype=np.float64)
        out = []
        for obj in mdl:
            if not obj.faces:
                continue
            idx_arr = np.asarray(obj.faces, dtype=np.int64)
            uniq, inv = np.unique(idx_arr.reshape(-1), return_inverse=True)
            out.append(
                {
                    "name": obj.name,
                    "matName": "unknown",
                    "verts": verts_all[uniq],
                    "tris": list(map(tuple, inv.reshape(-1, 3).tolist())),
                }
            )
        return out
