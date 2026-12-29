"""Coloured laser scan(s) of an indoor building -> web files for the photo view and the camera window (Rounds 16 and 17).

1 read (raw .laz, or the parts prepare.py made of a large one); 2 find the scan's place on the app's floor plan (locate.py); 3 per floor, only the
rooms that may be shown: pictures of the floor and of the walls (surfaces.py), the furniture as points (things.py) in levels of detail (tiles.py);
4 surroundings: the same for the facade, the ground, trees and everything else around the building (level 0), with an aerial photo (aerial.py);
5 pictures for the camera window: the scanner's own 360 degree photos (photos.py), elsewhere drawn from the points; 6 manifest.json and a report.
Usage: python scripts/pointcloud/build_cloud.py [--out DIR] [--no-panos]
"""
import argparse
import json
import math
import pickle
import re
import shutil
import sys
import time
from pathlib import Path

import cv2
import laspy
import numpy as np
from numba import njit
from PIL import Image
from scipy import ndimage
from scipy.spatial import cKDTree
from shapely import contains_xy, line_locate_point, points as shapely_points, prepare
from shapely.geometry import LineString
from shapely.geometry import box as rectangle
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I leaves the script's folder out
import aerial
import photos as ph
import sharpen
import tiles
from common import ROOT, Plan, Zone, load_config, rot
from floors import floor_picture, read_doors
from locate import confirm_floors, floor_heights, locate
from prepare import NO_COLOUR, gather, merge
from surfaces import Cloud, Walls, no_purple
from things import furniture, plants

T0, STEP = time.time(), 5_000_000


def log(*a):
    print(f'[{time.time() - T0:6.1f} s]', *a, flush=True)


# ---------- reading ----------
def read_scan(files, cfg):
    """Points (float32, the scan's own metres) and colours (uint8)."""
    P, C = [], []
    for f in files:
        if re.search(r'_part\d+$', f.stem):
            with laspy.open(f) as r:
                for ch in r.chunk_iterator(STEP):
                    P.append(np.stack([np.asarray(ch[k], np.float32) for k in 'xyz'], 1))
                    C.append(np.stack([np.asarray(ch[k]) >> 8 for k in ('red', 'green', 'blue')], 1).astype(np.uint8))
        else:
            tiles = gather(f, cfg['voxel_m'], cfg['max_range_m'])[0]
            for p, c, _ in tiles.done.values():
                P.append(p), C.append((c >> 8).astype(np.uint8))
    n = sum(map(len, P))
    p, c = np.empty((n, 3), np.float32), np.empty((n, 3), np.uint8)
    for a in np.cumsum([len(v) for v in P])[::-1]:  # one block after the other, freed as it goes
        v, w = P.pop(), C.pop()
        p[a - len(v):a], c[a - len(v):a] = v, w
    return p, c


def place(p, plan, expected):
    """Turns and shifts the points (in place, to save memory) to the app's local metres, height over the lowest level. Returns how, and the
    floors' heights."""
    floors, A, t = floor_heights(p[::4, 2], expected), np.eye(2), np.zeros(2)
    for _ in range(2):  # the second time with the floors' real heights
        fit = locate(p, floors, plan)
        for a in range(0, len(p), STEP):
            p[a:a + STEP, :2] = p[a:a + STEP, :2].astype(np.float64) @ fit['A'].T + fit['shift']
        A, t = fit['A'] @ A, fit['A'] @ t + fit['shift']
        floors = confirm_floors(p, floors, plan, expected)
    low = floors[min(floors)]
    p[:, 2] -= low
    turn = math.atan2(A[1, 0] - A[0, 1], A[0, 0] + A[1, 1])
    fit.update(A=A, shift=t, floor=low, turn_deg=math.degrees(turn), form=A @ rot(-turn))
    form = fit['form']
    log(f'placed: turned by {fit["turn_deg"]:.2f} deg, shifted by {t[0]:.2f} / {t[1]:.2f} m; median distance to the plan\'s walls {fit["median_m"] * 100:.1f} cm, '
        f'{fit["within_12cm"]:.0%} within 12 cm; next best direction scores {fit["second_best"]:.0%} of it; the plan is {form[0, 0] - 1:+.2%} / {form[1, 1] - 1:+.2%} longer '
        f'than the scan and sheared by {math.degrees(form[0, 1] + form[1, 0]):+.2f} deg')
    return fit, {k: v - low for k, v in floors.items()}


def blocks(p):
    return ((a, np.asarray(p[a:a + STEP])) for a in range(0, len(p), STEP))


def select(p, c, test):
    """Indices of the coloured points that pass a test, block by block."""
    return np.concatenate([a + np.flatnonzero(test(p[a:a + STEP]) & (c[a:a + STEP] != NO_COLOUR >> 8).any(1)) for a in range(0, len(p), STEP)])


def thin(p, c, voxel, strip=4.0):
    """One point per voxel (mean place and colour), in strips to save memory."""
    out, s = [], np.floor(p[:, 0] / strip).astype(np.int32)
    for v in np.unique(s):
        k = np.flatnonzero(s == v)
        q, r, _ = merge(p[k].astype(np.float64), c[k].astype(np.uint16) << 8, np.ones(len(k), np.float32), voxel)
        out.append((q, (r >> 8).astype(np.uint8)))
    return np.concatenate([o[0] for o in out]), np.concatenate([o[1] for o in out])


def just_places(p, voxel):
    return thin(p, np.zeros((len(p), 3), np.uint8), voxel)[0]


class Ground:
    """Height of the ground or of a floor at any place: the lowest surface, without what stands on it (narrower than 'width')."""

    def __init__(self, p, cell, width, soft):
        self.cell, self.o = cell, p[:, :2].min(0) - cell
        k = np.floor((p[:, :2] - self.o) / cell).astype(np.int64)
        w, h = k.max(0) + 2
        key = k[:, 1] * w + k[:, 0]
        o = np.lexsort((p[:, 2], key))
        first = np.flatnonzero(np.r_[True, np.diff(key[o]) != 0])
        n = np.diff(np.r_[first, len(o)])
        g = np.full(w * h, np.nan)
        g[key[o[first]]] = p[o[first + (n * 0.08).astype(int)], 2]
        g = g.reshape(h, w)
        g[np.bincount(key, minlength=w * h).reshape(h, w) < 3] = np.nan
        near = ndimage.distance_transform_edt(np.isnan(g), return_distances=False, return_indices=True)
        full = g[near[0], near[1]]
        low = ndimage.grey_opening(ndimage.median_filter(full, 3), int(width / cell) | 1)
        ok = (~np.isnan(g) & (np.abs(full - low) < 0.12)).astype(float)
        a, b = ndimage.gaussian_filter(np.where(ok > 0, full, 0) * ok, soft / cell), ndimage.gaussian_filter(ok, soft / cell)
        self.g = np.where(b > 0.02, a / np.maximum(b, 0.02), low).astype(np.float32)

    def __call__(self, x, y):
        u, v = (np.asarray(x) - self.o[0]) / self.cell - 0.5, (np.asarray(y) - self.o[1]) / self.cell - 0.5
        return ndimage.map_coordinates(self.g, [np.atleast_1d(v), np.atleast_1d(u)], order=1, mode='nearest').astype(np.float32)

    def under(self, p):
        return np.concatenate([self(p[i:i + STEP, 0], p[i:i + STEP, 1]) for i in range(0, len(p), STEP)])


