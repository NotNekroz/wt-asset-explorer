"""UserSkin template generation and per-export camo/custom-skin context managers."""

from __future__ import annotations

import contextlib
from pathlib import Path
import shutil
import tempfile

from parse.material import DDSx, _loadDdsArray
from util.assetcacher import AssetCacher

from wtx.asset_index import AssetRef, Status, _clean_tex_name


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

    def _skin_details(self, mat, tex: str, skin_dir: Path, work: Path) -> int:
        """Write detail layers (panel lines, rivets) for one texture into <skin_dir>/Details."""
        from wtx import skin_details as sd

        low = tex.lower()
        if not low.endswith(("_n", "_c")):
            return 0

        def load(name):
            dds = work / "textures" / f"{name}.dds"
            if not dds.exists():
                mat.exportTexture(name, str(work), True)
            return _loadDdsArray(str(dds), str(work)) if dds.exists() else None

        out_dir = Path(skin_dir) / sd.DETAILS_DIR
        if low.endswith("_n"):
            arr = load(tex)
            return sd.write_normal_details(out_dir, tex, arr) if arr is not None else 0

        rgb = load(tex)
        if rgb is None:
            return 0
        normal = getattr(mat, "normal", None)
        normal_arr = None
        if normal:
            n_name = str(normal).split("*")[0]
            n_name = n_name[:-4] if n_name.lower().endswith(".dds") else n_name
            normal_arr = load(n_name)
        return sd.write_colour_details(out_dir, tex, rgb, normal_arr)

    def export_skin_template(
        self,
        ref: AssetRef,
        skin_dir: Path,
        vehicle_id: str,
        status: Status,
        weapon_levels=(),
        lod: int = 0,
        vehicle_name: str = "",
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
    ) -> tuple[Path, int]:
        from parse.material import bakeCamoPairs, getCamoPair
        from wtx import skin_details, uv_guide
        from wtx.skin_blk import SKIN_EXT, skin_textures, write_blk
        from wtx.skin_docs import instructions_text

        skin_dir = Path(skin_dir)
        skin_dir.mkdir(parents=True, exist_ok=True)

        jobs = [(ref, ref.name)]
        seen = set()
        for lv in weapon_levels:
            key = "|".join((lv.stem, *lv.hints)).lower()
            if key in seen:
                continue
            seen.add(key)
            found = self.find_weapon_models(lv.stem, list(lv.hints))
            if found:
                jobs.append((found[0], found[0].name))
            else:
                status(f"  [skin] no 3D model found for weapon '{lv.stem}' - its textures are not included")

        names: list[str] = []
        done_refs = set()
        details_written = 0
        _det = Path(skin_dir) / skin_details.DETAILS_DIR
        if _det.is_dir():
            for _old in _det.iterdir():
                if _old.is_file():
                    try:
                        _old.unlink()
                    except OSError:
                        pass

        work = Path(tempfile.mkdtemp(prefix="wt_skin_"))
        try:
            for model_ref, label in jobs:
                if (model_ref.grp, model_ref.name) in done_refs:
                    continue
                done_refs.add((model_ref.grp, model_ref.name))
                try:
                    mdl = self._open_model(model_ref, status, lod, geometry=False)
                    all_mats = self._collect_all_materials(mdl)
                    self._load_texture_packs(all_mats, status)
                except Exception as e:  # noqa: BLE001
                    status(f"  [skin] ! could not read {label}: {type(e).__name__}: {e}")
                    continue

                wanted_here = []
                camo_of: dict[str, str] = {}
                for mat in all_mats:
                    try:
                        diffuse, camo = getCamoPair(mat)
                    except Exception:  # noqa: BLE001
                        diffuse, camo = None, None
                    if diffuse and camo:
                        camo_of.setdefault(diffuse, camo)
                    for tex in skin_textures(mat.getTextureSlots()):
                        if tex not in names:
                            names.append(tex)
                            wanted_here.append((mat, tex))

                for mat, tex in wanted_here:
                    target = skin_dir / f"{tex}{SKIN_EXT}"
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
                        self._dds_to_tga(got, target, work, baked_rgb, clear_alpha=bool(camo))
                    except Exception as e:  # noqa: BLE001
                        status(f"  [skin] ! could not write {target.name}: {type(e).__name__}: {e}")

                for mat, tex in wanted_here:
                    try:
                        details_written += self._skin_details(mat, tex, skin_dir, work)
                    except Exception as e:  # noqa: BLE001
                        status(f"  [skin] ! details for {tex} failed: {type(e).__name__}: {e}")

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
                    tris = None if tex.lower().endswith("_n") else tris_by_tex.get(tex)
                    if tris:
                        size = uv_guide.texture_size(work / "textures" / f"{tex}.dds")
                        if size is None:
                            try:
                                from PIL import Image as _PILImage

                                with _PILImage.open(skin_dir / f"{tex}{SKIN_EXT}") as _im:
                                    size = _im.size
                            except Exception:  # noqa: BLE001
                                size = None
                        try:
                            uv_guide.draw_guide(
                                tris,
                                size,
                                skin_dir / uv_guide.GUIDE_DIR / f"{tex}_uv.png",
                                on_skip=lambda n, t=tex: status(
                                    f"    {t}: left out {n} island(s) lying on top of other islands"
                                ),
                            )
                        except Exception as e:  # noqa: BLE001
                            status(f"  [skin] ! UV guide for {tex} failed: {type(e).__name__}: {e}")
                tris_by_tex = None
                AssetCacher.clearCache(DDSx)
        finally:
            shutil.rmtree(work, ignore_errors=True)

        present = [n for n in names if (skin_dir / f"{n}{SKIN_EXT}").exists()]
        for n in names:
            if n not in present:
                status(f"  [skin] ! {n} was not found in the game files - left out of the .blk")
        if details_written:
            status(
                f"  Details: {details_written} file(s) in {skin_details.DETAILS_DIR}/ "
                "(panel lines and rivets to paste over your skin)"
            )
        blk, fresh = write_blk(skin_dir, vehicle_id, present)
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
        diag = _material.DIAG_LINES
        _material.setNetNodes(camouflage_net_nodes(self.vehicle_blk))
        swaps = default_camo_swaps(self.vehicle_blk)
        if swaps:
            existing = self.store.existing_textures(_clean_tex_name(v) for v in swaps.values())
            if existing:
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
            if swaps:
                _material.clearVehicleTexSwaps()
            if diag:
                for _ln in diag:
                    status(_ln)
                diag.clear()

    @contextlib.contextmanager
    def _skin_textures(self, skin_dir, textures: bool, status: Status, gltf: bool = False):
        """Apply a custom skin folder's texture overrides for one export."""
        if not skin_dir or not textures:
            yield
            return
        from parse import material as _material
        from wtx.skin_blk import read_skin_folder_report

        skin, skin_notes = read_skin_folder_report(Path(skin_dir))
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
