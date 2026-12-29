"""Points for the photo view as a pyramid of tiles (Round 17). Every level stands alone: a point is the mean of the points in its little cube, in place
and colour, so the view has no grain at any zoom, and only one level is drawn at a place. js/cloud.js reads the files (unpackTile)."""
import gzip

import numpy as np

from splats import columns

PARTS = 6  # positions are stored in sixths of the level's spacing
LEAF = 33  # mark of a point: 0 seen from all sides, 1..32 upright surface facing there (clockwise from north), 33 leaves


def morton(a, b, c):
    r = np.zeros(len(a), np.uint64)
    for bit in range(16):
        for j, v in enumerate((a, b, c)):
            r |= ((v.astype(np.uint64) >> np.uint64(bit)) & np.uint64(1)) << np.uint64(3 * bit + j)
    return r


def cubes(p, c, mark, gap, w=None):
    """One point per cube of the size gap: mean place and colour, the most frequent mark; number of points it stands for."""
    k = np.floor((p - p.min(0)) / gap).astype(np.int64)
    n = k.max(0) + 1
    key = ((k[:, 0] * n[1] + k[:, 1]) * n[2] + k[:, 2]) * 64 + mark
    del k
    o = np.argsort(key, kind='stable')
    key, w = key[o], (np.ones(len(p), np.float32) if w is None else w)[o]
    part = np.flatnonzero(np.r_[True, key[1:] != key[:-1]])  # same cube, same mark
    many = np.add.reduceat(w, part)
    cube = key[part] >> 6
    first = np.flatnonzero(np.r_[True, cube[1:] != cube[:-1]])
    best = np.lexsort((-many, cube))[first]
    sums = np.add.reduceat(many, first)
    mean = lambda v: np.add.reduceat(np.add.reduceat(v[o] * w, part), first) / sums
    q = np.stack([mean(p[:, a].astype(np.float64)) for a in range(3)], 1).astype(np.float32)
    r = np.stack([mean(c[:, a].astype(np.float32)) for a in range(3)], 1)
    return q, np.clip(np.round(r), 0, 255).astype(np.uint8), (key[part][best] & 63).astype(np.uint8), sums.astype(np.float32)


def zigzag(v):
    v = np.diff(v.astype(np.int32), prepend=0)
    return ((v << 1) ^ (v >> 31)).astype(np.uint32)


def pack(q, rgb, mark, more=()):
    """q: whole numbers >= 0. Columns, each value as its difference to the point before: x, y, z as low and high bytes, green, red - green,
    blue - green (6 bit), then the marks and more columns as they are; gzip."""
    o = np.argsort(morton(*q.T), kind='stable')
    cols = [b for v in q[o].T for z in (zigzag(v),) for b in ((z & 255).astype(np.uint8), (z >> 8).astype(np.uint8))]
    r, g, b = (rgb[o] >> 2).astype(np.int32).T
    cols += [zigzag(v).astype(np.uint8) for v in (g, r - g, b - g)]
    return gzip.compress(np.concatenate([*cols, mark[o], *(v[o] for v in more)]).tobytes(), 9, mtime=0)


def write(level, p, c, mark, z0, cfg, out, splats=False):
    """p: points at the finest spacing, z0: their lowest height. cfg lod_m: spacing per level, coarse first; tile_m: size of its tiles, equal or half
    from level to level. splats: see splats.py. Returns the level's part of the manifest."""
    tiles, w = [], None
    for l in range(len(cfg['lod_m']) - 1, -1, -1):
        gap, t = cfg['lod_m'][l], cfg['tile_m'][l]
        if l < len(cfg['lod_m']) - 1:
            p, c, mark, w = cubes(p, c, mark, gap, w)
        more = columns(p, gap) if splats else []
        ij = np.floor(p[:, :2] / t).astype(np.int32)
        o = np.lexsort((ij[:, 1], ij[:, 0]))
        cut = np.flatnonzero(np.r_[True, (np.diff(ij[o], axis=0) != 0).any(1), True])
        for a, b in zip(cut, cut[1:]):
            k = o[a:b]
            i, j = ij[k[0]]
            q = np.clip(np.round((p[k] - np.float64([i * t, j * t, z0])) * PARTS / gap), 0, 65535).astype(np.int64)
            data, f = pack(q, c[k], mark[k], [v[k] for v in more]), f'L{level}_{l}_{i}_{j}.bin'
            (out / f).write_bytes(data)
            tiles.append({'f': f, 'lod': l, 'x': int(i * t), 'y': int(j * t), 'z': round(float(p[k, 2].max()), 2), 'n': len(k), 'bytes': len(data)})
    return {'z0': z0, 'parts': PARTS, 'lod_m': cfg['lod_m'], 'tile_m': cfg['tile_m'], 'tiles': tiles[::-1], **({'splats': True} if splats else {})}
