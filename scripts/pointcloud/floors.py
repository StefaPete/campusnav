"""Picture of a whole floor from above for the photo view. Rooms the scanner was in show their floor as scanned: only the floor's own surface,
nothing that stands on it. In rooms it never saw, or only through a window, the floor in front of their own door goes on (its measured colour,
the scan's carpet structure), because nothing else is known about them.
"""
import json
import math

import cv2
import numpy as np
from PIL import Image
from scipy import ndimage

SHOWN = 0.5  # a room is shown as scanned if the scanner was in it and saw at least this share of its floor
SEEN_M2, SEEN_SHARE = 1.5, 0.1  # its own colour counts from this area and share on
GREY = 0.2  # colours with less than this between their channels are the building's carpet, only the light differs from door to door
TILE_M, NEAR_M = 1.6, 1.3


def raster(p, c, x0, y0, w, h, px):
    """Mean colour per pixel, number of points."""
    i, j = np.floor((p[:, 0] - x0) / px).astype(int), h - 1 - np.floor((p[:, 1] - y0) / px).astype(int)
    k = (i >= 0) & (i < w) & (j >= 0) & (j < h)
    at = j[k] * w + i[k]
    n = np.bincount(at, minlength=w * h).reshape(h, w)
    return np.stack([np.bincount(at, v, minlength=w * h).reshape(h, w) for v in c[k].T], 2) / np.maximum(1, n)[..., None], n


