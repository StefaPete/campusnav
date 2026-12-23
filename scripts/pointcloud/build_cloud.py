"""Coloured point cloud (.laz) of an indoor building -> web files for the photo view and the camera window (Round 16).

1 read, transform to the work CRS, merge points closer than full_voxel_m; 2 measure the floor heights; 3 align to the app's floor plan
(shift and turn, reported); 4 keep only the public rooms (keep_categories); 5 photo view: point tiles in levels of detail and a floor
photo; 6 camera window: panoramas with depth along the walking network; 7 manifest.json and a report.
Usage: python scripts/pointcloud/build_cloud.py [--raw DIR] [--out DIR] [--synthetic] [--no-panos]
"""
import argparse
import gzip
import json
import math
import shutil
import sys
import time
from pathlib import Path

import laspy
import numpy as np
from numba import njit
from PIL import Image
from pyproj import CRS, Transformer
from scipy import ndimage
from scipy.spatial import cKDTree
from shapely import contains_xy, prepare
from shapely.geometry import LineString

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I leaves the script's folder out
from common import ROOT, Frame, keep_zone, load_config, load_plan

Z_LO, Z_SPAN = -0.5, 5.0  # tiles: height over the floor in 16 bit
T0 = time.time()


def log(*a):
    print(f'[{time.time() - T0:6.1f} s]', *a, flush=True)


def thin(p, c, w, voxel):
    """One point per voxel: mean position and colour, weighted by the number of merged points."""
    k = np.floor((p - p.min(0)) / voxel).astype(np.int64)
    n = k.max(0) + 1
    key = (k[:, 0] * n[1] + k[:, 1]) * n[2] + k[:, 2]
    _, inv = np.unique(key, return_inverse=True)
    sw = np.bincount(inv, w)
    mean = lambda v: np.bincount(inv, v * w) / sw
    return np.stack([mean(v) for v in p.T], 1), np.stack([mean(v) for v in c.T], 1), sw


# ---------- reading ----------
def read_scan(files, cfg):
    P, C, W = [], [], []
    total = 0
    for f in files:
        with laspy.open(f) as r:
            crs = r.header.parse_crs()
            tr = None
            if crs is None:
                log(f'{f.name}: no CRS in the file, {cfg["work_crs"]} assumed')
            elif CRS(crs).to_2d() != CRS.from_user_input(cfg['work_crs']):
                tr = Transformer.from_crs(CRS(crs).to_2d(), cfg['work_crs'], always_xy=True)
            if 'red' not in r.header.point_format.dimension_names:
                raise SystemExit(f'{f.name}: no colour (RGB) in the file. Export the cloud with colour.')
            for ch in r.chunk_iterator(8_000_000):
                total += len(ch)
                x, y = np.asarray(ch.x), np.asarray(ch.y)
                if tr:
                    x, y = tr.transform(x, y)
                rgb = np.stack([np.asarray(ch.red), np.asarray(ch.green), np.asarray(ch.blue)], 1).astype(np.float32)
                p, c, w = thin(np.c_[x, y, ch.z], rgb, np.ones(len(x)), cfg['full_voxel_m'])
                P.append(p), C.append(c.astype(np.float32)), W.append(w.astype(np.float32))
    if len(P) > 1:  # merge the chunks in 8 m strips: a large scan does not fit into memory several times
        lo, hi = min(p[:, 0].min() for p in P), max(p[:, 0].max() for p in P)
        out = []
        for a in np.arange(lo, hi + 1e-6, 8.0):
            k = [(p[:, 0] >= a) & (p[:, 0] < a + 8.0) for p in P]
            if any(i.any() for i in k):
                q = thin(*(np.concatenate([v[i] for v, i in zip(V, k)]) for V in (P, C, W)), cfg['full_voxel_m'])
                out.append((q[0], q[1].astype(np.float32)))
        P, C = [o[0] for o in out], [o[1] for o in out]
        del out
    p, c = np.concatenate(P), np.concatenate(C)
    del P, C, W
    if c.max() > 255:
        c = c / 257
    log(f'{total / 1e6:.1f} M points read, {len(p) / 1e6:.1f} M after merging at {cfg["full_voxel_m"] * 100:.1f} cm')
    return p, c.astype(np.float32), total


