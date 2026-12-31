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
            self.assertEqual(out_name, "headlight_glass_c_opaque.png")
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


if __name__ == "__main__":
    unittest.main()
