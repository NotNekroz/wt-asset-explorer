"""Model, companion skeleton/collision, texture pack, and animation loading from .grp / .dxp.bin packs."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import util.log as log
from parse.gameres import GameResDesc, GameResourcePack
from parse.material import DDSx, DDSxTexturePack2
from parse.realres import Anim2Data, AnimChar, CollisionGeom, DynModel, REALRES_CLASSES_DICT, RendInst
from util.assetcacher import AssetCacher

from wtx.asset_index import AssetRef, Status, _CACHED_TYPES, _clean_tex_name


class ModelLoaderMixin:
    """Loads models, companion resources, texture packs, animtrees, and collision geometry."""

    _COMPANION_SUFFIXES = ("_skeleton", "_collision", "_char", "_dmg_skeleton", "_dmg", "_xray", "_xray_skeleton")

    @classmethod
    def _companion_names(cls, base_name: str) -> set[str]:
        """Lower-case names of the side files belonging to one model."""
        name = base_name.lower()
        stem = name[:-9] if name.endswith("_dynmodel") else name
        return {b + suf for b in {name, stem} for suf in cls._COMPANION_SUFFIXES}

    def _cache_grp_once(self, grp_rel: str, done: set) -> None:
        """Fallback when a .grp has no entry list in the index: cache every skeleton/collision/model in it."""
        if grp_rel in done:
            return
        done.add(grp_rel)
        grp_path = self.game_dir / grp_rel
        if not grp_path.exists():
            return
        try:
            pack = GameResourcePack(str(grp_path))
            for a in pack.getPackedFiles():
                if type(a) in _CACHED_TYPES:
                    AssetCacher.cacheAsset(a)
        except Exception:
            pass

    def _cache_entry(self, grp_rel: str, lname: str) -> bool:
        """Cache a single indexed entry of a .grp without reading the rest of the pack."""
        grp_path = self.game_dir / grp_rel
        for item in self.grp_entries.get(grp_rel, []):
            item_name = item["name"] if isinstance(item, dict) else item[0]
            if item_name.lower() != lname:
                continue
            cid = item["class_id"] if isinstance(item, dict) else item[1]
            cls_type = REALRES_CLASSES_DICT.get(cid)
            if cls_type in _CACHED_TYPES:
                try:
                    AssetCacher.cacheAsset(
                        cls_type(
                            filePath=str(grp_path),
                            name=item_name,
                            size=item["size"] if isinstance(item, dict) else 0,
                            offset=item["offset"] if isinstance(item, dict) else 0,
                        )
                    )
                    return True
                except Exception:
                    return False
        return False

    def _preload_companions(self, base_name: str, status: Status) -> None:
        """Cache the skeleton / collision files of this one model, wherever in the game files they live."""
        n = 0
        done: set = set()
        for comp in sorted(self._companion_names(base_name)):
            hits = self.name_index.get(comp)
            if not hits:
                continue
            grp_rel = hits[0][1]
            if grp_rel in self.grp_entries:
                n += self._cache_entry(grp_rel, comp)
            else:
                self._cache_grp_once(grp_rel, done)
        status(f"  cached {n} companion file(s) of {base_name}")

    def _ensure_descs(self, grp_rel: str, status: Status) -> None:
        parts = grp_rel.split("/")
        pkg_name = parts[1] if len(parts) > 1 else ""
        for rel in self.desc_files:
            rel_parts = rel.split("/")
            rel_pkg = rel_parts[1] if len(rel_parts) > 1 else ""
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
        self._ensure_descs("content/base/res/x.grp", status)

    def _load_texture_packs(self, mdl, status: Status) -> None:
        wanted: set[str] = set()
        for mat in (getattr(mdl, "materials", None) or []):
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

        packs: dict[str, None] = {}
        missing = 0
        for t in wanted:
            where = self.tex_index.get(t)
            if where:
                chosen = where
                if not self.use_hq:
                    base_only = [d for d in where if "content.hq" not in d.lower()]
                    non_uhq = [d for d in where if "/uhq_" not in d.lower()]
                    chosen = base_only or non_uhq or where
                for d in chosen:
                    packs[d] = None
            else:
                missing += 1

        batch = self._pack_batch
        if batch is not None:
            if set(packs) <= batch:
                status(
                    f"Model uses {len(wanted)} textures -> {len(packs)} texture pack(s) already loaded"
                    + (f" ({missing} not found in any pack)" if missing else "")
                )
                return
            packs = {k: None for k in (batch | set(packs))}

        status(
            f"Model uses {len(wanted)} textures -> loading {len(packs)} texture pack(s)"
            + (f" ({missing} not found in any pack)" if missing else "")
        )
        AssetCacher.clearCache(DDSx)

        def _pack_rank(p: str) -> int:
            low = p.lower()
            if "/uhq_" in low:
                return 2
            return 1 if "content.hq" in low else 0

        for rel in sorted(packs.keys(), key=_pack_rank):
            log.setMuted(True)
            try:
                pack = DDSxTexturePack2(str(self.game_dir / rel))
                for ddsx in pack.getPackedFiles():
                    AssetCacher.cacheAsset(ddsx)
            finally:
                log.setMuted(False)
            status(f"  texture pack {rel.rsplit('/', 1)[-1]}")
            if batch is not None:
                batch.add(rel)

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
        """Load one model from its .grp (skeleton/collision cached, LOD built) and return the Model.

        Single shared loader used by OBJ export, GLB export, and skin template export.
        With `geometry=False`, skips building vertex data and returns the loaded resource with `materials`.
        """
        log.subLevel(log.curLevel)
        grp_path = self.game_dir / ref.grp
        if not grp_path.exists():
            raise FileNotFoundError(f"GRP file not found: {grp_path}")

        self._ensure_descs(ref.grp, status)
        status(f"Loading {ref.grp_file} ...")

        for cls in _CACHED_TYPES:
            AssetCacher.clearCache(cls)

        self._preload_companions(ref.name, status)

        target = None
        ref_name_lower = ref.name.lower()
        entries = self.grp_entries.get(ref.grp, [])
        cached_meta = None
        wanted = self._companion_names(ref.name)

        # Fast path: offset cache lookup with selective companion caching
        for item in entries:
            item_name = item["name"] if isinstance(item, dict) else item[0]
            item_cid = item["class_id"] if isinstance(item, dict) else item[1]

            if item_cid in REALRES_CLASSES_DICT:
                cls_type = REALRES_CLASSES_DICT[item_cid]
                if cls_type in _CACHED_TYPES and item_name.lower() in wanted:
                    try:
                        AssetCacher.cacheAsset(
                            cls_type(
                                filePath=str(grp_path),
                                name=item_name,
                                size=item["size"] if isinstance(item, dict) else 0,
                                offset=item["offset"] if isinstance(item, dict) else 0,
                            )
                        )
                    except Exception:
                        pass

            if item_name.lower() == ref_name_lower:
                cached_meta = item

        if cached_meta:
            cid = cached_meta["class_id"] if isinstance(cached_meta, dict) else cached_meta[1]
            if cid in REALRES_CLASSES_DICT:
                try:
                    cls_type = REALRES_CLASSES_DICT[cid]
                    target = cls_type(
                        filePath=str(grp_path),
                        name=cached_meta["name"] if isinstance(cached_meta, dict) else cached_meta[0],
                        size=cached_meta["size"] if isinstance(cached_meta, dict) else 0,
                        offset=cached_meta["offset"] if isinstance(cached_meta, dict) else 0,
                    )
                except Exception:
                    target = None

        # Fallback: direct .grp container scan
        if target is None:
            pack = GameResourcePack(str(grp_path))
            assets = pack.getPackedFiles()

            for a in assets:
                if type(a) in _CACHED_TYPES:
                    AssetCacher.cacheAsset(a)
                a_name = getattr(a, "name", None) or getattr(a, "resName", None)
                if a_name and str(a_name).lower() == ref_name_lower:
                    target = a

            if target is None:
                for a in assets:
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

    def _load_animtree(self, ref: AssetRef, status: Status) -> Optional[dict]:
        """Parsed animtree (anm_graph.extract_bytes output) of the model, or None."""
        try:
            hit = self.find_animtree(ref)
            if not hit:
                near = [
                    i["name"]
                    for i in self.grp_entries.get(ref.grp, [])
                    if isinstance(i, dict) and i["class_id"] == AnimChar.staticClassId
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

    def _add_animations(self, ref: AssetRef, glb_file: Path, status: Status) -> int:
        from parse.a2d_anim import add_a2d_to_glb

        hits = self.find_a2d(ref)
        if not hits:
            status("No .a2d animation found for this model (skipping animations).")
            return 0
        resources = []
        for name, grp_rel, item in hits:
            try:
                res = Anim2Data(
                    filePath=str(self.game_dir / grp_rel), name=name, size=item["size"], offset=item["offset"]
                )
                resources.append((name, res.getBin().read()))
            except Exception as e:
                status(f"  [WARNING] could not read a2d '{name}': {type(e).__name__}: {e}")
        status(f"Adding {len(resources)} animation(s) to the GLB ...")
        graph = self._load_animtree(ref, status)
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