def floor_heights(z, expected, search):
    """Floor heights measured in the scan: horizontal peaks with walls above them (a ceiling has them below). The scan's heights may be
    off as a whole (ellipsoid instead of AHD, a scanner's own zero): the offset at which most floors fit is found first."""
    st = 0.02
    lo = z.min() - 2
    n = np.bincount(((z - lo) / st).astype(int), minlength=int((z.max() + 2 - lo) / st) + 2).astype(float)
    c = np.r_[0, np.cumsum(n)]
    i = np.arange(len(n))
    span = lambda a, b: c[np.clip(i + b, 0, len(n))] - c[np.clip(i + a, 0, len(n))]
    f = np.where(span(5, 40) > span(-40, -4), n, 0)  # 0.1 .. 0.8 m above against below
    f /= max(1, f.max())
    near = ndimage.maximum_filter1d(f, 31)  # +- 0.3 m
    hs = np.array(list(expected.values()))
    best = (-1, 0.0)
    for dz in np.arange(-60, 60, 0.1):
        k = np.round((hs + dz - lo) / st).astype(int)
        v = np.where((k >= 0) & (k < len(n)), near[np.clip(k, 0, len(n) - 1)], 0)
        best = max(best, (np.minimum(v, 0.35).sum() - 0.01 * abs(dz), dz))
    out = {}
    for level, h in expected.items():
        w = np.abs(lo + (i + 0.5) * st - h - best[1]) <= search / 2
        if w.any() and f[w].max() > 0.004:
            m = lo + (np.flatnonzero(w)[f[w].argmax()] + 0.5) * st
            out[level] = float(np.median(z[np.abs(z - m) < 0.03]))
    return out


# ---------- alignment to the plan ----------
def align(p, floors, walls, cfg, seed=1):
    """2D shift + turn that puts the scan's wall points on the plan's wall faces (point-to-line ICP, all floors together)."""
    src, dst, nrm = [], [], []
    for level, h in floors.items():
        q = p[(p[:, 2] > h + 1.1) & (p[:, 2] < h + 2.0)][:, :2]
        k = np.floor(q / 0.05).astype(np.int64)
        u, inv, n = np.unique(k, axis=0, return_inverse=True, return_counts=True)
        q = np.stack([np.bincount(inv.ravel(), v) / n for v in q.T], 1)[n >= 12]  # upright surfaces: many points over one another
        w = walls[walls.level == level]
        if not len(q) or not len(w):
            continue
        d, m = [], []
        g = w.union_all().boundary
        for ln in getattr(g, 'geoms', [g]):
            c = np.array(ln.coords)
            for a, b in zip(c, c[1:]):
                L = np.hypot(*(b - a))
                if L > 0.02:
                    t = np.arange(0, L, 0.05)[:, None] / L
                    d.append(a + (b - a) * t), m.append(np.tile([(b - a)[1] / L, -(b - a)[0] / L], (len(t), 1)))
        far = np.full((1, 1), level * 1000.0)  # floors never match each other
        src.append(np.c_[q, np.repeat(far, len(q))]), dst.append(np.c_[np.vstack(d), np.repeat(far, sum(map(len, d)))]), nrm.append(np.vstack(m))
    s, d, n = np.vstack(src), np.vstack(dst), np.vstack(nrm)
    o = d[:, :2].mean(0)
    s[:, :2] -= o
    d[:, :2] -= o
    tree = cKDTree(d)
    turn = lambda th: np.array([[math.cos(th), -math.sin(th)], [math.sin(th), math.cos(th)]])
    place = lambda s, th, t: np.c_[s[:, :2] @ turn(th).T + t, s[:, 2]]

    def icp(s, th, t, stages):
        for lim, it in stages:
            for _ in range(it):
                m = place(s, th, t)
                dist, i = tree.query(m, distance_upper_bound=lim)
                k = np.isfinite(dist)
                if k.sum() < 50:
                    return th, t, 0.0, np.inf, 0.0
                q, nn = m[k, :2], n[i[k]]
                A = np.c_[nn, nn[:, 1] * q[:, 0] - nn[:, 0] * q[:, 1]]
                x, *_ = np.linalg.lstsq(A, ((d[i[k], :2] - q) * nn).sum(1), rcond=None)
                th, t = th + x[2], turn(x[2]) @ t + x[:2]
        dist, _ = tree.query(place(s, th, t))
        return th, t, float((dist < 0.12).mean()), float(np.median(dist)), float(np.exp(-(dist / 0.015) ** 2).mean())
    rng = np.random.default_rng(seed)
    sub = s[rng.choice(len(s), min(len(s), 6000), replace=False)]
    best = max((icp(sub, 0.0, np.array([a, b], float), [(1.5, 6), (0.6, 8), (0.25, 8)])
                for a in np.arange(-3, 3.1, 1.5) for b in np.arange(-3, 3.1, 1.5)), key=lambda r: r[2] - 0.03 * np.hypot(*r[1]))
    # (a short test corridor fits anywhere along itself: of equal fits the smallest shift)
    # long walls let the turn settle slightly off: try turns around it, keep the one with most points right on a wall
    sub = s[rng.choice(len(s), min(len(s), 20000), replace=False)]
    best = max((icp(sub, best[0] + math.radians(a), best[1], [(0.15, 2), (0.06, 4), (0.03, 6)]) for a in np.arange(-0.6, 0.61, 0.05)), key=lambda r: r[4])
    th, t, within, med, _ = icp(s, best[0], best[1], [(0.03, 8)])
    shift, deg = float(np.hypot(*t)), math.degrees(th)
    log(f'alignment to the plan: shift {t[0]:+.2f} m east, {t[1]:+.2f} m north, turn {deg:+.3f} deg; '
        f'median wall distance {med * 100:.1f} cm, {within:.0%} of the wall points within 12 cm')
    if np.ptp(s[:, 0]) < 30:
        log('note: only a short stretch was scanned, so its place along the corridor is uncertain by a metre or two; fine for a test')
    if shift > cfg['max_shift_m'] or abs(deg) > cfg['max_turn_deg'] or within < 0.5:
        raise SystemExit('The scan does not fit the floor plan (see the line above). Check its CRS, then max_shift_m / max_turn_deg.')
    p[:, :2] = (p[:, :2] - o) @ turn(th).T + t + o
    return {'dx_m': round(float(t[0]), 3), 'dy_m': round(float(t[1]), 3), 'turn_deg': round(deg, 3), 'origin': [round(float(v), 3) for v in o],
            'median_wall_distance_m': round(med, 3), 'within_12cm': round(within, 3)}


