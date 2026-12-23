"""A made-up coloured scan of P Building's public areas, to test build_cloud.py and the app before a real scan exists.

Surfaces come from the app's floor plan (rooms, walls, doors); colours, posters, lights and noise are invented. The cloud is written
in true coordinates (the plan's re-anchoring in gis/p_anchor.json undone, 7 cm height offset), so the alignment has work to do.
Usage: python scripts/pointcloud/synthetic.py [--spacing 0.015] [--out gis/plans/P_scan_synthetic]
"""
import argparse
import json
import math
import sys
from pathlib import Path

import geopandas as gpd
import laspy
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from pyproj import CRS
from shapely import contains_xy
from shapely.geometry import LineString, Point
from shapely.ops import unary_union

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I leaves the script's folder out
from common import ROOT, load_config, load_plan

CEIL = 2.7
rng = np.random.default_rng(7)


def hexc(h):
    return np.array([int(h[i:i + 2], 16) for i in (1, 3, 5)], float)


def noise2(x, y, scale, seed=0):  # smooth value noise 0..1
    r = np.random.default_rng(seed)
    g = r.random((257, 257))
    u, v = np.mod(x / scale, 256), np.mod(y / scale, 256)
    i, j = u.astype(int), v.astype(int)
    fu, fv = u - i, v - j
    fu, fv = fu * fu * (3 - 2 * fu), fv * fv * (3 - 2 * fv)
    return (g[i, j] * (1 - fu) * (1 - fv) + g[i + 1, j] * fu * (1 - fv) + g[i, j + 1] * (1 - fu) * fv + g[i + 1, j + 1] * fu * fv)


def grid(poly, s):
    x0, y0, x1, y1 = poly.bounds
    X, Y = np.meshgrid(np.arange(x0, x1, s), np.arange(y0, y1, s))
    x, y = X.ravel() + rng.uniform(-s / 2, s / 2, X.size), Y.ravel() + rng.uniform(-s / 2, s / 2, X.size)
    k = contains_xy(poly, x, y)
    return x[k], y[k]


def lamp(x, y):  # light pools under ceiling panels on a 2.4 m grid
    dx, dy = np.mod(x, 2.4) - 1.2, np.mod(y, 2.4) - 1.2
    return 0.86 + 0.2 * np.exp(-(dx * dx + dy * dy) / 1.1)


