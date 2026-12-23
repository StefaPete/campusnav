"""Where was the scan taken? Fits a scan in its own coordinates (turned and shifted by any amount, own height zero) to the app's floor plan.

1 floor heights: horizontal surfaces with walls above them; 2 direction: the walls' main direction leaves four candidates; 3 place: for each,
the scan's upright surfaces are slid over a picture of the plan's walls and the buildings' outlines (correlation by FFT); 4 refinement: point to
line, first with everything, then with this building's walls only. No GNSS needed; a scan in map coordinates works the same way.
"""
import math

import numpy as np
from scipy import fft, ndimage
from scipy.spatial import cKDTree

from common import Zone, rot


def floor_heights(z, expected, search=1.2):
    """Heights of the floors in the scan. The offset (scan minus expected) at which most floors fit is found first; the lowest expected
    floor must be among them (scans start on the ground). A ceiling can still pass for a floor: see confirm_floors."""
    st = 0.02
    lo = float(z.min()) - 2
    n = np.bincount(((z - lo) / st).astype(int), minlength=int((float(z.max()) + 2 - lo) / st) + 2).astype(float)
    c, i = np.r_[0, np.cumsum(n)], np.arange(len(n))
    span = lambda a, b: c[np.clip(i + b, 0, len(n))] - c[np.clip(i + a, 0, len(n))]
    f = np.where(span(5, 40) > span(-40, -4), n, 0)  # 0.1 .. 0.8 m above against below: a ceiling has its walls below
    f /= max(1, f.max())
    near, hs, best = ndimage.maximum_filter1d(f, 31), np.array(list(expected.values())), (-1, 0.0)
    for dz in np.arange(-80, 80, 0.1):
        k = np.round((hs + dz - lo) / st).astype(int)
        v = np.where((k >= 0) & (k < len(n)), near[np.clip(k, 0, len(n) - 1)], 0)
        best = max(best, (np.minimum(v, 0.35).sum() - (1 if v[0] < 0.2 else 0), dz))
    out = {}
    for level, h in expected.items():
        w = np.abs(lo + (i + 0.5) * st - h - best[1]) <= search / 2
        if w.any() and f[w].max() > 0.01:
            m = lo + (np.flatnonzero(w)[f[w].argmax()] + 0.5) * st
            out[level] = float(np.median(z[np.abs(z - m) < 0.03]))
    return out


def confirm_floors(p, floors, plan, expected, share=0.25):
    """After the scan was placed: each floor's height measured in its own public rooms, near its expected height over the lowest one.
    A floor covers its rooms and has walls standing on it (a ceiling seen from below has not); floors without them were not scanned."""
    out, low = {}, min(floors)
    grid = lambda q: len(np.unique(np.floor(q[:, :2] / 0.5).astype(np.int32), axis=0)) * 0.25
    for level in expected:
        zone = plan.public(level, -0.1)
        h, r = (out or floors).get(low, floors[low]) + expected[level] - expected[low], 0.5 if level == low else 0.9
        q = p[np.abs(p[:, 2] - h - 0.5) < r + 1.7]
        q = q[Zone(plan.public(level, 0.4))(q[:, 0], q[:, 1])]
        on = q[(np.abs(q[:, 2] - h) < r)]
        on = on[Zone(zone)(on[:, 0], on[:, 1])]
        if len(on) < 1000:
            continue
        n, b = np.histogram(on[:, 2], np.arange(h - r, h + r + 0.01, 0.02))
        tops = [b[i] + 0.01 for i in np.argsort(-n)[:12] if n[i]]
        m = max(tops, key=lambda t: grid(on[np.abs(on[:, 2] - t) < 0.04]))
        on = on[np.abs(on[:, 2] - m) < 0.05]
        if grid(on) >= share * zone.area and grid(q[np.abs(q[:, 2] - m - 1.3) < 0.3]) >= share * zone.length * 0.5:
            out[level] = float(np.median(on[:, 2]))
    if low not in out:
        raise SystemExit(f'Level {low} was not found in the scan: is it a scan of {plan.cfg["building"]}?')
    return out


