"""Round 18: the 360 degree pictures are sharper than the colours of the points, but each of them is turned by up to a degree and shifted by a few
centimetres against the scan. Both errors are measured here on the walls: what a picture shows of a wall against the wall's own picture. Then
- the camera window gets every picture's correction and its tone against its neighbours (manifest: c, g; the pictures themselves stay as they are),
- the walls of the photo view get their fine detail from the pictures that see them best; the slow changes of colour stay those of the points.
Only what the published pictures show is used: people, names and private rooms are already taken out of them. Rooms without a picture of their
own (teaching rooms) keep their walls."""
import math
import warnings

import cv2
import numpy as np
from PIL import Image
from scipy.spatial.transform import Rotation

import photos as ph
from surfaces import blur

NEAR = 0.35  # m: narrower walls say nothing about a picture's place
SLOW, BARE = 0.4, 0.07  # m: changes of colour slower than this stay those of the points; on the bare wall (light, reflections) already faster ones
TINT = 0.15  # a picture's tint changes by no more than this share: white paper on a coloured wall stays white


class Shot:
    """A published picture: where it stands (height as scanned), its colours and distances, its correction."""

    def __init__(self, e, z, folder):
        self.e, self.at = e, np.float64([e['x'], e['y'], z])
        self.im = cv2.imread(str(folder / f'{e["f"]}.webp'))[..., ::-1].copy()
        self.d = np.float32(0.3 * 200 ** (cv2.imread(str(folder / f'{e["f"]}.png'), 0) / 255.0))
        self.R, self.t, self.gain = np.eye(3), np.zeros(3), np.ones(3)

    def look(self, P):
        """Distance to places, whether nothing stands before them, whether something is there (and not only far behind), their pixel."""
        r = (P - (self.at + self.t)).astype(np.float32)
        n = np.sqrt((r * r).sum(-1))
        h, w = self.d.shape
        i, j = ph.to_pixel(r, w, h, 60)
        d = cv2.remap(self.d, i.astype(np.float32), j.astype(np.float32), cv2.INTER_NEAREST, borderMode=cv2.BORDER_WRAP)
        free, there = d > 0.965 * n - 0.05, d < 1.04 * n + 0.22
        h, w = self.im.shape[:2]
        i, j = ph.to_pixel(r @ self.R.astype(np.float32), w, h, 60)
        return n, free & (j > 3) & (j < h - 4), there, i.astype(np.float32), j.astype(np.float32)

    def read(self, i, j):
        return cv2.remap(self.im, i, j, cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP)


class Face:
    """A wall with its picture at px metres per pixel; every pixel has its place, also where a door lies deeper than the wall."""

    def __init__(self, f, px, height):
        a, b = np.float64(f['a']), np.float64(f['b'])
        self.f, self.px, self.a, self.len, (z0, z1) = f, px, a, float(np.hypot(*(b - a))), f['z']
        self.t = (b - a) / self.len
        self.n = np.float64([-self.t[1], self.t[0]])
        self.w, self.h = max(2, round(self.len / px)), round((z1 - z0) / px)
        fit = lambda v, how=cv2.INTER_LINEAR: cv2.resize(v, (self.w, self.h), interpolation=how)
        self.im, self.alpha, self.known = fit(f['im'], cv2.INTER_CUBIC), fit(f['alpha']), fit(f['known'].astype(np.uint8), cv2.INTER_NEAREST) > 0
        s, z = np.meshgrid((np.arange(self.w) + 0.5) / self.w * self.len, z1 - (np.arange(self.h) + 0.5) / self.h * (z1 - z0))
        deep = fit(f['deep'], cv2.INTER_NEAREST)
        x, y = a[0] + self.t[0] * s + self.n[0] * deep, a[1] + self.t[1] * s + self.n[1] * deep
        self.P = np.dstack([x, y, z + (f['base'] if 'base' in f else height(x, y))]).astype(np.float32)
        self.bare = fit(f['bare'].astype(np.float32)) > 0.5
        # panes and open doors, of which the scan has nothing or single points: pieces that are taken from one picture as a whole
        r = np.ones((round(0.12 / px) | 1,) * 2, np.uint8)
        gap = cv2.morphologyEx(np.pad((~self.known).astype(np.uint8), 20, mode='edge'), cv2.MORPH_CLOSE, r)
        gap = cv2.morphologyEx(gap, cv2.MORPH_OPEN, r)[20:-20, 20:-20]
        self.through = ~self.known & (self.alpha > 200) | (deep < -0.1 if 'base' in f else False)  # no echo, or one from behind a window
        self.known &= gap == 0
        n, lab = cv2.connectedComponents(gap, connectivity=4)
        self.parts, self.slow, self.fade = [lab == i for i in range(1, n)], SLOW, 0.02

    def before(self, s):
        return ((s.at + s.t)[:2] - self.a) @ self.n