def structure(im, n, good, px):
    """The grain of the most even piece of scanned floor, 1 on average, mirrored so that it can be repeated."""
    t = int(TILE_M / px)
    grey = im.mean(2).astype(np.float32)
    wide = cv2.GaussianBlur(grey, (0, 0), 0.12 / px)
    whole = cv2.blur((good & (n > 0)).astype(np.float32), (t, t), borderType=cv2.BORDER_CONSTANT)
    mean = cv2.blur(wide, (t, t))
    uneven = np.sqrt(np.maximum(0, cv2.blur(wide * wide, (t, t)) - mean * mean)) / np.maximum(1, mean)
    y, x = np.unravel_index(np.argmin(np.where(whole > min(0.9, whole.max() * 0.98), uneven, 9)), uneven.shape)
    y, x = max(0, y - t // 2), max(0, x - t // 2)
    piece = im[y:y + t, x:x + t].astype(np.float32)
    piece /= np.maximum(1, cv2.GaussianBlur(piece, (0, 0), 0.09 / px))
    return np.clip(np.block([[[piece], [piece[:, ::-1]]], [[piece[::-1]], [piece[::-1, ::-1]]]]), 0.6, 1.5)


def floor_picture(level, p, c, plan, doors, eyes, px, out):
    """p: points of the floor in all rooms (metres), c: their colours; doors: [(room, room, x, y)]; eyes: the scanner's way on this floor."""
    rooms = plan.rooms[(plan.rooms.level == level) & ~plan.rooms.category.isin(plan.cfg['open_air_categories'])]
    b = rooms.total_bounds
    x0, y0 = math.floor(b[0] / px - 8) * px, math.floor(b[1] / px - 8) * px
    w, h = int((b[2] - x0) / px) + 9, int((b[3] - y0) / px) + 9
    im, n = raster(p, c, x0, y0, w, h, px)
    dist, near = ndimage.distance_transform_edt(n == 0, return_indices=True)
    im = im[near[0], near[1]].astype(np.uint8)
    im = np.where((dist > 1.5)[..., None], cv2.GaussianBlur(im, (0, 0), 1.2), im)
    full, k = cv2.blur((n > 0).astype(np.float32), (int(0.5 / px) | 1,) * 2), np.ones((int(0.3 / px) | 1,) * 2, np.uint8)
    seen = (dist * px < 0.35) & (full > 0.1)  # not where only a few far measurements lie
    seen = cv2.morphologyEx(cv2.morphologyEx(seen.astype(np.uint8), cv2.MORPH_CLOSE, k), cv2.MORPH_OPEN, k) > 0

    lab = np.zeros((h, w), np.int32)  # which room a pixel belongs to, walls to the nearest one
    for i, g in enumerate(rooms.geometry, 1):
        for q in getattr(g, 'geoms', [g]):
            cv2.fillPoly(lab, [np.round((np.array(q.exterior.coords) - [x0, y0]) / px * [1, -1] + [-0.5, h - 0.5]).astype(np.int32)], i)
    d, at = ndimage.distance_transform_edt(lab == 0, return_indices=True)
    lab = np.where(d * px < 0.12, lab[at[0], at[1]], 0)

    grey = lambda v: np.ptp(v, axis=-1) < GREY * np.max(v, axis=-1)

    def main(v):
        """The colour that covers more of a piece of floor: its carpet or its coloured covering, not a mix of both."""
        v = v.astype(int)
        g = grey(v)
        return np.median(v[g] if g.mean() > 0.4 else v[~g], 0)

    ids, colour, shown = {r: i for i, r in enumerate(rooms.room_id, 1)}, {}, set()
    walks = {ids[r] for r in rooms.room_id[rooms.category == 'circulation']}
    u, v = np.floor((eyes[:, 0] - x0) / px).astype(int), h - 1 - np.floor((eyes[:, 1] - y0) / px).astype(int)
    k = (u >= 0) & (u < w) & (v >= 0) & (v < h)
    visited = set(np.unique(lab[v[k], u[k]]))
    for r, i in ids.items():
        own, all_ = seen & (lab == i), (lab == i).sum()
        if own.sum() * px * px > SEEN_M2 and own.sum() > SEEN_SHARE * all_:
            colour[i] = main(im[own])
            shown |= {i} if i in visited and own.sum() > SHOWN * all_ else set()
    seen &= np.isin(lab, list(shown))
    walk = seen & np.isin(lab, list(walks))
    carpet = np.median(im[walk][grey(im[walk].astype(int))], 0)
    X, Y = np.arange(w), np.arange(h)
    links = [(ids[a], ids[b_], x, y) for a, b_, x, y in doors if a in ids and b_ in ids]
    while True:  # from the scanned floors through the doors
        more = {}
        for a, b_, x, y in links:
            for i, j in ((a, b_), (b_, a)):
                if i in colour or j not in colour or i in more:
                    continue
                u, v = (x - x0) / px, h - (y - y0) / px
                box = np.s_[max(0, int(v - NEAR_M / px)):int(v + NEAR_M / px), max(0, int(u - NEAR_M / px)):int(u + NEAR_M / px)]
                m = seen[box] & (lab[box] == j)
                more[i] = main(im[box][m]) if m.sum() * px * px > 0.3 else colour[j]
        if not more:
            break
        colour.update(more)
    have = np.isin(lab, list(colour))
    for i in ids.values():  # no door in the plan: the nearest floor
        if i not in colour:
            q = np.where(lab == i)
            j, k_ = q[0][len(q[0]) // 2], q[1][len(q[0]) // 2]
            g = np.where(have[::8, ::8], np.hypot(Y[::8, None] - j, X[None, ::8] - k_), np.inf)
            colour[i] = colour[lab[tuple(8 * v for v in np.unravel_index(np.argmin(g), g.shape))]]

    s = structure(im, n, seen, px)
    tex = (s[Y[:, None] % s.shape[0], X[None] % s.shape[1]] + s[X[None] % s.shape[0], (Y[:, None] + X[None] // 3) % s.shape[1]]) / 2  # no visible repeats
    light = ndimage.zoom(np.random.default_rng(level).normal(0, 1, (int(h * px / 2.5) + 4, int(w * px / 2.5) + 4)), 2.5 / px, order=3)[:h, :w]
    lut = np.zeros((max(ids.values()) + 1, 3), np.float32)
    for i, v in colour.items():
        lut[i] = carpet if grey(v) and i not in shown else v
    made = np.clip(lut[lab] * tex * (1 + 0.04 * light)[..., None], 0, 255)
    e = np.clip(ndimage.distance_transform_edt(seen) * px / 0.25, 0, 1)[..., None]  # soft change from what was seen to what goes on
    im = np.where(lab[..., None] > 0, im * e + made * (1 - e), 0).astype(np.uint8)
    f = f'L{level}_floor.webp'
    Image.fromarray(np.dstack([im, (lab > 0).astype(np.uint8) * 255])).save(out / f, quality=80, method=6)
    share = lambda which: round(float(np.isin(lab, list(which)).sum() / (lab > 0).sum()), 2)
    return {'f': f, 'x0': round(float(x0), 3), 'y0': round(float(y0), 3), 'x1': round(float(x0 + w * px), 3), 'y1': round(float(y0 + h * px), 3),
            'rgb': [int(v) for v in np.median(im[lab > 0], 0)], 'bytes': (out / f).stat().st_size}, \
        {'rooms': len(ids), 'as_scanned': len(shown), 'their_share_of_the_area': share(shown)}


def read_doors(path, plan):
    """[(room, room, x, y)] of all doors and openings between two rooms."""
    q = [(f['properties'], f['geometry']['coordinates']) for f in json.loads(path.read_text(encoding='utf-8'))['features']]
    return [(a['room_a'], a['room_b'], (x - plan.lon0) * plan.kx, (y - plan.lat0) * plan.ky) for a, (x, y) in q if a.get('room_a') and a.get('room_b')]
