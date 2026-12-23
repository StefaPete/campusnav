"""Takes people's names off the door plates in the pictures of the camera window. A plate (a white strip on a door, at the same height everywhere)
keeps the room number at its left end, the rest is emptied. All pictures are searched first: a plate found in one of them is known in all, also where it
is not found again. Other places that must not be readable are listed by hand (config.yaml, names: hide).
"""
import math

import cv2
import numpy as np


class Names:
    def __init__(self, cfg, level, box):  # box: corners of the building
        self.o, self.up = cfg['names'], cfg['pano']['up_deg']
        self.hide = [q[1:] for q in self.o['hide'] if q[0] == level]
        v = np.subtract(box[1], box[0]) / math.dist(*box[:2])
        self.walls = [v, np.array([-v[1], v[0]])]
        self.known = []  # per plate: [(left end, right end (x, y, height over the floor), distance of the picture it was found in), ...]

    def distances(self, d, w, h):
        return cv2.resize(np.minimum(d, 60).astype(np.float32), (w, h), interpolation=cv2.INTER_NEAREST)

    def ends(self, e, r, i, j, pixels, w, h):
        """Places of a strip's two end pixels. The strip (columns i, rows j) is horizontal on a flat door, a straight line in plan: along one of the
        building's walls, where most of its pixels are (the distances near a door's edge are wrong), or as it comes (a door that stands open)."""
        ray = lambda x, y: ((x + 0.5) / w * 2 * np.pi, math.radians(self.up) * (1 - 2 * (y + 0.5) / h))
        az, el = ray(i, j)
        f = r[j, i % w] * np.cos(el)
        p, best = np.c_[f * np.sin(az), f * np.cos(az)].astype(np.float32), (0,)
        for v in self.walls:
            c = np.sort(p @ np.array([-v[1], v[0]]))
            n = np.searchsorted(c, c + 0.024) - np.arange(len(c))
            k = int(n.argmax())
            if n[k] > best[0]:
                best = (n[k], v, float(np.median(c[k:k + n[k]])))
        n, (vx, vy), c = best
        if n < 0.35 * len(p):
            vx, vy, qx, qy = cv2.fitLine(p, cv2.DIST_HUBER, 0, 0.01, 0.01).ravel()
            c = qy * vx - qx * vy
        out = []
        for x, y in pixels:
            az, el = ray(x, y)
            s = math.cos(az) * vx - math.sin(az) * vy
            f = c / s if abs(s) > 0.05 else 99
            out.append([e['x'] + f * math.sin(az), e['y'] + f * math.cos(az), e['z'] + f * math.tan(el)])
        out = np.array(out)
        out[:, 2] = out[:, 2].mean()
        return out

    def find(self, im, e, r):
        """Plates: corners (left top, right top, right bottom, left bottom), size in pixels, places of the left and the right end."""
        h, w = im.shape[:2]
        px, out = 2 * np.pi / w, []
        el = np.radians(self.up) * (1 - 2 * (np.arange(h) + 0.5) / h)
        z = e['z'] + r * np.sin(el)[:, None]
        lo, hi = self.o['height_m']
        band = (r < 5) & (z > lo - 0.06) & (z < hi + 0.06)
        v, r2, band = (np.c_[a, a[:, :256]] for a in (im.min(2), r, band))  # 256: plates across the picture's ends
        s = np.zeros(v.shape, np.uint8)
        for a in 0.35 * 1.3 ** np.arange(11):
            m = band & (r2 >= a) & (r2 < a * 1.3)
            if m.any():
                thin = cv2.morphologyEx(v, cv2.MORPH_TOPHAT, np.ones((max(3, int(round(0.11 / a / px))), 1), np.uint8))
                s |= (m & (thin > 22) & (thin > 0.28 * v) & (v > 50)).astype(np.uint8)
        bare = s.copy()
        for gap in (3, 7, 13, 23, 41):  # the text cuts a plate into pieces: joined along the row, the nearer the wider
            s |= cv2.morphologyEx(s, cv2.MORPH_CLOSE, np.ones((1, gap), np.uint8)) & (0.10 / np.maximum(r2, 0.3) / px > gap * 0.7).astype(np.uint8)
        c, lab, st, _ = cv2.connectedComponentsWithStats(s)
        for q in range(1, c):
            x0, y0, bw, bh, area = st[q]
            if area < 40 or x0 >= w:
                continue
            j, i = np.nonzero(lab[y0:y0 + bh, x0:x0 + bw] == q)
            m_px = float(np.median(r2[y0 + j, x0 + i])) * px
            (cx, cy), (u, t), g = cv2.minAreaRect(np.c_[i + x0, j + y0].astype(np.float32))
            if u < t:
                u, t, g = t, u, g + 90
            g = (g + 90) % 180 - 90
            if u * m_px < 0.17 or not 0.018 < t * m_px < 0.09 or u < 2.8 * t or abs(g) > 45 or bare[y0 + j, x0 + i].sum() < 0.5 * u * t:
                continue
            white = im[np.clip(y0 + j, 0, h - 1), (x0 + i) % w].astype(int)
            if np.median(white.min(1)) < 75 or np.median(white.max(1) - white.min(1)) > 70:
                continue  # light text on a dark poster, wood, yellow signs
            a = np.array([math.cos(math.radians(g)), math.sin(math.radians(g))])
            b = np.array([-a[1], a[0]])
            u, t = u / 2 + 1, t / 2 * 1.12 + 1
            ends = self.ends(e, r, i + x0, y0 + j, [np.array([cx, cy]) + s1 * (u - 1) * a for s1 in (-1, 1)], w, h)
            if 0.34 < np.linalg.norm(ends[1] - ends[0]) < 0.9 and lo < (ends[0][2] + ends[1][2]) / 2 < hi:
                box = np.float32([[cx, cy] + s1 * u * a + s2 * t * b for s1, s2 in ((-1, -1), (1, -1), (1, 1), (-1, 1))])
                out.append((box, (int(2 * u) + 1, int(2 * t) + 1), *ends))
        return out

    def flat(self, im, box, size):
        """The plate cut out, its place in the picture."""
        u, t = size
        to = np.float32([[0, 0], [u - 1, 0], [u - 1, t - 1], [0, t - 1]])
        return cv2.warpPerspective(im, cv2.getPerspectiveTransform(box, to), (u, t), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE), to

    def learn(self, im, e, d):
        h, w = im.shape[:2]
        for _, _, left, right in self.find(im, e, self.distances(d, w, h)):
            one = (left, right, float(np.linalg.norm((left + right) / 2 - [e['x'], e['y'], e['z']])))
            for q in self.known:
                if np.linalg.norm(left + right - q[0][0] - q[0][1]) < 1.0:
                    q.append(one)
                    break
            else:
                self.known.append([one])

    def place(self, seen):
        """A plate's two ends: from the nearest picture that shows its usual length; seen once and short: cut off by something, 0.6 m."""
        n = [float(np.linalg.norm(r - l)) for l, r, _ in seen]
        full = sorted(n)[len(n) // 2]
        left, right, _ = min((q for q, v in zip(seen, n) if abs(v - full) <= 0.1 * full), key=lambda q: q[2])
        more = max(0, 0.6 / full - 1) / 2 if len(seen) == 1 else 0
        return left - (right - left) * more, right + (right - left) * more

    def clean(self, im, e, d):
        """The picture without names; how many plates were found and how many only known from other pictures."""
        h, w = im.shape[:2]
        px, eye, n = 2 * np.pi / w, np.array([e['x'], e['y'], e['z']]), [0, 0]
        wide, r, done = np.concatenate([im, im[:, :256]], 1), self.distances(d, w, h), []
        for box, size, left, right in self.find(im, e, r):
            done += [i for i, q in enumerate(self.known) if np.linalg.norm(left + right - np.add(*self.place(q))) < 0.6]
            self._empty(wide, box, size)
            n[0] += 1

        def pixel(p):
            u = p - eye
            return np.array([(math.atan2(u[0], u[1]) / (2 * np.pi)) % 1 * w, (0.5 - math.degrees(math.asin(u[2] / np.linalg.norm(u))) / (2 * self.up)) * h])

        def seen(p):
            i, j = pixel(p).astype(int)
            f = np.linalg.norm(p - eye)
            return 4 < j < h - 4 and 0.2 < f < 3.5 and r[j, i % w] > f * 0.93 - 0.08
        for i, q in enumerate(self.known):
            left, right = self.place(q)
            if i in done or not (seen(left * 0.5 + right * 0.5) or seen(left * 0.2 + right * 0.8)):
                continue
            z = np.array([0, 0, 0.038])
            box = np.float32([pixel(p) for p in (left + z, right + z, right - z, left - z)])
            box[box[:, 0] < box[0, 0] - w / 2, 0] += w
            u, t = np.linalg.norm(box[1] - box[0]), np.linalg.norm(box[3] - box[0])
            if 14 < u < 1500 and box[:, 0].max() < w + 250:
                self._empty(wide, box, (int(u) + 1, max(3, int(t) + 1)))
                n[1] += 1
        for x, y, z, a in self.hide:
            p = np.array([x, y, z], float)
            if seen(p):
                i, j = pixel(p).astype(int)
                b = int(a / np.linalg.norm(p - eye) / px)
                y0, y1, cols = max(0, j - b), min(h, j + b + 1), np.arange(i - b - 60, i + b + 61) % w
                wide[y0:y1][:, cols[60:-60]] = cv2.GaussianBlur(wide[:, cols], (0, 0), max(2, b * 0.3))[y0:y1, 60:-60]
        out = wide[:, :w].copy()
        out[:, :256] = np.where(np.any(wide[:, w:] != im[:, :256], 2, keepdims=True), wide[:, w:], out[:, :256])
        return out, np.array(n)

    def _empty(self, im, box, size):
        (u, t), h, w = size, *im.shape[:2]
        p, to = self.flat(im, box, size)
        a, p = int(self.o['number_part'] * u), p.astype(np.float32)
        p[:, a:] = np.percentile(p[:, a:], 70, axis=1, keepdims=True)
        M, part = cv2.getPerspectiveTransform(to, box), np.zeros((t, u), np.uint8)
        part[:, a:] = 255
        m = cv2.warpPerspective(part, M, (w, h), flags=cv2.INTER_LINEAR)
        q = cv2.warpPerspective(np.clip(p, 0, 255).astype(np.uint8), M, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        k = m > 0
        s = (m[k] / 255.0)[:, None]
        im[k] = (im[k] * (1 - s) + q[k] * s).astype(np.uint8)