def faces(geom, step=0.05):
    """Points every 'step' along a polygon's outline, with the outline's normal."""
    p, n = [], []
    for ln in getattr(geom, 'geoms', [geom]):
        c = np.array(ln.coords)[:, :2]
        for a, b in zip(c, c[1:]):
            L = float(np.hypot(*(b - a)))
            if L > 0.02:
                t = np.arange(0, L, step)[:, None] / L
                p.append(a + (b - a) * t), n.append(np.tile([(b - a)[1] / L, -(b - a)[0] / L], (len(t), 1)))
    return np.vstack(p), np.vstack(n)


def uprights(p, z0, z1, cell=0.05, layer=0.1, share=0.8):
    """Middle of the 5 cm columns that are filled with points over most of the height z0 .. z1: walls, posts, door leaves."""
    q = p[(p[:, 2] > z0) & (p[:, 2] < z1)]
    if len(q) < 100:
        return np.empty((0, 2))
    k = np.floor(q[:, :2] / cell).astype(np.int64)
    o, n = k.min(0), k.max(0) - k.min(0) + 1
    m = int(round((z1 - z0) / layer))
    u = np.unique(((k[:, 0] - o[0]) * n[1] + k[:, 1] - o[1]) * m + np.minimum(m - 1, ((q[:, 2] - z0) / layer).astype(np.int64)))
    cells, count = np.unique(u // m, return_counts=True)
    cells = cells[count >= share * m]
    return np.c_[(cells // n[1] + o[0] + 0.5) * cell, (cells % n[1] + o[1] + 0.5) * cell]


def direction(q):
    """The walls' main direction, 0 .. 90 degrees."""
    _, i = cKDTree(q).query(q, k=12)
    m = q[i] - q[i].mean(1, keepdims=True)
    w, v = np.linalg.eigh(np.einsum('nki,nkj->nij', m, m))
    a = np.degrees(np.arctan2(v[:, 1, 1], v[:, 0, 1]))[w[:, 0] < 0.03 * w[:, 1]] % 90
    h = ndimage.gaussian_filter1d(np.histogram(a, np.arange(0, 90.01, 0.25))[0].astype(float), 2, mode='wrap')
    return (h.argmax() + 0.5) * 0.25


def locate(p, floors, plan):
    """Returns {A (2 x 2), shift [x, y]} with plan = A @ scan + shift (A: a turn and at most about 1 % of stretch or shear), and how well it fits."""
    S, D, N, far = [], [], [], lambda q, l: np.c_[q, np.full(len(q), l * 1000.0)]  # floors never match each other
    for level, h in floors.items():
        q = uprights(p, h + 1.0, h + 2.0)
        w = plan.walls[plan.walls.level == level]
        if len(q) and len(w):
            d, n = faces(w.union_all().boundary)
            S.append(far(q, level)), D.append(far(d, level)), N.append(n)
    s, d, n = np.vstack(S), np.vstack(D), np.vstack(N)
    near = np.hypot(*(s[:, :2] - np.median(s[:, :2], 0)).T) < 80
    s = s[near]
    od, on = faces(plan.outlines.union_all().boundary)
    k = np.hypot(*od.T) < 140
    od, on = np.vstack([far(od[k], l) for l in floors]), np.vstack([on[k]] * len(floors))
    px, size, c = 0.2, 1400, s[:, :2].mean(0)

    def picture(q, w):
        im = np.zeros((size, size), np.float32)
        i = np.floor(q / px).astype(int) + size // 2
        k = ((i >= 0) & (i < size)).all(1)
        np.add.at(im, (i[k, 1], i[k, 0]), w)
        return im
    base = direction(d[:, :2]) - direction(s[:, :2])
    maps = {}
    for level in floors:
        m = np.maximum(np.minimum(picture(d[d[:, 2] == level * 1000, :2], 1), 1), 0.5 * np.minimum(picture(od[:len(on) // len(floors), :2], 1), 1))
        maps[level] = np.conj(fft.rfft2(ndimage.gaussian_filter(m, 1.0), workers=-1))
    found = []
    for turn in range(4):
        for da in np.arange(-1.5, 1.51, 0.5):
            a = math.radians(base + 90 * turn + da)
            X = 0
            for level in floors:
                q = (s[s[:, 2] == level * 1000, :2] - c) @ rot(a).T
                if len(q):
                    X = X + maps[level] * fft.rfft2(np.minimum(picture(q, 1), 3), workers=-1)
            X = fft.irfft2(np.conj(X), s=(size, size), workers=-1)
            j, i = np.unravel_index(X.argmax(), X.shape)
            found.append((float(X.max()), turn, a, np.array([(v if v < size // 2 else v - size) * px for v in (i, j)])))
    found.sort(key=lambda r: -r[0])
    second = next((r[0] for r in found if r[1] != found[0][1]), 0) / found[0][0]

    def fit(s, d, n, a, t, stages):
        tree = cKDTree(d)
        at = lambda a, t: np.c_[(s[:, :2] - c) @ rot(a).T + t, s[:, 2]]
        for lim, rounds in stages:
            for _ in range(rounds):
                m = at(a, t)
                r, i = tree.query(m, distance_upper_bound=lim)
                k = np.isfinite(r)
                nn = n[i[k]]
                e = ((d[i[k], :2] - m[k, :2]) * nn).sum(1)
                w = 1 / (1 + (3 * e / lim) ** 2)
                A = np.c_[nn, nn[:, 1] * m[k, 0] - nn[:, 0] * m[k, 1]]
                x, *_ = np.linalg.lstsq(A * w[:, None], e * w, rcond=None)
                a, t = a + x[2], rot(x[2]) @ t + x[:2]
        m = at(a, t)
        return a, t, m, tree.query(m)[0]
    _, _, a, t = found[0]
    a, t, m, _ = fit(s, np.vstack([d, od]), np.vstack([n, on]), a, t, [(1.0, 10), (0.5, 10), (0.25, 15)])
    mine = Zone(plan.inside(buffer=0.4))(m[:, 0], m[:, 1])
    s = s[mine]
    # long walls let the turn settle slightly off: try turns around it, keep the one with most points right on a wall
    best = max((fit(s, d, n, a + math.radians(da), t, [(0.3, 5), (0.1, 6), (0.05, 6)]) for da in np.arange(-0.4, 0.41, 0.1)),
               key=lambda r: np.exp(-(r[3] / 0.02) ** 2).mean())
    a, t, m, r = best
    A, t = rot(a), t - rot(a) @ c
    # the plan itself can be a little stretched or sheared (drawings, map projection): the same is done to the scan so that both agree
    tree, count = cKDTree(d), len(s)
    for lim, rounds in ((0.5, 8), (0.3, 8), (0.15, 8), (0.08, 8)):
        for _ in range(rounds):
            p = np.c_[s[:, :2] @ A.T + t, s[:, 2]]
            r, i = tree.query(p, distance_upper_bound=lim)
            k = np.isfinite(r)
            nn, (x, y) = n[i[k]], p[k, :2].T
            e = ((d[i[k], :2] - p[k, :2]) * nn).sum(1)
            w = 1 / (1 + (3 * e / lim) ** 2)
            M = np.c_[nn, nn[:, 0] * x, nn[:, 0] * y, nn[:, 1] * x, nn[:, 1] * y] * w[:, None]
            U = A @ np.linalg.inv(rot(math.atan2(A[1, 0] - A[0, 1], A[0, 0] + A[1, 1]))) - np.eye(2)  # what is not a turn stays small
            hold = np.zeros((4, 6))
            hold[:, 2:] = np.array([[1, 0, 0, 0], [0, 0, 0, 1], [0, 1, 1, 0], [0, 0, 0, 0]]) * math.sqrt(0.08 * k.sum())
            z, *_ = np.linalg.lstsq(np.vstack([M, hold]), np.r_[e * w, -hold[:, 2:] @ U.ravel()], rcond=None)
            B = np.eye(2) + z[2:].reshape(2, 2)
            A, t = B @ A, B @ t + z[:2]
    p = np.c_[s[:, :2] @ A.T + t, s[:, 2]]
    r = tree.query(p)[0]
    return {'A': A, 'shift': t, 'median_m': float(np.median(r)), 'within_12cm': float((r < 0.12).mean()), 'second_best': second, 'wall_points': count,
            'residual': (p, r)}
