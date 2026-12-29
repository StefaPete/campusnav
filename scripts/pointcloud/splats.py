"""Furniture as splats (Round 18): every point of a tile becomes a small soft disc that lies in the surface of its neighbours, as large as the gap to
them. Its place, size and direction come from the laser points alone; nothing is trained. js/splats.js draws them."""
import numpy as np
from scipy.spatial import cKDTree

STEP = 200_000
SIZES = 15  # half axes: 0.1 x 16 ** (k / SIZES) of the level's spacing, k = 0 .. SIZES


def shapes(p, gap, near=10):
    """Per point: three half axes (k, see SIZES: across the surface, short, long), the surface's normal (clockwise from north in 256 parts, up from the
    horizon in 63 steps to 90 degrees) and the long axis in the surface (16 parts of 180 degrees, 0: level)."""
    n = len(p)
    if n < 4:
        return np.tile(np.uint8([8, 8, 8]), (n, 1)), np.zeros(n, np.uint8), np.full(n, 63, np.uint8), np.zeros(n, np.uint8)
    d, i = cKDTree(p).query(p, min(near, n), workers=-1)
    size, normal, long = np.empty((n, 3), np.float32), np.empty((n, 3), np.float32), np.empty((n, 3), np.float32)
    for a in range(0, n, STEP):
        s = slice(a, a + STEP)
        w = (d[s] < 3.2 * gap)[..., None]
        w[:, :4] = True
        x = p[i[s]].astype(np.float32)
        x = (x - (x * w).sum(1, keepdims=True) / w.sum(1, keepdims=True)) * w
        e, v = np.linalg.eigh(np.einsum('nki,nkj->nij', x, x) / w.sum(1)[:, None])
        size[s], normal[s], long[s] = np.sqrt(np.maximum(e, 1e-10)), v[:, :, 0], v[:, :, 2]
    apart = np.clip(d[:, 1:5].mean(1), 0.7 * gap, 2.2 * gap)
    size = np.stack([np.clip(0.6 * size[:, 0], 0.1 * gap, 0.5 * apart), np.clip(size[:, 1], 0.3 * apart, 0.62 * apart), np.clip(size[:, 2], 0.5 * apart, 0.7 * apart)], 1)
    k = np.clip(np.round(np.log(size / gap / 0.1) / np.log(16) * SIZES), 0, SIZES).astype(np.uint8)
    normal *= np.where(normal[:, 2] < 0, -1, 1)[:, None]
    az = np.round(np.arctan2(normal[:, 0], normal[:, 1]) / (2 * np.pi) * 256).astype(np.int64) % 256
    el = np.clip(np.round(np.arcsin(np.clip(normal[:, 2], 0, 1)) / (np.pi / 2) * 63), 0, 63).astype(np.uint8)
    level, up = axes(az, el)[1:]
    turn = np.round(np.arctan2((long * up).sum(1), (long * level).sum(1)) / np.pi * 16).astype(np.int64) % 16
    turn[k[:, 2] - k[:, 1].astype(int) < 2] = 0  # nearly round
    return k, az.astype(np.uint8), el, turn.astype(np.uint8)


def axes(az, el):
    """The normal and two directions in the surface (level, upwards), as js/splats.js has them."""
    a, e = np.asarray(az) / 256 * 2 * np.pi, np.asarray(el) / 63 * np.pi / 2
    n = np.stack([np.sin(a) * np.cos(e), np.cos(a) * np.cos(e), np.sin(e)], 1)
    level = np.stack([np.cos(a), -np.sin(a), 0 * a], 1)
    return n, level, np.cross(n, level)


def columns(p, gap):
    """The four bytes a splat has more than a point."""
    k, az, el, turn = shapes(p, gap)
    return [k[:, 0] | k[:, 1] << 4, k[:, 2] | turn << 4, az, el]
