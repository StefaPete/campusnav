"""Round 16: an aerial photo (straight down, north up; no georeference needed) for the photo view: the ground where the scan has none, and the
building's roof. The photo is fitted to the scan's own picture of the ground. Called by build_cloud.py; alone, for another photo:
python scripts/pointcloud/aerial.py"""
import argparse
import json
import math

import cv2
import numpy as np
from PIL import Image
from scipy import ndimage
from scipy.optimize import least_squares
from shapely import constrained_delaunay_triangles, contains_xy
from shapely.geometry import Polygon
from shapely.ops import unary_union

from common import ROOT, Plan, load_config

PX = 0.1  # m per pixel of the web picture and of the comparison


def grid(b, px):
    """Pixel of a picture of the area b (x0, y0, x1, y1; row 0 is north) -> local metres."""
    return np.array([[px, 0, b[0] + px / 2], [0, -px, b[3] - px / 2], [0, 0, 1]]), (round((b[2] - b[0]) / px), round((b[3] - b[1]) / px))


def warp(im, M, b, px, how=cv2.INTER_LINEAR):
    """The part b of a picture, M: local metres -> its pixels."""
    G, size = grid(b, px)
    return cv2.warpAffine(im, M @ G, size, flags=how | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_CONSTANT, borderValue=0)


def contrast(g, m, s):
    """Grey values against their surroundings: comparable in two pictures taken at different times."""
    g, m = g.astype(np.float32), m.astype(np.float32)
    blur = lambda v: cv2.GaussianBlur(v, (0, 0), s)
    n = blur(m) + 1e-3
    d = (g - blur(g * m) / n) * m
    return d / np.sqrt(blur(d * d) / n + 30)