# ---------- photo view ----------
def surface_picture(level, p, c, zone, px, reach, out, keep=None):
    """Picture from above of the floor's or the ground's own points; gaps up to 'reach' metres are closed. keep: a file for it as it is, with how
    closely the points lie (for aerial.py)."""
    x0, y0 = np.floor(p[:, :2].min(0) / px) * px
    w, h = (np.ceil((p[:, :2].max(0) - [x0, y0]) / px)).astype(int) + 1
    i = (h - 1 - np.floor((p[:, 1] - y0) / px).astype(int)) * w + np.floor((p[:, 0] - x0) / px).astype(int)
    n = np.bincount(i, minlength=w * h).reshape(h, w)
    im = np.stack([np.bincount(i, v, minlength=w * h).reshape(h, w) for v in c.T], 2) / np.maximum(1, n)[..., None]
    dist, near = ndimage.distance_transform_edt(n == 0, return_indices=True)
    im = im[near[0], near[1]].astype(np.uint8)
    soft = cv2.GaussianBlur(im, (0, 0), 1.2)
    im = np.where((dist > 1.5)[..., None], soft, im)
    full, k = cv2.blur((n > 0).astype(np.float32), (int(0.5 / px) | 1,) * 2), np.ones((int(0.3 / px) | 1,) * 2, np.uint8)
    a = (dist * px < reach) & (full > 0.1)  # not where only a few far measurements lie
    a = cv2.morphologyEx(cv2.morphologyEx(a.astype(np.uint8), cv2.MORPH_CLOSE, k), cv2.MORPH_OPEN, k) > 0
    if zone is not None:
        X, Y = np.meshgrid(x0 + (np.arange(w) + 0.5) * px, y0 + (h - np.arange(h) - 0.5) * px)
        a &= contains_xy(zone, X, Y)
    if keep:
        cv2.imwrite(str(keep), np.dstack([im[..., ::-1], np.where(a, 1 + full * 254, 0).astype(np.uint8)]))
    f = f'L{level}_floor.webp'
    Image.fromarray(np.dstack([im, a.astype(np.uint8) * 255])).save(out / f, quality=80, method=6)
    return {'f': f, 'x0': round(float(x0), 3), 'y0': round(float(y0), 3), 'x1': round(float(x0 + w * px), 3), 'y1': round(float(y0 + h * px), 3),
            'bytes': (out / f).stat().st_size}


def brighter(c):
    """Corridors are dark in the scan (black carpets, lamps in the picture): brightest parts to nearly white, dark tones lifted. The curve for c."""
    top = float(np.percentile(c[::50].max(1), 95))
    return np.round(255 * np.clip(np.arange(256) / max(120.0, top), 0, 1) ** 0.72).astype(np.uint8)


def lighter(c):
    """The facade lies in the shade of trees and roof edges: a little brighter."""
    return np.round(255 * (np.arange(256) / 255) ** 0.8).astype(np.uint8)[c]


def solid(p, voxel, cell, least, low=np.inf, share=0.3):
    """Not the loose points (seen through glass or from far away, reflections, passers-by): around a place, 3 cells wide, there must be at least
    this share of the points a scanned surface has there; what hangs together must be at least so many square metres big, and reach down to 'low'."""
    i = np.floor((p - p.min(0)) / cell).astype(np.int32)
    n = i.max(0) + 1
    at = np.ravel_multi_index(i.T, n)
    c = np.bincount(at, minlength=n.prod()).reshape(n).astype(np.float32)
    lab, m = ndimage.label((c > 0) & (ndimage.uniform_filter(c, 3, mode='constant') * 27 >= share * (3 * cell / voxel) ** 2), np.ones((3, 3, 3)))
    big = np.bincount(lab.ravel(), c.ravel(), m + 1) * voxel ** 2 >= least
    big[1:] &= np.array([b[2].start * cell for b in ndimage.find_objects(lab)]) + p[:, 2].min() < low
    big[0] = False
    return big[lab.ravel()[at]]


def indoor_level(level, q, c, floor, plan, cfg, eyes, out, work):
    """q: points of the level's shown rooms, height over its floor (levelled); floor: points of the floor in all rooms, their colours."""
    o, curve, top = cfg['indoor'], brighter(c), cfg['cut_m']
    walls, things = Walls(o['wall_px_m'], 0.18, 0.05, 0.07), []
    k = np.flatnonzero((q[:, 2] > -0.05) & (q[:, 2] < top + 0.1))
    q, c = q[k], curve[c[k]]
    cloud = Cloud(q, c)
    for room, poly in plan.shown(level).items():
        done, k = walls.add(poly, [cloud], 0.0, top, room in cfg['view_rooms']), cloud.near(np.array(poly.bounds[:2]), np.array(poly.bounds[2:]))
        k = k[~done[k] & (q[k, 2] > 0.03) & (q[k, 2] < top)]
        things.append(k[Zone(poly.buffer(0.02), 0.02)(q[k, 0], q[k, 1])])
    k = np.unique(np.concatenate(things))
    t, tc, mark = furniture(q[k], c[k], [(f['a'], f['b']) for f in walls.faces], eyes, top)
    log(f'L{level}: {len(walls.faces)} walls; {len(t) / 1e6:.2f} M points of furniture and other things, {1 - len(t) / len(k):.1%} left out as loose ones')
    if o['lod_m'][-1] > cfg['voxel_m']:
        t, tc, mark, _ = tiles.cubes(t, tc, mark, o['lod_m'][-1])
    p, pc = floor
    p[:, 2] -= Ground(p[::2], 0.5, 1.5, 1.0).under(p)
    k = np.abs(p[:, 2]) < 0.045
    picture, about = floor_picture(level, p[k], curve[pc[k]], plan, read_doors(ROOT / cfg['plan']['doors'], plan), eyes, o['floor_px_m'], out)
    log(f'L{level}: floor of {about["as_scanned"]} of {about["rooms"]} rooms as scanned ({about["their_share_of_the_area"]:.0%} of the area), in the others the one at their door goes on')
    return {**tiles.write(level, t, tc, mark, 0.0, o, out, splats=True), 'floor': picture, 'walls': walls.write(f'L{level}_walls', out, work)}


