"""The scanner's 360 degree photos as pictures for the camera window (Emesent Aura export: frames/*.jpg + frames_cintoo.csv).

Per photo: turned upright and to north with its pose from the scan; the small error of that pose taken out by laying the photo's edges on the
edges of the points; what the scanner itself or a person hides is filled from other photos that see the same place; what lies behind the
public rooms (offices seen through a door or a pane) is blurred. The depth of every picture comes from the points.
"""
import csv
import math
from pathlib import Path

import cv2
import numpy as np
from numba import njit
from scipy import ndimage
from scipy.spatial.transform import Rotation


# the scanner (Hovermap ST with its camera in front) in its own photos, as a share of the picture's width and height
SCANNER = np.array([(0, .484), (.046, .484), (.056, .603), (.082, .607), (.145, .652), (.205, .72), (.257, .766), (.331, .8125), (.387, .804),
                    (.435, .786), (.432, .7), (.446, .618), (.476, .568), (.521, .557), (.565, .573), (.595, .632), (.612, .7), (.6175, .774),
                    (.641, .762), (.685, .744), (.714, .766), (.7515, .762), (.789, .738), (.841, .6875), (.893, .631), (.9115, .607),
                    (.923, .58), (.856, .521), (.862, .488), (.885, .488), (.934, .536), (.939, .473), (1, .464), (1, 1), (0, 1)])
FAR = 60.0
THIN = 0.33  # a surface with fewer than this share of the points a closed one has is looked through


def directions(w, up):
    """Unit vectors of a picture's pixels: columns clockwise from north, rows from +up to -up degrees."""
    h = int(round(w * 2 * up / 360))
    az, el = (np.arange(w) + 0.5) / w * 2 * np.pi, np.radians(up) * (1 - 2 * (np.arange(h) + 0.5) / h)
    A, E = np.meshgrid(az, el)
    return np.stack([np.sin(A) * np.cos(E), np.cos(A) * np.cos(E), np.sin(E)], -1).astype(np.float32)


def to_photo(v, M, w, h):
    """Directions -> pixel in the original photo (its middle is the camera's x axis, to the right is clockwise)."""
    a = v @ M.astype(np.float32)
    n = np.sqrt((a * a).sum(-1))
    return ((np.arctan2(-a[..., 1], a[..., 0]) / (2 * np.pi) + 0.5) * w - 0.5).astype(np.float32), ((0.5 - np.arcsin(np.clip(a[..., 2] / n, -1, 1)) / np.pi) * h - 0.5).astype(np.float32)


def at_pixel(mask, v):
    """A full upright mask (90 .. -90 degrees) read in directions v."""
    h, w = mask.shape
    i, j = to_pixel(v, w, h, 90)
    return mask[np.clip(np.round(j), 0, h - 1).astype(np.int32), np.round(i).astype(np.int32) % w] > 0


def to_pixel(v, w, h, up):
    """Directions -> pixel in an upright picture."""
    n = np.sqrt((v * v).sum(-1))
    return (np.arctan2(v[..., 0], v[..., 1]) / (2 * np.pi)) % 1 * w - 0.5, (0.5 - np.degrees(np.arcsin(np.clip(v[..., 2] / n, -1, 1))) / (2 * up)) * h - 0.5


@njit(cache=True, fastmath=True)
def _splat(P, a, b, eye, w, h, up, spacing, r0, r1, zb, hits, thin):
    """Pass 1 (hits empty): distance of the nearest point per pixel. Pass 2: counts the points that lie on that surface. Pass 3 (thin given):
    as pass 1, without the points of surfaces that turned out to be thin."""
    px, count = w / (2 * np.pi), hits.shape[0] > 1
    for s in range(len(a)):
        for n in range(a[s], b[s]):
            x, y, z = P[n, 0] - eye[0], P[n, 1] - eye[1], P[n, 2] - eye[2]
            r2 = x * x + y * y + z * z
            if r2 >= r1 * r1 or r2 < r0 * r0:
                continue
            r = np.sqrt(r2)
            el = np.arcsin(z / r)
            v = (up - el) * px
            az = np.arctan2(x, y)
            u = az * px if az >= 0 else (az + 2 * np.pi) * px
            j, i = int(v), int(u) % w
            if j < 0 or j >= h:
                continue
            if count:
                if abs(r - zb[j, i]) < zb[j, i] * 0.03 + 0.02:
                    hits[j, i] += 1
                continue
            if thin.shape[0] > 1 and thin[j, i] > 0 and r < thin[j, i]:
                continue
            rad = max(0.55, 0.8 * spacing / r * px)
            ru = rad / max(0.2, np.cos(el))
            for j in range(int(np.floor(v - rad)), int(np.floor(v + rad)) + 1):
                if j < 0 or j >= h:
                    continue
                for i in range(int(np.floor(u - ru)), int(np.floor(u + ru)) + 1):
                    if ((i + 0.5 - u) / ru) ** 2 + ((j + 0.5 - v) / rad) ** 2 <= 1.3 and r < zb[j, i % w]:
                        zb[j, i % w] = r


