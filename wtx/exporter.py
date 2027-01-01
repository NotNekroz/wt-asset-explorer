"""Unified OBJ and GLB/glTF export pipelines, post-processing step runner, and HQ cockpit companion export."""

from __future__ import annotations

from pathlib import Path
from time import perf_counter as _pc
from typing import Callable, Optional

from parse.material import DDSx
from util.assetcacher import AssetCacher

from wtx.asset_index import AssetRef, Status


def _run_step(label: str, fn: Callable[[], None], status: Status) -> None:
    """Run one non-fatal post-processing step so a minor failure never loses the exported model."""
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        status(f"[WARNING] {label} skipped: {type(e).__name__}: {e}")


class ExporterMixin:
    """OBJ and GLB vehicle/weapon/cockpit export orchestration."""

    @staticmethod
    def _collect_used_raw_game_textures(out_dir: Path, materials) -> set[str]:
        """Collect raw War Thunder game textures (c, n, ao) belonging to materials that survived pruning."""
        if not materials:
            return set()
        from parse.tex_bake import getMaterialAoTex
        from parse.tex_prune import referenced_textures

        refs = referenced_textures(out_dir)
        if not refs:
            return set()
        ref_stems = {Path(r).stem.lower() for r in refs}

        keep: set[str] = set()
        for mat in materials:
            diff = getattr(mat, "diffuse", None)
            norm = getattr(mat, "normal", None)
            ao = getMaterialAoTex(mat)

            def _clean(t):
                if not t or not isinstance(t, str):
                    return None
                s = t.split("*")[0]
                return s[:-4] if s.lower().endswith(".dds") else s

            d_stem = _clean(diff)
            n_stem = _clean(norm)
            ao_stem = _clean(ao)

            # A material survived if its diffuse (raw or baked) or normal (converted) appears in refs
            survived = False
            if d_stem:
                dl = d_stem.lower()
                if dl in ref_stems or f"{dl}_opaque" in ref_stems or any(s.startswith(dl + "__") for s in ref_stems):
                    survived = True
            if not survived and n_stem:
                nl = n_stem.lower()
                if any(s == nl or s.startswith(nl + "_") for s in ref_stems):
                    survived = True
            if not survived:
                continue

            for s in (d_stem, n_stem, ao_stem):
                if s:
                    keep.add(f"{s}.dds")
        return keep

    @staticmethod
    def _prune_unused_textures(model_file, out_dir, status: Status, materials=None) -> None:
        """Remove unused materials/textures while keeping raw WT game files (c, n, ao) in textures/."""
        from parse.tex_prune import prune_glb_materials, prune_obj_materials, prune_textures_dir

        if Path(model_file).suffix.lower() == ".obj":
            prune_obj_materials(model_file, status)
        else:
            prune_glb_materials(model_file, status)
        keep_raw = ExporterMixin._collect_used_raw_game_textures(Path(out_dir), materials)
        prune_textures_dir(out_dir, status, keep_raw=keep_raw)

    def _export_hq_cockpit_companion(
        self,
        fmt: str,
        base_ref: AssetRef,
        out_dir: Path,
        status: Status,
        *,
        textures: bool,
        lod: int,
        animations: bool,
        strip_fx: bool,
        hide_nodes,
        mirror_nodes,
        prune_unused: bool,
        vehicle_name: Optional[str],
        vehicle_type: Optional[str],
        organize: bool,
        localize_names: bool = False,
        vehicle_id: Optional[str] = None,
    ) -> None:
        ck_ref = self.find_hq_cockpit(base_ref)
        if ck_ref is None:
            return
        ck_out_dir = Path(out_dir) / "cockpit"
        status(f"Exporting separate HQ cockpit '{ck_ref.name}' ({ck_ref.grp_file}) to {ck_out_dir} ...")
        ck_title = f"{vehicle_name or base_ref.name} (HQ Cockpit)"
        if fmt == "obj":
            _run_step(
                "HQ cockpit export",
                lambda: self._export_obj_impl(
                    ck_ref,
                    ck_out_dir,
                    status,
                    textures=textures,
                    lod=lod,
                    strip_fx=strip_fx,
                    hide_nodes=hide_nodes,
                    mounts=None,
                    mirror_nodes=mirror_nodes,
                    prune_unused=prune_unused,
                    skin_dir=None,
                    hq_cockpit=False,
                    internals=False,
                    hide_dm=None,
                    separate_internals=False,
                    vehicle_name=ck_title,
                    vehicle_type=vehicle_type,
                    organize=organize,
                    localize_names=localize_names,
                    vehicle_id=vehicle_id,
                ),
                status,
            )
        else:
            _run_step(
                "HQ cockpit export",
                lambda: self._export_gltf_impl(
                    ck_ref,
                    ck_out_dir,
                    status,
                    textures=textures,
                    lod=lod,
                    animations=animations,
                    strip_fx=strip_fx,
                    hide_nodes=hide_nodes,
                    mounts=None,
                    mirror_nodes=mirror_nodes,
                    prune_unused=prune_unused,
                    skin_dir=None,
                    hq_cockpit=False,
                    internals=False,
                    hide_dm=None,
                    separate_internals=False,
                    vehicle_name=ck_title,
                    vehicle_type=vehicle_type,
                    organize=organize,
                    localize_names=localize_names,
                    vehicle_id=vehicle_id,
                ),
                status,
            )

    def export_obj(
        self,
        ref: AssetRef,
        out_dir: Path,
        status: Status,
        textures: bool = True,
        lod: int = 0,
        strip_fx: bool = True,
        hide_nodes=None,
        mounts=None,
        mirror_nodes=None,
        prune_unused: bool = True,
        skin_dir=None,
        hq_cockpit: bool = False,
        internals: bool = False,
        hide_dm=None,
        separate_internals: bool = False,
        vehicle_name: Optional[str] = None,
        vehicle_type: Optional[str] = None,
        organize: bool = True,
        localize_names: bool = False,
        vehicle_id: Optional[str] = None,
        vehicle_blk: Optional[Path] = None,
    ) -> Path:
        """Export one model to OBJ/MTL (+ textures, loadout weapons, internals, optional HQ cockpit)."""
        prev_blk = self.vehicle_blk
        if vehicle_blk is not None:
            self.vehicle_blk = vehicle_blk
        try:
            with self._vehicle_camo(status), self._skin_textures(skin_dir, textures, status):
                return self._export_obj_impl(
                    ref,
                    out_dir,
                    status,
                    textures=textures,
                    lod=lod,
                    strip_fx=strip_fx,
                    hide_nodes=hide_nodes,
                    mounts=mounts,
                    mirror_nodes=mirror_nodes,
                    prune_unused=prune_unused,
                    skin_dir=skin_dir,
                    hq_cockpit=hq_cockpit,
                    internals=internals,
                    hide_dm=hide_dm,
                    separate_internals=separate_internals,
                    vehicle_name=vehicle_name,
                    vehicle_type=vehicle_type,
                    organize=organize,
                    localize_names=localize_names,
                    vehicle_id=vehicle_id,
                )
        finally:
            if vehicle_blk is not None:
                self.vehicle_blk = prev_blk

    def _export_obj_impl(
        self,
        ref: AssetRef,
        out_dir: Path,
        status: Status,
        textures: bool = True,
        lod: int = 0,
        strip_fx: bool = True,
        hide_nodes=None,
        mounts=None,
        mirror_nodes=None,
        prune_unused: bool = True,
        skin_dir=None,
        hq_cockpit: bool = False,
        internals: bool = False,
        hide_dm=None,
        separate_internals: bool = False,
        vehicle_name: Optional[str] = None,
        vehicle_type: Optional[str] = None,
        organize: bool = True,
        localize_names: bool = False,
        vehicle_id: Optional[str] = None,
        collected_materials: list | None = None,
    ) -> Path:
        from parse.fx_strip import strip_cockpit_model, strip_obj
        from parse.loadout_filter import hide_nodes_obj, mirror_nodes_obj
        from parse.mat_rename import rename_obj_materials
        from parse.scene_organize import organize_obj
        from parse.stray_strip import strip_stray_obj

        base_ref = ref
        is_cockpit = ref.name.lower().endswith(("_cockpit", "_cockpit_dynmodel"))
        _marks, _m0 = [], _pc()

        def _lap(stage: str):
            nonlocal _m0
            now = _pc()
            _marks.append((stage, now - _m0))
            _m0 = now

        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        mdl = self._open_model_with_textures(
            ref, status, lod, out_dir, textures=textures, strip_fx=strip_fx, derive_mode="obj"
        )
        all_materials = list(getattr(mdl, "_all_materials", None) or self._collect_all_materials(mdl))
        if collected_materials is not None:
            collected_materials.extend(all_materials)
        if is_cockpit and strip_fx:
            _run_step("cockpit FX/damage stripping", lambda: strip_cockpit_model(mdl, status), status)
        self.last_node_world = self._skeleton_world(mdl)
        _lap("read + build + textures")

        status(f"Writing OBJ to {out_dir} ...")
        mdl.exportObj(str(out_dir), textures, True)
        _lap("exportObj")

        if self._pack_batch is None:
            AssetCacher.clearCache(DDSx)

        obj_file = out_dir / f"{mdl.exportName}.obj"
        if strip_fx:
            _run_step("effect stripping", lambda: strip_obj(obj_file, status), status)
        _lap("fx strip")

        _run_step("stray-mesh stripping", lambda: strip_stray_obj(obj_file, status), status)
        _lap("stray strip")

        if hide_nodes:
            _run_step("loadout filter", lambda: hide_nodes_obj(obj_file, hide_nodes, status), status)
        _lap("loadout filter")

        vehicle_world = self.last_node_world
        if mirror_nodes:
            _run_step("pod mirroring", lambda: mirror_nodes_obj(obj_file, mirror_nodes, status), status)
        _lap("mirror")

        weapon_model_stems: dict[str, str] = {}
        weapon_materials: list = []
        if mounts:
            _run_step(
                "weapon models",
                lambda: self.attach_mounts_obj(
                    obj_file,
                    mounts,
                    vehicle_world,
                    out_dir,
                    status,
                    textures=textures,
                    weapon_model_stems=weapon_model_stems,
                    weapon_materials=weapon_materials,
                ),
                status,
            )
        _lap("weapons")

        if prune_unused and textures:
            _run_step(
                "texture cleanup",
                lambda: self._prune_unused_textures(obj_file, out_dir, status, all_materials + weapon_materials),
                status,
            )
        _lap("prune textures")

        _run_step("material renaming", lambda: rename_obj_materials(obj_file, status), status)
        _lap("material names")

        if internals:
            _run_step(
                "internal modules",
                lambda: self.attach_internals_obj(
                    obj_file, base_ref, out_dir, status, hide_dm=hide_dm, separate=separate_internals
                ),
                status,
            )
        _lap("internals")

        resolved_vid = vehicle_id or (self.vehicle_blk.stem.lower() if getattr(self, "vehicle_blk", None) else base_ref.name.lower())
        if localize_names:
            from parse.localize_names import build_export_context_map, localize_obj_export

            _ctx = build_export_context_map(
                vehicle_ref_name=base_ref.name,
                vehicle_name=vehicle_name,
                mounts=mounts,
                weapon_model_stems=weapon_model_stems,
                names_map=getattr(self, "names_map", None),
            )
            _run_step(
                "name localization",
                lambda: localize_obj_export(
                    obj_file,
                    out_dir,
                    names_map=getattr(self, "names_map", None),
                    context_map=_ctx,
                    vehicle_id=resolved_vid,
                    vehicle_name=vehicle_name or "",
                    say=status,
                ),
                status,
            )
        elif textures and organize:
            from parse.localize_names import embed_obj_skin_metadata

            _run_step(
                "skin metadata",
                lambda: embed_obj_skin_metadata(
                    obj_file,
                    vehicle_id=resolved_vid,
                    vehicle_name=vehicle_name or "",
                    localized=False,
                ),
                status,
            )
        _lap("localize")

        if organize:
            _run_step(
                "OBJ grouping",
                lambda: organize_obj(obj_file, vehicle_type=vehicle_type, grp_hint=base_ref.grp, say=status),
                status,
            )
        _lap("organize")

        status(
            "  [timing] "
            + getattr(mdl, "exportName", "model")
            + ": "
            + " | ".join(f"{k} {v:.1f} s" for k, v in _marks)
        )

        if hq_cockpit and not is_cockpit:
            self._export_hq_cockpit_companion(
                "obj",
                base_ref,
                out_dir,
                status,
                textures=textures,
                lod=lod,
                animations=False,
                strip_fx=strip_fx,
                hide_nodes=hide_nodes,
                mirror_nodes=mirror_nodes,
                prune_unused=prune_unused,
                vehicle_name=vehicle_name,
                vehicle_type=vehicle_type,
                organize=organize,
                localize_names=localize_names,
                vehicle_id=resolved_vid,
            )

        return obj_file

    def export_gltf(
        self,
        ref: AssetRef,
        out_dir: Path,
        status: Status,
        textures: bool = True,
        lod: int = 0,
        animations: bool = True,
        strip_fx: bool = True,
        hide_nodes=None,
        mounts=None,
        mirror_nodes=None,
        prune_unused: bool = True,
        skin_dir=None,
        hq_cockpit: bool = False,
        internals: bool = False,
        hide_dm=None,
        separate_internals: bool = False,
        vehicle_name: Optional[str] = None,
        vehicle_type: Optional[str] = None,
        organize: bool = True,
        localize_names: bool = False,
        vehicle_id: Optional[str] = None,
        vehicle_blk: Optional[Path] = None,
    ) -> Path:
        """Export one model to binary GLB (+ textures, animations, weapons, internals, optional HQ cockpit)."""
        prev_blk = self.vehicle_blk
        if vehicle_blk is not None:
            self.vehicle_blk = vehicle_blk
        try:
            with self._vehicle_camo(status), self._skin_textures(skin_dir, textures, status, gltf=True):
                return self._export_gltf_impl(
                    ref,
                    out_dir,
                    status,
                    textures=textures,
                    lod=lod,
                    animations=animations,
                    strip_fx=strip_fx,
                    hide_nodes=hide_nodes,
                    mounts=mounts,
                    mirror_nodes=mirror_nodes,
                    prune_unused=prune_unused,
                    skin_dir=skin_dir,
                    hq_cockpit=hq_cockpit,
                    internals=internals,
                    hide_dm=hide_dm,
                    separate_internals=separate_internals,
                    vehicle_name=vehicle_name,
                    vehicle_type=vehicle_type,
                    organize=organize,
                    localize_names=localize_names,
                    vehicle_id=vehicle_id,
                )
        finally:
            if vehicle_blk is not None:
                self.vehicle_blk = prev_blk

    def _export_gltf_impl(
        self,
        ref: AssetRef,
        out_dir: Path,
        status: Status,
        textures: bool = True,
        lod: int = 0,
        animations: bool = True,
        strip_fx: bool = True,
        hide_nodes=None,
        mounts=None,
        mirror_nodes=None,
        prune_unused: bool = True,
        skin_dir=None,
        hq_cockpit: bool = False,
        internals: bool = False,
        hide_dm=None,
        separate_internals: bool = False,
        vehicle_name: Optional[str] = None,
        vehicle_type: Optional[str] = None,
        organize: bool = True,
        localize_names: bool = False,
        vehicle_id: Optional[str] = None,
        collected_materials: list | None = None,
    ) -> Path:
        from parse.fx_strip import strip_cockpit_model, strip_glb
        from parse.gltf_conv import export_model_to_gltf
        from parse.loadout_filter import hide_nodes_glb, mirror_nodes_glb
        from parse.mat_rename import rename_glb_materials
        from parse.scene_organize import organize_glb
        from parse.stray_strip import strip_stray_glb

        base_ref = ref
        is_cockpit = ref.name.lower().endswith(("_cockpit", "_cockpit_dynmodel"))

        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        mdl = self._open_model_with_textures(
            ref, status, lod, out_dir, textures=textures, strip_fx=strip_fx, derive_mode="gltf"
        )
        all_materials = list(getattr(mdl, "_all_materials", None) or self._collect_all_materials(mdl))
        if collected_materials is not None:
            collected_materials.extend(all_materials)
        if is_cockpit and strip_fx:
            _run_step("cockpit FX/damage stripping", lambda: strip_cockpit_model(mdl, status), status)

        anim_prepared = self._prepare_animations(ref, status) if animations else None
        anim_bones = anim_prepared[2] if anim_prepared is not None else set()

        status(f"Writing GLTF/GLB to {out_dir} ...")
        glb_file = export_model_to_gltf(mdl, out_dir, export_textures=textures, animated_bones=anim_bones)

        if strip_fx:
            _run_step("effect stripping", lambda: strip_glb(glb_file, status), status)

        _run_step("stray-mesh stripping", lambda: strip_stray_glb(glb_file, status), status)

        if hide_nodes:
            _run_step("loadout filter", lambda: hide_nodes_glb(glb_file, hide_nodes, status), status)

        if mirror_nodes:
            _run_step("pod mirroring", lambda: mirror_nodes_glb(glb_file, mirror_nodes, status), status)

        if animations:
            _run_step(
                "animations",
                lambda: self._add_animations(ref, Path(glb_file), status, prepared=anim_prepared),
                status,
            )

        if self._pack_batch is None:
            AssetCacher.clearCache(DDSx)

        weapon_model_stems: dict[str, str] = {}
        weapon_materials: list = []
        if mounts:
            _run_step(
                "weapon models",
                lambda: self.attach_mounts(
                    Path(glb_file),
                    mounts,
                    out_dir,
                    status,
                    textures=textures,
                    weapon_model_stems=weapon_model_stems,
                    weapon_materials=weapon_materials,
                ),
                status,
            )

        if prune_unused and textures:
            _run_step(
                "texture cleanup",
                lambda: self._prune_unused_textures(glb_file, out_dir, status, all_materials + weapon_materials),
                status,
            )

        _run_step("material renaming", lambda: rename_glb_materials(glb_file, status), status)

        if internals:
            _run_step(
                "internal modules",
                lambda: self.attach_internals_glb(
                    Path(glb_file), base_ref, out_dir, status, hide_dm=hide_dm, separate=separate_internals
                ),
                status,
            )

        resolved_vid = vehicle_id or (self.vehicle_blk.stem.lower() if getattr(self, "vehicle_blk", None) else base_ref.name.lower())
        if localize_names:
            from parse.localize_names import build_export_context_map, localize_glb_export

            _ctx = build_export_context_map(
                vehicle_ref_name=base_ref.name,
                vehicle_name=vehicle_name,
                mounts=mounts,
                weapon_model_stems=weapon_model_stems,
                names_map=getattr(self, "names_map", None),
            )
            _run_step(
                "name localization",
                lambda: localize_glb_export(
                    Path(glb_file),
                    out_dir,
                    names_map=getattr(self, "names_map", None),
                    context_map=_ctx,
                    vehicle_id=resolved_vid,
                    vehicle_name=vehicle_name or "",
                    say=status,
                ),
                status,
            )
        elif textures and organize:
            from parse.localize_names import embed_glb_skin_metadata

            _run_step(
                "skin metadata",
                lambda: embed_glb_skin_metadata(
                    Path(glb_file),
                    vehicle_id=resolved_vid,
                    vehicle_name=vehicle_name or "",
                    localized=False,
                ),
                status,
            )

        if organize:
            _run_step(
                "GLB grouping",
                lambda: organize_glb(
                    Path(glb_file),
                    vehicle_name=vehicle_name or base_ref.name,
                    vehicle_type=vehicle_type,
                    grp_hint=base_ref.grp,
                    say=status,
                ),
                status,
            )

        if hq_cockpit and not is_cockpit:
            self._export_hq_cockpit_companion(
                "glb",
                base_ref,
                out_dir,
                status,
                textures=textures,
                lod=lod,
                animations=animations,
                strip_fx=strip_fx,
                hide_nodes=hide_nodes,
                mirror_nodes=mirror_nodes,
                prune_unused=prune_unused,
                vehicle_name=vehicle_name,
                vehicle_type=vehicle_type,
                organize=organize,
                localize_names=localize_names,
                vehicle_id=resolved_vid,
            )

        return glb_file