class Ground:
    """A square of the floor's picture."""
    n, parts, slow, fade, through = None, [], 0.12, 0.12, False

    def __init__(self, im, known, x0, y1, px, height):
        self.im, self.known, self.px, (self.h, self.w) = im, known, px, known.shape
        x, y = np.meshgrid(x0 + (np.arange(self.w) + 0.5) * px, y1 - (np.arange(self.h) + 0.5) * px)
        self.P, self.bare = np.dstack([x, y, height(x, y)]).astype(np.float32), np.zeros_like(known)

    def before(self, s):
        return (s.at + s.t)[2] - self.P[..., 2]


def pairs(shots, faces, reach):
    """Which picture stands before which wall."""
    out = []
    for i, s in enumerate(shots):
        for k, f in enumerate(faces):
            off, along = (s.at[:2] - f.a) @ f.n, (s.at[:2] - f.a) @ f.t
            if 0.25 < off and math.hypot(off, max(0, -along, along - f.len)) < reach and not f.f['room']:
                out.append((i, k))
    return out


# ---------- place and direction ----------
def fine(im, w, r=8):
    g = cv2.cvtColor(im, cv2.COLOR_RGB2GRAY).astype(np.float32)
    return (g - cv2.GaussianBlur(g * w, (0, 0), r) / np.maximum(cv2.GaussianBlur(w, (0, 0), r), 1e-3)) * w


