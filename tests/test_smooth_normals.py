import os
import sys
import tempfile
import unittest

import numpy as np
import pygltflib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "dae_core"))

from parse.smooth_normals import smooth_normals
from parse.gltf_conv import export_model_to_gltf


class _FakeObj:
    def __init__(self, name, faces):
        self.name = name
        self.faces = faces
        self.materials = {}
        self.skinned = False


class _FakeModel:
    def __init__(self, export_name, verts, uvs, objects):
        self.exportName = export_name
        self.skeleton = None
        self.materials = []
        self._verts = verts
        self._uvs = uvs
        self._objects = objects

    def __iter__(self):
        return iter(self._objects)

    def getVertex(self, idx):
        return self._verts[idx]

    def getUV(self, idx):
        return self._uvs[idx]


class TestNormals(unittest.TestCase):
    def test_splits_and_degenerate_face(self):
        v = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 0), (0, 1, 0), (0, 0, 1), (4, 4, 4)]
        n = smooth_normals(v, [0, 1, 2, 3, 4, 5, 6, 6, 6])
        np.testing.assert_allclose(n[:3], [[0, 0, 1]] * 3)
        np.testing.assert_allclose(n[3:6], [[1, 0, 0]] * 3)
        np.testing.assert_allclose(np.linalg.norm(n, axis=1), 1)
        self.assertEqual(n.dtype, np.dtype("<f4"))

    def test_area_weighted_shared_vertex(self):
        v = [(0, 0, 0), (2, 0, 0), (0, 2, 0), (0, 1, 0), (0, 0, 1)]
        n = smooth_normals(v, [0, 1, 2, 0, 3, 4])
        np.testing.assert_allclose(n[0], np.array([1, 0, 4]) / np.sqrt(17), atol=1e-7)

    def test_unused_vertex(self):
        n = smooth_normals([(0, 0, 0), (1, 0, 0), (0, 1, 0), (8, 8, 8)], [0, 1, 2])
        np.testing.assert_allclose(n[3], [0, 0, 1])
        self.assertTrue(n.flags.c_contiguous)

    def test_export_model_to_gltf_writes_normals(self):
        verts = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)]
        uvs = [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)]
        mdl = _FakeModel("tri_test", verts, uvs, [_FakeObj("tri", [(0, 1, 2)])])

        with tempfile.TemporaryDirectory() as tmpdir:
            glb_path = export_model_to_gltf(mdl, tmpdir, export_textures=False)
            gltf = pygltflib.GLTF2.load(str(glb_path))
            blob = gltf.binary_blob()

        prim = gltf.meshes[0].primitives[0]
        self.assertIsNotNone(prim.attributes.POSITION)
        self.assertIsNotNone(prim.attributes.TEXCOORD_0)
        self.assertIsNotNone(prim.attributes.NORMAL)

        pos_acc = gltf.accessors[prim.attributes.POSITION]
        norm_acc = gltf.accessors[prim.attributes.NORMAL]
        self.assertEqual(norm_acc.componentType, pygltflib.FLOAT)
        self.assertEqual(norm_acc.type, "VEC3")
        self.assertEqual(norm_acc.count, pos_acc.count)
        self.assertFalse(norm_acc.min)
        self.assertFalse(norm_acc.max)

        bv = gltf.bufferViews[norm_acc.bufferView]
        start = (bv.byteOffset or 0) + (norm_acc.byteOffset or 0)
        end = start + norm_acc.count * 12
        normals = np.frombuffer(blob[start:end], dtype="<f4").reshape(-1, 3)
        np.testing.assert_allclose(np.linalg.norm(normals, axis=1), 1.0, atol=1e-6)
        np.testing.assert_allclose(normals, [[0.0, 0.0, 1.0]] * 3, atol=1e-6)


if __name__ == "__main__":
    unittest.main()