# ---------- photo view ----------
def normals_azimuth(p, eyes):
    """1..255: facing direction of upright surfaces (clockwise from north, towards the nearest viewpoint); 0: not upright."""
    _, i = cKDTree(p).query(p, k=14, workers=-1)
    out = np.zeros(len(p), np.uint8)
    for a in range(0, len(p), 200_000):
        q = p[i[a:a + 200_000]]
        q = q - q.mean(1, keepdims=True)
        _, v = np.linalg.eigh(np.einsum('nki,nkj->nij', q, q))
        n = v[:, :, 0]
        up = np.abs(n[:, 2]) > 0.6
        _, e = eyes.query(p[a:a + 200_000, :2])
        to = eyes.data[e] - p[a:a + 200_000, :2]
        n = n * np.where((n[:, :2] * to).sum(1) < 0, -1, 1)[:, None]
        az = np.mod(np.arctan2(n[:, 0], n[:, 1]), 2 * np.pi) / (2 * np.pi)
        out[a:a + 200_000] = np.where(up, 0, 1 + np.minimum(254, az * 255).astype(np.uint8))
    return out


def lods(p, spacings):
    """Additive levels of detail: each adds the points that fill its finer grid's empty cells."""
    lod = np.full(len(p), 255, np.uint8)
    o = p.min(0)
    for l, s in enumerate(spacings):
        g = (p - o) / s
        k = np.floor(g).astype(np.int64)
        n = k.max(0) + 1
        key = (k[:, 0] * n[1] + k[:, 1]) * n[2] + k[:, 2]
        free = ~np.isin(key, key[lod < 255])
        idx = np.flatnonzero(free)
        d = ((g[idx] - k[idx] - 0.5) ** 2).sum(1)
        order = np.lexsort((d, key[idx]))
        first = np.r_[True, np.diff(key[idx][order]) > 0]
        lod[idx[order[first]]] = l
    return lod