def leaves(p, c, plant, high):
    """Leaves in front of the sky took its colour (white, blue), some are black: they get the colour of the leaves around them; all plants lose the blue
    of the sky's light and are a little brighter, without glaring ones. high: also branches, lamp posts, where the sky is behind."""
    q = c.astype(np.int16)
    sky = (plant | high) & (q.max(1) > 140) & ((q[:, 2] > q[:, 1] + 6) | (q.min(1) > 165)) | plant & (q.max(1) < 34)
    good, i, out = np.flatnonzero(plant & ~sky & (q[:, 2] <= q[:, 1] + 6)), np.flatnonzero(sky), c.copy()
    if len(i) and len(good) > 50:
        d, j = cKDTree(p[good]).query(p[i], k=10, distance_upper_bound=1.5, workers=-1)
        w = np.where(np.isfinite(d), 1 / np.maximum(d, 0.03), 0)
        n = w.sum(1)
        new = (c[np.append(good, good[0])[np.minimum(j, len(good))]] * w[..., None]).sum(1) / np.maximum(n, 1e-9)[:, None]
        grain = 0.85 + 0.3 * ((i * 2654435761 % 4096) / 4096)  # leaves are not all equally bright
        out[i[n > 0]] = np.clip(new * grain[:, None], 0, 255)[n > 0].astype(np.uint8)
    v = out[plant].astype(np.float32)
    v[:, 0] = np.where(v[:, 2] > v[:, 0], np.maximum(v[:, 0], 0.85 * v[:, 1]), v[:, 0])  # no petrol coloured ones
    v[:, 2] = np.minimum(v[:, 2], 0.78 * v[:, 1])
    v[:, 0] = np.minimum(v[:, 0], 1.3 * v[:, 1])
    light, a, b = cv2.split(cv2.cvtColor(((v / 255) ** 0.78)[:, None], cv2.COLOR_RGB2LAB))
    size = np.maximum(np.hypot(a, b), 1e-3)
    less = np.minimum(1, (24 + 0.35 * np.maximum(0, size - 24)) / size)
    v = cv2.cvtColor(cv2.merge([np.where(light > 60, 60 + 0.45 * (light - 60), light), a * less, b * less]), cv2.COLOR_LAB2RGB)[:, 0]
    out[plant] = np.clip(255 * v, 0, 255).astype(np.uint8)
    out[~plant] = no_purple(out[~plant][:, None])[:, 0]  # nor violet trunks
    return out


def area_of(cfg, plan):
    """What the photo view shows around the building."""
    a = plan.outline.buffer(cfg['outdoor']['reach_m'])
    return a.intersection(rectangle(*cfg['outdoor']['area'])) if 'area' in cfg['outdoor'] else a


def no_sky(p, c):
    """Thin things high up (edges of awnings, cables) got the colour of the sky behind them, panes that of the sky in them: they get that of what is
    next to them, or are left out."""
    v = c.astype(np.int16)
    sky = (p[:, 2] > 2.5) & ((v[:, 2] > v[:, 0] + 12) & (v[:, 2] > v[:, 1] - 4) & (v.sum(1) > 300) | (v.min(1) > 185) & (v[:, 2] >= v[:, 0]) | (v.min(1) > 235))
    k = np.flatnonzero(~sky & (p[:, 2] > 2))
    d, i = cKDTree(p[k]).query(p[sky], distance_upper_bound=0.5, workers=-1)
    c, keep, near = c.copy(), ~sky, np.isfinite(d)
    at = np.flatnonzero(sky)[near]
    c[at], keep[at] = c[k[i[near]]], True
    return p[keep], c[keep]


def facade(clouds, plan, heights, px, top=None):
    """Pictures of the outer walls. clouds: per scan points outside, height over the lowest floor, and colours. Returns them, per floor its outline with
    the wall, lower and upper height over the ground (the uppermost ends at top, else at the usual top of the walls), and which points of the first are
    done with."""
    ring, scans, kept = max(getattr(plan.outline, 'geoms', [plan.outline]), key=lambda g: g.area), [], []
    near, wall = Zone(ring.buffer(1.6)), Zone(ring.buffer(0.5))
    for p, c in clouds:
        k = np.flatnonzero(near(p[:, 0], p[:, 1]) & (p[:, 2] < max(heights.values()) + 5))
        kept.append(k)
        p, c = p[k], lighter(c[k])
        base = float(np.median(p[(p[:, 2] < 0.6) & ~wall(p[:, 0], p[:, 1]), 2]))  # one height of the ground all around: straight walls stay straight
        p[:, 2] -= base
        scans.append((Cloud(p, c), base))
    p, base = scans[0][0].p, scans[0][1]
    k = np.flatnonzero((p[:, 2] > 0.5) & wall(p[:, 0], p[:, 1]))[::40]
    at = np.floor(line_locate_point(ring.exterior, shapely_points(p[k, :2]))).astype(int)
    top = top or float(np.median([np.percentile(p[k[at == i], 2], 98) for i in np.unique(at) if (at == i).sum() > 50]))
    ls = sorted(heights)
    lows = [0.0, *(float(heights[l]) - base for l in ls[1:])]
    floors = [(plan.storey(l, 0.3, 'mitre'), lo, hi) for l, lo, hi in zip(ls, lows, [*lows[1:], top])]
    walls, seen, scans = Walls(px, 0.3, 0.12, 0.1, 0.6, outside=True), np.zeros(len(p), bool), [s for s, _ in scans]
    for i, (poly, lo, hi) in enumerate(floors):
        gaps = poly.buffer(4.5, join_style='mitre').buffer(-4.5, join_style='mitre').difference(poly.buffer(0.02, join_style='mitre'))
        for g in getattr(gaps, 'geoms', [gaps]):  # the plan steps back, but the scan has the wall going straight on (a void behind it)
            r = np.array(orient(g.simplify(0.05), -1.0).exterior.coords)[:, :2] if g.area > 1 else np.empty((0, 2))
            new = lambda a, b: LineString([a, b]).difference(poly.buffer(0.05)).length > max(1, 0.5 * np.hypot(*(b - a)))
            if any(new(a, b) and walls.seen(a, b, scans, lo, hi) > 0.5 for a, b in zip(r[:-1], r[1:])):
                poly = poly.union(g.buffer(0.05, join_style='mitre'))
        floors[i] = (poly, lo, hi)
        seen |= walls.add(poly, scans, lo, hi)
    walls.one_brick()
    for f in walls.faces:
        f['base'] = base  # their heights are over this one height of the ground
    log(f'facade: {len(walls.faces)} walls, ground at {base:.2f} m, top {top:.2f} m over it')
    return walls, floors, kept[0][seen]