class Depth:
    """Distance pictures from any place: near surfaces from all points, far ones from thinned copies."""
    CELL = 4.0

    def __init__(self, p, voxel, thin):
        self.sets = []
        for v, r0, r1 in ((voxel, 0.3, 7), (0.04, 7, 18), (0.1, 18, FAR)):
            q = p if v == voxel else thin(p, v)
            key = (np.floor(q[:, 0] / self.CELL).astype(np.int32) + 10000) * 20000 + np.floor(q[:, 1] / self.CELL).astype(np.int32) + 10000
            o = np.argsort(key, kind='stable')
            cut = np.flatnonzero(np.r_[True, np.diff(key[o]) != 0])
            c = key[o][cut]
            self.sets.append((q[o], np.c_[c // 20000 - 10000, c % 20000 - 10000] * self.CELL + self.CELL / 2, cut, np.r_[cut[1:], len(q)], v, r0, r1))

    def at(self, eye, w=2048, up=90):
        h = int(round(w * 2 * up / 360))
        eye, none = np.asarray(eye, np.float32), np.zeros((1, 1), np.float32)
        near = []
        for q, mid, a, b, v, r0, r1 in self.sets:
            d = np.hypot(mid[:, 0] - eye[0], mid[:, 1] - eye[1])
            k = (d < r1 + 3) & (d > r0 - 3)
            near.append((q, a[k], b[k], max(v, 0.016), r0, r1))

        def draw(thin):
            zb = np.full((h, w), np.inf, np.float32)
            for q, a, b, v, r0, r1 in near:
                _splat(q, a, b, eye, w, h, math.radians(up), v, r0, r1, zb, none, thin)
            return zb

        def close(zb):
            c = ndimage.maximum_filter(ndimage.minimum_filter(zb, 5, mode=('nearest', 'wrap')), 5, mode=('nearest', 'wrap'))
            return np.where(zb > 1.12 * c, c, zb)  # something far seen through a pinhole in something near is a gap

        def share(c):
            """How closed the surface at a pixel is: points at about its distance around it, against those a closed surface would have there."""
            hits, gap = np.zeros((h, w), np.float32), np.full((h, w), 0.1, np.float32)
            for q, a, b, v, r0, r1 in near[::-1]:
                gap[c < r1] = v
                _splat(q, a, b, eye, w, h, math.radians(up), v, r0, r1, c, hits, none)
            full = (2 * np.pi / w * np.where(np.isfinite(c), c, FAR) / gap).astype(np.float32) ** 2
            out, step = np.ones((h, w), np.float32), 1.25
            layer = np.where(np.isfinite(c), np.log(np.maximum(c, 0.3) / 0.3) / math.log(step), -9).astype(np.int8)
            for l in range(int(layer.max()) + 1):
                k = layer == l
                if k.any():
                    n = 13 if 0.3 * step ** l > 1.5 else 27 if 0.3 * step ** l > 0.75 else 55  # near surfaces have few points per pixel
                    m = np.where(np.abs(layer - l) <= 1, hits, 0)
                    out[k] = (cv2.boxFilter(np.c_[m[:, -n:], m, m[:, :n]], cv2.CV_32F, (n, n))[:, n:-n] / full)[k]
            return out
        c = close(draw(none))
        open_ = (share(c) < THIN) & np.isfinite(c)
        # panes, dust, a person who walked by: few points in front of a closed surface are looked through ...
        c2 = close(draw(np.where(open_, c * 1.05 + 0.05, 0).astype(np.float32)))
        through = open_ & np.isfinite(c2) & (share(c2) > 0.5)
        c = np.where(through, c2, c)
        # ... elsewhere (glossy or black things on a wall, holes without any point in it) the distance around them counts
        lost = open_ & ~through
        n, lab, st, _ = cv2.connectedComponentsWithStats((lost | np.isinf(c)).astype(np.uint8), connectivity=4)
        small = st[:, cv2.CC_STAT_AREA] < 0.02 * w * h
        small[0] = False
        lost |= small[lab]
        g = np.round(1000 * np.log(np.minimum(c, FAR) / 0.3)).astype(np.int16)
        cv2.filterSpeckles(g, -1, 150, 60)
        lost |= g < 0
        if lost.any() and not lost.all():
            i = ndimage.distance_transform_edt(lost, return_distances=False, return_indices=True)
            c = c[i[0], i[1]]
        return c.astype(np.float32)


def straight(c, gap=0.25, spacing=0.015):
    """Distances made fit for a picture: gaps narrower than 'gap' in something near are closed (black door frames give few points), borders between
    near and far, jagged because the points are 'spacing' apart, become straight."""
    pad, px = 160, c.shape[1] / (2 * np.pi)
    z = np.minimum(np.c_[c[:, -pad:], c, c[:, :pad]], 2 * FAR).astype(np.float32)
    r = 0.4
    while (n := int(gap / r * px) | 1) >= 5:
        k = np.ones((min(n, 151), min(n, 151)), np.uint8)
        s = cv2.dilate(cv2.erode(z, k), k)
        z = np.where((z > 1.12 * s) & (s >= r) & (s < 1.4 * r), s, z)
        r *= 1.4
    z = np.clip(z, 0.2, FAR)
    near, log, r, out = cv2.erode(z, np.ones((9, 9), np.uint8)), np.log(z), 0.2, z.copy()
    for n in (31, 21, 15, 9, 5):
        far = 4.5 * spacing * px / n if n > 5 else FAR + 1
        a, b = math.log(0.9 * r), math.log(min(4 * far, FAR) / (0.9 * r)) / 255
        m = np.exp(cv2.medianBlur(np.clip(np.round((log - a) / b), 0, 255).astype(np.uint8), n).astype(np.float32) * b + a)
        k = (near >= r) & (near < far) & (np.abs(m - z) > max(0.012, 1.5 * b) * z)
        out[k] = m[k]
        r = far
    # every point is drawn as a disc at its own distance: scales a centimetre or two high, which would shift near things in other photos
    log = np.log(out)
    for n, r, far, noise in ((25, 0, 1.2, 0.025), (13, 1.2, 2.6, 0.018), (7, 2.6, 7, 0.015)):
        k = (out >= r) & (out < far)
        if k.any():
            z[k] = np.exp(cv2.bilateralFilter(cv2.bilateralFilter(log, n, noise, n / 3.2), n, noise, n / 3.2)[k])
    k = out < 7
    return np.where(k, z, out)[:, pad:-pad]


def behind(d, mask):
    """Distances where a person stands, as if they were not there: per row between what is left and right of them (exact for a level floor)."""
    d, w = d.copy(), d.shape[1]
    k = cv2.dilate(mask.astype(np.uint8), np.ones((5, 9))) > 0
    q = 1 / np.minimum(d, FAR)
    for j in np.flatnonzero(k.any(1)):
        free = np.flatnonzero(~k[j])
        if len(free) > 20:
            s = ndimage.median_filter(q[j, free], 9)
            i = np.flatnonzero(k[j])
            q[j, i] = np.interp(i, np.r_[free[-9:] - w, free, free[:9] + w], np.r_[s[-9:], s, s[:9]])
    soft = 1 / ndimage.gaussian_filter1d(ndimage.median_filter(q, (15, 1)), 3, axis=0)
    return np.where(k, soft, d).astype(np.float32)


def faces(d, v, step=12):
    """The way flat upright things (doors, panes, walls) face, per pixel of a distance picture d (v: its directions): the horizontal normal; 0 elsewhere."""
    x = cv2.blur(np.where(d[..., None] < FAR, v * d[..., None], 0).astype(np.float32), (15, 15), borderType=cv2.BORDER_REPLICATE)
    left, right, up, down = (np.roll(x, n, a) for n, a in ((step, 1), (-step, 1), (step, 0), (-step, 0)))
    n = np.cross(right - left, down - up)
    n /= np.maximum(1e-9, np.linalg.norm(n, axis=2))[..., None]
    bend = np.maximum(np.linalg.norm(left + right - 2 * x, axis=2) / np.maximum(1e-6, np.linalg.norm(right - left, axis=2)),
                      np.linalg.norm(up + down - 2 * x, axis=2) / np.maximum(1e-6, np.linalg.norm(down - up, axis=2)))
    return np.where(((bend < 0.12) & (np.abs(n[..., 2]) < 0.3) & (d < 12))[..., None], n, 0).astype(np.float32)


class Photo:
    """at: place in the app's local metres, height over level 1. M: turns directions there (rows) into the camera's own axes."""

    def __init__(self, folder, name, at, M):
        self.folder, self.name, self.at, self.M = folder, name, np.asarray(at, float), M
        self.people = self.cars = self.d = None  # masks of found people and cars, distances (upright picture)
        self.outside = False

    def mark(self, found):
        """found: find_people's boxes. People are filled from other photos, near cars (number plates) blurred."""
        h, w = PEOPLE_W // 2, PEOPLE_W
        for name, _, x, y, a, b in found:
            m = 0.12 if name == 'person' else 0.03
            box = int(x - m * a - 3), int(x + a * (1 + m) + 3), int(max(0, y - m * b - 3)), int(min(h, y + b * (1 + m) + 3))
            t = self.people if name == 'person' else self.cars
            t = np.zeros((h, w), np.uint8) if t is None else t
            t[box[2]:box[3], np.arange(*box[:2]) % w] = 255
            if name == 'person':
                self.people = t
            else:
                self.cars = t

    def sees(self, u):
        """Whether the places u (measured from the camera) are what the photo shows there: nothing before them, and not looked through."""
        h, w = self.d.shape
        a, b = to_pixel(u, w, h, 90)
        j, i = np.floor(b).astype(np.int32), np.floor(a).astype(np.int32)
        fj, fi, q = (b - j).astype(np.float32), (a - i).astype(np.float32), 1 / np.minimum(self.d, 2 * FAR).astype(np.float32)
        j0, j1, i0, i1 = np.clip(j, 0, h - 1), np.clip(j + 1, 0, h - 1), i % w, (i + 1) % w
        seen = 1 / ((q[j0, i0] * (1 - fi) + q[j0, i1] * fi) * (1 - fj) + (q[j1, i0] * (1 - fi) + q[j1, i1] * fi) * fj)  # exact on flat surfaces
        r = np.sqrt((u * u).sum(1))
        return (r < seen * 1.015 + 0.04) & (r > seen * 0.96 - 0.12)

    def sky(self, u):
        """Whether the photo shows nothing but the sky (or something very far) in directions u."""
        h, w = self.d.shape
        a, b = to_pixel(u, w, h, 90)
        return self.d[np.clip(np.round(b), 0, h - 1).astype(np.int32), np.round(a).astype(np.int32) % w] > 0.98 * FAR

    def read(self):
        im = cv2.imread(str(self.folder / self.name))
        if im is None:
            raise SystemExit(f'{self.name} cannot be read')
        return im

    @property
    def heading(self):
        """The way the photo looks away from the scanner's body, degrees clockwise from north."""
        f = np.linalg.inv(self.M).T @ FRONT
        return math.degrees(math.atan2(f[0], f[1])) % 360


# away from the scanner: the middle of the picture's upper part (the camera is mounted with its top forward)
FRONT = np.array([math.cos(math.radians(40)), 0, math.sin(math.radians(40))])


def load(folder, place):
    """All photos of a scan. place: from locate.py, with 'floor' = height of the lowest level in the scan."""
    A = np.eye(3)
    A[:2, :2] = place['A']
    out = []
    for r in csv.DictReader((Path(folder) / 'frames_cintoo.csv').open(encoding='utf-8-sig')):
        at = A @ np.array([float(r[k]) for k in 'xyz'])
        turn = Rotation.from_quat([float(r[k]) for k in ('qx', 'qy', 'qz', 'qw')]).as_matrix()  # camera -> scan
        out.append(Photo(Path(folder), r['filename'], [at[0] + place['shift'][0], at[1] + place['shift'][1], at[2] - place['floor']], np.linalg.inv(A).T @ turn))
    return out


def scanner_mask(w, h):
    m = np.zeros((672, 1344), np.uint8)
    cv2.fillPoly(m, [np.round(SCANNER * [1344, 672]).astype(np.int32)], 255)
    return cv2.resize(m, (w, h), interpolation=cv2.INTER_LINEAR) > 127


# ---------- pose ----------
def _edges(d, rmax=14, ratio=1.1):
    """Directions of the borders of near things in front of farther ones."""
    h, w = d.shape
    g, out = np.minimum(np.where(np.isinf(d), 80, d), 80), []
    for ax in (0, 1):
        b = np.roll(g, -1, ax)
        k = (np.maximum(g, b) / np.minimum(g, b) > ratio) & (np.minimum(g, b) < rmax)
        if ax == 0:
            k[-1] = False
        j, i = np.nonzero(k)
        s = np.where((g < b)[j, i], -0.3, 1.3)  # the drawn points widen near things by about a pixel
        az, el = (i + 0.5 + (s if ax else 0)) / w * 2 * np.pi, np.pi / 2 - (j + 0.5 + (0 if ax else s)) / h * np.pi
        out.append(np.c_[np.sin(az) * np.cos(el), np.cos(az) * np.cos(el), np.sin(el), np.minimum(g, b)[j, i]])
    e = np.vstack(out).astype(np.float32)
    return e[np.abs(e[:, 2]) < 0.85]


class Edges:
    """How well a photo's edges lie on the edges of the points, for any turn of the photo."""
    W = 2688

    def __init__(self, photo, d):
        w = self.W
        im = cv2.resize(photo.read(), (w, w // 2), interpolation=cv2.INTER_AREA)
        g = cv2.GaussianBlur(im, (0, 0), 1.5).astype(np.float32)
        m = np.max([np.hypot(cv2.Sobel(g[..., c], cv2.CV_32F, 1, 0), cv2.Sobel(g[..., c], cv2.CV_32F, 0, 1)) for c in range(3)], 0)
        self.m = cv2.GaussianBlur(np.minimum(m / 40, 1.5), (0, 0), 1.2)
        self.m[cv2.dilate(scanner_mask(w, w // 2).astype(np.uint8), np.ones((25, 25))) > 0] = np.nan
        e = _edges(d)
        self.e = e[np.random.default_rng(0).choice(len(e), 15000, replace=False)] if len(e) > 15000 else e
        self.weight = 1 / np.sqrt(np.maximum(1, self.e[:, 3] / 3))

    def __call__(self, M):
        w = self.W
        u, v = to_photo(self.e[:, :3], M, w, w // 2)
        s = self.m[np.clip(np.round(v).astype(int), 0, w // 2 - 1), np.round(u).astype(int) % w]
        k = np.isfinite(s)
        return float((s[k] * self.weight[k]).sum() / max(1e-9, self.weight[k].sum()))


def _climb(value, x, steps):
    best = value(x), x
    for step in steps:
        while True:
            t = max(((value(y), y) for y in (best[1] + sg * step * np.eye(3)[a] for a in range(3) for sg in (-1, 1))), key=lambda t: t[0])
            if t[0] <= best[0] + 1e-6:
                break
            best = t
    return best[1]


turned = lambda x: Rotation.from_rotvec(np.radians(x)).as_matrix()


def calibrate(photos, depth_at, most=24):
    """The camera sits a little turned against what the scan's export says (the same for all photos): found from many photos at once and
    put into all of them. Returns the turn in the camera's axes, degrees."""
    some = photos[::max(1, len(photos) // most)]
    fits = [(Edges(p, depth_at(p)), p.M) for p in some]
    fits = [f for f in fits if len(f[0].e) > 500]
    x = _climb(lambda x: sum(f(M @ turned(x)) for f, M in fits), np.zeros(3), (0.4, 0.2, 0.1, 0.05))
    for p in photos:
        p.M = p.M @ turned(x)
    return x


def refine(photo, d):
    """Turns one photo a little more (the clock of its pose: up to 1.2 degrees while the scanner turns), only where its edges clearly say so."""
    f = Edges(photo, d)
    if len(f.e) < 500:
        return np.zeros(3)
    M, hold = photo.M, np.array([0.12, 0.12, 0.05])  # share of the fit a turn by 1 degree must gain
    value = lambda x: f(turned(x) @ M) * (1 - (hold * x * x).sum())
    start = max((np.array([a, b, c]) for a in (-0.3, 0, 0.3) for b in (-0.3, 0, 0.3) for c in np.arange(-1.2, 1.21, 0.15)), key=value)
    x = _climb(value, start, (0.1, 0.05, 0.025))
    if value(x) < 1.02 * value(np.zeros(3)):
        x = np.zeros(3)
    photo.M = turned(x) @ M
    return x


# ---------- people and cars ----------
PEOPLE_W = 2048


class Finder:
    """People and cars with YOLOX (Apache 2.0 licence, https://github.com/Megvii-BaseDetection/YOLOX/releases, yolox_m.onnx)."""

    def __init__(self, model):
        import onnxruntime
        self.net = onnxruntime.InferenceSession(str(model), providers=['CPUExecutionProvider'])
        s = 640
        g = [(np.stack(np.meshgrid(np.arange(s // t), np.arange(s // t)), -1).reshape(-1, 2), t) for t in (8, 16, 32)]
        self.grid, self.stride = np.vstack([a for a, _ in g]), np.concatenate([np.full(len(a), t) for a, t in g])[:, None]

    def boxes(self, im, least):
        r = self.net.run(None, {self.net.get_inputs()[0].name: im.transpose(2, 0, 1)[None].astype(np.float32)})[0][0]
        c, wh = (r[:, :2] + self.grid) * self.stride, np.exp(r[:, 2:4]) * self.stride
        out = []
        for cls, name in ((0, 'person'), (2, 'car'), (7, 'car'), (5, 'car')):
            p = r[:, 4] * r[:, 5 + cls]
            k = np.flatnonzero(p > least)
            b = np.c_[c[k] - wh[k] / 2, wh[k]]
            for i in np.array(cv2.dnn.NMSBoxes(b.tolist(), p[k].tolist(), least, 0.5)).ravel():
                out.append((name, float(p[k][i]), *b[i]))
        return out

    def find(self, up_im, hidden, least=0.4):
        """Boxes in an upright picture 2048 wide (90 .. -90 degrees): overlapping cuts around the horizon, two sizes. hidden: the scanner."""
        h, w = up_im.shape[:2]
        wide, found = np.hstack([up_im, up_im[:, :w // 2]]), []
        for size, y0, step in ((640, h // 2 - 280, 410), (400, h // 2 - 170, 293)):
            for x in range(0, w, step):
                cut = wide[y0:y0 + size, x:x + size]
                f = 640 / size
                for name, p, a, b, c, d in self.boxes(cv2.resize(cut, (640, 640)) if size != 640 else cut, least):
                    found.append((name, p, (x + a / f) % w, y0 + b / f, c / f, d / f))
        out = []
        for b in sorted(found, key=lambda b: -b[1]):
            x, y, bw, bh = (int(v) for v in b[2:])
            j, i = np.arange(max(0, y), min(h, y + bh)), np.arange(x, x + bw) % w
            if b[0] == 'car' and bh < 28 or not len(j) or hidden[np.ix_(j, i)].mean() > 0.4:
                continue  # too far to read a number plate; the scanner itself
            twice = any(o[0] == b[0] and abs(((o[2] + o[4] / 2) - (b[2] + b[4] / 2) + w / 2) % w - w / 2) < 0.5 * max(o[4], b[4])
                        and abs((o[3] + o[5] / 2) - (b[3] + b[5] / 2)) < 0.5 * max(o[5], b[5]) for o in out)
            if not twice:
                out.append(b)
        return out


def find_people(photo, finder):
    """People and near cars in a photo: [name, certainty, x, y, width, height] in the upright picture (PEOPLE_W wide)."""
    v = directions(PEOPLE_W, 90)
    look = lambda im, how: cv2.remap(im, *to_photo(v, photo.M, im.shape[1], im.shape[0]), how, borderMode=cv2.BORDER_WRAP)
    found = finder.find(look(photo.read(), cv2.INTER_LINEAR), look(scanner_mask(1344, 672).astype(np.uint8), cv2.INTER_NEAREST))
    return [[n, round(float(p), 2), *(round(float(t)) for t in b)] for n, p, *b in found]


# ---------- pictures ----------
class Maker:
    """hidden: test for places that must be blurred. paint: colours of the scan's points at given distances (build_cloud.Painter), for what no
    photo shows."""

    def __init__(self, photos, depth, cfg, hidden, paint=None):
        self.photos, self.depth, self.hide, self.paint = photos, depth, hidden, paint
        self.w, self.up = cfg['pano']['width'], cfg['pano']['up_deg']
        self.v = directions(self.w, self.up)
        self.h = self.v.shape[0]
        self.scanner = None
        self.cache = {}

    def _photo(self, p):
        """Original picture and its lens flares, the last few kept."""
        if p.name not in self.cache:
            im = p.read()
            if self.scanner is None or self.scanner.shape != im.shape[:2]:
                self.scanner = cv2.dilate(scanner_mask(im.shape[1], im.shape[0]).astype(np.uint8) * 255, np.ones((31, 31)))
            self.cache[p.name] = im, flare(im) if p.outside else None
            while len(self.cache) > 12:
                self.cache.pop(next(iter(self.cache)))
        return self.cache[p.name]

    def sample(self, p, v):
        """Colours of a photo in directions v and whether they can be used."""
        im, spots = self._photo(p)
        a, b = to_photo(v, p.M, im.shape[1], im.shape[0])
        if a.ndim == 1:  # OpenCV takes no picture wider than 32767
            fill = (0, -len(a) % 4096)
            a, b = np.pad(a, fill).reshape(-1, 4096), np.pad(b, fill).reshape(-1, 4096)
        c = cv2.remap(im, a, b, cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP)
        ok = cv2.remap(self.scanner, a, b, cv2.INTER_NEAREST, borderMode=cv2.BORDER_WRAP) == 0
        if spots is not None:
            k = spots.shape[1] / im.shape[1]
            ok &= cv2.remap(spots, a * k, b * k, cv2.INTER_NEAREST, borderMode=cv2.BORDER_WRAP) == 0
        if v.ndim == 2:
            c, ok = c.reshape(-1, 3)[:len(v)], ok.ravel()[:len(v)]
        if p.people is not None:
            ok &= ~at_pixel(p.people, v)
        return c, ok

    def make(self, p, others=9):
        """The picture at a photo's own place: (picture, depth). What is hidden comes from the other photos, the nearest first, each piece with
        its tone led over to what is there already, so that no seams show."""
        d = self.depth.at(p.at, self.w * 2 // 3, self.up)
        if p.people is not None:
            d = behind(d, at_pixel(p.people, directions(d.shape[1], self.up)))
        # turned so that the hidden part is in the middle of the picture
        turn = int(((p.heading + 180) / 360 - 0.5) * self.w) // 6 * 6
        v, as_is = np.roll(self.v, -turn, 1), np.roll(d, -turn * d.shape[1] // self.w, 1)
        d = straight(as_is)
        size = (self.w, self.h)
        big, raw = (cv2.resize(np.minimum(t, FAR), size, interpolation=cv2.INTER_NEAREST) for t in (d, as_is))
        im, ok = self.sample(p, v)
        out, hole = im.astype(np.float32), ~ok
        if hole.any():
            todo = cv2.dilate(hole.astype(np.uint8), np.ones((41, 41), np.uint8)) > 0
            j, i = np.nonzero(todo)
            far = big[j, i] >= FAR
            x = p.at.astype(np.float32) + v[j, i] * np.where(far, 1000, big[j, i])[:, None]
            near = sorted((q for q in self.photos if q is not p), key=lambda q: np.linalg.norm(q.at - p.at))
            # the sky: from any photo that looks another way, for its neighbours hide the same part
            sky = [q for q in near if q.outside and abs((q.heading - p.heading + 180) % 360 - 180) > 60][:6] if p.outside and far.mean() > 0.01 else []
            near = [q for q in near if np.linalg.norm(q.at - p.at) < 9][:others]
            given, late = [], []
            mask = np.zeros(hole.shape, np.uint8)
            side = faces(d, np.roll(directions(d.shape[1], self.up), -turn * d.shape[1] // self.w, 1))
            side = cv2.resize(side, size, interpolation=cv2.INTER_NEAREST)[j, i]
            mine = (side * v[j, i]).sum(1)
            for q in near + [q for q in sky if q not in near]:
                u = x - q.at.astype(np.float32)
                c, good = self.sample(q, u)
                theirs = (side * u).sum(1) / np.sqrt((u * u).sum(1))
                good &= (mine * theirs >= 0) | (np.minimum(np.abs(mine), np.abs(theirs)) < 0.12)  # a door or a pane from its other side: another view
                mask[j, i] = good & np.where(far, q.sky(u), q.sees(u) if q in near else False)
                good = cv2.erode(mask, np.ones((5, 5), np.uint8))[j, i] > 0  # not up to the very edge of what hides the rest
                if good.sum() < 200:
                    continue
                c = c.astype(np.float32) * self._gain(p, q, im, ok, big, v)
                burnt = c.max(1) > 246  # overexposed there: another photo knows the colour better; if none does, it is a lamp or the sky
                given.append((c, good & ~burnt))
                late.append((c, good & burnt & (v[j, i, 2] > -0.14)))
            C, G, have = np.zeros_like(out), np.zeros(hole.shape, bool), ok.copy()
            for n, (c, good) in enumerate(given + late):
                C[j, i], G[j, i] = c, good
                have = lay(out, have, C, G, tone=n < len(given))
            own = ~have & ~self._covered(p, v)  # a flare no other photo helps with stays
            have |= own
            wide = cv2.morphologyEx((~have).astype(np.uint8), cv2.MORPH_OPEN, np.ones((25, 25), np.uint8))  # small gaps: from their surroundings
            if self.paint and wide.mean() > 0.002:
                c, known = self.paint(p.at, np.roll(big, turn, 1))
                have = lay(out, have, np.roll(c, -turn, 1).astype(np.float32), np.roll(known, -turn, 1) & (cv2.dilate(wide, np.ones((9, 9), np.uint8)) > 0), least=0)
            if not have.all():
                out = fill_rest(out, (~have).astype(np.uint8))
            # borders between near and far come out ragged where they are drawn from distances: smoothed
            e = np.log(big)
            e = (cv2.dilate(e, np.ones((3, 3))) - cv2.erode(e, np.ones((3, 3))) > 0.12).astype(np.uint8)
            e = (cv2.dilate(e, np.ones((9, 9))) > 0) & hole & ~own
            out[e] = cv2.medianBlur(np.clip(out, 0, 255).astype(np.uint8), 11)[e]
        out = self._private(p, out, v, big, raw)
        return np.roll(out, turn, 1), np.roll(d, turn * d.shape[1] // self.w, 1)

    def _covered(self, p, v):
        """Where the scanner or a person hides the view, without the flares."""
        a, b = to_photo(v, p.M, self.scanner.shape[1], self.scanner.shape[0])
        k = cv2.remap(self.scanner, a, b, cv2.INTER_NEAREST, borderMode=cv2.BORDER_WRAP) > 0
        return k | at_pixel(p.people, v) if p.people is not None else k

    def _gain(self, p, q, im, ok, big, v):
        """Brightness and tint of photo q against p, from places both see."""
        k = np.random.default_rng(1).choice(self.h * self.w, 40000, replace=False)
        k = k[ok.ravel()[k] & (big.ravel()[k] < 25)]
        u = p.at.astype(np.float32) + v.reshape(-1, 3)[k] * big.ravel()[k][:, None] - q.at.astype(np.float32)
        c, good = self.sample(q, u)
        A, B = im.reshape(-1, 3)[k].astype(np.float32), c.astype(np.float32)
        good &= q.sees(u) & (A.min(1) > 12) & (B.min(1) > 12) & (A.max(1) < 245) & (B.max(1) < 245)
        if good.sum() < 300:
            return np.ones(3, np.float32)
        return np.clip(np.median(A[good] / B[good], 0), 0.6, 1.7).astype(np.float32)

    def _private(self, p, out, v, *distances):
        """Blurs what lies in the building but not in its public rooms (by any of the distances), and near cars."""
        big = distances[0]
        hide = np.zeros(big.shape, bool)
        for t in distances:
            hide |= self.hide(*(p.at[k] + v[..., k] * t for k in range(3))) & (t < FAR)
        # a pane or a dark surface gives no point: hidden if its surroundings are
        m = cv2.morphologyEx(cv2.morphologyEx(hide.astype(np.uint8), cv2.MORPH_OPEN, np.ones((9, 9))), cv2.MORPH_CLOSE, np.ones((25, 25)))
        if p.cars is not None:
            m |= (at_pixel(p.cars, v) & (big < 14)).astype(np.uint8)
        if m.any():
            s = self.w / 3072
            a = cv2.blur(cv2.dilate(m, np.ones((5, 5))).astype(np.float32), (9, 9))[..., None]
            q = cv2.GaussianBlur(cv2.resize(out, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA), (0, 0), 4.0 * s)
            out = out * (1 - a) + cv2.resize(q, (self.w, self.h), interpolation=cv2.INTER_LINEAR) * a
        return np.clip(out, 0, 255).astype(np.uint8)


def lay(out, have, c, good, band=20, least=150, tone=True, dark=12.0):
    """Lays picture c where good and nothing is there yet (have) into out. Its tone follows what is there: the ratio along the common border is
    led on smoothly into the new piece. Returns the new have."""
    new = good & ~have
    if least:
        new = cv2.morphologyEx(new.astype(np.uint8), cv2.MORPH_OPEN, np.ones((5, 5), np.uint8)) > 0
    if new.sum() <= least:
        return have
    ys, xs = np.flatnonzero(new.any(1)), np.flatnonzero(new.any(0))
    s = slice(max(0, ys[0] - 64), ys[-1] + 65), slice(max(0, xs[0] - 64), xs[-1] + 65)
    n, both = new[s], good[s] & have[s]
    edge = both & (cv2.dilate(n.astype(np.uint8), np.ones((2 * band + 1, 2 * band + 1), np.uint8)) > 0)
    piece = c[s]
    if tone and edge.sum() > 100:
        m = edge.astype(np.float32)[..., None]
        w = np.maximum(cv2.blur(m, (7, 7)), 1e-3)[..., None]
        ratio = np.log((cv2.blur(out[s] * m, (7, 7)) / w + dark) / (cv2.blur(piece * m, (7, 7)) / w + dark))
        mean = ratio.mean(2)
        use = edge & (np.abs(mean) < 1.1) & (np.abs(ratio - mean[..., None]).max(2) < 0.3)  # another colour is something else, not another light
        if use.sum() > 100:
            h, k = n.shape[0] // 2 * 2, n.shape[1] // 2 * 2
            a = cv2.resize(ratio[:h, :k] * use[:h, :k, None], (k // 2, h // 2), interpolation=cv2.INTER_AREA)
            b = cv2.resize(use[:h, :k].astype(np.float32), (k // 2, h // 2), interpolation=cv2.INTER_AREA)
            full = cv2.resize(spread(a, b), (n.shape[1], n.shape[0]), interpolation=cv2.INTER_LINEAR)
            piece = np.clip((piece + dark) * np.exp(full) - dark, 0, 255)
    out[s][n] = piece[n]
    # a few pixels of transition where both are known
    k = cv2.blur(n.astype(np.float32), (9, 9)) * both
    out[s] += (piece - out[s]) * k[..., None]
    return have | new


def flare(im):
    """Blue and purple spots of the sun in the lens (outdoors): nothing out there has so much blue with so little green. None if there are none."""
    q = cv2.resize(im, (1344, 672), interpolation=cv2.INTER_AREA).astype(np.int16)
    b, g, r = cv2.split(q)
    m = ((b > 105) & (b - g > 75) & (g < 80) & (r > g - 12)).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7))))
    m = ((st[:, cv2.CC_STAT_AREA] > 60) & (np.arange(n) > 0))[lab]
    return cv2.dilate(m.astype(np.uint8), np.ones((15, 15))) if m.any() else None


def spread(a, w):
    """a (values times their weight w, 0 .. 1) led on smoothly to where w is 0, from coarser and coarser averages of its surroundings."""
    lv = [(a, w)]
    while min(lv[-1][1].shape) > 3 and len(lv) < 10:
        a, w = lv[-1]
        half = (w.shape[1] + 1) // 2, (w.shape[0] + 1) // 2
        lv.append((cv2.resize(a, half, interpolation=cv2.INTER_AREA), cv2.resize(w, half, interpolation=cv2.INTER_AREA)))
    a, w = lv[-1]
    acc = np.where(w[..., None] > 1e-6, a / np.maximum(w, 1e-6)[..., None], a.sum((0, 1)) / max(1e-6, float(w.sum())))
    for a, w in lv[-2::-1]:
        up = cv2.resize(acc.astype(np.float32), (a.shape[1], a.shape[0]), interpolation=cv2.INTER_LINEAR)
        t = np.minimum(1, w * 4)[..., None]  # a quarter known is enough
        acc = a / np.maximum(w, 1e-6)[..., None] * t + up * (1 - t)
    return acc.astype(np.float32)


def fill_rest(im, rest):
    """Closes what no photo shows from its surroundings."""
    w = 1 - rest.astype(np.float32)
    k = rest > 0
    im[k] = spread(im * w[..., None], w)[k]
    return im