def morton(a, b, c):
    r = np.zeros(len(a), np.uint64)
    for bit in range(16):
        for j, v in enumerate((a, b, c)):
            r |= ((v.astype(np.uint64) >> np.uint64(bit)) & np.uint64(1)) << np.uint64(3 * bit + j)
    return r


def pack(q, rgb, n):
    """Tile file: per column the differences to the point before, x / y / z as low and high bytes; gzip. js/cloud.js unpack()."""
    o = np.argsort(morton(*q.T))
    d = np.diff(q[o].astype(np.int32), axis=0, prepend=0).astype(np.uint16)
    cols = [b for v in d.T for b in ((v & 255).astype(np.uint8), (v >> 8).astype(np.uint8))]
    e = np.diff(np.c_[rgb, n][o].astype(np.int16), axis=0, prepend=0).astype(np.uint8)
    return gzip.compress(np.concatenate(cols + list(e.T)).tobytes(), 9, mtime=0)


def write_tiles(level, p, c, eyes, cfg, out):
    k = (p[:, 2] < cfg['cut_m']) & (np.abs(p[:, 2]) > 0.05)  # the floor is a photo, see floor_photo
    q, c, _ = thin(p[k], c[k], np.ones(int(k.sum())), cfg['lod_m'][-1] * 0.7)
    lod = lods(q, cfg['lod_m'])
    q, c, lod = q[lod < 255], c[lod < 255], lod[lod < 255]
    az = normals_azimuth(q, eyes)
    t = cfg['tile_m']
    ij = np.floor(q[:, :2] / t).astype(int)
    tiles = []
    for l in range(len(cfg['lod_m'])):
        for i, j in np.unique(ij[lod == l], axis=0):
            s = (lod == l) & (ij[:, 0] == i) & (ij[:, 1] == j)
            u = np.c_[(q[s, :2] - [i * t, j * t]) / t, (q[s, 2] - Z_LO) / Z_SPAN]
            b = pack(np.clip(np.round(u * 65535), 0, 65535).astype(np.uint16), np.clip(np.round(c[s]), 0, 255).astype(np.uint8), az[s])
            f = f'L{level}_{l}_{i}_{j}.bin'
            (out / f).write_bytes(b)
            tiles.append({'f': f, 'lod': l, 'x': int(i * t), 'y': int(j * t), 'n': int(s.sum()), 'bytes': len(b)})
    return tiles


def floor_photo(level, p, c, zone, cfg, out):
    s = cfg['ortho_m']
    k = np.abs(p[:, 2]) < 0.05
    if k.sum() < 100:
        return None
    x0, y0 = np.floor(p[k, :2].min(0) / s) * s
    w, h = (np.ceil((p[k, :2].max(0) - [x0, y0]) / s)).astype(int) + 1
    i = (h - 1 - np.floor((p[k, 1] - y0) / s).astype(int)) * w + np.floor((p[k, 0] - x0) / s).astype(int)
    n = np.bincount(i, minlength=w * h).reshape(h, w)
    im = np.stack([np.bincount(i, v, minlength=w * h).reshape(h, w) for v in c[k].T], 2) / np.maximum(1, n)[..., None]
    dist, near = ndimage.distance_transform_edt(n == 0, return_indices=True)
    im = im[near[0], near[1]]
    X, Y = np.meshgrid(x0 + (np.arange(w) + 0.5) * s, y0 + (h - np.arange(h) - 0.5) * s)
    a = (dist * s < 0.35) & contains_xy(zone, X, Y)
    f = f'L{level}_floor.webp'
    Image.fromarray(np.dstack([im, a * 255]).astype(np.uint8)).save(out / f, quality=82, method=6)
    return {'f': f, 'x0': round(float(x0), 3), 'y0': round(float(y0), 3), 'x1': round(float(x0 + w * s), 3), 'y1': round(float(y0 + h * s), 3),
            'bytes': (out / f).stat().st_size}


