"""Walls and facade as pictures (Round 17). Every wall of the plan is moved to where the scan found it and gets a picture made from its points: sharp
at any zoom, and a fraction of the points' size. What stands in front of a wall stays as points."""
import pickle

import cv2
import numpy as np
from PIL import Image
from scipy import ndimage
from shapely.geometry.polygon import orient

GLASS = np.float32([44, 54, 64])  # panes and dark screens send no echo: a dark, glassy blue
PAGE = 4096
THICK = 0.12  # drawn thickness of a wall


def blur(v, r):
    """r: sigma in pixels; wide ones on a smaller picture."""
    v, f = v.astype(np.float32), max(1, int(r / 6))
    if f == 1:
        return cv2.GaussianBlur(v, (0, 0), r, borderType=cv2.BORDER_REPLICATE)
    h, w = v.shape[:2]
    small = cv2.resize(v, (max(1, round(w / f)), max(1, round(h / f))), interpolation=cv2.INTER_AREA)
    return cv2.resize(cv2.GaussianBlur(small, (0, 0), r / f, borderType=cv2.BORDER_REPLICATE), (w, h), interpolation=cv2.INTER_LINEAR)


def square(m):
    return np.ones((int(m) | 1,) * 2, np.uint8)


def opened(m, r):
    return cv2.morphologyEx(m.astype(np.uint8), cv2.MORPH_OPEN, square(r))


def closed(m, r):
    return cv2.morphologyEx(m.astype(np.uint8), cv2.MORPH_CLOSE, square(r))


def no_purple(im):
    """In the shade the scanner's camera sees brick purple and white walls blue."""
    light, a, b = cv2.split(cv2.cvtColor(im.astype(np.float32) / 255, cv2.COLOR_RGB2LAB))
    a = np.minimum(a, 15 + 0.25 * (a - 15))
    blue = (b < -22) | (light < 28) & (b < -1.2 * a)  # what is really blue stays
    b = np.where((a > 3) & ~blue, np.maximum(b, 0.8 * a), np.where((b < 0) & (b > -14) & ~blue, 0.3 * b, b))
    return np.clip(cv2.cvtColor(cv2.merge([light, a.astype(np.float32), b.astype(np.float32)]), cv2.COLOR_LAB2RGB) * 255, 0, 255).astype(np.uint8)


def moved(r, off, more):
    """The ring with each edge moved by its offset (None: as it is) + more to its left, corners where the moved edges meet."""
    n, out = len(r), []
    d = np.roll(r, -1, 0) - r
    d /= np.maximum(np.hypot(*d.T), 1e-9)[:, None]
    left = np.c_[-d[:, 1], d[:, 0]]
    o = np.array([(v or 0.0) + more for v in off])
    for i in range(n):
        h = i - 1  # the edge before
        x = d[h, 0] * d[i, 1] - d[h, 1] * d[i, 0]
        if abs(x) < 0.35:  # nearly straight on
            out.append(r[i] + (left[h] * o[h] + left[i] * o[i]) / 2)
        else:
            s = np.linalg.solve(np.c_[d[h], -d[i]], left[i] * o[i] - left[h] * o[h])[0]
            out.append(r[i] + left[h] * o[h] + d[h] * s)
    return np.array(out)


class Cloud:
    """Points and colours; those of a rectangle are found quickly: they are sorted by square metres."""

    def __init__(self, p, c):
        self.p, self.c, self.o = p, c, np.floor(p[:, :2].min(0)).astype(int)
        ij = np.floor(p[:, :2]).astype(np.int32) - self.o
        self.n = ij.max(0) + 1
        key = ij[:, 0] * self.n[1] + ij[:, 1]
        self.at = np.argsort(key, kind='stable')
        self.key = key[self.at]

    def near(self, lo, hi):
        (i0, j0), (i1, j1) = (np.clip(np.floor(v).astype(int) - self.o, 0, self.n - 1) for v in (lo, hi))
        cut = np.searchsorted(self.key, [[i * self.n[1] + j0, i * self.n[1] + j1 + 1] for i in range(i0, i1 + 1)])
        return np.concatenate([self.at[a:b] for a, b in cut])


