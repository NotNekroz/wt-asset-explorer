"""Reconstruct area-weighted vertex normals without welding UV or hard-edge splits."""
import numpy as np


def smooth_normals(vertices, indices):
    v = np.asarray(vertices, dtype=np.float64)
    faces = np.asarray(indices, dtype=np.int64).reshape(-1, 3)
    tri = v[faces]
    cross = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    cross[~np.isfinite(cross).all(axis=1)] = 0
    sums = np.zeros_like(v)
    np.add.at(sums, faces.ravel(), np.repeat(cross, 3, axis=0))
    length = np.linalg.norm(sums, axis=1)
    good = np.isfinite(length) & (length > 1e-30)
    sums[good] /= length[good, None]
    sums[~good] = (0., 0., 1.)
    return np.ascontiguousarray(sums, dtype='<f4')