# ---------- camera window ----------
def viewpoints(level, p, zone, graph, frame, cfg):
    """Places along the walking network, 'step' apart, in the middle of the corridor, each floor stretch seen by one."""
    c = cfg['pano']
    n = np.array([[a, b, l] for a, b, l, *_ in graph['nodes']], float)
    xy = frame.from_lonlat(n[:, 0], n[:, 1])
    cand = []
    for a, b, *_ in graph['edges']:
        if n[a, 2] == n[b, 2] == level:
            m = max(1, int(np.hypot(*(xy[b] - xy[a])) / 0.4))
            cand.append(xy[a] + (xy[b] - xy[a]) * np.linspace(0, 1, m + 1)[:, None])
    if not cand:
        return np.empty((0, 2))
    q = np.unique(np.round(np.vstack(cand), 1), axis=0)
    q = q[contains_xy(zone, q[:, 0], q[:, 1])]
    body = p[(p[:, 2] > 0.4) & (p[:, 2] < 1.9)]
    ground = cKDTree(p[np.abs(p[:, 2]) < 0.05][:, :2])
    clear = np.minimum(cKDTree(body[:, :2]).query(q)[0], 1.6)
    ok = (clear > c['clearance_m']) & (ground.query(q)[0] < 0.1)
    q, clear = q[ok], clear[ok]
    out = []
    for i in np.argsort(-np.round(clear, 1), kind='stable'):
        if all(np.hypot(*(q[i] - o)) >= c['step_m'] or (np.hypot(*(q[i] - o)) > 0.6 and not zone.covers(LineString([q[i], o]))) for o in out):
            out.append(q[i])
    return np.array(out).reshape(-1, 2)


@njit(cache=True, fastmath=True)
def splat(P, C, spacing, rlo, rhi, eye, W, H, up, zb, acc, wt, second):
    """Points at distance rlo..rhi as soft discs on an equirectangular image; first pass depth, second pass colours near that depth."""
    px = W / (2 * np.pi)
    for n in range(P.shape[0]):
        x, y, z = P[n, 0] - eye[0], P[n, 1] - eye[1], P[n, 2] - eye[2]
        r2 = x * x + y * y + z * z
        if r2 < rlo * rlo or r2 >= rhi * rhi or r2 < 0.04:
            continue
        r = np.sqrt(r2)
        el = np.arcsin(z / r)
        v = (up - el) * px
        az = np.arctan2(x, y)
        u = az * px if az >= 0 else (az + 2 * np.pi) * px
        rad = max(0.55, 0.75 * spacing / r * px)
        ce = max(0.2, np.cos(el))
        ru = rad / ce
        for j in range(int(np.floor(v - rad)), int(np.floor(v + rad)) + 1):
            if j < 0 or j >= H:
                continue
            for i in range(int(np.floor(u - ru)), int(np.floor(u + ru)) + 1):
                du, dv = (i + 0.5 - u) / ru, (j + 0.5 - v) / rad
                d2 = du * du + dv * dv
                if d2 > 1.6:
                    continue
                k = i % W
                if not second:
                    if r < zb[j, k]:
                        zb[j, k] = r
                elif r <= zb[j, k] * 1.012 + 0.02:
                    w = np.exp(-2.5 * d2)
                    wt[j, k] += w
                    for b in range(3):
                        acc[j, k, b] += w * C[n, b]


FOG = np.array([206, 210, 213], np.float32)  # where the scan has nothing (cropped rooms, gaps)


def fill(im, w, z):
    """Close small gaps from coarser and coarser averages; what stays empty is plain grey and far away."""
    H, W = w.shape
    lv = [(im * w[..., None], w, np.where(w > 0, z, 0) * w)]
    for _ in range(5):
        a, b, d = lv[-1]
        h, k = a.shape[0] // 2 * 2, a.shape[1] // 2 * 2
        s = lambda v: v[0:h:2, 0:k:2] + v[1:h:2, 0:k:2] + v[0:h:2, 1:k:2] + v[1:h:2, 1:k:2]
        lv.append((s(a), s(b), s(d)))
    out, dep, done = im.copy(), np.where(w > 0, z, 0), w > 0
    for l, (a, b, d) in enumerate(lv[1:], 1):
        ys, xs = np.nonzero(~done)
        y, x = np.minimum(ys >> l, b.shape[0] - 1), np.minimum(xs >> l, b.shape[1] - 1)
        g = b[y, x] > 0
        out[ys[g], xs[g]] = a[y[g], x[g]] / b[y[g], x[g]][:, None]
        dep[ys[g], xs[g]] = d[y[g], x[g]] / b[y[g], x[g]]
        done[ys[g], xs[g]] = True
    out[~done], dep[~done] = FOG, 1e3
    return out, dep