def misses(s, f, picture, far, tile=80, reach=7):
    """Places on a wall (every 40 cm), its directions, how far along it and up the picture's content lies from the wall's own (None: cannot be
    said), how sure that is, how far below the wall's top."""
    n, ok, there, i, j = s.look(f.P)
    ok &= there & (((s.at + s.t)[:2] - f.a) @ f.n / np.maximum(n, 1e-6) > 0.2) & (n < reach) & f.known
    if ok.mean() < 0.02:
        return []
    w, out = ok.astype(np.float32), []
    g, q = fine(cv2.GaussianBlur(s.read(i, j), (0, 0), 1.0), w), np.pad(fine(picture, w), far)
    for y in range(0, f.h - 40, tile // 2):
        for x in range(0, max(1, f.w - 40), tile // 2):
            y1, x1 = min(f.h, y + tile), min(f.w, x + tile)
            if min(y1 - y, x1 - x) < 44 or w[y:y1, x:x1].mean() < 0.85:
                continue
            a, b = g[y:y1, x:x1], q[y:y1 + 2 * far, x:x1 + 2 * far]
            if min(a.std(), b.std()) < 2.2:
                continue
            c = cv2.matchTemplate(b, a, cv2.TM_CCOEFF_NORMED)
            _, v, _, (u, o) = cv2.minMaxLoc(c)
            if v < 0.5:
                continue
            res = []
            for line, at in ((c[o], u), (c[:, u], o)):
                if v - max(line[0], line[-1]) < 0.1:  # says nothing about this direction (a skirting board: only its height)
                    res.append(None)
                elif 0 < at < 2 * far:
                    l, m, r = line[at - 1:at + 2]
                    res.append((at - far + (0 if l - 2 * m + r == 0 else 0.5 * (l - r) / (l - 2 * m + r))) * f.px)
            if len(res) == 2 and res != [None, None]:
                out.append((f.P[(y + y1) // 2, (x + x1) // 2], f.t, f.n, res[0], None if res[1] is None else -res[1], v, (y + y1) / 2 * f.px))
    return out


def solve(s, ms):
    """The small turn and shift that take these misses away (least squares, single wrong ones count less; no large corrections without need)."""
    if len(ms) < 4:
        return None
    A, b, sure = [], [], []
    for P, t, n, along, up, v, _ in ms:
        r = P - (s.at + s.t)
        M = np.eye(3) - np.outer(r, np.r_[n, 0.0]) / (r @ np.r_[n, 0.0])  # a ray that moves meets the wall there
        K = np.array([[0, r[2], -r[1]], [-r[2], 0, r[0]], [r[1], -r[0], 0]])
        for u, d in ((np.r_[t, 0.0], along), (np.float64([0, 0, 1]), up)):
            if d is not None:
                A.append(np.r_[u @ M @ K, u @ M])
                b.append(d)
                sure.append(2 * v - 0.8)
    A, b, sure, x = np.array(A), np.array(b), np.array(sure), np.zeros(6)
    usual = np.diag(np.r_[[1 / math.radians(0.6)] * 3, [1 / 0.03] * 3] ** 2)
    for _ in range(12):
        w = sure / np.maximum(1, np.abs(b - A @ x) / 0.008) / 0.008 ** 2
        x = np.linalg.solve(A.T @ (A * w[:, None]) + usual, A.T @ (w * b))
    return x, np.median(np.abs(b)), np.median(np.abs(b - A @ x))


def settle(shots, faces, see, log, rounds=4):
    """From the third round on against the walls' new pictures: then the pictures also fit each other."""
    now = [f.im for f in faces]
    for n in range(rounds):
        ms, res = {}, []
        for i, k in see:
            if faces[k].len > NEAR:
                ms.setdefault(i, []).extend(misses(shots[i], faces[k], now[k], 9 if n < 2 else 6))
        for i, m in ms.items():
            r = solve(shots[i], m)
            if r:
                s, (x, before, after) = shots[i], r
                s.R, s.t = Rotation.from_rotvec(x[:3]).as_matrix() @ s.R, s.t + x[3:]
                res.append((before * 100, after * 100))
        if not res:
            return
        log(f'  round {n + 1}: {len(res)} of {len(shots)} pictures; off the walls by {np.median(res, 0)[0]:.2f} cm before, {np.median(res, 0)[1]:.2f} cm after (median)')
        if 0 < n < rounds - 1:
            for k, im in sharper(shots, faces, see).items():
                now[k] = im
    turn, shift = (np.array(v) for v in zip(*((np.degrees(np.linalg.norm(Rotation.from_matrix(s.R).as_rotvec())), np.linalg.norm(s.t)) for s in shots)))
    log(f'  pictures turned by {np.median(turn):.2f} deg (median; at most {turn.max():.2f}), shifted by {np.median(shift) * 100:.1f} cm (at most {shift.max() * 100:.1f})')


def tones(shots, reach=5.0):
    """One factor per colour and picture, so that neighbours show a place equally light."""
    w = 72
    v, A, b, sure, soft = ph.directions(w, 50), [], [], [], [cv2.GaussianBlur(s.im, (0, 0), 6) for s in shots]
    for i, s in enumerate(shots):
        r = v @ s.R.T.astype(np.float32)  # true directions of a coarse grid of its pixels
        x, y = ph.to_pixel(r, s.d.shape[1], s.d.shape[0], 60)
        d = cv2.remap(s.d, x.astype(np.float32), y.astype(np.float32), cv2.INTER_NEAREST, borderMode=cv2.BORDER_WRAP)
        P = s.at + s.t + r * d[..., None]
        x, y = ph.to_pixel(v, s.im.shape[1], s.im.shape[0], 60)
        mine = cv2.remap(soft[i], x.astype(np.float32), y.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP).astype(np.float32)
        for k, o in enumerate(shots):
            if k == i or np.linalg.norm(o.at - s.at) > reach:
                continue
            _, ok, there, x, y = o.look(P)
            ok &= there
            its = cv2.remap(soft[k], x, y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP).astype(np.float32)
            ok &= (d < 12) & (mine.min(-1) > 25) & (its.min(-1) > 25) & (mine.max(-1) < 235) & (its.max(-1) < 235)
            if ok.sum() > 60:
                row = np.zeros(len(shots))
                row[i], row[k] = 1, -1
                A.append(row)
                b.append(np.median(np.log(its[ok] / mine[ok]), 0))
                sure.append(ok.sum() / 600)
    if not A:
        return
    A, b, sure = np.array(A), np.array(b), np.array(sure)
    g = np.linalg.solve(A.T @ (A * sure[:, None]) + 0.5 * np.eye(len(shots)), A.T @ (b * sure[:, None]))
    for s, v in zip(shots, np.exp(np.clip(g - np.median(g, 0), -0.3, 0.3))):
        s.gain = v


# ---------- the walls' new pictures ----------
def sharper(shots, faces, see, reach=8.0):
    """The new pictures of the walls that a picture sees."""
    by, out = {}, {}
    for i, k in see:
        by.setdefault(k, []).append(shots[i])
    for k, near in by.items():
        im = piece(faces[k], near, reach)
        if im is not None:
            out[k] = im
    return out


def piece(f, shots, reach, least=25.0):
    """One wall or piece of the floor. least: pixels per metre a picture must have there to be used."""
    seen, soft = [], lambda m, r: blur(m, r / f.px)
    edge = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * round(0.035 / f.px) + 1,) * 2)
    for s in shots:
        n, ok, there, x, y = s.look(f.P)
        there |= f.through
        for p in f.parts:  # a door that is closed in the picture, or a pane
            there[p] = (there & ok)[p].mean() > 0.35 or (f.alpha[p] > 200).mean() > 0.5
        slant = np.clip(f.before(s) / np.maximum(n, 1e-6), 0, 1)
        ok &= there & (slant > 0.17) & (n < reach)
        if ok.mean() < 0.01:
            continue
        ok = cv2.morphologyEx(np.pad(ok.astype(np.uint8), 9, mode='edge'), cv2.MORPH_CLOSE, edge)
        ok = cv2.erode(ok, edge)[9:-9, 9:-9]  # nothing right beside what stands in front
        q = np.where(ok > 0, np.sqrt(slant) * s.im.shape[1] / (2 * math.pi) / np.maximum(n, 0.3), 0).astype(np.float32)
        q[q < least] = 0
        for p in f.parts:
            q[p] = np.where(q[p] > 0, q[p].mean(), 0)
        if (q > 0).any():
            if f.n is not None:
                x, y = bent(s, f, x, y)
            im = tone(s.read(x, y).astype(np.float32) * s.gain.astype(np.float32), f.im.astype(np.float32), q > 0, f)
            seen.append((q, im, np.abs(soft(im, 0.04) - soft(f.im.astype(np.float32), 0.04)).max(-1) * f.known))
    if not seen:
        return None
    Q, rank = np.stack([v[0] for v in seen]), []
    for q, _, other in seen:  # sharp, a large piece at a time, and the same things as the points show
        there = (q > 0).astype(np.float32)
        rank.append(soft(q * np.exp(-(other / 60) ** 2), 0.2) / np.maximum(soft(there, 0.2), 1e-3) * (0.3 + 0.7 * soft(there, 0.3)) * there)
    first, base = np.stack(rank).argmax(0), f.im.astype(np.float32)
    new, sum_ = np.zeros_like(base), np.zeros(base.shape[:2], np.float32)
    for m, (q, im, _) in enumerate(seen):
        mine = (first == m) & (q > 0)
        if mine.any():
            w = soft(mine.astype(np.float32), 0.02) * (q > 0)
            new += im * w[..., None]
            sum_ += w
    new /= np.maximum(sum_, 1e-6)[..., None]
    f.filled = soft((sum_ > 0).astype(np.float32), f.fade) * (sum_ > 0) * np.clip((Q.max(0) - least) / 20, 0, 1)
    return np.clip(base * (1 - f.filled[..., None]) + new * f.filled[..., None], 0, 255).astype(np.uint8)


def bent(s, f, x, y):
    """The camera has several lenses: near walls do not fit everywhere, however it is turned. What is still off (up to 8 cm) is taken out
    piece by piece, against the wall's picture from the points, which is straight."""
    ms = misses(s, f, f.im, 8)
    if not ms:
        return x, y
    at = np.array([[(m[0][:2] - f.a) @ f.t, m[6], m[3] or 0, m[4] or 0, (2 * m[5] - 0.8) * (m[3] is not None), (2 * m[5] - 0.8) * (m[4] is not None)] for m in ms])
    u, v = np.meshgrid(np.arange(0, f.w + 10, 10), np.arange(0, f.h + 10, 10))
    near = np.exp(-((u[..., None] * f.px - at[:, 0]) ** 2 + (v[..., None] * f.px - at[:, 1]) ** 2) / (2 * 0.3 ** 2))
    mean = lambda value, sure: (near * at[:, sure] * at[:, value]).sum(-1) / ((near * at[:, sure]).sum(-1) + 0.15)
    along, up = (cv2.resize(g.astype(np.float32), (g.shape[1] * 10, g.shape[0] * 10), interpolation=cv2.INTER_LINEAR)[:f.h, :f.w] for g in (mean(2, 4), mean(3, 5)))
    P = f.P - along[..., None] * np.float32([*f.t, 0]) - up[..., None] * np.float32([0, 0, 1])
    return s.look(P)[3:]


def tone(im, base, ok, f):
    """The picture im in the colours of base: their ratio, changing slowly; places where they show different things do not count. On the bare wall,
    which has one colour in base, only the finest detail stays: no lamps, no shadows."""
    step = max(1, round(0.04 / f.px))
    h, w = base.shape[:2]
    small = lambda v: cv2.resize(v.astype(np.float32), (max(1, w // step), max(1, h // step)), interpolation=cv2.INTER_AREA)
    large = lambda v: cv2.resize(v.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
    m, v = small(ok & f.known), np.log((small(base) + 8) / (small(im) + 8))
    c = (m > 0.9).astype(np.float32)
    if c.sum() < 8:
        return im
    mean = lambda c, r: cv2.GaussianBlur(v * c[..., None], (0, 0), r) / np.maximum(cv2.GaussianBlur(c, (0, 0), r), 1e-4)[..., None]
    r, usual = f.slow / (f.px * step), np.median(v[c > 0], 0)
    c *= np.abs(v - usual).max(-1) < 0.5
    for near in (0.3, 0.18):
        if c.sum() > 8:
            c *= np.abs(v - mean(c, r)).max(-1) < near
    there = np.clip(cv2.GaussianBlur(c, (0, 0), r) / 0.05, 0, 1)[..., None]
    g = large(mean(c, r) * there + usual * (1 - there)).reshape(h, w, 3)
    bare = small(ok & f.bare) * (np.abs(v - usual).max(-1) < 1.5)
    if (bare > 0.9).sum() > 8:
        c, r = (bare > 0.9).astype(np.float32), BARE / (f.px * step)
        part = blur(f.bare.astype(np.float32), 2.0)[..., None] * np.clip(2 * large(cv2.GaussianBlur(c, (0, 0), r)) - 0.4, 0, 1)[..., None]
        g += part * (large(mean(c, r)).reshape(h, w, 3) - g)
    light = g.mean(-1, keepdims=True)
    return (im + 8) * np.exp(light + np.clip(g - light, -TINT, TINT)) - 8


def ground(shots, floor, folder, px, zone, height, indoors, reach=4.5, size=6.0, more=1.2):
    """The picture of the floor or the ground, finer where a picture sees it. Floors shine: the colour of a place is the one that most of the pictures
    around show, only the fine structure comes from the best one (carpets; the coloured covering is smooth and mirrors the lamps). zone(x, y):
    where that is allowed."""
    im = cv2.imread(str(folder / floor['f']), cv2.IMREAD_UNCHANGED)
    x0, y0, x1, y1 = (floor[k] for k in ('x0', 'y0', 'x1', 'y1'))
    w, h = round((x1 - x0) / px), round((y1 - y0) / px)
    im = cv2.cvtColor(cv2.resize(im, (w, h), interpolation=cv2.INTER_CUBIC), cv2.COLOR_BGRA2RGBA)
    allowed = lambda g: g.known & zone(g.P[..., 0].ravel(), g.P[..., 1].ravel()).reshape(g.known.shape)

    def squares(im, px, more):
        h, w = im.shape[:2]
        n, m = round(size / px), round(more / px)
        for v in range(0, h, n):
            for u in range(0, w, n):
                a, b, c, d = max(0, v - m), min(h, v + n + m), max(0, u - m), min(w, u + n + m)
                mid = np.array([x0 + (c + d) / 2 * px, y1 - (a + b) / 2 * px])
                near = [s for s in shots if np.linalg.norm(s.at[:2] - mid) < reach + 0.71 * (size + 2 * more)]
                if near:
                    yield v, u, n, a, c, near, Ground(im[a:b, c:d, :3].copy(), im[a:b, c:d, 3] > 200, x0 + c * px, y1 - a * px, px, height)

    # the colours, 4 cm fine
    rough = cv2.resize(im, (round((x1 - x0) / 0.04), round((y1 - y0) / 0.04)), interpolation=cv2.INTER_AREA)
    usual, many = np.zeros((*rough.shape[:2], 3), np.float32), np.zeros(rough.shape[:2], np.float32)
    for v, u, n, a, c, near, g in squares(rough, 0.04, 0):
        seen = []
        for s in near:
            far, ok, there, x, y = s.look(g.P)
            ok &= there & (far < reach + 1)
            if ok.any():
                seen.append(np.where(ok[..., None], s.read(x, y).astype(np.float32) * s.gain.astype(np.float32), np.nan))
        if seen:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')  # places that no picture shows
                usual[a:a + g.h, c:c + g.w] = np.nan_to_num(np.nanpercentile(np.stack(seen), 30, axis=0))
            many[a:a + g.h, c:c + g.w] = np.isfinite(np.stack(seen)[..., 0]).sum(0) * allowed(g)
    enough = (many >= 3).astype(np.float32)
    if not enough.any():
        return
    off = np.log((rough[..., :3] + 8.0) / (usual + 8.0)).astype(np.float32)  # against the points' colours: what changes within about 1 m
    c, all_ = enough.copy(), np.median(off[enough > 0], 0)
    for near in (0.8, 0.35, 0.25):
        mean = (cv2.GaussianBlur(off * c[..., None], (0, 0), 25) + 1e-3 * all_) / (cv2.GaussianBlur(c, (0, 0), 25) + 1e-3)[..., None]
        c = enough * (np.abs(off - mean).max(-1) < near)
    usual *= np.exp(mean)
    soft = cv2.GaussianBlur(enough, (0, 0), 2.5)
    usual = cv2.GaussianBlur(usual * enough[..., None], (0, 0), 2.5) / np.maximum(soft, 1e-3)[..., None]
    part = cv2.resize(np.clip(2 * soft - 1, 0, 1) * enough, (w, h), interpolation=cv2.INTER_LINEAR)[..., None]
    im[..., :3] = np.clip(im[..., :3] * (1 - part) + cv2.resize(usual, (w, h), interpolation=cv2.INTER_LINEAR) * part, 0, 255).astype(np.uint8)
    # the structure
    res = im.copy()
    for v, u, n, a, c, near, g in squares(im, px, more):
        g.known = allowed(g)
        new = piece(g, near, reach, 60.0)
        if new is not None:
            new = np.minimum(new, 1.25 * g.im + 6)
            k = blur(g.known.astype(np.float32), 0.04 / px) * g.known
            if indoors:
                a_, b_ = cv2.split(cv2.cvtColor(g.im.astype(np.float32) / 255, cv2.COLOR_RGB2LAB))[1:]
                k *= blur((np.hypot(a_, b_) < 20).astype(np.float32), 0.02 / px)
            k = k[..., None]
            new = (g.im * (1 - k) + new * k).astype(np.uint8)
            p, q = v - a, u - c
            res[v:v + n, u:u + n, :3] = new[p:p + n, q:q + n]
    Image.fromarray(res).save(folder / floor['f'], quality=80, method=6)
    floor['bytes'] = (folder / floor['f']).stat().st_size


def run(level, faces, floor, panos, folder, zone, height, o, log):
    """faces: of surfaces.Walls, floor: the manifest's entry; both get new pictures. height(x, y): the floor's height as scanned, as the walls' and the
    pictures' heights are over it. zone(x, y): the rooms with pictures. folder: where the pictures are. o: config.yaml, fine."""
    shots = [Shot(e, e['z'] + float(height(e['x'], e['y'])[0]), folder) for e in panos if 'h' in e]
    if not shots:
        return False
    high = lambda x, y: height(x.ravel(), y.ravel()).reshape(x.shape)
    fs = [Face(f, o['wall_px_m'], high) for f in faces]
    see = pairs(shots, fs, o['reach_m'])
    log(f'L{level}: {len(shots)} pictures, {len(faces)} walls')
    settle(shots, fs, see, log)
    tones(shots)
    new = sharper(shots, fs, see, o['reach_m'])
    for k, im in new.items():
        faces[k].update(im=im, alpha=np.where(fs[k].filled > 0.5, 255, fs[k].alpha).astype(np.uint8))  # a door open in the scan, closed in the picture
    ground(shots, floor, folder, o['floor_px_m'], zone, high, int(level) > 0)
    for s in shots:  # turn (degrees) and shift (cm) of the picture against the scan, height of the floor there (cm; not outside, where it is not level)
        rise = (s.at[2] - s.e['z']) * 100 if int(level) else 0.0
        s.e['c'] = [*np.round(np.degrees(Rotation.from_matrix(s.R).as_rotvec()), 2).tolist(), *np.round([*s.t * 100, rise], 1).tolist()]  # and factors of its colours
        s.e['g'] = np.round(s.gain, 2).tolist()
    log(f'L{level}: {len(new)} walls sharper; floor {floor["bytes"] / 1e6:.1f} MB')
    return True
