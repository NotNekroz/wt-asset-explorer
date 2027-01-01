"""Regression & contract tests for the modularized texture, glass, asset, and GUI layers."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "dae_core") not in sys.path:
    sys.path.insert(0, str(ROOT / "dae_core"))

from parse import dds_io, glass_look, material, tex_bake


class _FakeMat:
    def __init__(self, cls="dynamic_glass_chrome", slots=None, diff=(0, 0, 0, 1), params=None):
        self.cls = cls
        self._slots = list(slots or [None] * 11)
        self.diff = diff
        self._params = dict(params or {})
        self.diffuse = self._slots[0] if self._slots else None

    def getParams(self):
        return self._params

    def getTextureSlots(self):
        return list(self._slots)


class TestDdsAndColorMath(unittest.TestCase):
    def test_srgb_roundtrip_endpoints(self):
        arr = np.array([0, 128, 255], dtype=np.uint8)
        enc = dds_io.srgbEncodeU8(arr)
        self.assertEqual(int(enc[0]), 0)
        self.assertEqual(int(enc[2]), 255)
        self.assertGreater(int(enc[1]), 180)
        self.assertAlmostEqual(dds_io.srgbToLinear(0.0), 0.0, places=6)
        self.assertAlmostEqual(dds_io.srgbToLinear(1.0), 1.0, places=6)
        self.assertAlmostEqual(dds_io.srgbToLinear(0.5), 0.214041, places=4)

    def test_read_uncompressed_dds_rgba(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "test.dds"
            src = np.zeros((4, 6, 4), dtype=np.uint8)
            src[..., 0] = 12
            src[..., 1] = 34
            src[..., 2] = 56
            src[..., 3] = 78
            Image.fromarray(src, "RGBA").save(p, format="DDS")
            got = dds_io.readDdsRgba(str(p))
            self.assertIsNotNone(got)
            self.assertEqual(got.shape, (4, 6, 4))
            self.assertTrue(np.array_equal(got, src))


class TestGlassLook(unittest.TestCase):
    def test_textured_translucent_and_no_alpha(self):
        m_trans = _FakeMat("dynamic_pbr_glass", slots=["type_93_glass_c*"] + [None] * 10)
        gl = glass_look.computeGlassLook(m_trans, None)
        self.assertTrue(gl["textured"])
        self.assertEqual(gl["alpha_mode"], "BLEND")

        m_opaque = _FakeMat("dynamic_pbr_glass", slots=["flarakrad_glass_no_alpha_c*"] + [None] * 10)
        gl2 = glass_look.computeGlassLook(m_opaque, None)
        self.assertTrue(gl2["textured"])
        self.assertEqual(gl2["alpha_mode"], "OPAQUE")

    def test_textured_opaque_alpha_inspection(self):
        with tempfile.TemporaryDirectory() as tmp:
            arr = np.full((4, 4, 4), 255, dtype=np.uint8)
            Image.fromarray(arr, "RGBA").save(Path(tmp) / "opaque_glass_c.png")
            m = _FakeMat("dynamic_pbr_glass", slots=["opaque_glass_c*"] + [None] * 10)
            gl = glass_look.computeGlassLook(m, tmp)
            self.assertEqual(gl["alpha_mode"], "OPAQUE")

    def test_dynamic_opaque_glass(self):
        m = _FakeMat("dynamic_opaque_glass")
        gl = glass_look.computeGlassLook(m, None)
        self.assertFalse(gl["textured"])
        self.assertEqual(gl["alpha_mode"], "OPAQUE")
        self.assertEqual(gl["alpha"], 1.0)

    def test_coating_lut_gold_and_mirror(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Gold tinted canopy LUT (mid alpha ~0.24, edge alpha 1.0)
            gold = np.zeros((4, 64, 4), dtype=np.uint8)
            gold[..., 0] = 230
            gold[..., 1] = 175
            gold[..., 2] = 65
            gold[..., 3] = np.linspace(15, 255, 64, dtype=np.uint8)[None, :]
            Image.fromarray(gold, "RGBA").save(Path(tmp) / "golden_coating.png")

            m_gold = _FakeMat("dynamic_glass_chrome", slots=[None, None, None, "golden_coating*"] + [None] * 7, params={"opacity": "0.17"})
            gl = glass_look.computeGlassLook(m_gold, tmp)
            self.assertEqual(gl["alpha_mode"], "BLEND")
            self.assertTrue(gl["has_coating"])
            self.assertIsNotNone(gl["specular_linear"])
            self.assertGreater(gl["srgb"][0], gl["srgb"][2])
            self.assertGreater(gl["alpha"], 0.25)

            # Mirror coating LUT (high alpha everywhere)
            mirror = np.full((4, 32, 4), 240, dtype=np.uint8)
            Image.fromarray(mirror, "RGBA").save(Path(tmp) / "silver_mirror_coating.png")
            m_mir = _FakeMat("dynamic_glass_chrome", slots=[None, None, None, "silver_mirror_coating*"] + [None] * 7)
            glm = glass_look.computeGlassLook(m_mir, tmp)
            self.assertEqual(glm["alpha_mode"], "OPAQUE")
            self.assertGreaterEqual(glm["metallic"], 0.8)

    def test_plain_tinted_glass_preserves_diff(self):
        m = _FakeMat("dynamic_glass_chrome", diff=(0.15, 0.35, 0.85, 1.0), params={"opacity": "0.2"})
        gl = glass_look.computeGlassLook(m, None)
        self.assertEqual(gl["alpha_mode"], "BLEND")
        self.assertAlmostEqual(gl["srgb"][2], 0.85, places=3)
        self.assertGreaterEqual(gl["alpha"], 0.28)

    def test_make_opaque_diffuse_for_obj(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "headlight_glass_c.dds"
            arr = np.zeros((4, 4, 4), dtype=np.uint8)
            arr[..., :3] = 200
            arr[0, 0, 3] = 0
            arr[1:, :, 3] = 255
            Image.fromarray(arr, "RGBA").save(p, format="DDS")
            out_name = glass_look.makeOpaqueDiffuseForObj(str(p))
            self.assertEqual(out_name, "converted/headlight_glass_c_opaque.png")
            out_img = Image.open(Path(tmp) / out_name)
            self.assertEqual(out_img.mode, "RGB")
            out_img.close()


class TestTexBakeAndMaterialFacade(unittest.TestCase):
    def test_normal_rgb_reconstruction(self):
        # Neutral normal: alpha=128 (nx~0), green=128 (ny~0) -> (128, 128, 255)
        arr = np.zeros((2, 2, 4), dtype=np.uint8)
        arr[..., 1] = 128
        arr[..., 3] = 128
        rgb = tex_bake._normalRgbFromArr(arr, flip_g=False)
        self.assertEqual(rgb.shape, (2, 2, 3))
        self.assertAlmostEqual(int(rgb[0, 0, 0]), 128, delta=1)
        self.assertAlmostEqual(int(rgb[0, 0, 1]), 128, delta=1)
        self.assertEqual(int(rgb[0, 0, 2]), 255)

    def test_gloss_metal_scales(self):
        arr = np.zeros((2, 2, 4), dtype=np.uint8)
        arr[..., 0] = 200  # smoothness
        arr[..., 2] = 100  # metal
        r_std, m_std = tex_bake.glossMetalMaps(arr)
        r_glass, m_glass = tex_bake.glossMetalMaps(arr, smoothScale=1.0)
        self.assertGreater(int(r_std[0, 0]), int(r_glass[0, 0]))
        self.assertEqual(int(m_std[0, 0]), 100)
        self.assertEqual(int(m_glass[0, 0]), 100)

    def test_alpha_test_cutoff(self):
        self.assertIsNone(tex_bake.alphaTestCutoff(_FakeMat("dynamic_masked_tank")))
        self.assertAlmostEqual(tex_bake.alphaTestCutoff(_FakeMat("dynamic_atest")), 127.0 / 255.0, places=4)
        self.assertAlmostEqual(tex_bake.alphaTestCutoff(_FakeMat("dynamic_atest", params={"atest": "64"})), 64.0 / 255.0, places=4)
        self.assertAlmostEqual(tex_bake.alphaTestCutoff(_FakeMat("dynamic_tank_net_atest")), tex_bake.NET_ALPHA_CUTOFF, places=4)

    def test_material_facade_shares_mutable_state(self):
        self.assertIs(material.DIAG_LINES, tex_bake.DIAG_LINES)
        self.assertIs(material.SKIN_USED, tex_bake.SKIN_USED)
        self.assertIs(material.NET_NODES, tex_bake.NET_NODES)
        self.assertIs(material.VEHICLE_TEX_SWAPS, tex_bake.VEHICLE_TEX_SWAPS)
        self.assertIs(material.computeGlassLook, glass_look.computeGlassLook)
        self.assertIs(material.DDSx, dds_io.DDSx)


class TestAssetLibraryAndGui(unittest.TestCase):
    def test_asset_library_facade_methods(self):
        from wtx.assets import AssetLibrary, AssetRef

        with tempfile.TemporaryDirectory() as tmp:
            lib = AssetLibrary(Path(tmp), Path(tmp) / "cache")
            self.assertTrue(hasattr(lib, "build_index"))
            self.assertTrue(hasattr(lib, "export_obj"))
            self.assertTrue(hasattr(lib, "export_gltf"))
            self.assertTrue(hasattr(lib, "export_skin_template"))
            self.assertTrue(hasattr(lib, "attach_mounts"))
            self.assertTrue(hasattr(lib, "attach_mounts_obj"))
            self.assertTrue(hasattr(lib, "attach_internals_glb"))
            self.assertTrue(hasattr(lib, "attach_internals_obj"))
            ref = AssetRef("f_16c_block_50", "content/pkg_main/res/f_16c.grp", 1)
            self.assertEqual(ref.grp_file, "f_16c.grp")

    def test_headless_qt_widgets(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from wtx.gui import MainWindow
        from wtx.settings_dialog import SettingsDialog
        from wtx.widgets import Bridge, safe_name

        app = QApplication.instance() or QApplication([])
        self.assertEqual(safe_name("F/A-18C (Late)"), "F_A-18C (Late)")
        bridge = Bridge()
        # Construct SettingsDialog directly without blocking exec
        dlg = SettingsDialog(None, "", "", False, True, fast_export=True, separate_internals=False)
        self.assertTrue(dlg.fast_export())
        self.assertFalse(dlg.separate_internals())
        dlg.close()

        # Verify MainWindow builds all controls cleanly (bypass startup auto-loading dialog)
        orig_startup = MainWindow._startup
        try:
            MainWindow._startup = lambda self: None
            win = MainWindow(bridge)
            self.assertFalse(win.chk_hq_cockpit.isVisible())
            self.assertEqual(win.combo_format.count(), 2)
            win.close()
        finally:
            MainWindow._startup = orig_startup

    def test_sqlite_index_store_roundtrip(self):
        from wtx.index_store import AssetIndexStore

        with tempfile.TemporaryDirectory() as tmp:
            db = AssetIndexStore(Path(tmp) / "idx.db")
            try:
                db.open()
                hdr = b"\x00" * 32
                db.apply_updates(
                    removed_grps=[],
                    removed_dxps=[],
                    grp_updates=[
                        ("content/base/res/a.grp", 1000, 12345, [("f_16c", 1, 64, 512), ("f_16c_skeleton", 2, 576, 128)]),
                    ],
                    dxp_updates=[
                        ("content.hq/hq_tex/res/a.dxp.bin", 2000, 67890, [("f_16c_c", "f_16c_c*", 4096, hdr)]),
                    ],
                    model_class_ids={1},
                    bulk_initial=True,
                )
                self.assertEqual(db.counts({1}), (1, 1, 1))
                hits = db.find_by_name("f_16c")
                self.assertEqual(len(hits), 1)
                self.assertEqual(hits[0][3:], (64, 512))
                tex_map = db.find_textures(["f_16c_c"])
                self.assertIn("f_16c_c", tex_map)
                self.assertEqual(tex_map["f_16c_c"][0][2], 4096)
                self.assertEqual(len(tex_map["f_16c_c"][0][3]), 32)
            finally:
                db.close()

    def test_vromfs_uncompressed_header_peek(self):
        import struct
        from vehicle_core.vromfs import peek_uncompressed_entries, read_slice

        # Build minimal synthetic uncompressed VRFs archive with 1 entry "gameuiskin/test.avif"
        name = b"gameuiskin/test.avif\x00"
        payload = b"AVIF_FAKE_BYTES"
        fn_ofs = 0x30
        str_ofs = fn_ofs + 8
        di_ofs = str_ofs + len(name)
        data_ofs = di_ofs + 16

        body = bytearray(data_ofs + len(payload))
        struct.pack_into("<IIIIII", body, 0, fn_ofs, 1, 0, 0, di_ofs, 1)
        struct.pack_into("<Q", body, fn_ofs, str_ofs)
        body[str_ofs : str_ofs + len(name)] = name
        struct.pack_into("<IIII", body, di_ofs, data_ofs, len(payload), 0, 0)
        body[data_ofs : data_ofs + len(payload)] = payload

        header = struct.pack("<4s4sII", b"VRFs", b"\x00\x00PC", len(body), 0x80000000)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "test.vromfs.bin"
            p.write_bytes(header + bytes(body))
            entries = peek_uncompressed_entries(p)
            self.assertIsNotNone(entries)
            self.assertIn("gameuiskin/test.avif", entries)
            ofs, sz = entries["gameuiskin/test.avif"]
            self.assertEqual(read_slice(p, ofs, sz), payload)

    def test_compressed_data_uncompressed_method_zero(self):
        import struct
        from util.decompression import CompressedData
        from util.fileread import BinFile

        payload = b"ANIM\x00\x03\x00\x00\x10\x00\x00\x00TESTDATA"
        hdr = struct.pack("<I", len(payload))[:3] + b"\x00"
        out = CompressedData(BinFile(hdr + payload)).decompress()
        self.assertEqual(out, payload)

    def test_find_a2d_includes_rls_and_hatch_excludes_sibling_models(self):
        from parse.realres import Anim2Data, DynModel
        from wtx.asset_index import AssetIndexMixin, AssetRef
        from wtx.index_store import AssetIndexStore

        with tempfile.TemporaryDirectory() as tmp:
            db = AssetIndexStore(Path(tmp) / "idx.db")
            db.open()
            try:
                dm_id = DynModel.staticClassId
                a2d_id = Anim2Data.staticClassId
                db.apply_updates(
                    removed_grps=[],
                    removed_dxps=[],
                    grp_updates=[
                        (
                            "content/base/res/tanks/test.grp",
                            100,
                            1,
                            [
                                ("flarakrad", dm_id, 0, 10),
                                ("flarakrad_anim", a2d_id, 10, 10),
                                ("flarakrad_rls_anim", a2d_id, 20, 10),
                                ("flarakrad_dmg_anim", a2d_id, 30, 10),
                                ("flarakrad_v2", dm_id, 40, 10),
                                ("flarakrad_v2_anim", a2d_id, 50, 10),
                            ],
                        )
                    ],
                    dxp_updates=[],
                    model_class_ids={dm_id},
                    bulk_initial=True,
                )

                class _Lib(AssetIndexMixin):
                    def __init__(self, store):
                        self.store = store

                lib = _Lib(db)
                ref = AssetRef("flarakrad", "content/base/res/tanks/test.grp", dm_id, "test")
                names = [h[0] for h in lib.find_a2d(ref)]
                self.assertEqual(names, ["flarakrad_anim", "flarakrad_rls_anim"])
            finally:
                db.close()

    def test_skin_weight_extraction_and_procedural_clips(self):
        import numpy as np
        from parse.a2d_anim import add_procedural_clips
        from parse.mesh import MatVData

        # Synthetic 16/28 skinned vertex buffer: bytes 4..7 = joints, 8..11 = weights summing to 255
        n = 12
        buf = np.zeros((n, 28), dtype=np.uint8)
        buf[:, 4:8] = [0, 1, 0, 0]
        buf[:, 8:12] = [128, 127, 0, 0]
        vd_stub = object.__new__(MatVData.VertexData)
        j, w = vd_stub.__extractSkinWeights__(buf.tobytes(), n, 28, 16)
        self.assertIsNotNone(j)
        self.assertEqual(j.shape, (n, 4))
        self.assertTrue((j[:, 1] == 1).all())
        self.assertTrue((w[:, 0] == 128).all())

        # Procedural clips: continuous spinner + bounded fold + linear shutter translation
        js = {
            "nodes": [
                {"name": "root", "children": [1, 2, 3]},
                {"name": "radar_dish", "translation": [0.0, 2.0, 0.0], "rotation": [0.0, 0.0, 0.0, 1.0], "scale": [1.0, 1.0, 1.0]},
                {"name": "radar_arm", "translation": [0.0, 1.5, 0.0], "rotation": [0.0, 0.0, 0.0, 1.0], "scale": [1.0, 1.0, 1.0]},
                {"name": "gun_shutter", "translation": [0.5, 1.0, 0.0], "rotation": [0.0, 0.0, 0.0, 1.0], "scale": [1.0, 1.0, 1.0]},
            ],
            "buffers": [{"byteLength": 0}],
        }
        binb = bytearray()
        graph = {
            "procedural": [
                {"name": "radar_b_rotate", "targets": ["radar_dish"], "target_wt2": 1.0, "param": "radar_b_rotate", "dir_axis": [0.0, -1.0, 0.0], "is_rot": True, "k_mul": 1.0, "change_rate": None, "mod": None, "bounds": [], "mul": None, "alias": "radar_drive"},
                {"name": "radar_deploying", "targets": ["radar_arm"], "target_wt2": 1.0, "param": "radar_deploy", "dir_axis": [0.0, 0.0, -1.0], "is_rot": True, "k_mul": 1.0, "change_rate": -30.0, "mod": 180.0, "bounds": [-90.0], "mul": None, "alias": None},
                {"name": "gun_shutter_move", "targets": ["gun_shutter"], "target_wt2": 1.0, "param": "gun_shutter_move", "dir_axis": [0.0, -1.0, 0.0], "is_rot": False, "k_mul": 1.0, "change_rate": 0.5, "mod": 0.15, "bounds": [], "mul": None, "alias": None},
            ]
        }
        written = add_procedural_clips(js, binb, graph, say=lambda _s: None)
        self.assertEqual(written, 3)
        self.assertEqual([a["name"] for a in js["animations"]], ["radar_b_rotate", "radar_deploying", "gun_shutter_move"])
        self.assertEqual(js["animations"][2]["channels"][0]["target"]["path"], "translation")


class TestTextureFidelityPipeline(unittest.TestCase):
    def test_srgb_lut_roundtrip(self):
        vals = np.arange(256, dtype=np.uint8)
        lin = dds_io.srgbDecodeU8ToLinearF32(vals)
        back = dds_io.linearF32ToSrgbU8(lin)
        self.assertEqual(int(np.abs(back.astype(int) - vals.astype(int)).max()), 0)

    def test_linear_camo_bake_and_detail_color(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Base black (0) with 50% camo mask alpha (128), camo white (255) -> linear 0.5 -> sRGB ~188
            base = np.zeros((8, 8, 4), dtype=np.uint8)
            base[..., 3] = 128
            camo = np.full((4, 4, 4), 255, dtype=np.uint8)
            Image.fromarray(base, "RGBA").save(Path(tmp) / "hull_c.dds", format="DDS")
            Image.fromarray(camo, "RGBA").save(Path(tmp) / "test_camo.dds", format="DDS")

            tex_bake.bakeCamoPairs(tmp, {"hull_c__test_camo": ("hull_c", "test_camo")}, outExt=".png")
            out_p = Path(tmp) / "converted" / "hull_c__test_camo.png"
            self.assertTrue(out_p.exists())
            rgb = np.asarray(Image.open(out_p))
            self.assertGreaterEqual(int(rgb[0, 0, 0]), 185)
            self.assertLessEqual(int(rgb[0, 0, 0]), 191)

            # With darker-than-neutral detail_c (64 -> factor ~0.5x linear), output darkens cleanly
            det = np.full((4, 4, 4), 64, dtype=np.uint8)
            det[..., 3] = 255
            Image.fromarray(det, "RGBA").save(Path(tmp) / "detail_metal_c.dds", format="DDS")
            tex_bake.bakeCamoPairs(
                tmp,
                {"hull_c__test_camo_det": ("hull_c", "test_camo")},
                detailSpecs={"hull_c__test_camo_det": ("detail_metal_c", 2.0, 2.0)},
                outExt=".png",
            )
            rgb_det = np.asarray(Image.open(Path(tmp) / "converted" / "hull_c__test_camo_det.png"))
            self.assertLess(int(rgb_det[0, 0, 0]), int(rgb[0, 0, 0]) - 30)

    def test_detail_normal_whiteout_blend_and_orm_ao_packing(self):
        from parse.tex_pipeline import build_gltf_normal_and_mr

        with tempfile.TemporaryDirectory() as tmp:
            # Base _n: R=128 smoothness, G=128 (ny=0), B=50 metal, A=128 (nx=0)
            base_n = np.zeros((8, 8, 4), dtype=np.uint8)
            base_n[..., 0] = 128
            base_n[..., 1] = 128
            base_n[..., 2] = 50
            base_n[..., 3] = 128
            # Detail _n with strong +X tilt (A=200, G=128)
            det_n = np.full((4, 4, 4), 128, dtype=np.uint8)
            det_n[..., 3] = 200
            # AO texture (4x4 -> resized to 8x8) with value 100
            ao = np.full((4, 4, 4), 100, dtype=np.uint8)
            ao[..., 3] = 255

            n_p = Path(tmp) / "hull_n.dds"
            dn_p = Path(tmp) / "detail_metal_n.dds"
            ao_p = Path(tmp) / "hull_ao.dds"
            Image.fromarray(base_n, "RGBA").save(n_p, format="DDS")
            Image.fromarray(det_n, "RGBA").save(dn_p, format="DDS")
            Image.fromarray(ao, "RGBA").save(ao_p, format="DDS")

            n_name, mr_name, _ = build_gltf_normal_and_mr(
                n_p, True, True, False, ao_path=ao_p, detail_n_path=dn_p, detail_scale=(2.0, 2.0), detail_strength=0.85
            )
            self.assertEqual(n_name, "converted/hull_n_gltf.png")
            self.assertEqual(mr_name, "converted/hull_n_mr.png")

            n_rgb = np.asarray(Image.open(Path(tmp) / n_name))
            # +X detail tilt must shift R > 165 while keeping G ~ 128
            self.assertGreater(int(n_rgb[0, 0, 0]), 165)
            self.assertAlmostEqual(int(n_rgb[0, 0, 1]), 128, delta=2)

            orm = np.asarray(Image.open(Path(tmp) / mr_name))
            self.assertEqual(orm.shape, (8, 8, 3))
            self.assertAlmostEqual(int(orm[0, 0, 0]), 100, delta=1)  # R = AO
            self.assertGreater(int(orm[0, 0, 1]), 120)               # G = Roughness
            self.assertEqual(int(orm[0, 0, 2]), 50)                  # B = Metalness

    def test_convert_tex_passthrough_dxt1_and_dxt5(self):
        mat = material.MaterialData()
        for fourcc in (b"DXT1", b"DXT5"):
            fake = bytearray(144)
            fake[0:4] = b"DDS "
            fake[84:88] = fourcc
            raw = bytes(fake)
            out, new_name = mat.convertTex("sample_c", raw, texturePaths=None, forceConvert=True)
            self.assertIs(out, raw)
            self.assertIsNone(new_name)

    def test_material_ao_and_detail_slot_detection(self):
        m_ship = _FakeMat(
            "dynamic_masked_ship",
            slots=["hull_c*", "camo_grey*", "hull_n*", "hull_ao*", "detail_metal_sheet_c*", "detail_metal_sheet_n*"] + [None] * 5,
            params={"detail_scale_x": "16", "detail_scale_y": "16"},
        )
        self.assertEqual(tex_bake.getMaterialAoTex(m_ship), "hull_ao")
        self.assertEqual(tex_bake.getMaterialDetailMaps(m_ship), ("detail_metal_sheet_c", "detail_metal_sheet_n", 16.0, 16.0, 0.85))

        m_jet = _FakeMat(
            "dynamic_masked_chrome_bump",
            slots=["f16_c*", None, "f16_n*", None, "aircraft_normal_detail_lo_n*"] + [None] * 6,
        )
        self.assertIsNone(tex_bake.getMaterialAoTex(m_jet))
        self.assertEqual(tex_bake.getMaterialDetailMaps(m_jet), (None, None, 4.0, 4.0, 0.0))

    def test_prune_keeps_raw_wt_c_n_ao_and_converted_subfolder(self):
        from parse.tex_prune import prune_textures_dir

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            tdir = out / "textures"
            cdir = tdir / "converted"
            cdir.mkdir(parents=True)

            # Raw WT files in textures/
            for nm in ("hull_c.dds", "hull_n.dds", "hull_ao.dds", "shared_body_ao.dds", "us_camo.dds", "detail_metal_n.dds", "unused_fx_c.dds"):
                (tdir / nm).write_bytes(b"DDS_FAKE")
            # Converted software files in textures/converted/
            for nm in ("hull_c__us_camo.png", "hull_n_gltf.png", "hull_n_mr.png", "orphan_n_gltf.png"):
                (cdir / nm).write_bytes(b"PNG_FAKE")

            # Minimal .gltf referencing only converted maps
            (out / "model.gltf").write_text(
                '{"images":[{"uri":"textures/converted/hull_c__us_camo.png"},'
                '{"uri":"textures/converted/hull_n_gltf.png"},'
                '{"uri":"textures/converted/hull_n_mr.png"}]}',
                encoding="utf-8",
            )

            prune_textures_dir(out, say=lambda _s: None, keep_raw={"shared_body_ao.dds"})

            top_left = sorted(p.name for p in tdir.iterdir() if p.is_file())
            conv_left = sorted(p.name for p in cdir.iterdir() if p.is_file())
            self.assertEqual(top_left, ["hull_ao.dds", "hull_c.dds", "hull_n.dds", "shared_body_ao.dds"])
            self.assertEqual(conv_left, ["hull_c__us_camo.png", "hull_n_gltf.png", "hull_n_mr.png"])

    def test_uv_guide_preserves_mirrored_and_duplicated_islands(self):
        from wtx import uv_guide

        # 5 identical small quads stacked on the same UV square + 1 mirrored opposite-winding copy:
        # none should be dropped or cancelled out.
        quad_ccw = np.array(
            [
                [[0.2, 0.2], [0.4, 0.2], [0.4, 0.4]],
                [[0.2, 0.2], [0.4, 0.4], [0.2, 0.4]],
            ],
            dtype=np.float32,
        )
        quad_cw = quad_ccw[:, ::-1, :].copy()
        skipped_counts = []
        with tempfile.TemporaryDirectory() as tmp:
            out_p = Path(tmp) / "test_uv.png"
            ok = uv_guide.draw_guide(
                [quad_ccw, quad_ccw, quad_ccw, quad_ccw, quad_cw],
                (128, 128),
                out_p,
                on_skip=skipped_counts.append,
            )
            self.assertTrue(ok)
            self.assertEqual(skipped_counts, [])
            arr = np.asarray(Image.open(out_p))
            self.assertEqual(arr.shape, (128, 128, 4))
            # Border edges must be drawn (non-empty) and interior of quad must stay transparent
            self.assertGreater(int((arr[..., 3] == 255).sum()), 60)
            self.assertEqual(int(arr[88, 38, 3]), 0)

    def test_skin_details_poisson_polarity_and_transparency(self):
        from wtx import skin_details

        # Synthetic 64x64 normal map with a recessed vertical groove at x=32:
        # left wall (x=31) slopes down-right (+X => A > 128), right wall (x=33) slopes up-right (-X => A < 128).
        n_arr = np.full((64, 64, 4), 128, dtype=np.uint8)
        n_arr[:, 30:32, 3] = 190
        n_arr[:, 33:35, 3] = 66

        cav = skin_details.cavity(n_arr)
        # Center of recessed groove must be strongly negative, far flat area near zero
        self.assertLess(float(cav[32, 32]), -0.4)
        self.assertLess(abs(float(cav[32, 8])), 0.05)

        with tempfile.TemporaryDirectory() as tmp:
            rgb = np.full((64, 64, 3), 128, dtype=np.uint8)
            n_written = skin_details.write_colour_details(Path(tmp), "wing_c", rgb, n_arr)
            self.assertEqual(n_written, 1)
            out = np.asarray(Image.open(Path(tmp) / "wing_c.png"))
            self.assertEqual(int(out[32, 32, 0]), 0)        # recessed groove = pure black RGB
            self.assertGreater(int(out[32, 32, 3]), 150)    # crisp opaque groove center
            self.assertEqual(int(out[32, 29, 3]), 0)        # strictly zero halo bleed outside 1px support
            self.assertEqual(int(out[..., 0].max()), 0)     # zero white halo pixels anywhere
            self.assertEqual(int(out[32, 8, 3]), 0)         # flat surface = 100% transparent

    def test_skin_details_red_correlation_gates_flat_grime(self):
        from wtx import skin_details

        # 64x64 normal map: real recessed groove at x=32 (both Normal X+Y AND dark R seam),
        # plus dark flat-panel grime streak at x=10 in R ONLY (normal is flat 128).
        n_arr = np.full((64, 64, 4), 128, dtype=np.uint8)
        n_arr[:, 30:32, 3] = 190
        n_arr[:, 33:35, 3] = 66
        n_arr[:, 32, 0] = 30   # painted seam in Red smoothness channel aligned with normal groove
        n_arr[:, 10, 0] = 20   # flat-panel dirt/grime in Red with ZERO normal bevel

        alpha = skin_details.panel_alpha(n_arr)
        self.assertGreater(float(alpha[32, 32]), 0.75)  # correlated seam is crisp and solid
        self.assertEqual(float(alpha[32, 10]), 0.0)     # flat-panel R grime is 100% gated out
        self.assertEqual(float(alpha[32, 50]), 0.0)     # flat area stays 100% transparent


class TestLocalizeMaterialAndTextureNames(unittest.TestCase):
    def test_context_and_fallback_localization(self):
        from types import SimpleNamespace
        from parse.localize_names import (
            _localize_untextured_material,
            build_export_context_map,
            localize_stem,
        )

        names_map = {
            "weapons/su_r_74m": "R-74M",
            "weapons/su_kh_38ml": "Kh-38ML",
            "weapons/su_kh_31pd": "Kh-31PD",
            "mig_29_9_13_shop": "MiG-29 (9-13)",
            "mig_29kr_9_41r_shop": "MiG-29KR (9-41R)",
            "us_m1a2_sep_v3_shop": "M1A2 SEP V3",
        }
        mounts = [
            (1, "r74m", SimpleNamespace(levels=[SimpleNamespace(stem="su_r_74m", hints=("su_rvv_md",))])),
            (2, "kh38ml", SimpleNamespace(levels=[SimpleNamespace(stem="su_kh_38ml", hints=("su_kh38_ml_missile",))])),
            (3, "kh31pd", SimpleNamespace(levels=[SimpleNamespace(stem="su_kh_31pd", hints=("su_kh_31pd_missile",))])),
        ]
        ctx = build_export_context_map(
            vehicle_ref_name="mig_35",
            vehicle_name="MiG-35",
            mounts=mounts,
            names_map=names_map,
        )

        self.assertEqual(localize_stem("su_rvv_md", names_map, ctx), "R-74M")
        self.assertEqual(localize_stem("su_kh38_ml_missile", names_map, ctx), "Kh-38ML")
        self.assertEqual(localize_stem("su_kh_31pd_missile_details", names_map, ctx), "Kh-31PD_Details")
        self.assertEqual(localize_stem("mig_35_interior", names_map, ctx), "MiG-35_Interior")
        self.assertEqual(localize_stem("mig_29_9_13_interior", names_map, ctx), "MiG-29_9-13_Interior")
        self.assertEqual(localize_stem("mig_29kr_9_41r_aso", names_map, ctx), "MiG-29KR_9-41R_ASO")
        self.assertEqual(localize_stem("su_aku58_adapter", names_map, ctx), "AKU-58_Adapter")
        self.assertEqual(localize_stem("su_aku_58", names_map, ctx), "AKU-58")
        self.assertEqual(localize_stem("fa_18_reflective", names_map, ctx), "FA-18_Reflective")
        self.assertEqual(localize_stem("m1a2_sep_v3_body", names_map, ctx), "M1A2_SEP_V3_Body")
        self.assertEqual(localize_stem("mig_2150l_drop_tank", names_map, ctx), "MiG_2150L_Drop_Tank")
        # Glass / dynamic materials preserve 'Glass' keyword AND start with 'Dynamic_' when dynamic
        self.assertEqual(_localize_untextured_material("dynamic_glass_chrome__su_rvv_md", names_map, ctx), "Dynamic_R-74M_Glass")
        self.assertEqual(_localize_untextured_material("dynamic_glass_chrome", names_map, ctx), "Dynamic_Glass")
        self.assertEqual(_localize_untextured_material("dynamic_masked_chrome_bump", names_map, ctx), "Dynamic_Masked_Chrome_Bump")
        self.assertEqual(_localize_untextured_material("glass_chrome", names_map, ctx), "Glass")

    def test_localize_glb_and_obj_preserves_plugin_pairing(self):
        from parse.a2d_anim import read_glb, write_glb
        from parse.localize_names import localize_glb_export, localize_obj_export

        names_map = {"weapons/su_r_74m": "R-74M", "mig_35_shop": "MiG-35"}
        ctx = {"su_rvv_md": "R-74M", "mig_35": "MiG-35"}

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            tex = out / "textures"
            conv = tex / "converted"
            conv.mkdir(parents=True)
            # Raw WT files + converted software maps
            (tex / "su_rvv_md_c.dds").write_bytes(b"DDS_C")
            (tex / "su_rvv_md_n.dds").write_bytes(b"DDS_N")
            (conv / "su_rvv_md_n_gltf.png").write_bytes(b"PNG_GLTF")
            (conv / "su_rvv_md_n_mr.png").write_bytes(b"PNG_MR")

            glb = out / "mig_35.glb"
            js = {
                "asset": {"version": "2.0"},
                "images": [
                    {"uri": "textures/su_rvv_md_c.dds", "name": "su_rvv_md_c"},
                    {"uri": "textures/converted/su_rvv_md_n_gltf.png", "name": "su_rvv_md_n_gltf"},
                    {"uri": "textures/converted/su_rvv_md_n_mr.png", "name": "su_rvv_md_n_mr"},
                ],
                "textures": [{"source": 0}, {"source": 1}, {"source": 2}],
                "materials": [
                    {
                        "name": "su_rvv_md_c",
                        "pbrMetallicRoughness": {
                            "baseColorTexture": {"index": 0},
                            "metallicRoughnessTexture": {"index": 2},
                        },
                        "normalTexture": {"index": 1},
                    },
                    {"name": "dynamic_glass_chrome__su_rvv_md"},
                ],
            }
            write_glb(glb, js, b"")

            n_mat, n_tex = localize_glb_export(glb, out, names_map=names_map, context_map=ctx, say=lambda _m: None)
            self.assertEqual(n_mat, 2)
            self.assertGreaterEqual(n_tex, 4)

            js2, _ = read_glb(glb)
            self.assertEqual([m["name"] for m in js2["materials"]], ["R-74M", "Dynamic_R-74M_Glass"])
            self.assertEqual(
                [im["uri"] for im in js2["images"]],
                [
                    "textures/R-74M_c.dds",
                    "textures/converted/R-74M_n_gltf.png",
                    "textures/converted/R-74M_n_mr.png",
                ],
            )
            # Raw companion _n.dds renamed in lockstep so Substance plugin _find_raw_normal_dds finds it
            self.assertTrue((tex / "R-74M_c.dds").is_file())
            self.assertTrue((tex / "R-74M_n.dds").is_file())
            self.assertTrue((conv / "R-74M_n_gltf.png").is_file())
            self.assertTrue((conv / "R-74M_n_mr.png").is_file())
            self.assertFalse((tex / "su_rvv_md_c.dds").exists())
            self.assertFalse((tex / "su_rvv_md_n.dds").exists())

        # Also test OBJ/MTL localization
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            tex = out / "textures"
            conv = tex / "converted"
            conv.mkdir(parents=True)
            (tex / "su_rvv_md_c.dds").write_bytes(b"DDS_C")
            (tex / "su_rvv_md_n.dds").write_bytes(b"DDS_N")
            (conv / "su_rvv_md_c_opaque.png").write_bytes(b"PNG_OP")
            (conv / "su_rvv_md_n_normal_s.png").write_bytes(b"PNG_NRM")

            mtl = out / "mig_35.mtl"
            mtl.write_text(
                "newmtl su_rvv_md_c\n"
                "map_Kd textures/converted/su_rvv_md_c_opaque.png\n"
                "bump -bm 1.0 textures/converted/su_rvv_md_n_normal_s.png\n"
                "newmtl dynamic_glass_chrome__su_rvv_md\n"
                "Kd 0.5 0.5 0.5\n",
                encoding="utf-8",
            )
            obj = out / "mig_35.obj"
            obj.write_text(
                "mtllib mig_35.mtl\nusemtl su_rvv_md_c\nusemtl dynamic_glass_chrome__su_rvv_md\n",
                encoding="utf-8",
            )
            n_mat, n_tex = localize_obj_export(obj, out, names_map=names_map, context_map=ctx, say=lambda _m: None)
            self.assertEqual(n_mat, 2)
            self.assertGreaterEqual(n_tex, 4)
            mtl_txt = mtl.read_text(encoding="utf-8")
            obj_txt = obj.read_text(encoding="utf-8")
            self.assertIn("newmtl R-74M\n", mtl_txt)
            self.assertIn("newmtl Dynamic_R-74M_Glass\n", mtl_txt)
            self.assertIn("map_Kd textures/converted/R-74M_c_opaque.png", mtl_txt)
            self.assertIn("bump -bm 1.0 textures/converted/R-74M_n_normal_s.png", mtl_txt)
            self.assertIn("usemtl R-74M\n", obj_txt)
            self.assertIn("usemtl Dynamic_R-74M_Glass\n", obj_txt)
            self.assertTrue((tex / "R-74M_c.dds").is_file())
            self.assertTrue((tex / "R-74M_n.dds").is_file())

    def test_skin_blk_localized_to_names_roundtrip(self):
        from wtx.skin_blk import read_skin_folder, write_blk

        with tempfile.TemporaryDirectory() as tmp:
            skin_dir = Path(tmp)
            (skin_dir / "MiG-35_c.tga").write_bytes(b"TGA_C")
            (skin_dir / "R-74M_c.tga").write_bytes(b"TGA_W")
            (skin_dir / "R-74M_n.tga").write_bytes(b"TGA_WN")

            blk, fresh = write_blk(
                skin_dir,
                "mig_35",
                ["mig_35_c", "su_rvv_md_c", "su_rvv_md_n"],
                to_names={
                    "mig_35_c": "MiG-35_c",
                    "su_rvv_md_c": "R-74M_c",
                    "su_rvv_md_n": "R-74M_n",
                },
            )
            self.assertTrue(fresh)
            txt = blk.read_text(encoding="utf-8")
            self.assertIn('from:t="mig_35_c*"', txt)
            self.assertIn('to:t="MiG-35_c.tga"', txt)
            self.assertIn('from:t="su_rvv_md_c*"', txt)
            self.assertIn('to:t="R-74M_c.tga"', txt)
            self.assertIn('from:t="su_rvv_md_n*"', txt)
            self.assertIn('to:t="R-74M_n.tga"', txt)

            # Custom skin preview reads the .blk and maps internal game names -> localized .tga files
            found = read_skin_folder(skin_dir)
            self.assertEqual(found["mig_35_c"], skin_dir / "MiG-35_c.tga")
            self.assertEqual(found["su_rvv_md_c"], skin_dir / "R-74M_c.tga")
            self.assertEqual(found["su_rvv_md_n"], skin_dir / "R-74M_n.tga")

    def test_skin_template_dialog_selection_and_live_blk(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from wtx.skin_dialog import SkinTemplateDialog
        from wtx.skin_export import SkinTextureItem

        app = QApplication.instance() or QApplication([])
        items = [
            SkinTextureItem(
                group="VEHICLE",
                base_id="mig_35",
                display_name="MiG-35",
                tex_c="mig_35_c",
                tex_n="mig_35_n",
                out_c="MiG-35_c",
                out_n="MiG-35_n",
            ),
            SkinTextureItem(
                group="INTERIOR & MISC",
                base_id="mig_35_interior",
                display_name="MiG-35_Interior",
                tex_c="mig_35_interior_c",
                tex_n="mig_35_interior_n",
                out_c="MiG-35_Interior_c",
                out_n="MiG-35_Interior_n",
            ),
            SkinTextureItem(
                group="PYLONS",
                base_id="su_aku_58",
                display_name="AKU-58",
                tex_c="su_aku_58_c",
                tex_n="su_aku_58_n",
                out_c="AKU-58_c",
                out_n="AKU-58_n",
            ),
            SkinTextureItem(
                group="ARMAMENT",
                base_id="su_rvv_md",
                display_name="R-74M",
                tex_c="su_rvv_md_c",
                tex_n="su_rvv_md_n",
                out_c="R-74M_c",
                out_n="R-74M_n",
                linked_pylons=("su_aku_58",),
            ),
        ]

        dlg = SkinTemplateDialog(None, "MiG-35", "mig_35", items, localize_names=True)
        self.assertGreaterEqual(dlg.height(), 700)  # taller default height to fit more textures
        # Custom remembered size is honored
        from PySide6.QtCore import QSize
        dlg_custom = SkinTemplateDialog(None, "MiG-35", "mig_35", items, localize_names=True, initial_size=QSize(780, 790))
        self.assertEqual(dlg_custom.size(), QSize(780, 790))
        dlg_custom.close()
        # Default on open: Vehicle only (avoids dumping dozens of unselected armaments by accident)
        self.assertEqual(dlg.selected_textures(), {"mig_35_c", "mig_35_n"})
        self.assertTrue(dlg.btn_create.isEnabled())
        self.assertNotIn("su_rvv_md_c", dlg.blk_preview.toPlainText())

        # Preset: All -> selects all 8 textures
        dlg._apply_preset("all")
        self.assertEqual(len(dlg.selected_textures()), 8)
        self.assertIn('from:t="su_rvv_md_c*"', dlg.blk_preview.toPlainText())
        self.assertIn('to:t="R-74M_c.tga"', dlg.blk_preview.toPlainText())

        # Preset: Vehicle only -> selects only mig_35_c and mig_35_n
        dlg._apply_preset("vehicle")
        self.assertEqual(dlg.selected_textures(), {"mig_35_c", "mig_35_n"})
        self.assertNotIn("su_rvv_md_c", dlg.blk_preview.toPlainText())

        # Toggle single channel (_c only on R-74M) -> auto-includes linked pylon AKU-58_c too!
        dlg._rows[3]._toggle_c()
        self.assertEqual(dlg.selected_textures(), {"mig_35_c", "mig_35_n", "su_rvv_md_c", "su_aku_58_c"})
        self.assertIn('from:t="su_rvv_md_c*"', dlg.blk_preview.toPlainText())
        self.assertIn('from:t="su_aku_58_c*"', dlg.blk_preview.toPlainText())
        self.assertNotIn('from:t="su_rvv_md_n*"', dlg.blk_preview.toPlainText())

        # Toggle full row on R-74M after resetting -> auto-includes both _c and _n of linked pylon
        dlg._apply_preset("vehicle")
        dlg._rows[3]._on_master_clicked()
        self.assertEqual(
            dlg.selected_textures(),
            {"mig_35_c", "mig_35_n", "su_rvv_md_c", "su_rvv_md_n", "su_aku_58_c", "su_aku_58_n"},
        )

        # Preset: None -> disables Create Template button
        dlg._apply_preset("none")
        self.assertEqual(dlg.selected_textures(), set())
        self.assertFalse(dlg.btn_create.isEnabled())
        self.assertTrue(dlg.include_uv_guides())
        self.assertTrue(dlg.include_details())
        dlg.close()

    def test_skin_template_dialog_shared_normal_dedup(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from wtx.skin_dialog import SkinTemplateDialog
        from wtx.skin_export import SkinTextureItem

        _app = QApplication.instance() or QApplication([])
        items = [
            SkinTextureItem(
                group="ARMAMENT",
                base_id="us_aim_120b_missile",
                display_name="AIM-120B",
                tex_c="us_aim_120b_missile_c",
                tex_n="us_aim_120_missile_n",
                out_c="AIM-120B_c",
                out_n="AIM-120_Missile_n",
            ),
            SkinTextureItem(
                group="ARMAMENT",
                base_id="us_aim_120d_missile",
                display_name="AIM-120D",
                tex_c="us_aim_120d_missile_c",
                tex_n="us_aim_120_missile_n",
                out_c="AIM-120D_c",
                out_n="AIM-120_Missile_n",
            ),
        ]
        dlg = SkinTemplateDialog(None, "F-15EX", "f_15ex", items, localize_names=True)
        dlg._apply_preset("all")
        # Both share us_aim_120_missile_n: selected_textures has 3 unique files and .blk lists _n only ONCE
        self.assertEqual(
            dlg.selected_textures(),
            {"us_aim_120b_missile_c", "us_aim_120d_missile_c", "us_aim_120_missile_n"},
        )
        blk = dlg.blk_preview.toPlainText()
        self.assertEqual(blk.count('from:t="us_aim_120_missile_n*"'), 1)
        self.assertIn('to:t="AIM-120_Missile_n.tga"', blk)
        self.assertIn("shared _n", dlg._rows[1].lbl_sub.text())
        dlg.close()

    def test_embedded_skin_metadata_and_substance_export_popup_blk(self):
        import os, sys
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Addons" / "Substance"))
        from PySide6.QtWidgets import QApplication
        from parse.a2d_anim import write_glb
        from parse.localize_names import embed_obj_skin_metadata, localize_glb_export
        import wt_substance_plugin as sp_plug

        _app = QApplication.instance() or QApplication([])

        # 1. Localized GLB embeds asset.extras.wt_asset_explorer -> Substance reads it back cleanly
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            tex = out / "textures"
            conv = tex / "converted"
            conv.mkdir(parents=True)
            for fn in ("su_rvv_md_c.dds", "su_rvv_md_n.dds", "us_aim_120d_missile_c.dds", "us_aim_120c_missile_n.dds"):
                (tex / fn).write_bytes(b"DDS")
            for fn in ("su_rvv_md_n_gltf.png", "us_aim_120c_missile_n_gltf.png"):
                (conv / fn).write_bytes(b"PNG")
            glb = out / "mig_35_0.glb"
            write_glb(glb, {
                "asset": {"version": "2.0"},
                "images": [
                    {"uri": "textures/su_rvv_md_c.dds"},
                    {"uri": "textures/converted/su_rvv_md_n_gltf.png"},
                    {"uri": "textures/us_aim_120d_missile_c.dds"},
                    {"uri": "textures/converted/us_aim_120c_missile_n_gltf.png"},
                ],
                "textures": [{"source": 0}, {"source": 1}, {"source": 2}, {"source": 3}],
                "materials": [
                    {
                        "name": "su_rvv_md_c",
                        "pbrMetallicRoughness": {"baseColorTexture": {"index": 0}},
                        "normalTexture": {"index": 1},
                    },
                    {
                        "name": "us_aim_120d_missile_c",
                        "pbrMetallicRoughness": {"baseColorTexture": {"index": 2}},
                        "normalTexture": {"index": 3},
                    },
                    {"name": "dynamic_glass_chrome__su_rvv_md"},
                ],
            }, b"")
            localize_glb_export(
                glb,
                out,
                names_map={"weapons/su_r_74m": "R-74M", "weapons/us_aim_120d": "AIM-120D", "weapons/us_aim_120c_5": "AIM-120C-5"},
                context_map={"su_rvv_md": "R-74M", "us_aim_120d_missile": "AIM-120D", "us_aim_120c_missile": "AIM-120C-5"},
                vehicle_id="mig_35",
                vehicle_name="MiG-35",
                say=lambda _m: None,
            )

            meta = sp_plug.parse_wt_skin_metadata(glb)
            self.assertIsNotNone(meta)
            self.assertEqual(meta["vehicle_id"], "mig_35")
            self.assertEqual(meta["materials"]["R-74M"]["c"], "su_rvv_md_c")
            self.assertEqual(meta["materials"]["R-74M"]["n"], "su_rvv_md_n")
            self.assertEqual(meta["materials"]["AIM-120D"]["c"], "us_aim_120d_missile_c")
            self.assertEqual(meta["materials"]["AIM-120D"]["n"], "us_aim_120c_missile_n")

            # Test Substance export popup defaults (Dynamic_* unchecked, skinnable checked)
            dlg_cls = sp_plug._build_export_dialog_class()
            dlg = dlg_cls(None, ["R-74M", "AIM-120D", "Dynamic_R-74M_Glass"], meta, "mig_35")
            sels = dlg.selected_entries()
            self.assertEqual([s["tset"] for s in sels], ["R-74M", "AIM-120D"])

            # Verify Substance export config uses exact localized fileNames without _c_c doubling
            cfg = sp_plug.build_wt_export_config(out / "skin_out", sels)
            self.assertEqual([e["rootPath"] for e in cfg["exportList"]], ["R-74M", "AIM-120D"])
            fnames = [m["fileName"] for p in cfg["exportPresets"] for m in p["maps"]]
            self.assertIn("R-74M_c", fnames)
            self.assertIn("R-74M_n", fnames)
            self.assertIn("AIM-120D_c", fnames)
            self.assertIn("AIM-120C-5_n", fnames)

            # Verify auto-.blk creation when missing, and preservation when already present
            skin_out = out / "skin_out"
            blk_p, created = sp_plug.write_wt_userskin_blk_if_missing(skin_out, sels, "mig_35")
            self.assertTrue(created)
            self.assertEqual(blk_p.name, "mig_35.blk")
            blk_txt = blk_p.read_text(encoding="utf-8")
            self.assertIn('from:t="su_rvv_md_c*"', blk_txt)
            self.assertIn('to:t="R-74M_c.tga"', blk_txt)
            self.assertIn('from:t="us_aim_120c_missile_n*"', blk_txt)
            self.assertIn('to:t="AIM-120C-5_n.tga"', blk_txt)

            # Second call MUST NOT overwrite existing .blk
            blk_p.write_text("// user custom blk\n", encoding="utf-8")
            blk_p2, created2 = sp_plug.write_wt_userskin_blk_if_missing(skin_out, sels, "mig_35")
            self.assertFalse(created2)
            self.assertEqual(blk_p2.read_text(encoding="utf-8"), "// user custom blk\n")
            dlg.close()

        # 2. Unlocalized OBJ/MTL embeds # wt_asset_explorer_meta header -> Substance reads it back cleanly
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            mtl = out / "f_15ex.mtl"
            mtl.write_text(
                "newmtl f_15ex_c\n"
                "map_Kd textures/converted/f_15ex_c_opaque.png\n"
                "bump -bm 1.0 textures/converted/f_15ex_n_normal_s.png\n",
                encoding="utf-8",
            )
            obj = out / "f_15ex.obj"
            obj.write_text("mtllib f_15ex.mtl\nusemtl f_15ex_c\n", encoding="utf-8")
            embed_obj_skin_metadata(obj, vehicle_id="f_15ex", vehicle_name="F-15EX", localized=False)
            meta_obj = sp_plug.parse_wt_skin_metadata(obj)
            self.assertIsNotNone(meta_obj)
            self.assertEqual(meta_obj["vehicle_id"], "f_15ex")
            self.assertEqual(meta_obj["materials"]["f_15ex_c"]["c"], "f_15ex_c")
            self.assertEqual(meta_obj["materials"]["f_15ex_c"]["n"], "f_15ex_n")

            # 3. Verify War Thunder DXT5/BC3 DDS encoder (legacy DX9 DXT5 128-byte header + mipmaps + exact RGBA)
            if os.name == "nt":
                import struct as _st
                from PIL import Image as _PILImage

                src_tga = out / "test_c.tga"
                dst_dds = out / "test_c.dds"
                _PILImage.new("RGBA", (128, 128), (210, 95, 45, 190)).save(str(src_tga), format="TGA")
                sp_plug.convert_image_to_wt_dds(src_tga, dst_dds, generate_mipmaps=True)
                raw = dst_dds.read_bytes()
                self.assertEqual(raw[:4], b"DDS ")
                self.assertEqual(raw[84:88], b"DXT5")  # legacy DX9 DXT5 header (not DX10)
                mips = _st.unpack_from("<I", raw, 28)[0]
                self.assertEqual(mips, 8)  # 128 -> 1
                with _PILImage.open(dst_dds) as im_dds:
                    px = im_dds.convert("RGBA").getpixel((32, 32))
                for got_ch, exp_ch in zip(px, (210, 95, 45, 190)):
                    self.assertLessEqual(abs(got_ch - exp_ch), 8)

                # Verify .blk uses .dds extension when DDS format is chosen
                dds_dir = out / "dds_skin"
                blk_dds, created_dds = sp_plug.write_wt_userskin_blk_if_missing(
                    dds_dir,
                    [{"tset": "R-74M", "export_c": True, "export_n": True, "from_c": "su_rvv_md_c", "from_n": "su_rvv_md_n", "out_c": "R-74M_c", "out_n": "R-74M_n"}],
                    "mig_35",
                    ext=".dds",
                )
                self.assertTrue(created_dds)
                txt_dds = blk_dds.read_text(encoding="utf-8")
                self.assertIn('to:t="R-74M_c.dds"', txt_dds)
                self.assertIn('to:t="R-74M_n.dds"', txt_dds)


class TestGlbMergerWeaponHandedness(unittest.TestCase):
    @staticmethod
    def _write_min_glb(path: Path, nodes: list[dict], root_idx: int, pos: np.ndarray, nrm: np.ndarray, idx: np.ndarray):
        from parse.a2d_anim import write_glb

        buf = bytearray()

        def add_view(arr: np.ndarray, target: int) -> int:
            while len(buf) % 4:
                buf.append(0)
            off = len(buf)
            b = np.ascontiguousarray(arr).tobytes()
            buf.extend(b)
            views.append({"buffer": 0, "byteOffset": off, "byteLength": len(b), "target": target})
            return len(views) - 1

        views: list[dict] = []
        v_pos = add_view(pos.astype("<f4"), 34962)
        v_nrm = add_view(nrm.astype("<f4"), 34962)
        v_idx = add_view(idx.astype("<u2"), 34963)
        js = {
            "asset": {"version": "2.0"},
            "scene": 0,
            "scenes": [{"nodes": [root_idx]}],
            "nodes": nodes,
            "meshes": [
                {
                    "name": "wpn_mesh",
                    "primitives": [{"attributes": {"POSITION": 0, "NORMAL": 1}, "indices": 2, "mode": 4}],
                }
            ],
            "accessors": [
                {
                    "bufferView": v_pos,
                    "componentType": 5126,
                    "count": len(pos),
                    "type": "VEC3",
                    "min": pos.min(axis=0).tolist(),
                    "max": pos.max(axis=0).tolist(),
                },
                {"bufferView": v_nrm, "componentType": 5126, "count": len(nrm), "type": "VEC3"},
                {"bufferView": v_idx, "componentType": 5123, "count": len(idx), "type": "SCALAR"},
            ],
            "bufferViews": views,
            "buffers": [{"byteLength": len(buf)}],
        }
        write_glb(path, js, buf)

    def test_weapon_mount_bakes_mirror_z_and_keeps_positive_det(self):
        from parse.glb_merge import GlbMerger

        # Triangle on +Z face in Dagor LH space: raw indices are CW (smooth_normals points along -Z,
        # which becomes outward -Z CCW after Z -> -Z reflection via det(S)*S^-T = (-nx, -ny, +nz))
        pos = np.array([[0.0, 0.0, 1.0], [0.0, 1.0, 1.0], [1.0, 0.0, 1.0]], dtype=np.float32)
        nrm = np.array([[0.0, 0.0, -1.0]] * 3, dtype=np.float32)  # exact smooth_normals(pos, idx)
        idx = np.array([0, 1, 2], dtype=np.uint16)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            # Vehicle GLB: wt_mirror_z (det -1) -> emitter_pos (det -1, so world_det = +1)
            #              and emitter_neg (det +1, so world_det = -1)
            veh_glb = tmp_p / "veh.glb"
            self._write_min_glb(
                veh_glb,
                nodes=[
                    {"name": "wt_mirror_z", "scale": [1.0, 1.0, -1.0], "children": [1, 2]},
                    {"name": "emitter_pos", "scale": [-1.0, 1.0, 1.0]},
                    {"name": "emitter_neg", "scale": [1.0, 1.0, 1.0]},
                ],
                root_idx=0,
                pos=pos,
                nrm=nrm,
                idx=idx,
            )

            # Case 1 weapon: wt_mirror_z -> child (det +1, translation [1, 2, 3]) -> mesh
            wpn1_glb = tmp_p / "wpn1.glb"
            self._write_min_glb(
                wpn1_glb,
                nodes=[
                    {"name": "wt_mirror_z", "scale": [1.0, 1.0, -1.0], "children": [1]},
                    {"name": "body", "mesh": 0, "translation": [1.0, 2.0, 3.0]},
                ],
                root_idx=0,
                pos=pos,
                nrm=nrm,
                idx=idx,
            )

            # Case 2 weapon/pylon: wt_mirror_z -> 3dsMax-style bone (det -1) -> mesh
            wpn2_glb = tmp_p / "wpn2.glb"
            self._write_min_glb(
                wpn2_glb,
                nodes=[
                    {"name": "wt_mirror_z", "scale": [1.0, 1.0, -1.0], "children": [1]},
                    {"name": "pylon_root", "mesh": 0, "scale": [-1.0, 1.0, 1.0], "translation": [0.0, 0.0, 2.0]},
                ],
                root_idx=0,
                pos=pos,
                nrm=nrm,
                idx=idx,
            )

            merger = GlbMerger(veh_glb, say=lambda _s: None)
            m1 = merger.load_model(wpn1_glb, "wpn1")
            m2 = merger.load_model(wpn2_glb, "wpn2")
            self.assertTrue(m1.has_mirror_root)
            self.assertTrue(m2.has_mirror_root)

            res1 = merger.instance(m1, merger.find_node("emitter_pos"), "slot1/wpn1")
            res2 = merger.instance(m2, merger.find_node("emitter_pos"), "slot2/wpn2")
            res3 = merger.instance(m1, merger.find_node("emitter_neg"), "slot3/wpn1")

            # Case 1 under emitter_pos: world_det == +1, translation Z negated, vertex & normal Z negated
            n1 = merger.js["nodes"][res1["body"]]
            self.assertGreater(merger._world_det(res1["body"]), 0.0)
            self.assertEqual(n1["translation"], [1.0, 2.0, -3.0])
            pr1 = merger.js["meshes"][n1["mesh"]]["primitives"][0]
            acc_p = merger.js["accessors"][pr1["attributes"]["POSITION"]]
            bv_p = merger.js["bufferViews"][acc_p["bufferView"]]
            p_out = np.frombuffer(
                merger.bin[bv_p["byteOffset"] : bv_p["byteOffset"] + bv_p["byteLength"]], dtype="<f4"
            ).reshape(-1, 3)
            self.assertTrue(np.allclose(p_out[:, 2], -1.0))
            acc_n = merger.js["accessors"][pr1["attributes"]["NORMAL"]]
            bv_n = merger.js["bufferViews"][acc_n["bufferView"]]
            n_out = np.frombuffer(
                merger.bin[bv_n["byteOffset"] : bv_n["byteOffset"] + bv_n["byteLength"]], dtype="<f4"
            ).reshape(-1, 3)
            self.assertTrue(np.allclose(n_out[:, 2], -1.0))
            # Check outward CCW normal of reflected triangle: (v1-v0)x(v2-v0) points along -Z (same as n_out!)
            fn = np.cross(p_out[1] - p_out[0], p_out[2] - p_out[0])
            self.assertGreater(float(np.dot(fn, n_out[0])), 0.0)

            # Case 2 under emitter_pos: wt_mirror_z absorbed into det=-1 bone -> world_det == +1, mesh untouched
            n2 = merger.js["nodes"][res2["pylon_root"]]
            self.assertGreater(merger._world_det(res2["pylon_root"]), 0.0)
            self.assertAlmostEqual(n2["translation"][2], -2.0, places=5)
            pr2 = merger.js["meshes"][n2["mesh"]]["primitives"][0]
            acc_p2 = merger.js["accessors"][pr2["attributes"]["POSITION"]]
            bv_p2 = merger.js["bufferViews"][acc_p2["bufferView"]]
            p_out2 = np.frombuffer(
                merger.bin[bv_p2["byteOffset"] : bv_p2["byteOffset"] + bv_p2["byteLength"]], dtype="<f4"
            ).reshape(-1, 3)
            self.assertTrue(np.allclose(p_out2[:, 2], 1.0))

            # Case 1 under emitter_neg: unwrapped without extra Z flip (parent already carries -1 reflection)
            n3 = merger.js["nodes"][res3["body"]]
            self.assertEqual(n3["translation"], [1.0, 2.0, 3.0])

    def test_uv_island_normalization_and_substance_plugin_glass_embedded(self):
        import importlib.util
        from parse.gltf_conv import normalize_uv_islands
        from parse.a2d_anim import write_glb
        from parse.glb_merge import GlbMerger

        # Two disconnected triangles: one at V in [-0.8, -0.2], one at U in [1.1, 1.9]
        uvs = np.array(
            [
                [0.2, -0.8], [0.8, -0.8], [0.5, -0.2],
                [1.1, 0.1], [1.9, 0.1], [1.5, 0.9],
            ],
            dtype=np.float32,
        )
        tris = np.array([[0, 1, 2], [3, 4, 5]], dtype=np.int64)
        norm = normalize_uv_islands(uvs, tris)
        self.assertGreaterEqual(float(norm.min()), 0.0)
        self.assertLessEqual(float(norm.max()), 1.0)
        self.assertTrue(np.allclose(norm[:3, 1], [0.2, 0.2, 0.8]))
        self.assertTrue(np.allclose(norm[3:, 0], [0.1, 0.9, 0.5]))

        # Test Substance plugin parsing of embedded bufferView weapon texture + untextured BLEND glass + alpha extract
        spec = importlib.util.spec_from_file_location(
            "wt_substance_plugin", ROOT / "Addons" / "Substance" / "wt_substance_plugin.py"
        )
        sp_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sp_mod)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            # Create a small RGBA PNG with alpha=64 to verify embedded extraction & true alpha extraction
            png_p = tmp_p / "missile_c.png"
            arr = np.full((4, 4, 4), [200, 100, 50, 64], dtype=np.uint8)
            Image.fromarray(arr, "RGBA").save(png_p)
            png_bytes = png_p.read_bytes()

            glb_p = tmp_p / "sample.glb"
            js = {
                "asset": {"version": "2.0"},
                "scene": 0,
                "scenes": [{"nodes": []}],
                "nodes": [],
                "meshes": [],
                "images": [{"bufferView": 0, "mimeType": "image/png", "name": "missile_c.png"}],
                "textures": [{"source": 0}],
                "materials": [
                    {
                        "name": "su_kh38_ml_missile_c",
                        "alphaMode": "BLEND",
                        "pbrMetallicRoughness": {"baseColorTexture": {"index": 0}},
                    },
                    {
                        "name": "dynamic_glass_chrome",
                        "alphaMode": "BLEND",
                        "pbrMetallicRoughness": {
                            "baseColorFactor": [0.477, 0.604, 0.711, 0.16],
                            "roughnessFactor": 0.05,
                            "metallicFactor": 0.0,
                        },
                    },
                ],
                "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(png_bytes)}],
                "buffers": [{"byteLength": len(png_bytes)}],
            }
            write_glb(glb_p, js, bytearray(png_bytes))

            mats = sp_mod.parse_glb_materials(glb_p)
            self.assertIn("su_kh38_ml_missile_c", mats)
            self.assertIn("dynamic_glass_chrome", mats)

            work = tmp_p / "work"
            ext_p = sp_mod.materialize_tex_ref(mats["su_kh38_ml_missile_c"]["baseColor"], work)
            self.assertIsNotNone(ext_p)
            self.assertTrue(ext_p.is_file())
            alpha_p = sp_mod.extract_alpha_channel_png(ext_p, work)
            self.assertIsNotNone(alpha_p)
            self.assertEqual(int(np.asarray(Image.open(alpha_p))[0, 0]), 64)

            g = mats["dynamic_glass_chrome"]
            self.assertEqual(g["alpha_mode"], "BLEND")
            self.assertAlmostEqual(g["alpha_factor"], 0.16, places=3)
            self.assertAlmostEqual(g["roughness_factor"], 0.05, places=3)
            self.assertTrue(g["is_glass"])

            # Verify GlbMerger copies external weapon texture + raw sibling DDS and deduplicates identical glass
            veh_dir = tmp_p / "veh"
            wpn_dir = tmp_p / "wpn"
            (veh_dir / "textures").mkdir(parents=True)
            (wpn_dir / "textures" / "converted").mkdir(parents=True)
            (wpn_dir / "textures" / "wpn_c.dds").write_bytes(b"DDS_FAKE_C")
            (wpn_dir / "textures" / "wpn_n.dds").write_bytes(b"DDS_FAKE_N")
            (wpn_dir / "textures" / "converted" / "wpn_n_gltf.png").write_bytes(png_bytes)

            veh_glb = veh_dir / "veh.glb"
            wpn_glb = wpn_dir / "wpn.glb"
            glass_mat = {
                "name": "dynamic_glass_chrome",
                "alphaMode": "BLEND",
                "pbrMetallicRoughness": {"baseColorFactor": [0.5, 0.6, 0.7, 0.2]},
            }
            write_glb(veh_glb, {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": []}], "nodes": [], "materials": [glass_mat], "buffers": [{"byteLength": 0}]}, bytearray())
            write_glb(
                wpn_glb,
                {
                    "asset": {"version": "2.0"},
                    "scene": 0,
                    "scenes": [{"nodes": []}],
                    "nodes": [],
                    "images": [
                        {"uri": "textures/wpn_c.dds"},
                        {"uri": "textures/converted/wpn_n_gltf.png"},
                    ],
                    "textures": [{"source": 0}, {"source": 1}],
                    "materials": [
                        glass_mat,
                        {
                            "name": "wpn_mat",
                            "pbrMetallicRoughness": {"baseColorTexture": {"index": 0}},
                            "normalTexture": {"index": 1},
                        },
                    ],
                    "buffers": [{"byteLength": 0}],
                },
                bytearray(),
            )
            merger = GlbMerger(veh_glb, say=lambda _s: None)
            merger.load_model(wpn_glb, "wpn")
            # Identical glass_mat must be deduplicated (2 materials total, not 3)
            self.assertEqual(len(merger.js["materials"]), 2)
            # External weapon textures + raw wpn_n.dds must be copied into veh/textures/
            self.assertTrue((veh_dir / "textures" / "wpn_c.dds").is_file())
            self.assertTrue((veh_dir / "textures" / "wpn_n.dds").is_file())
            self.assertTrue((veh_dir / "textures" / "converted" / "wpn_n_gltf.png").is_file())

    def test_substance_plugin_glb_animation_poser(self):
        import importlib.util
        import math
        from parse.a2d_anim import write_glb

        spec = importlib.util.spec_from_file_location(
            "wt_substance_plugin", ROOT / "Addons" / "Substance" / "wt_substance_plugin.py"
        )
        sp_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sp_mod)

        times = np.array([0.0, 1.0], dtype="<f4")
        trans = np.array([[0.0, 0.0, 0.0], [0.0, 2.0, 0.0]], dtype="<f4")
        # 0 deg -> 90 deg around Y
        s45 = math.sin(math.pi / 4.0)
        rots = np.array([[0.0, 0.0, 0.0, 1.0], [0.0, s45, 0.0, s45]], dtype="<f4")
        buf = bytearray()
        views = []
        for arr in (times, trans, rots):
            off = len(buf)
            b = arr.tobytes()
            buf.extend(b)
            views.append({"buffer": 0, "byteOffset": off, "byteLength": len(b)})

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "jet.glb"
            out = Path(tmp) / "jet_posed.glb"
            js = {
                "asset": {"version": "2.0"},
                "scene": 0,
                "scenes": [{"nodes": [0]}],
                "nodes": [
                    {"name": "blister", "translation": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0, 1.0]},
                ],
                "materials": [{"name": "mig_35_c", "pbrMetallicRoughness": {"baseColorFactor": [1, 1, 1, 1]}}],
                "accessors": [
                    {"bufferView": 0, "componentType": 5126, "count": 2, "type": "SCALAR"},
                    {"bufferView": 1, "componentType": 5126, "count": 2, "type": "VEC3"},
                    {"bufferView": 2, "componentType": 5126, "count": 2, "type": "VEC4"},
                ],
                "bufferViews": views,
                "buffers": [{"byteLength": len(buf)}],
                "animations": [
                    {
                        "name": "blister",
                        "samplers": [
                            {"input": 0, "output": 1, "interpolation": "LINEAR"},
                            {"input": 0, "output": 2, "interpolation": "LINEAR"},
                        ],
                        "channels": [
                            {"sampler": 0, "target": {"node": 0, "path": "translation"}},
                            {"sampler": 1, "target": {"node": 0, "path": "rotation"}},
                        ],
                    }
                ],
            }
            write_glb(src, js, buf)
            data = sp_mod.parse_glb_animations(src)
            self.assertIsNotNone(data)
            self.assertEqual([c["label"] for c in data["clips"]], ["Canopy / Cockpit"])

            sp_mod.build_posed_glb(data, {"blister": 0.5}, out)
            import struct as _st, json as _js
            raw = out.read_bytes()
            jl = _st.unpack_from("<I", raw, 12)[0]
            pjs = _js.loads(raw[20 : 20 + jl])
            self.assertNotIn("animations", pjs)
            self.assertEqual(pjs["materials"][0]["name"], "mig_35_c")
            self.assertTrue(np.allclose(pjs["nodes"][0]["translation"], [0.0, 1.0, 0.0], atol=1e-4))
            # Halfway SLERP between 0 deg and 90 deg around Y = 45 deg -> sin(22.5 deg)
            s22 = math.sin(math.pi / 8.0)
            c22 = math.cos(math.pi / 8.0)
            self.assertTrue(np.allclose(pjs["nodes"][0]["rotation"], [0.0, s22, 0.0, c22], atol=1e-4))

    def test_skinned_mesh_negative_ibm_normals_outward(self):
        from types import SimpleNamespace
        from pygltflib import GLTF2
        from parse.gltf_conv import export_model_to_gltf

        # CW unit cube in model-root space (negative signed volume, matching raw Dagor skinned meshes)
        verts = np.array([
            [0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0],
            [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1],
        ], dtype=np.float32)
        # CW faces when viewed from outside (so e1 x e2 points INWARD in model space)
        faces = [
            (0, 1, 2), (0, 2, 3),  # z=0: normal +z (inward)
            (4, 6, 5), (4, 7, 6),  # z=1: normal -z (inward)
            (0, 5, 1), (0, 4, 5),  # y=0: normal +y (inward)
            (3, 2, 6), (3, 6, 7),  # y=1: normal -y (inward)
            (0, 3, 7), (0, 7, 4),  # x=0: normal +x (inward)
            (1, 5, 6), (1, 6, 2),  # x=1: normal -x (inward)
        ]
        uvs = np.zeros((len(verts), 2), dtype=np.float32)

        def _make_fake_model(root_scale_z: float):
            class _FakeObj:
                name = "gun_mask"
                skinned = True
                skin_bones = ["bone_a", "bone_b"]
                materials = {}
                material_ids = {}
                def __init__(self):
                    self.faces = faces

            class _FakeModel:
                name = "mmpm_test"
                exportName = "mmpm_test"
                materials = []
                _Model__vertices = verts
                _Model__uvs = uvs
                def __iter__(self):
                    return iter([_FakeObj()])
                def getSkinDataForVerts(self, uniq):
                    j = np.zeros((len(uniq), 4), dtype=np.int32)
                    w = np.zeros((len(uniq), 4), dtype=np.float32)
                    j[:, 0] = 0
                    j[:, 1] = 1
                    w[:, 0] = 0.5
                    w[:, 1] = 0.5
                    return j, w

            # Skeleton: @root -> root (det = root_scale_z) -> bone_a, bone_b
            eye = np.eye(4, dtype=np.float64)
            root_tm = np.diag([1.0, 1.0, root_scale_z, 1.0])
            n0 = SimpleNamespace(name="@root", parent=None, tm=eye, wtm=eye)
            n1 = SimpleNamespace(name="root", parent=n0, tm=root_tm, wtm=root_tm)
            n2 = SimpleNamespace(name="bone_a", parent=n1, tm=eye, wtm=root_tm)
            n3 = SimpleNamespace(name="bone_b", parent=n1, tm=eye, wtm=root_tm)
            mdl = _FakeModel()
            mdl.skeleton = SimpleNamespace(getNodes=lambda: [n0, n1, n2, n3])
            return mdl

        def _extract_normals(glb_path: Path):
            gltf = GLTF2().load(str(glb_path))
            blob = gltf.binary_blob()
            prim = gltf.meshes[0].primitives[0]
            acc = gltf.accessors[prim.attributes.NORMAL]
            bv = gltf.bufferViews[acc.bufferView]
            off = (bv.byteOffset or 0) + (acc.byteOffset or 0)
            n = np.frombuffer(blob, dtype="<f4", count=acc.count * 3, offset=off).reshape(-1, 3)
            p_acc = gltf.accessors[prim.attributes.POSITION]
            p_bv = gltf.bufferViews[p_acc.bufferView]
            p_off = (p_bv.byteOffset or 0) + (p_acc.byteOffset or 0)
            p = np.frombuffer(blob, dtype="<f4", count=p_acc.count * 3, offset=p_off).reshape(-1, 3)
            return p, n

        for root_sz, expect_outward_sign in ((-1.0, +1.0), (+1.0, -1.0)):
            with tempfile.TemporaryDirectory() as tmp:
                mdl = _make_fake_model(root_sz)
                export_model_to_gltf(
                    mdl,
                    str(tmp),
                    export_textures=False,
                    animated_bones={"bone_a", "bone_b"},
                )
                glbs = list(Path(tmp).glob("*.glb"))
                self.assertEqual(len(glbs), 1)
                p, n = _extract_normals(glbs[0])
                # Outward vector from cube center (0.5, 0.5, 0.5)
                outward = p - np.array([0.5, 0.5, 0.5], dtype=np.float32)
                mean_dot = float(np.mean(np.sum(outward * n, axis=1)))
                # det(IBM) < 0 (root_sz=-1.0) negates CW normals so they point OUTWARD (+);
                # det(IBM) > 0 (root_sz=+1.0) leaves CW normals un-negated (-).
                if expect_outward_sign > 0:
                    self.assertGreater(mean_dot, 0.5, f"Expected outward normals for det(IBM)<0, got {mean_dot}")
                else:
                    self.assertLess(mean_dot, -0.5, f"Expected un-flipped normals for det(IBM)>0, got {mean_dot}")


if __name__ == "__main__":
    unittest.main()