def label(text, w, h, fg, bg):
    im = Image.new('RGB', (w * 4, h * 4), bg)
    d = ImageDraw.Draw(im)
    f = ImageFont.load_default(size=int(h * 2.9))
    b = d.textbbox((0, 0), text, font=f)
    d.text(((w * 4 - b[2] - b[0]) / 2, (h * 4 - b[3] - b[1]) / 2), text, fill=fg, font=f)
    return np.asarray(im.resize((w, h), Image.LANCZOS), float)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--spacing', type=float, default=0.015)
    ap.add_argument('--out', default='gis/plans/P_scan_synthetic')
    a = ap.parse_args()
    s, cfg = a.spacing, load_config()
    rooms, walls, _, _ = load_plan(cfg)
    doors = gpd.read_file(ROOT / 'data/doors.geojson').to_crs(cfg['work_crs'])
    anchor = json.loads((ROOT / 'gis/p_anchor.json').read_text(encoding='utf-8'))
    out = ROOT / a.out
    out.mkdir(parents=True, exist_ok=True)
    num = dict(zip(rooms.room_id, rooms.number))
    cat = dict(zip(rooms.room_id, rooms.category))
    for level, z0 in cfg['floors_ahd'].items():
        lr = rooms[rooms.level == level]
        pub = lr[lr.category.isin(['circulation', 'stair'])]
        if not len(pub):
            continue
        zone = unary_union([g.buffer(0.02) for g in pub.geometry]).buffer(-0.02)
        W = walls[walls.level == level].union_all()
        P, C = [], []

        def add(x, y, z, c):
            P.append(np.c_[x, y, z])
            C.append(np.clip(c, 0, 255))

        for _, r in pub.iterrows():
            x, y = grid(r.geometry, s)
            tile = (np.floor(x / 0.5) + np.floor(y / 0.5)) % 2
            foyer, stair = 'FOYER' in str(r['name']), r.category == 'stair'
            base = hexc('#b9b2a4') if foyer else hexc('#5d6f86') if level == 1 else hexc('#7a6a5c')
            c = base * (0.94 + 0.1 * noise2(x, y, 0.05, 1) + (0.03 if foyer else 0.09) * tile)[:, None]
            if foyer:  # stone tiles with joints
                j = (np.mod(x, 0.6) < 0.012) | (np.mod(y, 0.6) < 0.012)
                c[j] *= 0.72
            z = np.zeros(len(x))
            if stair and level < 3:  # one straight flight along the longer side
                bx0, by0, bx1, by1 = r.geometry.bounds
                along = (y - by0) / (by1 - by0) if by1 - by0 > bx1 - bx0 else (x - bx0) / (bx1 - bx0)
                n = 24
                k = np.floor(np.clip(along * 1.15 - 0.08, 0, 0.999) * n)
                z = k / n * 4.0
                c = hexc('#8d8f92') * np.where(np.mod(np.clip(along * 1.15 - 0.08, 0, 0.999) * n, 1) < 0.12, 0.45, 0.95)[:, None]
            c = c * lamp(x, y)[:, None]
            add(x, y, z, c)
            if stair and level < 3:  # risers
                ax, lo, L = (1, by0, by1 - by0) if by1 - by0 > bx1 - bx0 else (0, bx0, bx1 - bx0)
                o0, o1 = (bx0, bx1) if ax else (by0, by1)
                for i in range(1, n):
                    U, V = np.meshgrid(np.arange(o0, o1, s), np.arange(0, 4.0 / n, s))
                    U, V = U.ravel(), V.ravel()
                    A = np.full(len(U), lo + L * (i / n + 0.08) / 1.15)
                    rx, ry = (U, A) if ax else (A, U)
                    k = contains_xy(r.geometry, rx, ry)
                    add(rx[k], ry[k], (i - 1) / n * 4.0 + V[k], np.tile(hexc('#6b6d70'), (int(k.sum()), 1)))
            if not stair:  # ceiling
                x, y = grid(r.geometry, s)
                c = np.tile(hexc('#e9e8e3'), (len(x), 1))
                c[(np.mod(x, 0.6) < 0.02) | (np.mod(y, 0.6) < 0.02)] *= 0.86
                pan = (np.abs(np.mod(x, 2.4) - 1.2) < 0.6) & (np.abs(np.mod(y, 2.4) - 1.2) < 0.3)
                c[pan] = 255
                add(x, y, np.full(len(x), CEIL), c)
        # vertical surfaces along the outline of the public area: walls, door leaves, glazing
        D = doors[doors.level == level]
        lines = zone.boundary.geoms if zone.boundary.geom_type.startswith('Multi') else [zone.boundary]
        for ln in lines:
            L = ln.length
            if L < 0.3:
                continue
            t = np.arange(0, L, s)
            q = np.array([ln.interpolate(v).coords[0] for v in t])
            q2 = np.array([ln.interpolate(min(L, v + 0.01)).coords[0] for v in t])
            d = q2 - q
            d /= np.maximum(1e-9, np.hypot(*d.T))[:, None]
            nrm = np.c_[-d[:, 1], d[:, 0]]
            ins = contains_xy(zone, *(q + nrm * 0.06).T)
            nrm[~ins] *= -1
            near = np.array([W.distance(Point(p)) < 0.14 for p in q[::4]]).repeat(4)[:len(q)]
            door = np.full(len(q), -1)
            if len(D):
                dx = np.array([[g.x, g.y] for g in D.geometry])
                dist = np.hypot(q[:, None, 0] - dx[None, :, 0], q[:, None, 1] - dx[None, :, 1])
                k = dist.argmin(1)
                door = np.where(dist.min(1) < 0.55, k, -1)
            zs = np.arange(0.0, CEIL, s)
            T, Z = np.meshgrid(np.arange(len(q)), zs)
            T, Z = T.ravel(), Z.ravel() + rng.uniform(-s / 2, s / 2, T.size)
            u = t[T]
            c = np.tile(hexc('#e6e2d8'), (len(T), 1)) * (0.97 + 0.05 * noise2(u, Z, 0.4, 3))[:, None]
            band = noise2(u, u * 0, 9.0, 11 + level) > 0.62  # some walls in the feature colour
            c[band] = hexc('#1f6f78' if level == 1 else '#a8482f') * (0.96 + 0.06 * noise2(u[band], Z[band], 0.3, 5))[:, None]
            c[Z < 0.1] = hexc('#3b3b3d')
            for m in np.arange(1.5, L - 1.5, 4.2):  # posters
                w, h0 = 0.42 + 0.25 * rng.random(), 1.15
                k = (np.abs(u - m) < w) & (Z > h0) & (Z < h0 + 0.85)
                if not k.any():
                    continue
                pal = [hexc(v) for v in ('#d9482b', '#2b6cb0', '#f2b134', '#3f8f4f', '#6b4fa0', '#f7f7f2')]
                A, B = pal[rng.integers(6)], pal[rng.integers(6)]
                c[k] = np.where((noise2(u[k], Z[k], 0.16, int(m * 7) % 97) > 0.5)[:, None], A, B)
                c[k & ((np.abs(np.abs(u - m) - w) < 0.02) | (Z < h0 + 0.03) | (Z > h0 + 0.82))] = hexc('#2a2a2a')
            gl = ~near[T] & (door[T] < 0)
            mull = (np.mod(u, 1.2) < 0.05) | (np.abs(Z - 1.0) < 0.03) | (Z < 0.12) | (Z > 2.5)
            c[gl] = np.where(mull[gl, None], hexc('#4b4f54'), hexc('#a9c6d4') * (0.85 + 0.25 * noise2(u[gl], Z[gl], 1.1, 9))[:, None])
            dk = (door[T] >= 0) & (Z < 2.1)
            c[dk] = hexc('#a5713f') * (0.86 + 0.22 * noise2(u[dk] * 9, Z[dk] * 0.8, 0.5, 13))[:, None]
            offset = np.where(dk, -0.05, 0.0)
            for k in np.unique(door[door >= 0]):  # frame, handle, number sign
                g = D.geometry.iloc[k]
                m = t[door == k]
                if m[-1] - m[0] > 2:
                    continue
                mid = (m[0] + m[-1]) / 2
                e = np.abs(u - mid)
                half = (m[-1] - m[0]) / 2
                c[(np.abs(e - half) < 0.035) & (Z < 2.14)] = hexc('#5a5c60')
                c[(e < half) & (np.abs(Z - 2.11) < 0.035)] = hexc('#5a5c60')
                c[(np.abs(u - mid - half * 0.75) < 0.07) & (np.abs(Z - 1.02) < 0.02)] = hexc('#d8d8d8')
                rid = D.iloc[k].room_a if cat.get(D.iloc[k].room_a) not in ('circulation', None) else D.iloc[k].room_b
                txt = str(num.get(rid, ''))
                if txt and txt != 'nan':
                    w, h = 0.52, 0.17
                    im = label(txt, int(w / s), int(h / s), '#ffffff', '#26343f')
                    kk = (np.abs(u - mid) < w / 2) & (np.abs(Z - 1.62) < h / 2)
                    side = 1 if (nrm[T[kk][0]] @ np.array([-d[T[kk][0], 1], d[T[kk][0], 0]])) > 0 else -1 if kk.any() else 1
                    ix = np.clip(((u[kk] - mid) / w + 0.5) * im.shape[1], 0, im.shape[1] - 1).astype(int)
                    ix = ix if side < 0 else im.shape[1] - 1 - ix
                    iy = np.clip((0.5 - (Z[kk] - 1.62) / h) * im.shape[0], 0, im.shape[0] - 1).astype(int)
                    c[kk] = im[iy, ix]
            shade = lamp(*(q[T] + nrm[T] * 0.3).T) * (0.80 + 0.2 * np.clip(Z / 0.5, 0, 1)) * (0.9 + 0.1 * np.clip((CEIL - Z) / 0.4, 0, 1))
            xy = q[T] + nrm[T] * offset[:, None]
            add(xy[:, 0], xy[:, 1], Z, c * shade[:, None])
        p, c = np.vstack(P), np.vstack(C)
        keep = noise2(p[:, 0] + 3.1 * p[:, 2], p[:, 1], 0.7, 21) < 0.93  # small scan gaps
        p, c = p[keep], c[keep]
        p += rng.normal(0, 0.003, p.shape)
        c = np.clip(c + rng.normal(0, 4, (len(c), 1)) + rng.normal(0, 1.5, c.shape), 0, 255)
        # plan coordinates -> true coordinates: undo p' = R(p - o) + o + d
        th, o = math.radians(anchor['rotation_deg']), np.array(anchor['origin'])
        v = p[:, :2] - o - np.array([anchor['dx'], anchor['dy']])
        x = math.cos(th) * v[:, 0] + math.sin(th) * v[:, 1] + o[0]
        y = -math.sin(th) * v[:, 0] + math.cos(th) * v[:, 1] + o[1]
        h = laspy.LasHeader(point_format=7, version='1.4')
        h.add_crs(CRS.from_user_input(cfg['work_crs']))
        h.offsets, h.scales = [math.floor(x.min()), math.floor(y.min()), 0], [0.001] * 3
        las = laspy.LasData(h)
        las.x, las.y, las.z = x, y, p[:, 2] + z0 + 0.07
        las.red, las.green, las.blue = (c.T * 257).astype(np.uint16)
        f = out / f'P_L{level}.laz'
        las.write(f)
        print(f'{f.name}: {len(x) / 1e6:.1f} M points, {f.stat().st_size / 1e6:.0f} MB')


if __name__ == '__main__':
    main()