def body(floors, walls):
    """What the app draws behind the pictures of the facade, which have gaps: per floor its outline from lo to hi, and the colour of the walls."""
    parts = [{'lo': round(lo, 2), 'hi': round(hi, 2), 'ring': np.round(np.array(q.exterior.coords), 2).tolist()}
             for g, lo, hi in floors for q in getattr(g.simplify(0.05), 'geoms', [g.simplify(0.05)])]
    return {'rgb': [int(v) for v in np.median(np.concatenate([f['im'][f['alpha'] > 0][::50] for f in walls.faces]), 0)], 'parts': parts}


def surroundings(scans, plan, cfg, heights, out, work):
    """The building from outside, ground, trees, street furniture around it: level 0. The map is flat, so heights are over the ground. scans: points
    and colours; all but the first only for the facade."""
    o = cfg['outdoor']
    gap, near = o['lod_m'][-1], Zone(area_of(cfg, plan), 0.1)
    rooms = [(h - 0.4, Zone(plan.storey(l, 0.0))) for l, h in sorted(heights.items())]  # the outer wall with its windows belongs to the outside

    def outside(b):
        """Not in the rooms of the floor at that height: an upper floor may stand out over the one below."""
        return ~np.select([b[:, 2] >= z0 for z0, _ in rooms[:0:-1]], [r(b[:, 0], b[:, 1]) for _, r in rooms[:0:-1]], rooms[0][1](b[:, 0], b[:, 1]))
    parts = []
    for p, c in scans:
        k = select(p, c, lambda b: near(b[:, 0], b[:, 1]) & outside(b) & (b[:, 2] > -4) & (b[:, 2] < o['top_m'] + 2))
        parts.append((p[k], c[k]))
    q, qc = parts[0]
    walls, floors, done = facade(parts, plan, heights, o['wall_px_m'], cfg['aerial']['roof']['wall_m'] - 0.25 if 'aerial' in cfg else None)  # up to the roof's edge
    del parts
    ground = Ground(just_places(q[q[:, 2] < 2.5], 0.056), 0.25, 3.0, 0.6)
    q[:, 2] -= ground.under(q)
    k = np.abs(q[:, 2]) < 0.12
    photo = surface_picture(0, q[k], qc[k], None, o['floor_px_m'], 0.5, out, work / 'ground.png')
    use = (q[:, 2] > 0.06) & (q[:, 2] < o['top_m'])
    use[done] = False
    t, tc = thin(q[use], qc[use], gap)
    del q, qc, use
    k = np.ones(len(t), bool)
    if 'aerial' in cfg:  # the roof with its edge comes from the aerial photo
        k &= (t[:, 2] < cfg['aerial']['roof']['wall_m'] - 0.3) | ~Zone(plan.outline.buffer(0.45))(t[:, 0], t[:, 1])
    if 'area' in o:  # walls of other buildings, cut off by the edge of the area, would hang in the air: the map's own blocks stand there
        others = plan.outlines[~plan.outlines.intersects(plan.outline.buffer(-2))].union_all().buffer(3.5).intersection(rectangle(*o['area']))
        if not others.is_empty:
            k &= (t[:, 2] < 0.3) | ~Zone(others)(t[:, 0], t[:, 1])
    t, tc = t[k], tc[k]
    k = solid(t, gap, 0.2, 1.5) | solid(t, gap, 0.2, 0.2, low=0.35)  # small things only where they stand on the ground
    log(f'surroundings: {(~k).mean():.1%} of the points left out: loose ones')
    t, tc = no_sky(t[k], tc[k])
    big = tiles.cubes(t, tc, np.zeros(len(t), np.uint8), 2 * gap)[0]
    plant, loose = (v[cKDTree(big).query(t, workers=-1)[1]] for v in plants(big))
    plant &= t[:, 2] > 0.3
    k = np.ones(len(t), bool)
    for x0, y0, x1, y1 in o.get('leave_out', []):
        k &= (t[:, 2] > 2.2) | ~((t[:, 0] > x0) & (t[:, 0] < x1) & (t[:, 1] > y0) & (t[:, 1] < y1))
    t, tc, plant, loose = t[k], tc[k], plant[k], loose[k]
    tc = leaves(t, tc, plant, loose & (t[:, 2] > 1.5))
    log(f'surroundings: {len(t) / 1e6:.2f} M points, {plant.mean():.0%} of them leaves')
    return {**tiles.write(0, t, tc, np.where(plant, tiles.LEAF, 0).astype(np.uint8), 0.0, o, out), 'floor': photo, 'walls': walls.write('L0_walls', out, work),
            'body': body(floors, walls), 'panos': []}, ground


# ---------- pictures drawn from the points ----------
def viewpoints(level, p, plan, cfg, eyes, taken):
    """Places along the walking network where the scanner passed but no photo is near, 'drawn_step_m' apart, in the middle of the corridor."""
    c, n, zone = cfg['pano'], plan.nodes(), plan.public(level, 0.08)
    cand = []
    for a, b, *_ in plan.graph['edges']:
        if n[a, 2] == n[b, 2] == level:
            m = max(1, int(np.hypot(*(n[b, :2] - n[a, :2])) / 0.4))
            cand.append(n[a, :2] + (n[b, :2] - n[a, :2]) * np.linspace(0, 1, m + 1)[:, None])
    if not cand:
        return np.empty((0, 2))
    q = np.unique(np.round(np.vstack(cand), 1), axis=0)
    prepare(zone)
    q = q[contains_xy(zone, q[:, 0], q[:, 1])]
    body = p[(p[:, 2] > 0.4) & (p[:, 2] < 1.9)]
    ground = cKDTree(p[np.abs(p[:, 2]) < 0.05][:, :2])
    clear = np.minimum(cKDTree(body[:, :2]).query(q)[0], 1.6)
    ok = (clear > c['clearance_m']) & (ground.query(q)[0] < 0.1) & (cKDTree(eyes[:, :2]).query(q)[0] < 2.5)
    if len(taken):
        ok &= cKDTree(taken).query(q)[0] > c['drawn_step_m']
    q, clear = q[ok], clear[ok]
    out = []
    for i in np.argsort(-np.round(clear, 1), kind='stable'):
        if all(np.hypot(*(q[i] - o)) >= c['drawn_step_m'] or (np.hypot(*(q[i] - o)) > 0.6 and not zone.covers(LineString([q[i], o]))) for o in out):
            out.append(q[i])
    return np.array(out).reshape(-1, 2)