def shrink(scan, at, px):
    """The scan's picture of the ground at px m per pixel: grey, where it has any."""
    f = (at['x1'] - at['x0']) / scan.shape[1] / px
    s = cv2.resize(scan, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(s[..., :3], cv2.COLOR_RGB2GRAY), (s[..., 3] > 200).astype(np.float32)


def rough(photo, scan, at, px=0.4):
    """Metres per pixel and place of the photo: the scale at which the scan's ground fits best somewhere."""
    g, m = shrink(scan, at, px)
    s, best = contrast(g, m, 5), (0,)
    for k in np.geomspace(0.05, 0.4, 70):
        a = cv2.resize(photo, None, fx=k / px, fy=k / px, interpolation=cv2.INTER_AREA if k < px else cv2.INTER_LINEAR)
        py, qx = s.shape[0] // 2, s.shape[1] // 2
        pad = lambda v: cv2.copyMakeBorder(v, py, py, qx, qx, cv2.BORDER_CONSTANT, value=0)
        a, one = pad(contrast(a, np.ones(a.shape), 5)), pad(np.ones(a.shape, np.float32))
        n = cv2.matchTemplate(one, m, cv2.TM_CCORR)
        c = cv2.matchTemplate(a, s, cv2.TM_CCORR) / np.sqrt(np.maximum(cv2.matchTemplate(a * a, m, cv2.TM_CCORR), 1) * np.maximum((s ** 2).sum() * n / m.sum(), 1))
        c[n < 0.5 * m.sum()] = 0
        j, i = np.unravel_index(c.argmax(), c.shape)
        best = max(best, (float(c[j, i]), k, (i - qx) * px, (j - py) * px))
    _, k, x, y = best
    return np.array([[1 / k, 0, (x - at['x0']) / k], [0, -1 / k, (y + at['y1']) / k]])


def pieces(photo, sc, m, b, M, half, reach, step):
    """Small pieces of the scan's ground found again in the photo: x, y, how far it is off there (m)."""
    a = contrast(warp(photo, M, b, PX), warp(np.full_like(photo, 255), M, b, PX) > 250, 8)
    out, mid = [], lambda p, q, r: 0.0 if p - 2 * q + r == 0 else 0.5 * (p - r) / (p - 2 * q + r)
    for y in range(half + reach, m.shape[0] - half - reach, step):
        for x in range(half + reach, m.shape[1] - half - reach, step):
            w, t = np.s_[y - half:y + half, x - half:x + half], np.s_[y - half - reach:y + half + reach, x - half - reach:x + half + reach]
            if m[w].mean() < 0.75 or sc[w].std() < 0.45:
                continue
            q = np.nan_to_num(cv2.matchTemplate(a[t], sc[w], cv2.TM_CCOEFF_NORMED, mask=m[w]), nan=-1, posinf=-1, neginf=-1)
            j, i = np.unravel_index(q.argmax(), q.shape)
            if q[j, i] > 0.42 and 0 < i < q.shape[1] - 1 and 0 < j < q.shape[0] - 1:
                out.append((b[0] + x * PX, b[3] - y * PX, (i + mid(*q[j, i - 1:i + 2]) - reach) * PX, -(j + mid(*q[j - 1:j + 2, i]) - reach) * PX))
    return np.array(out).reshape(-1, 4)


def agree(P, M, near, stretch):
    """The map most pieces agree on (within 'near' m). stretch: the plan's frame may be longer in one direction or sheared; not at first."""
    X = np.c_[P[:, :2], np.ones(len(P))]
    U, m_px, need = np.c_[P[:, :2] + P[:, 2:], np.ones(len(P))] @ M.T, 1 / math.hypot(*M[:, 0]), 3 if stretch else 2

    def solve(k):
        if stretch:
            return np.linalg.lstsq(X[k], U[k], rcond=None)[0].T
        (x, y, o), z = X[k].T, np.zeros(k.sum())
        a, b, c, d = np.linalg.lstsq(np.r_[np.c_[x, y, o, z], np.c_[-y, x, z, o]], U[k].T.ravel(), rcond=None)[0]
        return np.array([[a, b, c], [b, -a, d]])
    off = lambda Q: np.hypot(*(X @ Q.T - U).T) * m_px
    rng, best = np.random.default_rng(1), np.zeros(len(P), bool)
    for _ in range(3000):
        k = np.zeros(len(P), bool)
        k[rng.choice(len(P), need, replace=False)] = True
        g = off(solve(k)) < near
        best = g if g.sum() > best.sum() else best
    for _ in range(5):
        Q = solve(best)
        best = off(Q) < near
    return Q, best.sum(), float(np.median(off(Q)[best]))


def fit(photo, scan, at):
    """Local metres -> pixels of the photo, as an affine map; how many pieces of ground agree, and how well (m)."""
    grey, b = cv2.cvtColor(photo, cv2.COLOR_RGB2GRAY), (at['x0'], at['y0'], at['x1'], at['y1'])
    M = rough(grey, scan, at)
    g, m = shrink(scan, at, PX)
    sc = contrast(g, m, 8)
    b = (b[0], b[3] - m.shape[0] * PX, b[0] + m.shape[1] * PX, b[3])
    for half, reach, step, near, stretch in ((40, 40, 30, 0.8, False), (36, 14, 24, 0.4, False), (32, 10, 16, 0.35, True), (32, 8, 12, 0.3, True), (28, 6, 8, 0.25, True)):
        P = pieces(grey, sc, m, b, M, half, reach, step)
        if len(P) < 12:
            break
        M, n, err = agree(P, M, near, stretch)
    if len(P) < 12 or n < 60 or n < 0.5 * len(P):
        raise SystemExit('The aerial photo does not fit the ground of the scan. It must look straight down, north up, and show the same place.')
    return M, {'pieces': len(P), 'agree': int(n), 'median_m': round(err, 3), 'm_per_px': [round(1 / math.hypot(*M[:, i]), 4) for i in (0, 1)]}


def toned(a, scan, m, roof):
    """The photo in the colours of the scan: one curve for its brightness, one tint, slow local changes near the
    scanned ground. The roof, which the scan did not see: half as dark, no tint."""
    a, s = a.astype(np.float32), scan.astype(np.float32)
    lum = lambda v: v @ np.float32([0.299, 0.587, 0.114])
    la, ls, q = lum(a), lum(s), np.arange(3, 98, 2)
    x, y = np.percentile(la[m], q), np.percentile(ls[m], q)
    curve = lambda p, v: 255 * p[0] * np.clip((v - p[1]) / (255 - p[1]), 1e-3, 1) ** p[2]
    p = least_squares(lambda p: curve(p, x) - y, (0.9, 20, 1.3), bounds=((0.4, 0, 0.6), (1.2, 60, 2.2))).x
    tint = np.median(s[m] / (ls[m][:, None] + 1), 0) / np.median(a[m] / (la[m][:, None] + 1), 0)
    b = a / (la[..., None] + 1) * curve(p, la)[..., None]
    b = np.where(roof[..., None], a / (la[..., None] + 1) * curve((1, p[1], 1 + (p[2] - 1) * 0.4), la)[..., None], b * (tint / lum(tint)))
    blur = lambda v, r: cv2.GaussianBlur(v.astype(np.float32), (0, 0), r / PX)
    w = (m & ~roof).astype(np.float32)
    n = blur(w, 2.5)[..., None]
    gain = np.clip((blur(s * w[..., None], 2.5) + 8 * n) / (blur(b * w[..., None], 2.5) + 8 * n + 1e-3), 0.6, 1.5)
    far, (j, i) = ndimage.distance_transform_edt(n[..., 0] < 0.35, return_indices=True)
    gain = 1 + (blur(gain[j, i], 1.5) - 1) * np.exp(-far * PX / 6)[..., None]
    b = np.where(roof[..., None], b, b * gain)
    return np.clip(b + 0.6 * (b - cv2.GaussianBlur(b, (0, 0), 1.2)), 0, 255).astype(np.uint8), np.round(p, 2).tolist()


# ---------- the roof ----------
def inset(ring, d):
    """The ring d m farther in, corner for corner (counter-clockwise ring)."""
    p = np.asarray(ring)[:-1]
    e = np.roll(p, -1, 0) - p
    n = np.c_[-e[:, 1], e[:, 0]] / np.hypot(*e.T)[:, None]  # inwards
    a = np.roll(n, 1, 0)
    q = p + (a + n) / np.maximum(0.3, 1 + (a * n).sum(1))[:, None] * d
    return np.vstack([q, q[:1]])


def ccw(ring):
    p = Polygon(ring)
    return np.array(p.exterior.coords if p.exterior.is_ccw else p.exterior.coords[::-1])


class Mesh:
    """Triangles that show the aerial photo. A corner: x, y, z (m), the place in the photo whose colour it has, brightness."""

    def __init__(self, sun):
        az, up = np.radians(sun)
        self.sun, self.v, self.t = np.array([math.sin(az) * math.cos(up), math.cos(az) * math.cos(up), math.sin(up)]), [], []

    def add(self, corners):
        n = len(self.v)
        self.v += corners
        self.t += [(n, n + i, n + i + 1) for i in range(1, len(corners) - 1)]

    def top(self, ring, z=None, hole=None):
        """As the photo shows it. z: its height, or the corners have their own."""
        high = {tuple(p[:2]): p[2] if z is None else z for p in np.vstack([ring, *([] if hole is None else [hole])]).tolist()}
        for t in constrained_delaunay_triangles(Polygon(ring[:, :2], [] if hole is None else [hole[:, :2]])).geoms:
            self.add([(x, y, high[x, y], x, y, 1) for x, y in t.exterior.coords[:3]])

    def sides(self, low, high, z0, z1, colour, inner=False):
        """From one ring up to another one, corner for corner, in one colour; sides to the sun are brighter. inner: around a hole."""
        for i in range(len(low) - 1):
            a, b, c, d = (np.array([*p[:2], z]) for p, z in ((low[i], z0), (low[i + 1], z0), (high[i + 1], z1), (high[i], z1)))
            n = np.cross(b - a, d - a) * (-1 if inner else 1)
            s = (0.65 + 0.35 * max(0, n @ self.sun / max(1e-9, np.linalg.norm(n)))) / (0.65 + 0.35 * self.sun[2])
            self.add([(*p, *colour, s) for p in (a, b, c, d)])


def typical(pic, G, area):
    """A place in the area that has its usual colour."""
    k = contains_xy(area, *np.meshgrid(G[0, 2] + np.arange(pic.shape[1]) * PX, G[1, 2] - np.arange(pic.shape[0]) * PX))
    im = cv2.blur(pic, (5, 5)).astype(np.int16)
    d = np.where(k, np.abs(im - np.median(im[k], 0)).sum(2), 1e9)
    j, i = np.unravel_index(d.argmin(), d.shape)
    return G[0, 2] + i * PX, G[1, 2] - j * PX


def outline(plan, r):
    """The main roof with its edge on top of the walls: the floor below it, over recesses where a part of the config stands."""
    top = unary_union([plan.storey(r['level'], 0.35, 'mitre'), *(Polygon(p['foot']) for p in r['parts'] if 'foot' in p)])
    return max(getattr(top, 'geoms', [top]), key=lambda g: g.area)


def roof(wall, r, pic, G):
    """The top of the walls, the main roof set back from it, the parts named in the config."""
    m, edge = Mesh(r['sun_deg']), lambda d: ccw(wall.buffer(-d, join_style='mitre').simplify(0.2).exterior.coords)
    rim, main = edge(0), edge(r['set_back_m'])
    beige, light = typical(pic, G, Polygon(main).buffer(-1)), typical(pic, G, Polygon(rim).buffer(-0.2).difference(Polygon(main).buffer(0.2)))
    m.top(rim, r['wall_m'])
    m.sides(rim, rim, r['wall_m'] - 0.3, r['wall_m'], light)
    m.top(main, r['main_m'])
    m.sides(main, main, r['wall_m'], r['main_m'], beige)
    for p in r['parts']:
        ring, hole, z = ccw(p['ring']), ccw(p['hole']) if 'hole' in p else None, p.get('top_m')
        m.top(ring, z, hole)
        if 'foot' in p:
            m.sides(ccw(p['foot']), ring, r['main_m'], z, beige)
        if hole is not None:
            m.sides(hole, hole, r['main_m'], z, beige, inner=True)
    return {'v': [round(float(x), 2) for v in m.v for x in v], 'i': [i for t in m.t for i in t]}


def share(scan, dense, pic, at, b, plan):
    """How much the scan's ground counts against the photo's: nothing at its edges (the building is none), all of it 1.5 m farther in. The photo
    where the scan is dazzled or black, and where both show the same (a street, not a tree over it) and the scan has few points."""
    px = (at['x1'] - at['x0']) / scan.shape[1]
    X, Y = np.meshgrid(at['x0'] + (np.arange(scan.shape[1]) + 0.5) * px, at['y1'] - (np.arange(scan.shape[0]) + 0.5) * px)
    step = lambda v, lo, hi: (lambda t: t * t * (3 - 2 * t))(np.clip((v - lo) / (hi - lo), 0, 1).astype(np.float32))
    has = dense > 0
    far = ndimage.distance_transform_edt(np.pad(has | contains_xy(plan.outline.buffer(0.5), X, Y), 1, constant_values=True))[1:-1, 1:-1] * px
    blur = lambda v, r: cv2.GaussianBlur(v.astype(np.float32), (0, 0), r / px)
    n = blur(has, 0.6) + 1e-3
    k = 1 / PX
    seen = cv2.warpAffine(pic, np.array([[k * px, 0, (at['x0'] - b[0]) * k], [0, k * px, (b[3] - at['y1']) * k]]), scan.shape[1::-1], flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
    mean = blur(scan * has[..., None], 0.6) / n[..., None]
    off, few = np.abs(mean - blur(seen, 0.6)).max(2), 1 - step(blur(dense, 0.6) / n / 255, 0.35, 0.8)
    lit = step(mean.max(2), 12, 35) * (1 - step(mean.min(2), 165, 205))
    return np.where(has, step(blur(step(far, 0, 1.5), 0.2) * (1 - few * (1 - step(off, 18, 40))) * lit, 0, 1), 0)


def build(cfg, plan, work, raw, out, level0):
    """Fits the photo; writes aerial.webp (ground and roof), the scan's ground picture so that it fades into it, and the triangles of the roof."""
    a, at = cfg['aerial'], level0['floor']
    photo, ground = np.array(Image.open(raw / a['file']).convert('RGB')), np.array(Image.open(work / 'ground.png'))
    scan, dense = ground[..., :3], ground[..., 3]
    whole = np.dstack([scan, (dense > 0).astype(np.uint8) * 255])
    M, rep = fit(photo, whole, at)
    b = cfg['outdoor'].get('area') or [round(v, 1) for v in plan.outline.buffer(cfg['outdoor']['reach_m']).bounds]
    if (warp(np.full(photo.shape[:2], 255, np.uint8), M, b, PX) < 250).any():
        rep['note'] = 'the photo does not cover the whole area'
    k = scan.shape[1] / (at['x1'] - at['x0'])
    near = warp(cv2.GaussianBlur(whole, (0, 0), k * PX / 2.5), np.array([[k, 0, -at['x0'] * k - 0.5], [0, -k, at['y1'] * k - 0.5]]), b, PX)
    wall, (G, (w, h)) = outline(plan, a['roof']), grid(b, PX)
    X, Y = np.meshgrid(G[0, 2] + np.arange(w) * PX, G[1, 2] - np.arange(h) * PX)
    up = unary_union([wall, *(Polygon([c[:2] for c in p['ring']]) for p in a['roof']['parts'])])
    pic, rep['curve'] = toned(warp(photo, M, b, PX, cv2.INTER_CUBIC), near[..., :3], near[..., 3] > 250, contains_xy(up, X, Y))
    Image.fromarray(pic).save(out / 'aerial.webp', quality=84, method=6)
    level0['aerial'] = {'f': 'aerial.webp', 'x0': b[0], 'y0': b[1], 'x1': b[2], 'y1': b[3], 'credit': a['credit'], 'bytes': (out / 'aerial.webp').stat().st_size}
    level0['roof'] = roof(wall, a['roof'], pic, G)
    s = np.round(share(scan, dense, pic, at, b, plan) * 255).astype(np.uint8)
    unseen = cv2.dilate(s, np.ones((9, 9), np.uint8)) == 0  # there only a soft colour, for the picture's smaller copies: it saves a third of the file
    scan = np.where(unseen[..., None], cv2.GaussianBlur(scan, (0, 0), 1 / PX), scan)
    Image.fromarray(np.dstack([scan, s])).save(out / at['f'], quality=80, method=6, exact=True)
    at['bytes'] = (out / at['f']).stat().st_size
    return rep


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--config')
    ap.add_argument('--out')
    a = ap.parse_args()
    cfg = load_config(a.config)
    out = ROOT / (a.out or cfg['out_dir'])
    man = json.loads((out / 'manifest.json').read_text(encoding='utf-8'))
    raw = ROOT / cfg['raw_dir']
    print('aerial photo:', build(cfg, Plan(cfg), raw / '_work', raw, out, man['levels']['0']))
    (out / 'manifest.json').write_text(json.dumps(man, separators=(',', ':')), encoding='utf-8')


if __name__ == '__main__':
    main()
