"""UserSkin template generation and per-export camo/custom-skin context managers."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from pathlib import Path
import shutil
import tempfile

from parse.material import DDSx, _loadDdsArray
from util.assetcacher import AssetCacher

from wtx.asset_index import AssetRef, Status, _clean_tex_name


import re

_SKIN_MISC_RE = re.compile(
    r"(?:^|_)(?:interior|inside|cockpit|glass|headlight|reflective|aso|pilot|seat|"
    r"panel|hud|mfd|gauge\w*|console|optic\w*|mirror|net|lattice|mesh\d*|details)(?:_|$)",
    re.I,
)

_SKIN_TANK_RE = re.compile(
    r"(?:^|_)(?:fuel_tank|drop_tank|ptb\w*|\d+gal|\d+l_drop|fastpack|cft)(?:_|$)",
    re.I,
)

_SKIN_POD_RE = re.compile(
    r"(?:^|_)(?:pod|lantirn|sniper|litening|atflir|targeting|an_?aaq\d*|an_?alq\d*|"
    r"ecm|asw_?\d*\w*|lau_?131\w*|ub_?\d+\w*|b_?8m\w*|b_?13l\w*|gunpod\w*)(?:_|$)",
    re.I,
)

_SKIN_PYLON_RE = re.compile(
    r"(?:^|_)(?:pylon\d*|lau_?\d*\w*|apu_?\d*\w*|aku_?\d*\w*|bdz\w*|mbd\w*|"
    r"ter\d*[a-z]?|mer|bru_?\d+\w*|adu_?\d+\w*|adapter|launcher|rack|rail)(?:_|$)",
    re.I,
)

SKIN_GROUP_ORDER: tuple[str, ...] = (
    "VEHICLE",
    "INTERIOR & MISC",
    "PYLONS",
    "PODS",
    "TANKS",
    "ARMAMENT",
)


def _classify_skin_group(base_low: str, is_weapon: bool) -> str:
    """Assign a skin texture stem to VEHICLE, INTERIOR & MISC, PYLONS, PODS, TANKS, or ARMAMENT."""
    if re.search(r"(?:^|_)pylon\d*(?:_|$)", base_low):
        return "PYLONS"
    if _SKIN_TANK_RE.search(base_low):
        return "TANKS"
    if _SKIN_POD_RE.search(base_low):
        return "PODS"
    if _SKIN_PYLON_RE.search(base_low):
        return "PYLONS"
    if is_weapon:
        return "ARMAMENT"
    if _SKIN_MISC_RE.search(base_low):
        return "INTERIOR & MISC"
    return "VEHICLE"


def _node_to_skin_bases(mdl) -> dict[str, set[str]]:
    """Fast LOD0 header mapping `{node_name_lower: {skin_base_id_lower}}` (zero vertex decoding)."""
    from wtx.skin_blk import skin_textures

    out: dict[str, set[str]] = {}
    lods = getattr(mdl, "_DynModel__lods", None)
    skin_nodes = getattr(mdl, "_DynModel__skinNodes", None)
    node_names = getattr(mdl, "_DynModel__nodeNames", None)
    mats = getattr(mdl, "materials", None) or ()
    if not (lods and skin_nodes and node_names and mats):
        return out
    lod0 = lods[0]
    for rg, sm in zip(getattr(lod0, "rigids", ()) or (), getattr(lod0, "shaderMesh", ()) or ()):
        idx = getattr(rg, "nodeId", -1)
        if not (0 <= idx < len(skin_nodes)):
            continue
        nid = skin_nodes[idx]
        if not (0 <= nid < len(node_names)):
            continue
        nm = str(node_names[nid]).lower()
        for el in getattr(sm, "elems", ()) or ():
            mid = getattr(el, "mat", -1)
            if 0 <= mid < len(mats):
                for tex in skin_textures(mats[mid].getTextureSlots()):
                    b, _ = _split_skin_tex(tex)
                    out.setdefault(nm, set()).add(b.lower())
    return out


@dataclass
class SkinTextureItem:
    """One paired (_c / _n) texture entry presented in the UserSkin template picker."""

    group: str            # "VEHICLE" | "INTERIOR & MISC" | "PYLONS" | "PODS" | "TANKS" | "ARMAMENT"
    base_id: str          # internal game base stem (e.g. "su_rvv_md", "mig_35")
    display_name: str     # localized base name when localize_names=True, else base_id
    tex_c: str | None = None
    tex_n: str | None = None
    out_c: str | None = None
    out_n: str | None = None
    linked_pylons: tuple[str, ...] = ()  # lower-case base_ids of pylons carrying this armament/pod/tank


def _split_skin_tex(tex: str) -> tuple[str, str]:
    low = tex.lower()
    if low.endswith("_c"):
        return tex[:-2], "c"
    if low.endswith("_n"):
        return tex[:-2], "n"
    return tex, ""


def _pick_best_normal(tex_c: str, n_list: list[str], mat=None) -> str | None:
    """Pick the best _n texture for a given _c texture: exact `<base>_n` first, then `mat.normal`, then `n_list[0]`."""
    if not n_list:
        return None
    base, _ = _split_skin_tex(tex_c)
    exact_low = (base + "_n").lower()
    for n in n_list:
        if n.lower() == exact_low:
            return n
    if mat is not None:
        raw_norm = getattr(mat, "normal", None)
        if raw_norm:
            rn = str(raw_norm).split("*")[0]
            if rn.lower().endswith(".dds"):
                rn = rn[:-4]
            rn_low = rn.lower()
            for n in n_list:
                if n.lower() == rn_low:
                    return n
    return n_list[0]


class SkinExportMixin:
    """Custom skin template export (.tga + .blk + UV guides + detail layers) and camo/skin contexts."""

    @staticmethod
    def _dds_to_tga(dds: Path, dst: Path, tmp: Path, rgb=None, clear_alpha: bool = False) -> None:
        """Convert a .dds to an uncompressed 32-bit .tga (War Thunder UserSkins format)."""
        import numpy as np
        from PIL import Image

        arr = _loadDdsArray(str(dds), str(tmp))
        if arr is None:
            raise RuntimeError(f"could not decode {Path(dds).name}")
        arr = np.array(arr, dtype=np.uint8)
        if rgb is not None and rgb.shape[:2] == arr.shape[:2]:
            arr[..., :3] = rgb
        if clear_alpha:
            arr[..., 3] = 0
        Image.fromarray(np.ascontiguousarray(arr), "RGBA").save(str(dst), format="TGA")

    def _skin_details(
        self,
        mat,
        tex: str,
        skin_dir: Path,
        work: Path,
        out_name: str | None = None,
        normal_name: str | None = None,
    ) -> int:
        """Write detail layers (panel lines, rivets) for one texture into <skin_dir>/Details."""
        from wtx import skin_details as sd

        low = tex.lower()
        if not low.endswith(("_n", "_c")):
            return 0
        dst_stem = out_name or tex

        def load(name):
            dds = work / "textures" / f"{name}.dds"
            if not dds.exists():
                mat.exportTexture(name, str(work), True)
            return _loadDdsArray(str(dds), str(work)) if dds.exists() else None

        out_dir = Path(skin_dir) / sd.DETAILS_DIR
        if low.endswith("_n"):
            arr = load(tex)
            return sd.write_normal_details(out_dir, dst_stem, arr) if arr is not None else 0

        rgb = load(tex)
        if rgb is None:
            return 0
        n_name = normal_name
        if not n_name:
            from wtx.skin_blk import skin_textures

            slots_n = [t for t in skin_textures(mat.getTextureSlots()) if t.lower().endswith("_n")]
            raw_norm = getattr(mat, "normal", None)
            if raw_norm:
                rn = str(raw_norm).split("*")[0]
                rn = rn[:-4] if rn.lower().endswith(".dds") else rn
                if rn and rn.lower() not in {t.lower() for t in slots_n}:
                    slots_n.append(rn)
            n_name = _pick_best_normal(tex, slots_n, mat)
        normal_arr = load(n_name) if n_name else None
        return sd.write_colour_details(out_dir, dst_stem, rgb, normal_arr)

    def _collect_skin_jobs(self, ref: AssetRef, weapon_levels, status: Status) -> tuple[list[tuple[AssetRef, str, bool]], dict[str, str]]:
        """Collect `(asset_ref, label, is_weapon)` jobs plus `{model_name_lower: weapon_blk_stem}` aliases."""
        jobs: list[tuple[AssetRef, str, bool]] = [(ref, ref.name, False)]
        seen: set[str] = set()
        weapon_model_stems: dict[str, str] = {}
        for lv in weapon_levels or ():
            key = "|".join((lv.stem, *lv.hints)).lower()
            if key in seen:
                continue
            seen.add(key)
            found = self.find_weapon_models(lv.stem, list(lv.hints))
            if found:
                jobs.append((found[0], found[0].name, True))
                if getattr(lv, "stem", ""):
                    weapon_model_stems.setdefault(found[0].name.lower(), lv.stem)
                    for h in getattr(lv, "hints", ()) or ():
                        weapon_model_stems.setdefault(str(h).lower(), lv.stem)
            else:
                status(f"  [skin] no 3D model found for weapon '{lv.stem}' - its textures are not included")
        return jobs, weapon_model_stems

    def _build_skin_loc_mapper(self, ref: AssetRef, vehicle_name: str, weapon_model_stems: dict[str, str]):
        from parse.localize_names import _StemMapper, build_export_context_map

        ctx = build_export_context_map(
            vehicle_ref_name=ref.name,
            vehicle_name=vehicle_name,
            weapon_model_stems=weapon_model_stems,
            names_map=getattr(self, "names_map", None),
        )
        return _StemMapper(getattr(self, "names_map", None) or {}, ctx)

    def list_skin_template_textures(
        self,
        ref: AssetRef,
        status: Status,
        weapon_levels=(),
        lod: int = 0,
        vehicle_name: str = "",
        localize_names: bool = False,
        preset_links=(),
    ) -> list[SkinTextureItem]:
        """Fast material-header-only scan returning paired (_c/_n) textures for the UserSkin picker popup.

        `preset_links`: optional sequence of `(show_nodes, mount_level_chains)` collected from the
        vehicle's loadout presets so each armament/pod/tank records its carrying pylon texture(s).
        """
        from wtx.skin_blk import SKIN_EXT, skin_textures

        with self._vehicle_camo(status, fixed_skin=False):
            jobs, weapon_model_stems = self._collect_skin_jobs(ref, weapon_levels, status)
            loc_mapper = self._build_skin_loc_mapper(ref, vehicle_name, weapon_model_stems) if localize_names else None

            items_by_base: dict[str, SkinTextureItem] = {}
            order: list[str] = []
            done_refs: set[tuple[str, str]] = set()
            ref_to_bases: dict[str, set[str]] = {}
            node_to_bases: dict[str, set[str]] = {}

            for model_ref, label, is_weapon in jobs:
                if (model_ref.grp, model_ref.name) in done_refs:
                    continue
                done_refs.add((model_ref.grp, model_ref.name))
                try:
                    mdl = self._open_model(model_ref, status, lod, geometry=False)
                    all_mats = self._collect_all_materials(mdl)
                except Exception as e:  # noqa: BLE001
                    status(f"  [skin] ! could not inspect {label}: {type(e).__name__}: {e}")
                    continue

                if not is_weapon:
                    node_to_bases = _node_to_skin_bases(mdl)

                model_bases: set[str] = set()
                # Track _n textures paired with a _c texture on the same material, plus orphan _n textures
                orphan_n_candidates: list[tuple[str, str, bool]] = []
                for mat in all_mats:
                    slots = skin_textures(mat.getTextureSlots())
                    c_list = [t for t in slots if t.lower().endswith("_c")]
                    n_list = [t for t in slots if t.lower().endswith("_n")]

                    if c_list:
                        assigned_n_lows: set[str] = set()
                        for tex_c in c_list:
                            base, _ = _split_skin_tex(tex_c)
                            key = base.lower()
                            model_bases.add(key)
                            item = items_by_base.get(key)
                            if item is None:
                                grp = _classify_skin_group(key, is_weapon)
                                disp = loc_mapper.map_base(base) if loc_mapper is not None else base
                                item = SkinTextureItem(group=grp, base_id=base, display_name=disp)
                                items_by_base[key] = item
                                order.append(key)
                            if item.tex_c is None:
                                item.tex_c = tex_c
                                item.out_c = (
                                    Path(loc_mapper.map_filename(f"{tex_c}{SKIN_EXT}")[0]).stem
                                    if loc_mapper is not None
                                    else tex_c
                                )
                            # Prefer exact <base>_n match over mismatched n_list[0]; keep shared _n fallback
                            best_n = _pick_best_normal(tex_c, n_list, mat)
                            if best_n:
                                exact_n = (base + "_n").lower()
                                is_exact = best_n.lower() == exact_n
                                cur_is_exact = item.tex_n is not None and item.tex_n.lower() == exact_n
                                if item.tex_n is None or (is_exact and not cur_is_exact):
                                    item.tex_n = best_n
                                    item.out_n = (
                                        Path(loc_mapper.map_filename(f"{best_n}{SKIN_EXT}")[0]).stem
                                        if loc_mapper is not None
                                        else best_n
                                    )
                                assigned_n_lows.add(best_n.lower())
                        for tex_n in n_list:
                            if tex_n.lower() not in assigned_n_lows:
                                orphan_n_candidates.append((tex_n, model_ref.name.lower(), is_weapon))
                    else:
                        for tex_n in n_list:
                            orphan_n_candidates.append((tex_n, model_ref.name.lower(), is_weapon))

                # Also attach any same-base _n discovered on another material, and emit true orphan _n-only rows
                paired_n_lows = {it.tex_n.lower() for it in items_by_base.values() if it.tex_n}
                for tex_n, _mname, is_w in orphan_n_candidates:
                    base, _ = _split_skin_tex(tex_n)
                    key = base.lower()
                    if key in items_by_base:
                        item = items_by_base[key]
                        exact_n = (item.base_id + "_n").lower()
                        if item.tex_n is None or (tex_n.lower() == exact_n and item.tex_n.lower() != exact_n):
                            item.tex_n = tex_n
                            item.out_n = (
                                Path(loc_mapper.map_filename(f"{tex_n}{SKIN_EXT}")[0]).stem
                                if loc_mapper is not None
                                else tex_n
                            )
                            paired_n_lows.add(tex_n.lower())
                        continue
                    if tex_n.lower() in paired_n_lows:
                        continue
                    model_bases.add(key)
                    grp = _classify_skin_group(key, is_w)
                    disp = loc_mapper.map_base(base) if loc_mapper is not None else base
                    out_n = (
                        Path(loc_mapper.map_filename(f"{tex_n}{SKIN_EXT}")[0]).stem
                        if loc_mapper is not None
                        else tex_n
                    )
                    items_by_base[key] = SkinTextureItem(
                        group=grp, base_id=base, display_name=disp, tex_n=tex_n, out_n=out_n
                    )
                    order.append(key)
                    paired_n_lows.add(tex_n.lower())
                ref_to_bases[model_ref.name.lower()] = model_bases

            # Second pass: drop any earlier _n-only orphan row if a later model paired that exact _n with a _c row
            paired_with_c_n = {it.tex_n.lower() for it in items_by_base.values() if it.tex_c and it.tex_n}
            order = [
                k for k in order
                if not (
                    items_by_base[k].tex_c is None
                    and items_by_base[k].tex_n is not None
                    and items_by_base[k].tex_n.lower() in paired_with_c_n
                )
            ]
            items_by_base = {k: items_by_base[k] for k in order}

            # Build weapon/pod/tank -> carrying PYLONS dependency graph from loadout presets
            if preset_links:
                # Map weapon level key -> resolved model bases (fast lookup using already-resolved jobs)
                lv_to_bases: dict[str, set[str]] = {}
                for lv in weapon_levels or ():
                    lk = "|".join((lv.stem, *lv.hints)).lower()
                    if lk in lv_to_bases:
                        continue
                    found = self.find_weapon_models(lv.stem, list(lv.hints))
                    if found:
                        lv_to_bases[lk] = set(ref_to_bases.get(found[0].name.lower(), ()))

                pylon_bases = {k for k, it in items_by_base.items() if it.group == "PYLONS"}
                links_acc: dict[str, set[str]] = {}

                for show_nodes, chains in preset_links:
                    baked_pylons: set[str] = set()
                    for sn in show_nodes or ():
                        for b in node_to_bases.get(str(sn).lower(), ()):
                            if b in pylon_bases:
                                baked_pylons.add(b)

                    # Also associate baked-in PODS/TANKS shown by this preset with its baked-in pylons
                    if baked_pylons:
                        for sn in show_nodes or ():
                            for b in node_to_bases.get(str(sn).lower(), ()):
                                it = items_by_base.get(b)
                                if it is not None and it.group in ("PODS", "TANKS"):
                                    links_acc.setdefault(b, set()).update(baked_pylons)

                    # For every mounted chain [parent_pylon, ..., leaf_weapon], link parent pylons + baked pylons
                    for chain in chains or ():
                        chain_pylons = set(baked_pylons)
                        for lv in chain:
                            lk = "|".join((lv.stem, *lv.hints)).lower()
                            bases = lv_to_bases.get(lk, set())
                            if not bases:
                                continue
                            # First collect any PYLONS textures from this level for deeper children
                            here_pylons = bases & pylon_bases
                            for b in bases:
                                it = items_by_base.get(b)
                                if it is not None and it.group in ("ARMAMENT", "PODS", "TANKS", "PYLONS") and chain_pylons:
                                    links_acc.setdefault(b, set()).update(chain_pylons - {b})
                            chain_pylons |= here_pylons

                for b, pl_set in links_acc.items():
                    if b in items_by_base and pl_set:
                        items_by_base[b].linked_pylons = tuple(sorted(pl_set))

            items = [items_by_base[k] for k in order]
            # Safety: if every main-vehicle texture matched a misc keyword, keep them under VEHICLE
            if items and not any(it.group == "VEHICLE" for it in items):
                for it in items:
                    if it.group == "INTERIOR & MISC":
                        it.group = "VEHICLE"
            grp_rank = {g: i for i, g in enumerate(SKIN_GROUP_ORDER)}
            items.sort(key=lambda it: grp_rank.get(it.group, len(SKIN_GROUP_ORDER)))
            return items

    def export_skin_template(
        self,
        ref: AssetRef,
        skin_dir: Path,
        vehicle_id: str,
        status: Status,
        weapon_levels=(),
        lod: int = 0,
        vehicle_name: str = "",
        localize_names: bool = False,
        selected_textures: set[str] | None = None,
        include_uv_guides: bool = True,
        include_details: bool = True,
    ) -> tuple[Path, int]:
        """Generate a UserSkin template folder (.tga textures, .blk, UV guides, detail layers)."""
        with self._vehicle_camo(status, fixed_skin=False):
            return self._export_skin_template_impl(
                ref,
                skin_dir,
                vehicle_id,
                status,
                weapon_levels=weapon_levels,
                lod=lod,
                vehicle_name=vehicle_name,
                localize_names=localize_names,
                selected_textures=selected_textures,
                include_uv_guides=include_uv_guides,
                include_details=include_details,
            )

    def _export_skin_template_impl(
        self,
        ref: AssetRef,
        skin_dir: Path,
        vehicle_id: str,
        status: Status,
        weapon_levels=(),
        lod: int = 0,
        vehicle_name: str = "",
        localize_names: bool = False,
        selected_textures: set[str] | None = None,
        include_uv_guides: bool = True,
        include_details: bool = True,
    ) -> tuple[Path, int]:
        from parse.material import NET_CLASS_KEY, alphaTestCutoff, bakeCamoPairs, getCamoPair
        from wtx import skin_details, uv_guide
        from wtx.skin_blk import SKIN_EXT, skin_textures, write_blk
        from wtx.skin_docs import instructions_text

        skin_dir = Path(skin_dir)
        skin_dir.mkdir(parents=True, exist_ok=True)

        selected_low = {s.lower() for s in selected_textures} if selected_textures is not None else None
        jobs, weapon_model_stems = self._collect_skin_jobs(ref, weapon_levels, status)
        loc_mapper = self._build_skin_loc_mapper(ref, vehicle_name, weapon_model_stems) if localize_names else None

        to_names: dict[str, str] = {}

        def _out_stem(tex_name: str) -> str:
            if loc_mapper is None:
                return tex_name
            if tex_name not in to_names:
                mapped, _, _ = loc_mapper.map_filename(f"{tex_name}{SKIN_EXT}")
                to_names[tex_name] = Path(mapped).stem
            return to_names[tex_name]

        names: list[str] = []
        done_refs = set()
        details_written = 0
        _det = Path(skin_dir) / skin_details.DETAILS_DIR
        if include_details and _det.is_dir():
            for _old in _det.iterdir():
                if _old.is_file():
                    try:
                        _old.unlink()
                    except OSError:
                        pass

        work = Path(tempfile.mkdtemp(prefix="wt_skin_"))
        try:
            for model_ref, label, _is_weapon in jobs:
                if (model_ref.grp, model_ref.name) in done_refs:
                    continue
                done_refs.add((model_ref.grp, model_ref.name))
                try:
                    mdl = self._open_model(model_ref, status, lod, geometry=False)
                    all_mats = self._collect_all_materials(mdl)
                except Exception as e:  # noqa: BLE001
                    status(f"  [skin] ! could not read {label}: {type(e).__name__}: {e}")
                    continue

                wanted_here = []
                camo_of: dict[str, str] = {}
                best_normal_of: dict[str, str] = {}
                all_n_by_base: dict[str, str] = {}
                for mat in all_mats:
                    try:
                        diffuse, camo = getCamoPair(mat)
                    except Exception:  # noqa: BLE001
                        diffuse, camo = None, None
                    if diffuse and camo:
                        camo_of.setdefault(diffuse, camo)
                    slots = skin_textures(mat.getTextureSlots())
                    c_list = [t for t in slots if t.lower().endswith("_c")]
                    n_list = [t for t in slots if t.lower().endswith("_n")]
                    for tn in n_list:
                        nb, _ = _split_skin_tex(tn)
                        all_n_by_base.setdefault(nb.lower(), tn)
                    for tc in c_list:
                        cand_n = _pick_best_normal(tc, n_list, mat)
                        if cand_n:
                            tc_low = tc.lower()
                            tb, _ = _split_skin_tex(tc)
                            exact_n = (tb + "_n").lower()
                            cur_n = best_normal_of.get(tc_low)
                            if cur_n is None or (cand_n.lower() == exact_n and cur_n.lower() != exact_n):
                                best_normal_of[tc_low] = cand_n
                    for tex in slots:
                        if selected_low is not None and tex.lower() not in selected_low:
                            continue
                        if tex not in names:
                            names.append(tex)
                            wanted_here.append((mat, tex))

                for _m, tex in wanted_here:
                    if tex.lower().endswith("_c"):
                        tb, _ = _split_skin_tex(tex)
                        exact_n = all_n_by_base.get(tb.lower())
                        if exact_n:
                            best_normal_of[tex.lower()] = exact_n

                if not wanted_here:
                    continue

                try:
                    self._load_texture_packs(all_mats, status)
                except Exception as e:  # noqa: BLE001
                    status(f"  [skin] ! could not load texture packs for {label}: {type(e).__name__}: {e}")
                    continue

                for mat, tex in wanted_here:
                    out_tex = _out_stem(tex)
                    target = skin_dir / f"{out_tex}{SKIN_EXT}"
                    if target.exists():
                        status(f"    kept your existing {target.name}")
                        continue
                    mat.exportTexture(tex, str(work), True)
                    got = work / "textures" / f"{tex}.dds"
                    if not got.exists():
                        continue
                    baked_rgb = None
                    camo = camo_of.get(tex)
                    if camo:
                        try:
                            mat.exportTexture(camo, str(work), True)
                            baked = f"{tex}__{camo}"
                            bakeCamoPairs(str(work / "textures"), {baked: (tex, camo)}, outExt=".png", outDir=str(work / "textures"))
                            baked_p = work / "textures" / f"{baked}.png"
                            if baked_p.exists():
                                from parse.dds_io import readRgbaImage
                                arr = readRgbaImage(str(baked_p))
                            else:
                                arr = _loadDdsArray(str(work / "textures" / f"{baked}.dds"), str(work))
                            if arr is not None:
                                baked_rgb = arr[..., :3]
                                status(f"    {tex}: camo '{camo}' baked in")
                        except Exception as e:  # noqa: BLE001
                            status(f"  [skin] ! camo bake failed for {tex}: {type(e).__name__}: {e}")
                    try:
                        cls = str(getattr(mat, "cls", "") or "").lower()
                        clear_alpha = (
                            (baked_rgb is not None)
                            and (alphaTestCutoff(mat) is None)
                            and ("alpha_blend" not in cls)
                            and (NET_CLASS_KEY not in cls)
                        )
                        self._dds_to_tga(got, target, work, baked_rgb, clear_alpha=clear_alpha)
                    except Exception as e:  # noqa: BLE001
                        status(f"  [skin] ! could not write {target.name}: {type(e).__name__}: {e}")

                if include_details:
                    for mat, tex in wanted_here:
                        try:
                            details_written += self._skin_details(
                                mat,
                                tex,
                                skin_dir,
                                work,
                                out_name=_out_stem(tex),
                                normal_name=best_normal_of.get(tex.lower()),
                            )
                        except Exception as e:  # noqa: BLE001
                            status(f"  [skin] ! details for {tex} failed: {type(e).__name__}: {e}")

                if include_uv_guides and any(not tex.lower().endswith("_n") for _m, tex in wanted_here):
                    tris_by_tex = {}
                    try:
                        geo = mdl.getModel(lod if lod < mdl.lodCount else 0)
                        tris_by_tex = uv_guide.collect(
                            geo, getattr(geo, "materials", None) or all_mats, lambda m: skin_textures(m.getTextureSlots())
                        )
                        geo = None
                    except Exception as e:  # noqa: BLE001
                        geo = None
                        status(f"  [skin] ! no UV guides for {label}: {type(e).__name__}: {e}")

                    for _mat, tex in wanted_here:
                        out_tex = _out_stem(tex)
                        tris = None if tex.lower().endswith("_n") else tris_by_tex.get(tex)
                        if tris:
                            size = uv_guide.texture_size(work / "textures" / f"{tex}.dds")
                            if size is None:
                                try:
                                    from PIL import Image as _PILImage

                                    with _PILImage.open(skin_dir / f"{out_tex}{SKIN_EXT}") as _im:
                                        size = _im.size
                                except Exception:  # noqa: BLE001
                                    size = None
                            try:
                                uv_guide.draw_guide(
                                    tris,
                                    size,
                                    skin_dir / uv_guide.GUIDE_DIR / f"{out_tex}_uv.png",
                                    on_skip=lambda n, t=out_tex: status(
                                        f"    {t}: left out {n} island(s) lying on top of other islands"
                                    ),
                                )
                            except Exception as e:  # noqa: BLE001
                                status(f"  [skin] ! UV guide for {tex} failed: {type(e).__name__}: {e}")
                    tris_by_tex = None
                AssetCacher.clearCache(DDSx)
        finally:
            shutil.rmtree(work, ignore_errors=True)

        present = [n for n in names if (skin_dir / f"{_out_stem(n)}{SKIN_EXT}").exists()]
        for n in names:
            if n not in present:
                status(f"  [skin] ! {n} was not found in the game files - left out of the .blk")
        if details_written:
            status(
                f"  Details: {details_written} file(s) in {skin_details.DETAILS_DIR}/ "
                "(panel lines and rivets to paste over your skin)"
            )
        blk, fresh = write_blk(skin_dir, vehicle_id, present, to_names=to_names if localize_names else None)
        if not fresh:
            status(f"  [skin] {vehicle_id}.blk already exists and was kept; the new one is {blk.name}")
        shown = vehicle_name or vehicle_id
        (skin_dir / "INSTRUCTIONS.txt").write_text(instructions_text(shown, vehicle_id, SKIN_EXT), encoding="utf-8")
        return blk, len(present)

    @contextlib.contextmanager
    def _vehicle_camo(self, status: Status, fixed_skin: bool = True):
        """Apply the selected vehicle BLK's default_skin texture swaps & net nodes for one export."""
        from parse import material as _material
        from wtx.vehicle_camo import camouflage_net_nodes, default_camo_swaps, default_fixed_skin_swaps

        _material.DIAG_LINES.clear()
        _material.clearCamoBakeState()
        diag = _material.DIAG_LINES
        _material.setNetNodes(camouflage_net_nodes(self.vehicle_blk))
        swaps = default_camo_swaps(self.vehicle_blk)
        if swaps:
            store = getattr(self, "store", None)
            has_tex_index = True
            if store is not None and hasattr(store, "counts"):
                try:
                    from wtx.asset_index import MODEL_CLASS_IDS

                    has_tex_index = store.counts(MODEL_CLASS_IDS)[2] > 0
                except Exception:
                    has_tex_index = True
            if store is not None and has_tex_index:
                existing = store.existing_textures(_clean_tex_name(v) for v in swaps.values())
                if existing is not None:
                    swaps = {k: v for k, v in swaps.items() if _clean_tex_name(v) in existing}
        _material.setFixedSkinOverlays(default_fixed_skin_swaps(self.vehicle_blk) if fixed_skin else {})
        if swaps:
            _material.setVehicleTexSwaps(swaps)
        else:
            _material.clearVehicleTexSwaps()
        try:
            yield
        finally:
            _material.setNetNodes(set())
            _material.setFixedSkinOverlays({})
            _material.clearCamoBakeState()
            if swaps:
                _material.clearVehicleTexSwaps()
            if diag:
                for _ln in diag:
                    status(_ln)
                diag.clear()

    @contextlib.contextmanager
    def _skin_textures(self, skin_dir, textures: bool, status: Status, gltf: bool = False, vehicle_id: str | None = None):
        """Apply a custom skin folder's texture overrides for one export."""
        if not skin_dir or not textures:
            yield
            return
        from parse import material as _material
        from wtx.skin_blk import read_skin_folder_report

        vid = vehicle_id or (Path(self.vehicle_blk).stem if getattr(self, "vehicle_blk", None) else None)
        skin, skin_notes = read_skin_folder_report(Path(skin_dir), vehicle_id=vid)
        if not skin:
            status(f"[skin] no textures found in {skin_dir}")
            yield
            return
        for _n in skin_notes:
            status(f"[skin] {_n}")
        _material.setSkinOverrides(skin, gltf=gltf)
        try:
            yield
        finally:
            used = set(_material.SKIN_USED)
            _material.clearSkinOverrides()
            unused = sorted(k for k in skin if k not in used)
            if unused:
                status("[skin] not used by this model (not one of its textures): " + ", ".join(unused))