@njit(cache=True, fastmath=True)
def splat(P, C, spacing, rlo, rhi, eye, W, H, up, zb, off, acc, wt):
    """Colours of the points that lie on the nearest surface (zb), as soft discs on an equirectangular image."""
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
                k = i % W
                if d2 <= 1.6 and abs(r - zb[j, k]) <= zb[j, k] * 0.02 + off:
                    w = np.exp(-2.5 * d2)
                    wt[j, k] += w
                    for b in range(3):
                        acc[j, k, b] += w * C[n, b]


FOG = np.array([206, 210, 213], np.float32)  # where the scan has nothing (cropped rooms, gaps)


def fill(im, w, z):
    """Close small gaps from coarser and coarser averages; what stays empty (rooms that are not public, nothing scanned) is plain grey."""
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
    out[~done], dep[~done] = FOG, np.where(np.isfinite(z), z, 1e3)[~done]
    return out, dep


class Painter:
    """Pictures from the points alone. p, c: points that may be shown; depth: distances from all points (photos.Depth), same heights."""
    RING = (0, 3.5, 7, 14, 45)

    def __init__(self, p, c, depth, voxel, cfg):
        self.o, self.depth, self.sets = cfg['pano'], depth, [(p.astype(np.float32), c, voxel)]
        for v in (0.025, 0.05, 0.1):  # far surfaces need fewer points
            self.sets.append((*thin(p, c, v), v))

    def colours(self, eye, zb, off=0.02):
        """Mean colour of the points that lie at the distances zb (+- 2 % + off), and their weight."""
        H, W = zb.shape
        acc, wt = np.zeros((H, W, 3), np.float32), np.zeros((H, W), np.float32)
        for (a, b, sp), lo, hi in zip(self.sets, self.RING, self.RING[1:]):
            splat(a, b, sp, lo, hi, np.asarray(eye, np.float32), W, H, math.radians(self.o['up_deg']), zb, off, acc, wt)
        return acc / np.maximum(wt, 1e-6)[..., None], wt

    def at(self, eye):
        """Picture, distances and the share of the picture that has points."""
        zb = ph.straight(self.depth.at(eye, self.o['width'], self.o['up_deg']))
        im, wt = self.colours(eye, zb, 0.04)
        im, dep = fill(im, wt, zb)
        return cv2.medianBlur(np.clip(im, 0, 255).astype(np.uint8), 9), dep, float((wt > 0).mean())  # neighbouring points differ in brightness: speckles

    def under(self, eye, zb):
        """For photos (blue, green, red): colours where the scan has points, small gaps closed, and where that is."""
        im, wt = self.colours(eye, zb, 0.06)
        k = cv2.blur((wt > 0).astype(np.float32), (9, 9)) > 0.2
        im = cv2.blur(im * wt[..., None], (5, 5)) / np.maximum(1e-6, cv2.blur(wt, (5, 5)))[..., None]
        return im[..., ::-1], k & (cv2.blur(wt, (5, 5)) > 0)