class Walls:
    """The upright faces of polygons with their pictures. px: metres per pixel; back, front: what belongs to a wall lies at most so far behind or
    before it (deep: behind, where that closes much more of it: windows set back); near: gaps up to this width are closed."""

    def __init__(self, px, back, front, near, deep=0, outside=False):
        self.px, self.back, self.front, self.near, self.deep, self.outside, self.faces = px, back, front, near, deep, outside, []

    def add(self, poly, clouds, z0, top, room=False):
        """clouds: the points, of one or more scans; each wall is taken from the scan that saw most of it. z0, top: its lower and upper height. room: not
        a corridor or the outside. Every edge of the plan first moves to where most of the points along it lie, corners follow. Returns True for the
        points of the first scan that the pictures show or that lie behind them."""
        self.z0, self.top, shown = z0, top - z0, np.zeros(len(clouds[0].p), bool)
        for g in getattr(poly, 'geoms', [poly]):
            g = orient(g.simplify(0.03), -1.0 if self.outside else 1.0)
            for ring in ([g.exterior] if self.outside else [g.exterior, *g.interiors]):  # what looks at the wall is on the left
                r = np.array(ring.coords)[:-1, :2]
                fits = [[(*self.offset(a, b, c), -i) for i, c in enumerate(clouds)] for a, b in zip(r, np.roll(r, -1, 0))]
                best = [f[0] if f[0][0] > max(v[0] for v in f) - 0.1 else max(f) for f in fits]  # (seen share, offset, -scan)
                off = [b[1] if b[0] else None for b in best]
                r, back = moved(r, off, 0.0), moved(r, off, -THICK)
                for i, o in enumerate(off):
                    if o is not None:
                        j = (i + 1) % len(r)
                        self.face(r[i], r[j], back[i], back[j], clouds[-best[i][2]], room)
                        k, s, d, _, length = self.along(r[i], r[j], clouds[0])
                        shown[k[(s > -0.05) & (s < length + 0.05) & (d < self.front) & (d > -self.back - 0.1)]] = True
        return shown

    def seen(self, a, b, clouds, z0, top):
        """How much of a wall from a to b the scans have."""
        self.z0, self.top = z0, top - z0
        return max(self.offset(a, b, c)[0] for c in clouds)

    def along(self, a, b, cloud):
        """The points near an edge: their indices, how far along it, in front of it, over its foot; its length."""
        length = float(np.hypot(*(b - a)))
        t = (b - a) / max(length, 1e-9)
        reach = max(self.back, self.deep) + 0.1
        k = cloud.near(np.minimum(a, b) - reach, np.maximum(a, b) + reach)
        p = cloud.p[k]
        in_ = (p[:, 2] > self.z0) & (p[:, 2] < self.z0 + self.top)
        k, p = k[in_], p[in_]
        return k, (p[:, :2] - a) @ t, (p[:, :2] - a) @ np.array([-t[1], t[0]]), p[:, 2] - self.z0, length

    def offset(self, a, b, cloud):
        """How much of the wall was seen (0: not seen, or no wall there) and how far in front of the plan's line it stands. From outside, a wall that far
        behind may be its inner side, seen through a window: only if no other scan saw more."""
        _, s, d, z, length = self.along(a, b, cloud)
        m = (s > 0) & (s < length) & (np.abs(d) < 0.2) & (z > 0.15)
        if m.sum() < 60 + 600 * min(length, 0.15):
            return 0, 0.0
        hist = np.convolve(np.histogram(d[m], np.arange(-0.2, 0.205, 0.01))[0], [1, 2, 1], 'same')
        off = -0.195 + hist.argmax() * 0.01
        off = float(np.median(d[m][np.abs(d[m] - off) < 0.03]))
        on = m & (np.abs(d - off) < 0.03)
        if len(np.unique((s[on] / 0.05).astype(int))) < 0.3 * length / 0.05:
            return 0, 0.0
        on = m & (np.abs(d - off) < 0.1)
        seen = len(np.unique((s[on] / 0.05).astype(int) * 1000 + (z[on] / 0.05).astype(int))) / (length * self.top / 0.05 ** 2)
        return (max(0.01, seen - 0.2 * (self.outside and off < -0.1)), off) if seen > 0.12 else (0, 0.0)

    def face(self, a, b, back_a, back_b, cloud, room):
        k, s, d, z, length = self.along(a, b, cloud)
        w, h = max(2, int(np.ceil(length / self.px))), int(round(self.top / self.px))
        if length < 0.06:
            return
        close = lambda back: (s > -0.03) & (s < length + 0.03) & (d > -back) & (d < self.front)
        cells = lambda m: len(np.unique((s[m] / 0.05).astype(int) * 1000 + (z[m] / 0.05).astype(int))) / (length * self.top / 0.05 ** 2)
        m = close(self.back)
        if self.deep and cells(close(self.deep)) > cells(m) + 0.15:
            m = close(self.deep)
        if m.sum() < 60:
            return
        at = np.clip(h - 1 - (z[m] / self.px).astype(int), 0, h - 1) * w + np.clip((s[m] / length * w).astype(int), 0, w - 1)
        out = np.full(w * h, -9, np.float32)
        np.maximum.at(out, at, d[m].astype(np.float32))
        front = d[m] > out[at] - 0.025
        many = np.bincount(at[front], minlength=w * h)
        im = np.stack([np.bincount(at[front], v, minlength=w * h) for v in cloud.c[k[m][front]].T], 1) / np.maximum(1, many)[:, None]
        im, alpha, deep, known, bare = self.picture(im.reshape(h, w, 3).astype(np.uint8), many.reshape(h, w) > 0, out.reshape(h, w), room)
        self.faces.append({'a': a, 'b': b, 'back': (back_a, back_b), 'z': (self.z0, self.z0 + self.top), 'im': im, 'alpha': alpha,
                           'deep': deep, 'known': known, 'bare': bare, 'room': room})  # for sharpen.py

    # ---------- from points to a picture ----------
    def picture(self, im, has, out, gently):
        px, (h, w) = self.px, has.shape
        if self.outside:  # single points far behind a pane
            d = np.where(has, out, 0).astype(np.float32)
            n = np.maximum(cv2.blur(has.astype(np.float32), (7, 7)), 1e-3)
            uneven = np.sqrt(np.maximum(0, cv2.blur(d * d, (7, 7)) / n - (cv2.blur(d, (7, 7)) / n) ** 2))
            has = has & ~((out < -0.15) & (uneven > 0.04))
        dist, (j, i) = ndimage.distance_transform_edt(~has, return_indices=True)
        ok = (dist * px < self.near) & (cv2.blur(has.astype(np.float32), (int(0.12 / px) | 1,) * 2) > (0.08 if self.outside else 0.2))
        ok = opened(closed(ok, 0.06 / px), 0.06 / px) > 0
        im, deep = cv2.bilateralFilter(cv2.medianBlur(im[j, i], 3), 7, 28, 2.2), ndimage.median_filter(out[j, i], 9).astype(np.float32)
        if self.outside:  # what is seen behind panes: only its rough colours
            behind = blur(closed(has & (out < -0.12), 0.1 / px), 1.5)[..., None]
            im = no_purple(im * (1 - behind) + cv2.medianBlur(im, 9) * behind)
        full, bare = np.where(ok[..., None], im, self.around(im, ok)), np.zeros((h, w), bool)
        alpha, lab = np.full((h, w), 255, np.uint8), ndimage.label(~ok)[0]
        for q, s in enumerate(ndimage.find_objects(lab), 1):
            k = lab[s] == q
            low, high, wide, area = (h - s[0].stop) * px, (h - s[0].start) * px, (s[1].stop - s[1].start) * px, k.sum() * px * px
            tight = area > (0.72 if self.outside else 0.5) * wide * (high - low)
            shade = (1.15 - 0.3 * np.linspace(0, 1, k.shape[0]))[:, None, None] * GLASS
            if self.outside:
                if tight and area > 0.12 and low > 0.25 and high < self.top - 0.2:
                    full[s] = np.where(k[..., None], shade, full[s])
            elif low < 0.2 and high > 1.75 and wide > 0.5 and tight:
                alpha[s][k] = 0  # an open door
            elif low < 0.2 or area < 0.012 or wide < 0.35 and (s[1].start < 3 or s[1].stop > w - 3):
                pass  # something stood in front of it, or a corner
            elif area > 3:
                alpha[s][k] = 0
            else:
                full[s] = np.where(k[..., None], shade, full[s])
        if not self.outside:
            full, bare = self.even(full.astype(np.float32), ok, has, out, gently)
        return np.clip(full, 0, 255).astype(np.uint8), alpha, deep, ok, bare

    def around(self, im, ok):
        """The colours around, soft, where nothing is known."""
        w, o = ok.astype(np.float32), im * ok[..., None].astype(np.float32)
        full, done = np.zeros_like(o), np.zeros(ok.shape, bool)
        for r in (0.06, 0.15, 0.4, 1.0, 3.0):
            q = blur(w, r / self.px)
            t = (q > 0.02) & ~done
            full[t] = (blur(o, r / self.px) / np.maximum(q, 1e-6)[..., None])[t]
            done |= t
        full[~done] = im[ok].mean(0) if ok.any() else GLASS
        return full

    def even(self, im, ok, has, out, gently):
        """At every step the scanner lit a wall differently. The bare wall, told from doors, boards and panes by its depth and colour, gets one colour
        with a trace of its own structure; gently: only its slow changes of light are taken out, so that white boards on white walls stay.
        Also returns where that was."""
        px, h = self.px, len(im)
        lab = cv2.cvtColor((im / 255).astype(np.float32), cv2.COLOR_RGB2LAB)
        light, a, b = cv2.split(lab)
        z, d, seen = ((h - np.arange(h)) * px)[:, None], np.where(has, out, 0).astype(np.float32), has.astype(np.float32)
        mean = lambda v, w, r: blur(v * w, r / px) / np.maximum(blur(w, r / px), 1e-3)
        deep, rough = mean(d, seen, 0.03), np.sqrt(np.maximum(0, mean(d * d, seen, 0.05) - mean(d, seen, 0.05) ** 2))
        wall, own = ok & (np.hypot(a, b) < 20) & (light > 42) & (np.abs(deep) < 0.035) & (rough < 0.02), np.zeros_like(deep)
        for r, near in ((0.6, 0.014), (0.4, 0.01)):  # its slow bends
            own = np.where(blur(wall, r / px) > 0.02, mean(deep, wall.astype(np.float32), r), 0)
            wall &= np.abs(deep - own) < near
        level = (np.abs(deep - own) < (0.03 if gently else 0.0085)) & (rough < 0.016)
        bare = ok & level & (np.hypot(a, b) < 16) & (light > 50)
        big = np.zeros(ok.shape, bool)
        if bare.mean() < 0.08:
            return im, big
        a0, b0 = np.median(a[bare]), np.median(b[bare])
        off = np.hypot(a - a0, b - b0)
        big = opened(level & (off < np.where(light > 88, 14, 9)) & (light > np.where(z < 0.14, 50, 27)), 0.1 / px)
        part, n = ndimage.label(big)
        big = (np.bincount(part.ravel(), minlength=n + 1)[part] * px * px > 0.3) & (part > 0)
        if big.mean() < 0.05:
            return im, big
        things = opened((off > 24) & (light > 25) & ~(level & (off < 30) & (light < 55)), 0.045 / px) > 0
        part, _ = ndimage.label(opened((off > 12) & (light > 25) & (z > 0.14), 0.045 / px))
        for q, box in enumerate(ndimage.find_objects(part), 1):  # boards and posters are rectangles, also where they are pale
            if 0.1 < part[box].size * px * px < 4 and (part[box] == q).mean() > 0.33:
                things[box] = True
        things |= (ok & (off > 12) & (light > 15)).mean(0)[None] > 0.62  # and doors go up to their frame
        things = cv2.dilate((things | (light < 30) & (z < 0.14)).astype(np.uint8), square(0.03 / px)) > 0
        big = (closed(big, 0.11 / px) > 0) & ~things
        if big.mean() < 0.03:
            return im, big
        soft = blur(big, 1.3)[..., None]
        top = float(np.clip(np.percentile(light[big], 75), 80, 90)) * (1 - 0.09 * np.exp(-z / 0.22))
        w = big.astype(np.float32)
        if gently:
            new = np.dstack([light + 0.8 * (top - mean(light, w, 0.45)), a - 0.8 * (mean(a, w, 0.45) - a0 * 0.7), b - 0.8 * (mean(b, w, 0.45) - b0 * 0.7)])
        else:
            new = np.dstack([top + 0.4 * np.clip(light - mean(light, w, 0.12), -6, 6), np.full(ok.shape, a0 * 0.7), np.full(ok.shape, b0 * 0.7)])
        new[..., 0] = np.clip(new[..., 0], 0, 99)
        return im * (1 - soft) + cv2.cvtColor(new.astype(np.float32), cv2.COLOR_LAB2RGB) * 255 * soft, big

    def one_brick(self, part=0.65):
        """Outside every wall was seen in its own light: the brick of all of them comes closer to its usual colour."""
        labs = [cv2.cvtColor(f['im'].astype(np.float32) / 255, cv2.COLOR_RGB2LAB) for f in self.faces]
        ramp = lambda v, lo, hi: np.clip((v - lo) / (hi - lo), 0, 1)
        brick = [ramp(l[..., 1], 1.5, 5) * ramp(l[..., 2], 0, 3) * ramp(l[..., 0], 8, 16) * ramp(l[..., 0], 92, 80) for l in labs]
        usual = np.median(np.concatenate([l[b > 0.99][::40] for l, b in zip(labs, brick)]), 0)
        for f, l, b in zip(self.faces, labs, brick):
            w, r = blur(b, 0.06 / self.px), 0.5 / self.px
            here = blur(l * w[..., None], r) / np.maximum(blur(w, r), 1e-3)[..., None]
            l += (part * (usual - here) * w[..., None]).astype(np.float32)
            f['im'] = np.clip(cv2.cvtColor(l, cv2.COLOR_LAB2RGB) * 255, 0, 255).astype(np.uint8)

    # ---------- files ----------
    def write(self, name, out, keep=None, quality=82):
        """All pictures on pages of at most 4096 x 4096 pixels. Returns per page its file and the walls on it: x, y, x, y of its foot (what looks at
        it is on the left), the same THICK behind it, lower and upper height, place on the page in pixels (left, top, right, bottom). keep: folder for the
        faces as they are, for sharpen.py."""
        if keep:
            (keep / f'{name}.pkl').write_bytes(pickle.dumps(self.faces))
        pages, x, y, row = [[]], 0, 0, max((f['im'].shape[0] for f in self.faces), default=0) + 4
        for f in sorted(self.faces, key=lambda f: -f['im'].shape[1]):
            h, w = f['alpha'].shape
            if x + w + 4 > PAGE:
                x, y = 0, y + row
            if y + row > PAGE:
                pages.append([])
                x = y = 0
            pages[-1].append((x + 2, y + 2, f))
            x += w + 4
        res = []
        for i, page in enumerate(pages):
            high = max(y for _, y, _ in page) + row - 2
            wide = max(x + f['im'].shape[1] for x, _, f in page) + 2
            im, walls = np.zeros((high, wide, 4), np.uint8), []
            for x, y, f in page:
                h, w = f['alpha'].shape
                im[y - 2:y + h + 2, x - 2:x + w + 2] = cv2.copyMakeBorder(np.dstack([f['im'], f['alpha']]), 2, 2, 2, 2, cv2.BORDER_REPLICATE)
                walls.append([*np.round([*f['a'], *f['b'], *f['back'][0], *f['back'][1], *f['z']], 3).tolist(), x, y, x + w, y + h])
            file = f'{name}{i or ""}.webp'
            Image.fromarray(im).save(out / file, quality=quality, method=6)
            res.append({'f': file, 'w': wide, 'h': high, 'walls': walls, 'bytes': (out / file).stat().st_size})
        return res