def render_panos(level, p, c, at, cfg, out):
    o = cfg['pano']
    W, up = o['width'], math.radians(o['up_deg'])
    H = int(round(2 * up / (2 * math.pi) * W))
    p = p.astype(np.float32)
    k = np.random.default_rng(3).choice(len(p), min(len(p), 20000), replace=False)
    real = float(np.median(cKDTree(p).query(p[k], k=5)[0][:, 4]))  # what the scan really has, if coarser than the voxels
    sets, one = [(p, c, max(cfg['full_voxel_m'], real))], np.ones(len(p))
    for v in (0.025, 0.05, 0.1):  # far surfaces need fewer points
        a, b, _ = thin(p.astype(float), c, one, v)
        sets.append((a.astype(np.float32), b.astype(np.float32), v))
    ring = [0, 3.5, 7, 14, o['max_range_m']]
    dw = o['depth_width']
    f0 = W // dw
    dh = H // f0
    items, size = [], 0
    for n, (x, y) in enumerate(at):
        eye = np.array([x, y, o['eye_m']], np.float32)
        zb = np.full((H, W), np.inf, np.float32)
        acc, wt = np.zeros((H, W, 3), np.float32), np.zeros((H, W), np.float32)
        for second in (False, True):
            if second:  # pinholes: something far seen through a small gap in something near counts as a gap
                near = ndimage.maximum_filter(ndimage.minimum_filter(zb, 7, mode=('nearest', 'wrap')), 7, mode=('nearest', 'wrap'))
                zb = np.where(zb > 1.15 * near, near, zb).astype(np.float32)
            for (a, b, sp), lo, hi in zip(sets, ring, ring[1:]):
                splat(a, b, sp, lo, hi, eye, W, H, up, zb, acc, wt, second)
        im, dep = fill(acc / np.maximum(wt, 1e-6)[..., None], wt, zb)
        f = f'L{level}_{n:03d}'
        Image.fromarray(np.clip(im, 0, 255).astype(np.uint8)).save(out / f'{f}.jpg', quality=o['quality'], optimize=True, progressive=True)
        d = np.median(dep[:dh * f0, :dw * f0].reshape(dh, f0, dw, f0).swapaxes(1, 2).reshape(dh, dw, -1), 2)
        e = np.log(np.clip(d, 0.3, 60) / 0.3) / math.log(200) * 255  # 0.3 m .. 60 m, 2 % per step
        Image.fromarray(np.round(e).astype(np.uint8)).save(out / f'{f}.png')
        size += (out / f'{f}.jpg').stat().st_size + (out / f'{f}.png').stat().st_size
        # free distance at eye height in 48 directions (dm; 0: nothing scanned there): which places on a route this panorama can show
        band = np.where(dep > 900, 0, dep)[H // 2 - W // 90:H // 2 + W // 90 + 1, :W // 48 * 48].reshape(-1, W // 48 * 48)
        free = [int(min(600, 10 * np.percentile(band[:, a:a + W // 48], 25))) for a in range(0, W // 48 * 48, W // 48)]
        items.append({'f': f, 'x': round(float(x), 2), 'y': round(float(y), 2), 's': free})
    return items, size


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--raw')
    ap.add_argument('--out')
    ap.add_argument('--synthetic', action='store_true', help='mark the output as made-up test data')
    ap.add_argument('--no-panos', action='store_true')
    a = ap.parse_args()
    cfg = load_config()
    raw, out = ROOT / (a.raw or cfg['raw_dir']), ROOT / (a.out or cfg['out_dir'])
    files = sorted([*raw.glob('*.laz'), *raw.glob('*.las')])
    if not files:
        raise SystemExit(f'No .laz or .las file in {raw}')
    rooms, walls, levels, graph = load_plan(cfg)
    frame = Frame(levels['bounds'], cfg['work_crs'])
    p, c, total = read_scan(files, cfg)
    floors = floor_heights(p[:, 2], cfg['floors_ahd'], cfg['floor_search_m'])
    log('floor heights measured:', ', '.join(f'L{k} {v:.2f} m' for k, v in floors.items()) or 'none')
    if not floors:
        raise SystemExit('No floor found: is this the scan of an indoor building?')
    off = np.median([v - cfg['floors_ahd'][k] for k, v in floors.items()])
    if abs(off) > 0.5:
        log(f'note: the scan\'s heights are {off:+.2f} m off the plan\'s AHD heights (another height system?); only heights over each floor are used')
    fit = align(p, floors, walls, cfg)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    man = {'version': 1, 'building': cfg['building'], 'synthetic': a.synthetic, 'anchor': [frame.lon0, frame.lat0], 'kx': frame.kx, 'ky': frame.ky,
           'tile_m': cfg['tile_m'], 'z': [Z_LO, Z_SPAN], 'lod_m': cfg['lod_m'], 'cut_m': cfg['cut_m'],
           'pano': {'eye_m': cfg['pano']['eye_m'], 'up_deg': cfg['pano']['up_deg'], 'step_m': cfg['pano']['step_m'], 'depth': [0.3, 60]}, 'levels': {}}
    order = sorted(floors)
    kept = 0
    for level in order:
        zone = keep_zone(rooms, cfg, level)
        if zone is None:
            continue
        top = floors.get(level + 1, floors[level] + 4.0) - 0.25
        s = np.flatnonzero((p[:, 2] > floors[level] - 0.25) & (p[:, 2] < top))
        prepare(zone)
        s = s[contains_xy(zone, p[s, 0], p[s, 1])]
        if len(s) < 5000:
            log(f'L{level}: {len(s)} points in public rooms, left out')
            continue
        kept += len(s)
        q = np.c_[frame.local(p[s, :2]), p[s, 2] - floors[level]]
        from shapely.affinity import affine_transform
        M, o = frame.M, frame.origin
        loc = lambda g: affine_transform(g, [M[0, 0], M[1, 0], M[0, 1], M[1, 1], M[2, 0] - o @ M[:2, 0], M[2, 1] - o @ M[:2, 1]])
        inner = loc(keep_zone(rooms, cfg, level, 0.08))
        at = viewpoints(level, q, inner, graph, frame, cfg)
        if not len(at):
            log(f'L{level}: no walkable place with scan data, left out')
            continue
        tiles = write_tiles(level, q, c[s], cKDTree(at), cfg, out)
        photo = floor_photo(level, q, c[s], inner, cfg, out)
        e = man['levels'][str(level)] = {'floor_ahd': round(floors[level], 3), 'tiles': tiles, 'floor': photo, 'panos': []}
        log(f'L{level}: {sum(t["n"] for t in tiles) / 1e3:.0f} k points in {len(tiles)} tiles, {sum(t["bytes"] for t in tiles) / 1e6:.1f} MB; '
            f'floor photo {(photo or {}).get("bytes", 0) / 1e6:.1f} MB; {len(at)} viewpoints')
        if not a.no_panos:
            e['panos'], size = render_panos(level, q, c[s], at, cfg, out)
            log(f'L{level}: {len(at)} panoramas, {size / 1e6:.1f} MB')
    (out / 'manifest.json').write_text(json.dumps(man, separators=(',', ':')), encoding='utf-8')
    sizes = [f.stat().st_size for f in out.iterdir()]
    rep = {'files': [f.name for f in files], 'points_read': total, 'points_public': int(kept), 'points_dropped_not_public': int(len(p) - kept),
           'floors_ahd': {k: round(v, 3) for k, v in floors.items()}, 'alignment': fit, 'web_files': len(sizes), 'web_mb': round(sum(sizes) / 1e6, 1),
           'largest_mb': round(max(sizes) / 1e6, 2)}
    raw.joinpath('build_report.json').write_text(json.dumps(rep, indent=1), encoding='utf-8')
    log(f'done: {len(sizes)} files, {rep["web_mb"]} MB, largest {rep["largest_mb"]} MB; report in {raw.name}/build_report.json')


if __name__ == '__main__':
    main()