# ---------- picture files ----------
def save_pano(name, rgb, dep, at, z, heading, cfg, out, first=None):
    """Picture (WebP), its depth (small PNG, 0.3 .. 60 m, 2 % per step) and the entry for the manifest. first: folder for the picture if it is
    not finished yet."""
    o = cfg['pano']
    Image.fromarray(rgb).save((first or out) / f'{name}.webp', quality=95 if first else o['quality'], method=2 if first else 5)
    H, W = dep.shape
    dw, f0 = o['depth_width'], W // o['depth_width']
    dh = H // f0
    d = np.median(np.where(np.isfinite(dep), dep, 1e3)[:dh * f0, :dw * f0].reshape(dh, f0, dw, f0).swapaxes(1, 2).reshape(dh, dw, -1), 2)
    e = np.round(np.log(np.clip(d, 0.3, 60) / 0.3) / math.log(200) * 255).astype(np.uint8)
    e = cv2.medianBlur(np.c_[e[:, -4:], e, e[:, :4]], 5)[:, 4:-4]  # straight borders between near and far
    Image.fromarray(e).save(out / f'{name}.png')
    # free distance at eye height in 48 directions (dm; 0: nothing scanned there): which places on a route this picture can show
    band = np.where((dep > 900) | ~np.isfinite(dep), 0, dep)[H // 2 - W // 90:H // 2 + W // 90 + 1, :W // 48 * 48].reshape(-1, W // 48 * 48)
    n = W // 48
    free = [int(min(600, 10 * np.percentile(band[:, a:a + n], 25))) for a in range(0, 48 * n, n)]
    e = {'f': name, 'x': round(float(at[0]), 2), 'y': round(float(at[1]), 2), 'z': round(float(z), 2), 's': free}
    return {**e, 'h': round(heading)} if heading is not None else e


def scanner_path(scan, raw, fit):
    """Places the scanner was at (x, y, height over level 1): from its trajectory file, else from its photos."""
    if scan.get('path'):
        with (raw / scan['path']).open() as f:
            head = f.readline().split()
        q = np.loadtxt(raw / scan['path'], skiprows=1, usecols=[head.index(k) for k in 'xyz'])[::20]
    else:
        q = np.genfromtxt(raw / scan['photos'] / 'frames_cintoo.csv', delimiter=',', skip_header=1, usecols=(1, 2, 3))
    return np.c_[q[:, :2] @ fit['A'].T + fit['shift'], q[:, 2] - fit['floor']]


def not_public(plan, expected):
    """Test for places (height over level 1): inside the building, but not in a room that may be published."""
    low = min(expected)
    lv = [(expected[l] - expected[low] - 0.4, Zone(plan.inside(l)), plan.public(l)) for l in sorted(expected) if (plan.rooms.level == l).any()]
    lv = [(a, b, Zone(z) if z is not None else None) for a, b, z in lv]

    def test(x, y, z):
        out = np.zeros(np.shape(x), bool)
        for n, (lo, room, pub) in enumerate(lv):
            k = (z >= lo) & (z < (lv[n + 1][0] if n + 1 < len(lv) else 99))
            out[k] = room(x[k], y[k]) & (~pub(x[k], y[k]) if pub else True)
        return out
    return test


def on_poster(p, d, box, posters):
    """Whether a person found in photo p is printed on one of the posters: at its place on the wall, and not standing on the floor."""
    f = d.shape[1] / ph.PEOPLE_W
    x, y, w, h = (v * f for v in box[2:])
    az, el, low = (x + w / 2) / d.shape[1] * 2 * np.pi, np.pi / 2 - (y + h / 2) / d.shape[0] * np.pi, np.pi / 2 - (y + h) / d.shape[0] * np.pi
    r = float(np.median(d[int(y + h * 0.3):int(y + h * 0.7) + 1, np.arange(int(x + w * 0.3), int(x + w * 0.7) + 1) % d.shape[1]])) * math.cos(el)
    at = p.at[0] + r * math.sin(az), p.at[1] + r * math.cos(az)
    return any(math.hypot(at[0] - a, at[1] - b) < 1.2 for a, b in posters) and r * math.tan(low) > -1.2  # the camera is about 1.8 m up


def passers(p, other, at, inside):
    """Points of p that belong to people who stood outside during this scan: something of a person's size within 9 m of the photos (at) that the
    other scan does not have although it saw the ground there."""
    near = cKDTree(at[:, :2])
    pick = lambda q: np.concatenate([i + np.flatnonzero((b[:, 2] > -0.6) & (b[:, 2] < 2.3) & ~inside(b[:, 0], b[:, 1])
                                                        & (near.query(b[:, :2], distance_upper_bound=9)[0] < 9)) for i, b in blocks(q)])
    i, ref = pick(p), np.asarray(other[pick(other)])
    a, lo, n = p[i], np.floor(at[:, :2].min(0) / 0.25).astype(int) - 40, np.ceil(np.ptp(at[:, :2], axis=0) / 0.25).astype(int) + 81
    ground = np.zeros(n, bool)
    ground[tuple((np.floor(ref[ref[:, 2] < 0.1, :2] / 0.25).astype(int) - lo).T)] = True
    alone = cKDTree(ref).query(a, distance_upper_bound=0.12, workers=-1)[0] > 0.12
    alone &= ground[tuple((np.floor(a[:, :2] / 0.25).astype(int) - lo).T)]
    out = np.zeros(len(p), bool)
    if not alone.any():
        return out
    v = np.floor((a[alone] - a[alone].min(0)) / 0.1).astype(int)
    cells = np.zeros(v.max(0) + 1, np.int32)
    np.add.at(cells, tuple(v.T), 1)
    lab, k = ndimage.label(cells >= 2, np.ones((3, 3, 3)))
    size = np.array([[(s.stop - s.start) * 0.1 for s in b] for b in ndimage.find_objects(lab)]).reshape(-1, 3)
    wide, high = size[:, :2].max(1), size[:, 2]
    person = np.r_[False, (high > 1.1) & (high < 2.15) & (wide >= 0.55) & (wide < 2.5)]  # posts and signs are narrower or taller
    mine = person[lab[tuple(v.T)]]
    if mine.any():  # with what is loose beside them: an arm, a bag
        mine |= cKDTree(a[alone][mine][::3]).query(a[alone], distance_upper_bound=0.4, workers=-1)[0] < 0.4
    out[i[alone][mine]] = True
    return out


def take_photos(scan, q, fit, heights, plan, cfg, ground, levels, out, raw, painter):
    """The scan's own photos as pictures: aligned, people taken out, private rooms and near number plates blurred."""
    o, work = cfg['pano'], raw / '_work'
    (work / 'pictures').mkdir(parents=True, exist_ok=True)
    all_ = [p for p in ph.load(raw / scan['photos'], fit) if (p.folder / p.name).exists() and f'{scan["name"]}/{p.name}' not in cfg.get('skip_photos', [])]
    depth = ph.Depth(q, cfg['voxel_m'], just_places)
    log(f'{scan["name"]}: {len(all_)} photos')
    note, finder = work / f'people_{scan["name"]}.json', None
    known = json.loads(note.read_text()) if note.exists() else {}
    aligned = work / f'aligned_{scan["name"]}.npz'  # until this scan's pictures are done
    if aligned.exists():
        with np.load(aligned) as a:
            for p, M, d in zip(all_, a['M'], a['d'], strict=True):
                p.M, p.d = M, d
    else:
        log('  camera turned by', ph.calibrate(all_, lambda p: depth.at(p.at)).round(2).tolist(), 'deg against the export')
    turned = []
    for n, p in enumerate(all_):
        d = depth.at(p.at) if p.d is None else p.d
        if p.d is None:
            turned.append(float(np.linalg.norm(ph.refine(p, d))))
            p.d = ph.straight(d)[::2, ::2].astype(np.float16)
        if p.name not in known:
            finder = finder or ph.Finder(raw / cfg['people_model'])
            known[p.name] = ph.find_people(p, finder)
            note.write_text(json.dumps(known))
        p.mark([b for b in known[p.name] if b[0] != 'person' or not on_poster(p, d, b, cfg.get('posters', []))])
        if n % 25 == 24:
            log(f'  {n + 1} aligned and searched for people')
    if turned:
        log(f'  photos turned by another {np.median(turned):.2f} deg (median), {max(turned):.2f} at most; people in {sum(p.people is not None for p in all_)} photos')
        np.savez(aligned, M=np.array([p.M for p in all_]), d=np.array([p.d for p in all_]))
    maker = ph.Maker(all_, depth, cfg, not_public(plan, cfg['floors_m']), painter.under)
    inside, rooms, made = Zone(plan.inside()), {l: Zone(plan.public(l, 0.0)) for l in heights}, 0
    for p in all_:
        p.outside = not inside(*p.at[:2])
    for p in all_:
        x, y, z = p.at
        if not p.outside:
            level = next((l for l, h in heights.items() if 0.5 < z - h < 2.3 and rooms[l](x, y)), None)
        else:
            level = 0
        if level is None or str(level) not in levels:
            continue
        there = levels[str(level)]['panos']
        if any('h' in e and math.hypot(e['x'] - x, e['y'] - y) < o['step_m'] and abs((e['h'] - p.heading + 180) % 360 - 180) < 100 for e in there):
            continue
        rgb, d = maker.make(p)
        there.append(save_pano(f'L{level}_{scan["name"]}_{re.sub(r"[^0-9]", "", p.name)}', rgb[..., ::-1], d, p.at,
                               z - (float(ground[level](x, y)[0]) + (heights[level] if level else 0)), p.heading, cfg, out, work / 'pictures'))
        made += 1
    log(f'  {made} pictures')
    aligned.unlink()


def without_names(levels, cfg, out, folder, box):
    """The photos' last step: names on door plates taken out, then written for the web."""
    from names import Names
    for level, v in levels.items():
        photos, names, n = [e for e in v['panos'] if 'h' in e], Names(cfg, int(level), box), np.zeros(2, int)
        read = lambda e: (cv2.imread(str(folder / f'{e["f"]}.webp')), 0.3 * 200 ** (cv2.imread(str(out / f'{e["f"]}.png'), 0) / 255.0))
        for step in ('learn', 'clean'):
            for e in photos:
                im, d = read(e)
                if step == 'learn' and level != '0':
                    names.learn(im, e, d)
                elif step == 'clean':
                    if level != '0':
                        im, m = names.clean(im, e, d)
                        n += m
                    Image.fromarray(im[..., ::-1]).save(out / f'{e["f"]}.webp', quality=cfg['pano']['quality'], method=5)
        if photos and level != '0':
            log(f'L{level}: {len(names.known)} door plates; {n[0]} times found, {n[1]} times known from another photo, in {len(photos)} photos')


def contact_sheets(out, levels, folder):
    """All pictures small on a few sheets, to be looked at before anything is published."""
    folder.mkdir(parents=True, exist_ok=True)
    for f in folder.glob('*.jpg'):
        f.unlink()
    for level, e in levels.items():
        for a in range(0, len(e['panos']), 14):
            rows = []
            for p in e['panos'][a:a + 14]:
                im = cv2.resize(cv2.imread(str(out / f'{p["f"]}.webp')), (1100, 367), interpolation=cv2.INTER_AREA)
                rows.append(cv2.putText(im, p['f'], (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2))
            rows += [np.zeros_like(rows[0])] * (len(rows) % 2)
            cv2.imwrite(str(folder / f'L{level}_{a // 14 + 1:02d}.jpg'), np.vstack([np.hstack(rows[i:i + 2]) for i in range(0, len(rows), 2)]), [1, 82])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--config')
    ap.add_argument('--out')
    ap.add_argument('--no-panos', action='store_true', help='only the 3D view; the pictures of the last build are kept')
    ap.add_argument('--resume', action='store_true', help='go on with a build that was interrupted')
    a = ap.parse_args()
    cfg = load_config(a.config)
    raw, out, plan, expected = ROOT / cfg['raw_dir'], ROOT / (a.out or cfg['out_dir']), Plan(cfg), cfg['floors_m']
    if not a.no_panos and any(s.get('photos') for s in cfg['scans']) and not (raw / cfg['people_model']).exists():
        raise SystemExit(f'{raw / cfg["people_model"]} is missing (finds people in the photos). Download it from the address in config.yaml.')
    work, final, out = raw / '_work', out, out.with_name(out.name + '_new')  # swapped in at the end
    work.mkdir(exist_ok=True)
    if not (a.resume and (out / 'manifest.json').exists()):
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        for f in work.glob('aligned_*.npz'):
            f.unlink()
        box = plan.outline.minimum_rotated_rectangle.exterior.coords[:4]
        (out / 'manifest.json').write_text(json.dumps({
            'version': 3, 'building': cfg['building'], 'date': cfg['date'], 'anchor': [plan.lon0, plan.lat0], 'kx': plan.kx, 'ky': plan.ky, 'cut_m': cfg['cut_m'],
            'box': [[round(v, 2) for v in b] for b in box], 'pano': {'up_deg': cfg['pano']['up_deg'], 'depth': [0.3, 60]}, 'done': [], 'levels': {}}), encoding='utf-8')
    man = json.loads((out / 'manifest.json').read_text(encoding='utf-8'))
    levels, done = man['levels'], man['done']

    def finished(stage):
        done.append(stage)
        (out / 'manifest.json').write_text(json.dumps(man, separators=(',', ':')), encoding='utf-8')

    def points(scan):
        files = [f for s in np.atleast_1d(scan['files']) for f in sorted(raw.glob(str(s)))]
        if not files:
            raise SystemExit(f'{scan["name"]}: no file {scan["files"]} in {raw}')
        q, c = read_scan(files, cfg)
        log(f'{scan["name"]}: {len(q) / 1e6:.1f} M points')
        fit, heights = place(q, plan, expected)
        if fit['within_12cm'] < cfg['min_fit']:
            raise SystemExit('The scan does not fit the floor plan (see the lines above).')
        log('floors over the lowest one:', ', '.join(f'L{k} {v:+.2f} m' for k, v in heights.items()))
        return q, c, fit, heights

    # 1 the 3D view
    first = cfg['scans'][0]
    q, c, fit, heights = points(first)
    path = scanner_path(first, raw, fit)
    if 'view' in done:
        ground = pickle.loads((work / 'ground.pkl').read_bytes())
    else:
        others = [points(s)[:2] for s in cfg['scans'][1:] if s.get('facade')]
        levels['0'], g = surroundings([(q, c), *others], plan, cfg, heights, out, work)
        del others
        ground = {0: g}
        if 'aerial' in cfg:
            log('aerial photo:', aerial.build(cfg, plan, work, raw, out, levels['0']))
    public = {}
    for level, h in heights.items():
        zone, top = Zone(plan.public(level)), heights.get(level + 1, h + 4.0) - 0.25
        eyes = path[np.abs(path[:, 2] - h - 1.4) < 1.0]
        if not len(eyes):
            log(f'L{level}: the scanner was not on this floor, left out')
            continue
        k = select(q, c, lambda b: (b[:, 2] > h - 0.25) & (b[:, 2] < top) & zone(b[:, 0], b[:, 1]))
        p, pc = q[k] - np.float32([0, 0, h]), c[k]
        if 'view' not in done:
            ground[level] = Ground(p[np.abs(p[:, 2]) < 0.12][::4], 0.5, 1.5, 1.0)
        p[:, 2] -= ground[level].under(p)
        public[level] = (p, pc, eyes)
        if 'view' not in done:
            whole, view = Zone(plan.inside(level, 0.1)), Zone(unary_union(list(plan.shown(level).values())).buffer(0.4))
            k = select(q, c, lambda b: (np.abs(b[:, 2] - h) < 0.09) & whole(b[:, 0], b[:, 1]))
            floor = (q[k] - np.float32([0, 0, h]), c[k])
            k = select(q, c, lambda b: (b[:, 2] > h - 0.2) & (b[:, 2] < h + cfg['cut_m'] + 0.3) & view(b[:, 0], b[:, 1]))
            v = q[k] - np.float32([0, 0, h])
            v[:, 2] -= ground[level].under(v)
            levels[str(level)] = {**indoor_level(level, v, c[k], floor, plan, cfg, eyes, out, work), 'panos': []}
            del v, k, floor
    if 'view' not in done:
        for l, e in levels.items():
            mb = lambda v: sum(t['bytes'] for t in v) / 1e6
            log(f'L{l}: {sum(t["n"] for t in e["tiles"]) / 1e6:.2f} M points in {len(e["tiles"])} tiles, {mb(e["tiles"]):.1f} MB; pictures of the walls {mb(e["walls"]):.1f} MB, '
                f'of the floor {e["floor"]["bytes"] / 1e6:.1f} MB')
        (work / 'ground.pkl').write_bytes(pickle.dumps(ground))
        finished('view')

    # 2 the pictures
    if a.no_panos and (final / 'manifest.json').exists():
        for k, v in json.loads((final / 'manifest.json').read_text(encoding='utf-8'))['levels'].items():
            if k in levels:
                levels[k]['panos'] = v['panos']
                for p in v['panos']:
                    for ext in ('webp', 'png'):
                        shutil.copy(final / f'{p["f"]}.{ext}', out)
    if not a.no_panos:
        near, inner = Zone(plan.outline.buffer(cfg['outdoor']['reach_m']), 0.25), Zone(plan.inside())
        k = select(q, c, lambda b: near(b[:, 0], b[:, 1]) & ~inner(b[:, 0], b[:, 1]) & (b[:, 2] > -4))
        around, ac = thin(q[k], c[k], 0.04)
        lift = lambda l: np.c_[public[l][0][:, :2], public[l][0][:, 2] + heights[l] + ground[l].under(public[l][0])]  # levelled -> as scanned
        painter = Painter(np.vstack([around, *(lift(l) for l in public)]), np.vstack([ac, *(v[1] for v in public.values())]), None, cfg['voxel_m'], cfg)
        # a large scan does not stay in memory while the photos are worked on
        np.save(work / 'points.npy', q)
        del q, c, k, ac
        q = np.load(work / 'points.npy', mmap_mode='r')
        for scan in cfg['scans']:
            if scan.get('photos') and scan['name'] not in done:
                mine = (q, fit, heights) if scan is first else (lambda r: (r[0], r[2], r[3]))(points(scan))
                if scan.get('passers'):
                    gone = passers(mine[0], q, np.array([p.at for p in ph.load(raw / scan['photos'], mine[1])]), inner)
                    log(f'{scan["name"]}: {gone.sum()} points of people who stood outside left out')
                    mine = (mine[0][~gone], *mine[1:])
                take_photos(scan, *mine, plan, cfg, ground, levels, out, raw, painter)
                del mine
                finished(scan['name'])
        if 'names' not in done:
            without_names(levels, cfg, out, work / 'pictures', man['box'])
            shutil.rmtree(work / 'pictures', ignore_errors=True)
            finished('names')
        close = Zone(plan.outline.buffer(3), 0.1)
        for level, (p, pc, eyes) in public.items():
            e, h = levels[str(level)], heights[level]
            if f'drawn {level}' in done:
                continue
            at, n0 = viewpoints(level, p, plan, cfg, eyes, np.array([[v['x'], v['y']] for v in e['panos']]).reshape(-1, 2)), len(e['panos'])
            if len(at):
                k = np.concatenate([i + np.flatnonzero((b[:, 2] > h - 0.6) & (b[:, 2] < h + 4.2) & close(b[:, 0], b[:, 1])) for i, b in blocks(q)])
                painter.depth = ph.Depth(np.vstack([q[k], around[(around[:, 2] > h - 4) & ~close(around[:, 0], around[:, 1])]]), cfg['voxel_m'], just_places)
                del k
                for n, (x, y) in enumerate(at):
                    z = cfg['pano']['eye_m']
                    im, dep, covered = painter.at((x, y, z + h + float(ground[level](x, y)[0])))
                    if covered >= cfg['pano']['min_cover']:
                        e['panos'].append(save_pano(f'L{level}_{n:03d}', im, dep, (x, y), z, None, cfg, out))
                    else:
                        log(f'L{level}: no picture at {x:.1f}, {y:.1f}: only {covered:.0%} of it have points')
                painter.depth = None
            log(f'L{level}: {len(e["panos"]) - n0} pictures drawn from the points')
            finished(f'drawn {level}')
        del q
        (work / 'points.npy').unlink()
        contact_sheets(out, levels, work / 'check')

    # 3 walls and floors finer from the pictures
    for level, e in levels.items():
        part, faces = cfg['outdoor' if level == '0' else 'indoor'], pickle.loads((work / f'L{level}_walls.pkl').read_bytes())
        zone = Zone(plan.public(int(level), 0.05)) if int(level) else (lambda x, y: np.ones(len(x), bool))
        if any('h' in p for p in e['panos']) and f'finer {level}' not in done:
            sharpen.run(level, faces, e['floor'], e['panos'], out, zone, ground[int(level)], part['fine'], log)
            walls = Walls(part['fine']['wall_px_m'], 0, 0, 0)
            walls.faces = faces
            e['walls'] = walls.write(f'L{level}_walls', out)
            finished(f'finer {level}')

    # 4 swap in, report
    del man['done']
    (out / 'manifest.json').write_text(json.dumps(man, separators=(',', ':')), encoding='utf-8')
    shutil.rmtree(final, ignore_errors=True)
    out.rename(final)
    sizes = [f.stat().st_size for f in final.iterdir()]
    rep = {'floors_m': {k: round(v, 3) for k, v in heights.items()}, 'turn_deg': round(fit['turn_deg'], 2),
           'plan_against_scan': np.round(fit['form'], 5).tolist(), 'median_wall_distance_m': round(fit['median_m'], 3), 'within_12cm': round(fit['within_12cm'], 3),
           'pictures': {k: len(v['panos']) for k, v in levels.items()}, 'web_files': len(sizes), 'web_mb': round(sum(sizes) / 1e6, 1), 'largest_mb': round(max(sizes) / 1e6, 2)}
    (work / 'build_report.json').write_text(json.dumps(rep, indent=1), encoding='utf-8')
    log(f'done: {len(sizes)} files, {rep["web_mb"]} MB, largest {rep["largest_mb"]} MB')


if __name__ == '__main__':
    main()
