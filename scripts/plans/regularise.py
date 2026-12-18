"""Room regularisation v2 for the web export (import_models.convert), every level of a building, EPSG:7854 (2026-12-17).
Walls are authoritative; printed / model areas are reported only.

1. close the wall network (dominant axes per building, length-weighted wall angles mod 90): collinear gaps <= JOIN_M joined;
   dangling wall ends snapped to a wall / closure / the level outline within SNAP_END_M; the rest extended straight along their
   own direction up to EXTEND_M until they meet a wall, a closure or the outline (a ray that meets nothing is dropped: no stub in
   open space). A closure with a door / opening node within DOOR_AT_M is a door sill. Closures and sills shape the faces only:
   never drawn, never graph obstacles (the published walls are unchanged).
2. polygonise walls + closures + level outline into faces; wall bodies (narrow faces bounded mostly by wall lines) are walls;
   faces < MIN_FACE_M2 or narrower than MIN_FACE_W merge into the neighbour with the longest shared edge.
3. faces -> rooms: one label in a face: that room is the whole face; several labels: the face is split by straight lines along
   the axes between the labels (each part >= SPLIT_MIN_M2); a face OPEN_FACTOR x larger than its labelled rooms (an open area
   without walls): the room keeps its model polygon squared to the axes and snapped to walls within SNAP_M, clipped to the face.
   Unlabelled faces / leftovers: covered >= COVER by an adjacent labelled room's model polygon and touching its face: that room;
   corridor-like (equivalent width < CORRIDOR_W and elongated, or >= CORRIDOR_DOORS doors, or >= half on the model's unnamed
   circulation): circulation (the unnamed space it overlaps most); else a new room <id>_(n) after the labelled room it shares the
   longest edge with: category "unassigned", tier 2 (routing cost x10, labelled on the map, not in search), inferred.
   A labelled room without a face keeps its model polygon (minus the faces of other labelled rooms): "kept".
4. QA per level: share of room boundary length within ON_WALL_M of a wall / closure / outline line, before and after (target
   >= QA_TARGET, a level < QA_FAIL fails the gate); labels outside, overlap, coverage; new _(n) rooms; rooms kept.
Log: gis/plans/fixlist/<code>_regularise.gpkg / .csv (rooms: face / split / squared / kept / circulation / new / merged; lines:
join / snap / extend / door_sill).
"""
from __future__ import annotations

import csv
import math
import re
from pathlib import Path

import numpy as np
import shapely
import shapely.ops
from shapely import affinity

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "gis" / "plans" / "fixlist"
JOIN_M = 1.5
SNAP_END_M = 0.5
EXTEND_M = 8.0
CONE_M, CONE_DEG = 2.0, 30.0  # a free wall end also closes to the nearest wall point this close within this angle of its direction
DOOR_AT_M = 0.6  # a door / opening node this close to a closure makes it a door sill
DOOR_HALF_M = 1.2  # a door sill: the walls on both sides of the door node within this
MIN_FACE_M2 = 0.5
MIN_FACE_W = 0.4
SPLIT_MIN_M2 = 2.0
OPEN_FACTOR = 3.0
CORES = ("stair", "lift")
OPEN_CIRC = 0.25  # a face holding several labels and >= this share of model circulation is an open area
COVER = 0.60
CORRIDOR_W = 2.5
CORRIDOR_ELONG = 3.0
CORRIDOR_DOORS = 3
POOL_SHARE = 0.5
SNAP_M = 0.5
SQUARE_M = 0.3
SQUARE_IOU = 0.80  # a fully squared room must keep this IoU with its model polygon (else only edges within SQUARE_M are squared)
AXIS_DEG = 3.0  # segments within this of an axis are axis-parallel
COLLINEAR_M = 0.05
ON_WALL_M = 0.3
QA_TARGET, QA_FAIL = 0.85, 0.70
QA_GAIN = 0.05  # round 2: a level < QA_FAIL still passes when it improved by >= 5 points (never when worse)
SIZE_LO, SIZE_HI = 0.67, 1.5  # round 7: a named room's area within these x its target (printed, else pre-v2 area) is not corrected
MAX_ASPECT = 3.0
DOOR_TOUCH_M = 0.3  # round 7: a door / opening this close to a room's outline is its door  # a carved rectangle's longer side <= this x its shorter side
HOLE_M2 = 20.0  # outline holes smaller than this are gaps between the model rooms (filled); larger ones are courtyards
CIRC_SIMPLIFY_M = 0.05
BAND_MIN_M, BAND_MAX_M = 0.08, 0.6  # round 3: parallel wall lines this far apart are one wall band (a double-line wall)
BAND_OVERLAP = 0.7  # ... when they overlap along >= this share of the shorter line
CIRC_JOIN_M = 0.5
LOST_MIN_M2 = 0.1  # floor in no room: pieces from this size are kept (< MIN_FACE_M2 join a neighbour)  # circulation pieces sharing this much edge (across a closure / sill) are one space
U_ID = re.compile(r"-U\d+$")


def axes(lines):
    """Dominant axis angle (degrees, 0-90) from 2-point segments, length weighted."""
    c = [np.asarray(g.coords) for g in shapely.get_parts(lines) if not g.is_empty]
    d = np.concatenate([x[1:] - x[:-1] for x in c if len(x) > 1]) if c else np.zeros((0, 2))
    ln = np.hypot(d[:, 0], d[:, 1])
    if not ln.sum():
        return 0.0
    a = np.degrees(np.arctan2(d[:, 1], d[:, 0])) % 90
    h, e = np.histogram(a, bins=180, range=(0, 90), weights=ln)
    h = h + np.roll(h, 1) + np.roll(h, -1)
    k = int(np.argmax(h))
    sel = np.abs(((a - (e[k] + e[k + 1]) / 2) + 45) % 90 - 45) <= 1.5
    return float(np.average(a[sel] if sel.any() else a, weights=ln[sel] if sel.any() else ln)) % 90


def segments(lines):
    out = []
    for g in shapely.get_parts(lines):
        c = np.asarray(g.coords)
        for i in range(len(c) - 1):
            if np.hypot(*(c[i + 1] - c[i])) > 1e-3:
                out.append((tuple(c[i]), tuple(c[i + 1])))
    return out


def bands(segs):
    """Wall bands (round 3, 2026-12-17): each pair of parallel wall segments (within AXIS_DEG) BAND_MIN_M..BAND_MAX_M apart that
    overlap along >= BAND_OVERLAP of the shorter one -> the quadrilateral between them over the overlap. The strip between the
    two lines of a double-line wall is wall: never a face or a room; rooms fill up to the band. Returns their union."""
    S = [(np.asarray(a, float), np.asarray(b, float)) for a, b in segs]
    S = [(a, b, np.hypot(*(b - a))) for a, b in S]
    S = [(a, b, L) for a, b, L in S if L >= 0.1]
    if len(S) < 2:
        return shapely.Polygon()
    tree = shapely.STRtree([shapely.LineString([a, b]) for a, b, _ in S])
    cosmax = math.cos(math.radians(AXIS_DEG))
    out = []
    for i, (a, b, L) in enumerate(S):
        u = (b - a) / L
        n = np.array([-u[1], u[0]])
        for j in tree.query(shapely.LineString([a, b]).buffer(BAND_MAX_M)):
            j = int(j)
            if j <= i:
                continue
            c, d, M = S[j]
            v = (d - c) / M
            if abs(float(u @ v)) < cosmax:
                continue
            dc, dd = float((c - a) @ n), float((d - a) @ n)
            if abs(dc - dd) > 0.05 or not (BAND_MIN_M <= abs((dc + dd) / 2) <= BAND_MAX_M):
                continue
            tc, td = sorted((float((c - a) @ u), float((d - a) @ u)))
            t0, t1 = max(0.0, tc), min(L, td)
            if t1 - t0 < BAND_OVERLAP * min(L, M):
                continue
            off = (dc + dd) / 2
            p0, p1 = a + t0 * u, a + t1 * u
            out.append(shapely.Polygon([p0, p1, p1 + off * n, p0 + off * n]))
    return shapely.union_all(out).buffer(0.005) if out else shapely.Polygon()


def width(p):
    return 2 * p.area / p.length if p.length else 0.0

def iou(a, b):
    u = a.union(b).area
    return a.intersection(b).area / u if u else 0.0


def orthogonal(poly, wsegs):
    """poly (axis frame) simplified by SQUARE_M (the jaggedness), every edge run squared to its nearest axis at the run's
    length-weighted mean position, then snapped to a parallel wall line within SNAP_M. None unless IoU >= SQUARE_IOU."""
    p = poly.simplify(SQUARE_M)
    if p.geom_type != "Polygon" or p.is_empty or len(p.exterior.coords) < 5:
        return None
    c = list(p.exterior.coords)[:-1]
    n = len(c)
    ed = []
    for i in range(n):
        (x0, y0), (x1, y1) = c[i], c[(i + 1) % n]
        h = abs(x1 - x0) >= abs(y1 - y0)
        ed.append(("h" if h else "v", math.hypot(x1 - x0, y1 - y0), (y0 + y1) / 2 if h else (x0 + x1) / 2, (x0, x1) if h else (y0, y1)))
    k0 = next((i for i in range(n) if ed[i][0] != ed[i - 1][0]), None)
    if k0 is None:
        return None
    ed = ed[k0:] + ed[:k0]
    runs = []
    for e in ed:
        if runs and runs[-1][0] == e[0]:
            r = runs[-1]
            r[2] = (r[2] * r[1] + e[2] * e[1]) / (r[1] + e[1]) if r[1] + e[1] else r[2]
            r[1] += e[1]
            r[3] = (min(r[3][0], *e[3]), max(r[3][1], *e[3]))
        else:
            runs.append([e[0], e[1], e[2], (min(e[3]), max(e[3]))])
    if len(runs) < 4 or len(runs) % 2:
        return None
    for r in runs:
        best = None
        for (a, b) in wsegs:
            if r[0] == "h" and abs(a[1] - b[1]) <= 0.02:
                w, lo, hi = (a[1] + b[1]) / 2, min(a[0], b[0]), max(a[0], b[0])
            elif r[0] == "v" and abs(a[0] - b[0]) <= 0.02:
                w, lo, hi = (a[0] + b[0]) / 2, min(a[1], b[1]), max(a[1], b[1])
            else:
                continue
            ov = min(hi, r[3][1]) - max(lo, r[3][0])
            if abs(w - r[2]) <= SNAP_M and ov >= 0.5 * (r[3][1] - r[3][0]) and (best is None or abs(w - r[2]) < abs(best - r[2])):
                best = w
        if best is not None:
            r[2] = best
    pts = []
    for i in range(len(runs)):
        a, b = runs[i - 1], runs[i]
        pts.append((b[2], a[2]) if a[0] == "h" else (a[2], b[2]))
    q = shapely.make_valid(shapely.Polygon(pts))
    q = max((g for g in shapely.get_parts(q) if g.geom_type == "Polygon"), key=lambda g: g.area, default=None)
    if q is None or q.area <= 0 or iou(q, poly) < SQUARE_IOU:
        return None
    return q


def square(poly, wsegs):
    """Edges of poly (axis frame) within SQUARE_M of axis-parallel squared, then snapped to a parallel wall line within SNAP_M."""
    q = orthogonal(poly, wsegs)
    if q is not None:
        return q
    p = poly.simplify(SQUARE_M)
    if p.geom_type != "Polygon" or p.is_empty:
        return poly
    c = list(p.exterior.coords)[:-1]
    n = len(c)
    if n < 4:
        return poly
    kind = []  # per edge i (c[i] -> c[i+1]): ('h', y) / ('v', x) / None
    for i in range(n):
        (x0, y0), (x1, y1) = c[i], c[(i + 1) % n]
        if abs(y1 - y0) <= SQUARE_M and abs(x1 - x0) > abs(y1 - y0):
            kind.append(["h", (y0 + y1) / 2, min(x0, x1), max(x0, x1)])
        elif abs(x1 - x0) <= SQUARE_M and abs(y1 - y0) > abs(x1 - x0):
            kind.append(["v", (x0 + x1) / 2, min(y0, y1), max(y0, y1)])
        else:
            kind.append(None)
    for k in kind:  # snap to the nearest parallel wall line overlapping half the edge
        if k is None:
            continue
        best = None
        for (a, b) in wsegs:
            if k[0] == "h" and abs(a[1] - b[1]) <= 0.02:
                w, lo, hi = (a[1] + b[1]) / 2, min(a[0], b[0]), max(a[0], b[0])
            elif k[0] == "v" and abs(a[0] - b[0]) <= 0.02:
                w, lo, hi = (a[0] + b[0]) / 2, min(a[1], b[1]), max(a[1], b[1])
            else:
                continue
            ov = min(hi, k[3]) - max(lo, k[2])
            if abs(w - k[1]) <= SNAP_M and ov >= 0.5 * (k[3] - k[2]) and (best is None or abs(w - k[1]) < abs(best - k[1])):
                best = w
        if best is not None:
            k[1] = best
    out = []
    for i in range(n):
        kp, kn = kind[i - 1], kind[i]
        x, y = c[i]
        if kp and kn and kp[0] != kn[0]:
            x, y = (kn[1], kp[1]) if kp[0] == "h" else (kp[1], kn[1])
        elif kp or kn:
            k = kn or kp
            x, y = (x, k[1]) if k[0] == "h" else (k[1], y)
        out.append((x, y))
    q = shapely.make_valid(shapely.Polygon(out, [list(r.coords) for r in p.interiors]))
    q = max(shapely.get_parts(q), key=lambda g: g.area if g.geom_type == "Polygon" else 0, default=None)
    return q if q is not None and q.geom_type == "Polygon" and q.area > 0 else poly


def polys(g):
    ps = [p for p in shapely.get_parts(g) if p.geom_type == "Polygon" and p.area > 0]
    return shapely.MultiPolygon(ps) if len(ps) > 1 else ps[0] if ps else shapely.Polygon()



def eq_rect(p):
    """(length, width) of the rectangle with p's area and perimeter (an L-shaped corridor reads as long and narrow)."""
    a, h = p.area, p.length / 2
    d = h * h - 4 * a
    if d <= 0:
        s = math.sqrt(max(a, 0.0))
        return s, s
    return (h + math.sqrt(d)) / 2, (h - math.sqrt(d)) / 2


def closures(segs, outline, doors):
    """[(line, kind)] in the axis frame: collinear gap joins; snaps between separate wall bodies / lines and to the outline within
    SNAP_END_M; a sill through each door / opening node between the nearest walls on both sides along one axis (each <= DOOR_HALF_M);
    dangling line ends and free wall-body ends extended along their own direction (<= EXTEND_M) to the first wall / closure /
    outline (shortest first; a ray meeting nothing is dropped). kind door_sill for a closure within DOOR_AT_M of a door node."""
    dtree = shapely.STRtree(doors) if doors else None

    def kind_of(ln, k):
        return "door_sill" if dtree is not None and len(dtree.query(ln, predicate="dwithin", distance=DOOR_AT_M)) else k

    joins = []
    for ax in (0, 1):  # 0: horizontal (y const), 1: vertical (x const)
        rows = []
        for a, b in segs:
            dx, dy = b[0] - a[0], b[1] - a[1]
            ang = abs(math.degrees(math.atan2(dy, dx))) % 180
            ok = min(ang, 180 - ang) <= AXIS_DEG if ax == 0 else abs(ang - 90) <= AXIS_DEG
            if ok:
                k, u0, u1 = ((a[1] + b[1]) / 2, a[0], b[0]) if ax == 0 else ((a[0] + b[0]) / 2, a[1], b[1])
                rows.append((k, min(u0, u1), max(u0, u1)))
        rows.sort()
        i = 0
        while i < len(rows):
            j = i
            while j + 1 < len(rows) and rows[j + 1][0] - rows[i][0] <= COLLINEAR_M:
                j += 1
            grp = sorted(rows[i:j + 1], key=lambda r: r[1])
            k = float(np.mean([r[0] for r in grp]))
            runs = []
            for _, u0, u1 in grp:
                if runs and u0 <= runs[-1][1] + 0.02:
                    runs[-1][1] = max(runs[-1][1], u1)
                else:
                    runs.append([u0, u1])
            for r0, r1 in zip(runs, runs[1:]):
                gap = r1[0] - r0[1]
                if 0.05 < gap <= JOIN_M:
                    p, q = ((r0[1], k), (r1[0], k)) if ax == 0 else ((k, r0[1]), (k, r1[0]))
                    joins.append(shapely.LineString([p, q]))
            i = j + 1
    lines = [shapely.LineString(s) for s in segs]
    if not lines:
        return []
    wall = shapely.union_all(lines)
    out = []
    for ln in joins:  # the gap must be free: only its ends touch the walls
        inner = shapely.ops.substring(ln, 0.02, ln.length - 0.02) if ln.length > 0.05 else ln
        if not inner.intersects(wall):
            out.append((ln, kind_of(ln, "join")))
    tree = shapely.STRtree(lines)
    # wall components (segments touching each other)
    par = list(range(len(lines)))

    def find(i):
        while par[i] != i:
            par[i] = par[par[i]]
            i = par[i]
        return i
    a_, b_ = tree.query(lines, predicate="dwithin", distance=0.005)
    for i, j in zip(a_, b_):
        if i != j:
            par[find(int(i))] = find(int(j))
    comp = [find(i) for i in range(len(lines))]
    ob = outline.boundary
    # snaps between components within SNAP_END_M (one per pair: the closest segments)
    best = {}
    a_, b_ = tree.query(lines, predicate="dwithin", distance=SNAP_END_M)
    for i, j in zip(a_, b_):
        i, j = int(i), int(j)
        if comp[i] >= comp[j]:
            continue
        dd = lines[i].distance(lines[j])
        key = (comp[i], comp[j])
        if dd > 0.01 and (key not in best or dd < best[key][0]):
            best[key] = (dd, i, j)
    for dd, i, j in best.values():
        p, q = shapely.ops.nearest_points(lines[i], lines[j])
        ln = shapely.LineString([p, q])
        if not ln.crosses(wall):
            out.append((ln, kind_of(ln, "snap")))
    for c in set(comp):  # a component within SNAP_END_M of the outline (not touching it): snapped to it
        idx = [i for i in range(len(lines)) if comp[i] == c]
        dd = min(lines[i].distance(ob) for i in idx)
        if 0.01 < dd <= SNAP_END_M:
            i = min(idx, key=lambda i: lines[i].distance(ob))
            p, q = shapely.ops.nearest_points(lines[i], ob)
            out.append((shapely.LineString([p, q]), "snap"))
    # door sills: through each door / opening node, along the axis whose both rays meet a wall within DOOR_HALF_M
    btree = shapely.STRtree(lines)

    def first_hit(p, d, lim, geoms, gtree):
        ray = shapely.LineString([p.coords[0], (p.x + d[0] * lim, p.y + d[1] * lim)])
        hit = None
        for j in gtree.query(ray, predicate="intersects"):
            for q in shapely.get_parts(shapely.extract_unique_points(ray.intersection(geoms[int(j)]))):
                dist = q.distance(p)
                if hit is None or dist < hit[0]:
                    hit = (dist, q)
        return hit
    for p in doors:
        opts = []
        for d in (((1, 0), (-1, 0)), ((0, 1), (0, -1))):
            h = [first_hit(p, v, DOOR_HALF_M, lines, btree) for v in d]
            if all(x is not None for x in h):
                opts.append((h[0][0] + h[1][0], h))
        if opts:
            _, h = min(opts, key=lambda t: t[0])
            ln = shapely.LineString([h[0][1], h[1][1]])
            if ln.length > 0.05:
                out.append((ln, "door_sill"))
    # dangling line ends and free wall-body ends: rays along their own direction
    ends = []
    for i, (a, b) in enumerate(segs):
        for e, o in ((b, a), (a, b)):
            pe = shapely.Point(e)
            if any(int(j) != i for j in tree.query(pe, predicate="dwithin", distance=0.01)):
                continue
            d = np.subtract(e, o)
            n = np.hypot(*d)
            if n > 1e-6:
                ends.append((e, d / n))
    faces = [f for f in shapely.get_parts(shapely.polygonize(shapely.get_parts(shapely.node(wall)))) if width(f) <= MIN_FACE_W]
    for f in faces:  # wall-body end caps: a short edge between two longer, parallel edges; free when no other wall touches it
        c = np.asarray(f.exterior.simplify(0.01).coords)[:-1]
        n = len(c)
        if n < 4:
            continue
        for k in range(n):
            p0, p1 = c[k], c[(k + 1) % n]
            cap = p1 - p0
            lc = np.hypot(*cap)
            if lc < 0.02 or lc > 2 * MIN_FACE_W:
                continue
            u0, u1 = p0 - c[k - 1], c[(k + 2) % n] - p1
            l0, l1 = np.hypot(*u0), np.hypot(*u1)
            if min(l0, l1) < 0.3 or np.dot(u0, u1) / (l0 * l1) > -0.9 or abs(np.dot(u0, cap)) / (l0 * lc) > 0.2:
                continue
            d = u0 / l0  # along the wall, towards the cap
            m = (p0 + p1) / 2
            pe = shapely.Point(m + d * 0.03)
            if f.contains(pe):
                d = -d
                pe = shapely.Point(m + d * 0.03)
            near = [int(j) for j in tree.query(pe, predicate="dwithin", distance=0.02)]
            if any(not f.buffer(0.01).contains(lines[j]) for j in near):
                continue  # a junction: another wall continues here
            ends.append((tuple(m), d))
    base = [l for l, _ in out] + lines + [ob]
    gtree = shapely.STRtree(base)
    rays = []
    cos_c = math.cos(math.radians(CONE_DEG))
    for e, d in ends:
        pe = shapely.Point(e)
        p3 = shapely.Point(e[0] + d[0] * 0.03, e[1] + d[1] * 0.03)
        h = first_hit(p3, d, EXTEND_M, base, gtree)
        if h is not None:
            h = (h[0] + 0.03, h[1])
        for j in gtree.query(p3, predicate="dwithin", distance=CONE_M):  # an offset gap: the nearest wall point in the cone
            g = base[int(j)]
            cand = [shapely.ops.nearest_points(p3, g)[1]] + [shapely.Point(x) for x in shapely.get_coordinates(g)]
            for q in cand:
                v = np.subtract(q.coords[0], e)
                dist = np.hypot(*v)
                if 0.05 < dist <= CONE_M and np.dot(v, d) / dist >= cos_c and (h is None or dist < h[0]):
                    ln = shapely.LineString([e, q.coords[0]])
                    if not shapely.ops.substring(ln, 0.02, ln.length - 0.02).intersects(wall):
                        h = (dist, q)
        if h is not None and h[0] > 0.02:
            rays.append((h[0], e, h[1]))
    acc = []
    for dist, e, q in sorted(rays, key=lambda t: t[0]):
        ln = shapely.LineString([e, q.coords[0]])
        for a in acc:
            if a.intersects(ln):
                for x in shapely.get_parts(shapely.extract_unique_points(a.intersection(ln))):
                    if 0.02 < x.distance(shapely.Point(e)) < ln.length:
                        ln = shapely.LineString([e, x.coords[0]])
        if ln.length > 0.02:
            acc.append(ln)
            out.append((ln, kind_of(ln, "extend")))
    return out


def overshoot(ln, eps=0.01):
    """A 2-point closure line lengthened by eps at both ends, so noding meets the walls it ends on (float error)."""
    c = np.asarray(ln.coords)
    if len(c) != 2:
        return ln
    d = c[1] - c[0]
    n = np.hypot(*d)
    if n < 1e-9:
        return ln
    d = d / n * eps
    return shapely.LineString([c[0] - d, c[1] + d])


def merge_small(faces):
    """Faces < MIN_FACE_M2 or narrower than MIN_FACE_W join the neighbour with the longest shared edge (union-find)."""
    n = len(faces)
    if not n:
        return []
    tree = shapely.STRtree(faces)
    par = list(range(n))

    def find(i):
        while par[i] != i:
            par[i] = par[par[i]]
            i = par[i]
        return i
    small = sorted((i for i, f in enumerate(faces) if f.area < MIN_FACE_M2 or width(f) < MIN_FACE_W), key=lambda i: faces[i].area)
    for i in small:
        best, bl = None, 0.0
        for j in tree.query(faces[i], predicate="intersects"):
            j = int(j)
            if j == i or find(j) == find(i):
                continue
            s = faces[i].boundary.intersection(faces[j].boundary).length
            if s > bl:
                best, bl = j, s
        if best is not None and bl > 0.01:
            par[find(i)] = find(best)
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(faces[i])
    out = []
    for g in groups.values():
        u = shapely.union_all(g).buffer(0)
        u = polys(u)
        if not u.is_empty and u.area >= MIN_FACE_M2:
            out.append(u)
    return out


def parts(g):
    return [p for p in shapely.get_parts(g) if p.geom_type == "Polygon" and p.area > 1e-6]


def holding(g, pt):
    """The part of g holding pt (else the nearest within 0.05 m), or None."""
    ps = parts(g)
    if not ps:
        return None
    best = min(ps, key=lambda p: p.distance(pt))
    return best if best.distance(pt) <= 0.05 else None


def split(face, items):
    """{room id: part} splitting face with straight axis-parallel cuts between the labels (recursive, largest gap first; each
    labelled part >= SPLIT_MIN_M2), or None."""
    if len(items) == 1:
        rid, pt = items[0]
        h = holding(face, pt)
        return {rid: face} if h is not None and h.area >= SPLIT_MIN_M2 else None
    x0, y0, x1, y1 = face.bounds
    spreads = sorted(((max(p.x for _, p in items) - min(p.x for _, p in items), 0),
                      (max(p.y for _, p in items) - min(p.y for _, p in items), 1)), reverse=True)
    for spread, ax in spreads:
        if spread < 0.2:
            continue
        key = (lambda t: t[1].x) if ax == 0 else (lambda t: t[1].y)
        vals = sorted(items, key=key)
        gaps = sorted(((key(vals[k + 1]) - key(vals[k]), k) for k in range(len(vals) - 1)), reverse=True)[:1]
        for gap, k in gaps:  # the largest gap only (per axis): linear in the labels
            if gap < 0.2:
                break
            c = (key(vals[k]) + key(vals[k + 1])) / 2
            A = shapely.box(x0 - 1, y0 - 1, c, y1 + 1) if ax == 0 else shapely.box(x0 - 1, y0 - 1, x1 + 1, c)
            B = shapely.box(c, y0 - 1, x1 + 1, y1 + 1) if ax == 0 else shapely.box(x0 - 1, c, x1 + 1, y1 + 1)
            ra, rb = split(polys(face.intersection(A)), vals[:k + 1]), split(polys(face.intersection(B)), vals[k + 1:])
            if ra and rb:
                return {**ra, **rb}
    return None


def carve(g, lab, T, W, doors=()):
    """The part of g (rotated frame: walls axis-parallel) covered by an axis-aligned rectangle of ~T m2 anchored in a corner of g
    with wall lines on both sides, nearest lab first; aspect <= MAX_ASPECT, lab inside (0.3 m in), the part within SIZE_LO-SIZE_HI
    x T and >= 90 % of the rectangle; a room with doors / openings on its boundary keeps one (round 7). None when no corner fits."""
    mine = [d for d in doors if g.boundary.distance(d) <= DOOR_TOUCH_M]
    wz = W.buffer(0.1)
    pts = [np.array(c) for c in list(g.exterior.coords)[:-1]]
    n, cs = len(pts), []
    for i in range(n):
        v, e1, e2 = pts[i], pts[i - 1] - pts[i], pts[(i + 1) % n] - pts[i]
        l1, l2 = float(np.hypot(*e1)), float(np.hypot(*e2))
        if l1 < 0.2 or l2 < 0.2:
            continue
        ex = e1 if abs(e1[1]) <= 0.05 * l1 else e2 if abs(e2[1]) <= 0.05 * l2 else None
        ey = e1 if abs(e1[0]) <= 0.05 * l1 else e2 if abs(e2[0]) <= 0.05 * l2 else None
        if ex is None or ey is None or ex is ey:
            continue
        sx, sy = (1.0 if ex[0] > 0 else -1.0), (1.0 if ey[1] > 0 else -1.0)
        if not g.contains(shapely.Point(v[0] + 0.05 * sx, v[1] + 0.05 * sy)):
            continue  # a reflex corner
        on = lambda e, l: shapely.LineString([v, v + e * min(0.5, l) / l])
        if any(on(e, l).intersection(wz).length < 0.8 * min(0.5, l) for e, l in ((e1, l1), (e2, l2))):
            continue  # not walls on both sides
        cs.append((float(np.hypot(lab.x - v[0], lab.y - v[1])), v, sx, sy))
    for _, v, sx, sy in sorted(cs, key=lambda c: c[0]):
        nx, ny = (lab.x - v[0]) * sx + 0.3, (lab.y - v[1]) * sy + 0.3
        if nx < 0.25 or ny < 0.25:
            continue  # the label is not in this corner's quadrant
        for A in (T, 1.2 * T, 1.45 * T):
            lo, hi = max(nx, math.sqrt(A / MAX_ASPECT)), min(A / ny, math.sqrt(A * MAX_ASPECT))
            if lo > hi:
                continue
            dx = min(max(math.sqrt(A), lo), hi)
            dy = A / dx
            x1, y1 = v[0] + sx * dx, v[1] + sy * dy
            rect = shapely.box(min(v[0], x1), min(v[1], y1), max(v[0], x1), max(v[1], y1))
            q = holding(polys(g.intersection(rect)), lab)
            if (q is not None and SIZE_LO * T <= q.area <= SIZE_HI * T and q.area >= 0.9 * rect.area
                    and (not mine or any(q.boundary.distance(d) <= DOOR_TOUCH_M for d in mine))):
                return q
    return carve_fallback(g, lab, T, wz, mine)


def carve_fallback(g, lab, T, wz, mine):
    """No two-wall corner fits (round 9, 2026-12-18): the rectangle of ~T m2 anchored on the face's longest wall edge (axis-parallel,
    on a wall line; the next longest when that fails), centred on the label along it, deep enough to hold the label 0.3 m in,
    aspect <= MAX_ASPECT; else a rectangle of ~T m2 centred on the label, clipped to the face (aspect 1, 2, 1/2; up to 3 x T before
    clipping). The part holding the label within SIZE_LO-SIZE_HI x T, the room's doors kept as in carve(); else None."""
    ok = lambda q: (q is not None and SIZE_LO * T <= q.area <= SIZE_HI * T
                    and (not mine or any(q.boundary.distance(d) <= DOOR_TOUCH_M for d in mine)))
    cs = list(g.exterior.coords)
    edges = []
    for a, b in zip(cs[:-1], cs[1:]):
        sg = shapely.LineString([a, b])
        if sg.length >= 1.0 and (abs(b[0] - a[0]) <= 0.05 * sg.length or abs(b[1] - a[1]) <= 0.05 * sg.length) \
                and sg.intersection(wz).length >= 0.8 * sg.length:
            edges.append(sg)
    for sg in sorted(edges, key=lambda e: -e.length):
        (x0, y0), (x1, y1) = sg.coords[0], sg.coords[-1]
        horiz = abs(y1 - y0) < abs(x1 - x0)
        lo_, hi_ = (min(x0, x1), max(x0, x1)) if horiz else (min(y0, y1), max(y0, y1))
        e0 = (y0 + y1) / 2 if horiz else (x0 + x1) / 2  # the wall's line
        lp, ld = (lab.x, lab.y - e0) if horiz else (lab.y, lab.x - e0)  # the label along / off the wall
        s = 1.0 if ld >= 0 else -1.0
        if not g.contains(shapely.Point(((x0 + x1) / 2, e0 + 0.1 * s) if horiz else (e0 + 0.1 * s, (y0 + y1) / 2))):
            continue  # the face lies on the other side of this wall
        for A in (T, 1.2 * T, 1.45 * T):
            dep = max(abs(ld) + 0.3, math.sqrt(A / MAX_ASPECT))
            ln = A / dep
            if ln > MAX_ASPECT * dep or ln < dep / MAX_ASPECT or ln > hi_ - lo_ + 1e-6:
                continue
            c0 = min(max(lp - ln / 2, lo_), hi_ - ln)
            rect = (shapely.box(c0, min(e0, e0 + s * dep), c0 + ln, max(e0, e0 + s * dep)) if horiz
                    else shapely.box(min(e0, e0 + s * dep), c0, max(e0, e0 + s * dep), c0 + ln))
            q = holding(polys(g.intersection(rect)), lab)
            if ok(q) and q.area >= 0.9 * rect.area:
                return q
    for k in (1.0, 1.2, 1.45, 2.0, 3.0):
        for asp in (1.0, 2.0, 0.5):
            w = math.sqrt(k * T * asp)
            h = k * T / w
            q = holding(polys(g.intersection(shapely.box(lab.x - w / 2, lab.y - h / 2, lab.x + w / 2, lab.y + h / 2))), lab)
            if ok(q):
                return q
    return None


def grow(g, lab, T, circs, wline, doors=()):
    """(room, circulation id, circulation after): g (rotated frame) grown towards T into adjacent circulation circs {id: shape},
    axis-aligned, extruded from its longest open (not along a wall line) axis-parallel edge shared with circulation; the
    circulation keeps its connected parts, its 0.8 m wide passages and its doors, and the room its doors, on their boundaries
    (round 7). None when no edge works."""
    on = lambda shp: {i for i, d in enumerate(doors) if shp.boundary.distance(d) <= DOOR_TOUCH_M}
    cand = []
    cs = list(g.exterior.coords)
    for k, c in circs.items():
        cb = c.buffer(0.06)
        for a, b in zip(cs[:-1], cs[1:]):
            sg = shapely.LineString([a, b])
            if sg.length < 0.5 or not (abs(b[0] - a[0]) <= 0.05 * sg.length or abs(b[1] - a[1]) <= 0.05 * sg.length):
                continue
            for piece in shapely.get_parts(sg.intersection(cb).difference(wline)):
                if piece.geom_type == "LineString" and piece.length >= 0.5:
                    cand.append((piece.length, k, piece))
    op = lambda x: len(parts(x.buffer(-0.4).buffer(0.4)))
    for L, k, piece in sorted(cand, key=lambda t: -t[0]):
        c = circs[k]
        (x0, y0), (x1, y1) = piece.coords[0], piece.coords[-1]
        horiz = abs(y1 - y0) < abs(x1 - x0)
        mx, my = (x0 + x1) / 2, (y0 + y1) / 2
        nrm = next((s for s in (1.0, -1.0) if c.contains(shapely.Point(mx, my + 0.1 * s) if horiz else shapely.Point(mx + 0.1 * s, my))), None)
        if nrm is None:
            continue
        need = (T - g.area) / L
        for d in (need, 0.75 * need, 0.5 * need):
            rect = (shapely.box(min(x0, x1), min(my, my + nrm * d), max(x0, x1), max(my, my + nrm * d)) if horiz
                    else shapely.box(min(mx, mx + nrm * d), min(y0, y1), max(mx, mx + nrm * d), max(y0, y1)))
            add = polys(rect.buffer(0.01).intersection(c))
            if add.is_empty:
                continue
            cq = polys(c.difference(add))
            q = holding(polys(shapely.union_all([g, add]).buffer(0.005).buffer(-0.005)), lab)
            if (q is not None and not cq.is_empty and len(parts(cq)) <= len(parts(c)) and op(cq) <= op(c)
                    and abs(q.area - T) < abs(g.area - T) and q.area <= SIZE_HI * T and on(g) <= on(q)
                    and on(c) <= set().union(*(on(x) for x in parts(cq)))):
                return q, k, cq
    return None


def level(lv, rooms, wl, nodes, theta, origin, code):
    """Regularise one level (rooms: convert's dicts with g7). Returns (rooms after, room log, line log, qa); rooms after:
    {room id: (shape, action, detail, new room dict or None)} in EPSG:7854."""
    rot = lambda g: affinity.rotate(g, -theta, origin=origin)
    unrot = lambda g: affinity.rotate(g, theta, origin=origin)
    W = rot(wl)
    segs = segments(W)
    orig = {r["room_id"]: rot(r["g7"]) for r in rooms}
    outline = polys(shapely.union_all(list(orig.values()) + [W.buffer(0.1)]).buffer(0.3).buffer(-0.3))
    outline = polys(shapely.union_all([shapely.Polygon(p.exterior, [h for h in p.interiors if shapely.Polygon(h).area >= HOLE_M2])
                                       for p in shapely.get_parts(outline)]))
    dn = [rot(p) for k, p, _, _ in nodes if k in ("door", "opening")]
    lab = {rid: rot(p) for k, p, _, rid in nodes if k == "room" and rid in orig}
    # unnamed circulation; a room whose id was taken from its name (round 7) stays what its U id made it
    pool = [r["room_id"] for r in rooms if r["category"] == "circulation" and (U_ID.search(r["room_id"]) or not r.get("name") or r.get("id_from_name"))]
    labelled = [r for r in rooms if r["room_id"] not in pool]
    for r in labelled:
        if r["room_id"] not in lab:
            lab[r["room_id"]] = orig[r["room_id"]].representative_point()
    cl = closures(segs, outline, dn)
    net = shapely.node(shapely.union_all([W, outline.boundary] + [overshoot(l) for l, _ in cl]))
    raw = [f for f in shapely.get_parts(shapely.polygonize(shapely.get_parts(net))) if outline.contains(f.representative_point())]
    wb = W.buffer(0.02)
    B = bands(segs)  # double-line walls: the strip between the lines is wall
    inb = lambda f: not B.is_empty and f.intersection(B).area >= 0.5 * f.area
    bodies = [f for f in raw if (width(f) <= MIN_FACE_W and f.boundary.intersection(wb).length >= 0.5 * f.boundary.length) or inb(f)]
    bset = set(id(f) for f in bodies)
    rest = [f for f in raw if id(f) not in bset]
    if not B.is_empty:  # a face reaching into a band (no line closes the band's end): the band part cut off
        rest = [q for f in rest for q in (parts(f.difference(B)) if f.intersects(B) else [f]) if q.area >= 1e-3]
    faces = merge_small(rest)
    ft = shapely.STRtree(faces) if faces else None
    face_of = {}
    for r in labelled:
        p = lab[r["room_id"]]
        hit = [int(i) for i in ft.query(p, predicate="within")] if ft is not None else []
        if not hit and ft is not None:
            hit = [int(i) for i in ft.query(p, predicate="dwithin", distance=0.6)]
            hit = sorted(hit, key=lambda i: faces[i].distance(p))[:1]
        if hit:
            face_of[r["room_id"]] = hit[0]
    by_face = {}
    for rid, i in face_of.items():
        by_face.setdefault(i, []).append(rid)
    rmap = {r["room_id"]: r for r in rooms}
    ref = lambda rid: max(orig[rid].area, rmap[rid].get("printed") or 0.0, 1.0) * (0.5 if rmap[rid]["category"] in CORES else 1.0)  # cores: open from 1.5 x
    pool_all = shapely.union_all([orig[rid] for rid in pool]) if pool else shapely.Polygon()
    new, how, pieces, kept = {}, {}, [], []

    def open_area(f, ids, why):
        rest = f
        for rid in sorted(ids, key=lambda r: -orig[r].area):
            g = holding(polys(square(orig[rid], segs).intersection(rest)), lab[rid]) or holding(polys(orig[rid].intersection(rest)), lab[rid])
            if g is None or g.area < MIN_FACE_M2:
                kept.append(rid)
                continue
            new[rid], how[rid] = g, ("squared", why)
            rest = rest.difference(g)
        pieces.extend(parts(rest))

    for i, f in enumerate(faces):
        ids = by_face.get(i, [])
        if not ids:
            pieces.append(f)
            continue
        on_circ = f.intersection(pool_all).area if not pool_all.is_empty else 0.0
        if f.area > OPEN_FACTOR * sum(ref(r) for r in ids) or (len(ids) > 1 and on_circ >= OPEN_CIRC * f.area):
            # an open area (much larger than its rooms, or several rooms in a face that is largely model circulation, e.g. an
            # open hall): model polygons squared, clipped to the face; the rest stays circulation
            open_area(f, ids, f"open area {f.area:.0f} m2: model polygon squared to the axes, snapped to walls")
            continue
        if len(ids) == 1:
            new[ids[0]], how[ids[0]] = f, ("face", "wall-bounded face")
            continue
        sp = split(f, [(rid, lab[rid]) for rid in ids])
        if sp is None:  # no valid split (parts < SPLIT_MIN_M2): treated as an open area, model polygons squared in the face
            open_area(f, ids, f"face shared with {', '.join(ids)} (no split >= {SPLIT_MIN_M2:g} m2): model polygon squared")
            continue
        for rid, g in sp.items():
            h = holding(g, lab[rid])
            if h.area > OPEN_FACTOR * ref(rid):  # its part is an open area: the model polygon squared, clipped to the part (a stair /
                base = f if rmap[rid]["category"] in CORES else h  # lift shaft: to the face; it wins over the split parts)
                q = holding(polys(square(orig[rid], segs).intersection(base)), lab[rid]) or holding(polys(orig[rid].intersection(base)), lab[rid])
                if q is not None and q.area >= MIN_FACE_M2:
                    new[rid], how[rid] = q, ("squared", f"open part of a face split between {', '.join(ids)}: model polygon squared")
                    pieces += parts(g.difference(q))
                    if base is f:
                        pieces[:] = [x for p in pieces for x in parts(p.difference(q))]
                    continue
            new[rid], how[rid] = h, ("split", f"face split between {', '.join(ids)}")
            pieces += [p for p in parts(g) if not p.equals(h)]
    kept += [r["room_id"] for r in labelled if r["room_id"] not in face_of]
    taken = shapely.union_all(list(new.values())) if new else shapely.Polygon()
    for rid in kept:
        g = polys(orig[rid].difference(taken))
        h = holding(g, lab[rid]) or (max(parts(g), key=lambda p: p.area) if parts(g) else None)
        if h is not None:
            new[rid] = h
            how[rid] = ("kept", "model polygon kept (no face holds its label alone)" if rid in face_of else "model polygon kept (label in no face)")
    kept_u = shapely.union_all([new[r] for r in kept if r in new]) if kept else shapely.Polygon()
    pieces = [p for q in pieces for p in parts(q.difference(kept_u) if not kept_u.is_empty else q) if p.area >= MIN_FACE_M2]
    # unlabelled faces / leftovers
    pool_u = {rid: orig[rid] for rid in pool}
    pool_all = shapely.union_all(list(pool_u.values())) if pool_u else shapely.Polygon()
    dtree = shapely.STRtree(dn) if dn else None
    circ, extra, cnt = {}, [], {}
    for p in sorted(pieces, key=lambda q: -q.area):
        cov = [(orig[rid].intersection(p).area, rid) for rid in new if rid in orig and how[rid][0] != "kept" and new[rid].distance(p) < 0.05]
        a, rid = max(cov, default=(0.0, None))
        if rid is not None and a >= COVER * p.area:
            new[rid] = polys(shapely.union_all([new[rid], p]).buffer(0))
            how[rid] = (how[rid][0], how[rid][1] + "; + adjacent face it covered")
            continue
        L, w = eq_rect(p)
        nd = len(dtree.query(p, predicate="dwithin", distance=DOOR_AT_M)) if dtree is not None else 0
        on_pool = p.intersection(pool_all).area >= POOL_SHARE * p.area if not pool_all.is_empty else False
        if (w < CORRIDOR_W and L >= CORRIDOR_ELONG * w) or nd >= CORRIDOR_DOORS or on_pool:
            why = "on the model circulation" if on_pool else f"{nd} doors" if nd >= CORRIDOR_DOORS else f"corridor-like ({w:.1f} x {L:.1f} m)"
            circ.setdefault("_", []).append((p, why))
            continue
        nb = [(p.boundary.intersection(new[r].buffer(0.6)).length, r) for r in new if new[r].distance(p) < 0.6]
        ln, r0 = max(nb, default=(0.0, None))
        if r0 is None or ln <= 0.05:
            circ.setdefault("_", []).append((p, "no labelled neighbour"))
            continue
        cnt[r0] = cnt.get(r0, 0) + 1
        extra.append((f"{r0}_({cnt[r0]})", p, f"unlabelled face after {r0} (longest shared edge {ln:.1f} m)"))
    # circulation pieces -> the unnamed space they overlap most (else the nearest); one id per connected part
    cpieces = circ.get("_", [])
    owner = {}
    for p, why in cpieces:
        if pool_u:
            ov = max(pool_u, key=lambda r: (pool_u[r].intersection(p).area, -pool_u[r].distance(p)))
            owner.setdefault(ov, []).append((p, why))
        else:
            owner.setdefault(None, []).append((p, why))
    used = {int(m.group(0)[2:]) for m in (U_ID.search(r["room_id"]) for r in rooms) if m}
    nxt = max(used, default=0)
    # circulation pieces touching across a closure / sill (shared edge >= CIRC_JOIN_M) are one space: a closure never splits one
    # corridor from another (round 2); each connected group goes to the unnamed space it overlaps most, else a new U id
    allp = [(p, w, rid) for rid, ps in owner.items() for p, w in ps]
    grp = list(range(len(allp)))

    def root(i):
        while grp[i] != i:
            grp[i] = grp[grp[i]]
            i = grp[i]
        return i
    if allp:
        ptree = shapely.STRtree([p for p, _, _ in allp])
        for i, (p, _, _) in enumerate(allp):
            for j in ptree.query(p.buffer(0.05), predicate="intersects"):
                j = int(j)
                if j <= i:
                    continue
                sh = p.buffer(0.05).intersection(allp[j][0].boundary)
                if sh.length >= CIRC_JOIN_M and not (dtree is not None and len(dtree.query(sh, predicate="dwithin", distance=DOOR_AT_M))):
                    grp[root(j)] = root(i)  # not across a door / opening: those keep two spaces joined by the door
    groups = {}
    for i in range(len(allp)):
        groups.setdefault(root(i), []).append(allp[i])
    cshape = {}
    for g_ in sorted(groups.values(), key=lambda g_: -sum(p.area for p, _, _ in g_)):
        u = shapely.union_all([p for p, _, _ in g_]).buffer(0)
        for comp in sorted(parts(u), key=lambda q: -q.area):
            why = ", ".join(sorted({w for p, w, _ in g_ if p.intersects(comp)}))[:120]
            cand = [r for r in pool_u if r not in cshape and pool_u[r].intersection(comp).area > 0]
            rid = max(cand, key=lambda r: pool_u[r].intersection(comp).area) if cand else None
            if rid is not None:
                cshape[rid] = (comp, "circulation: " + why)
            else:
                nxt += 1
                cshape[f"{code}{lv}-U{nxt:02d}"] = (comp, "circulation (new unnamed space): " + why)
    after = {}
    for r in rooms:
        rid = r["room_id"]
        if rid in pool:
            if rid in cshape:
                after[rid] = (polys(cshape[rid][0].simplify(CIRC_SIMPLIFY_M)), "circulation", cshape[rid][1], None)
            else:
                after[rid] = (None, "merged", "unnamed space: its area went to other faces", None)
        elif rid in new:
            after[rid] = (new[rid], how[rid][0], how[rid][1], None)
        else:
            after[rid] = (orig[rid], "kept", "no face, nothing left after the faces of other rooms: model polygon", None)
    for rid, (g, d) in cshape.items():
        if rid not in after:
            after[rid] = (polys(g.simplify(CIRC_SIMPLIFY_M)), "circulation", d,
                          {"room_id": rid, "level": lv, "name": "", "category": "circulation", "tier": 1, "inferred": True, "printed": None})
    for rid, g, d in extra:
        after[rid] = (g, "new", d, {"room_id": rid, "level": lv, "name": "", "category": "unassigned", "tier": 2, "inferred": True,
                                     "printed": None})
    # disjoint: each shape minus the shapes of higher priority (faces / splits, squared, kept, circulation, new rooms); a room
    # keeps the part holding its label, circulation all parts >= MIN_FACE_M2
    prio = {"face": 0, "split": 0, "squared": 1, "kept": 2, "circulation": 3, "new": 4}
    done = shapely.Polygon()
    core = lambda k: k in rmap and rmap[k]["category"] in CORES and after[k][1] == "squared"  # a squared shaft first
    for rid in sorted((k for k, v in after.items() if v[0] is not None and not v[0].is_empty), key=lambda k: -1 if core(k) else prio.get(after[k][1], 5)):
        g, act, d, nr = after[rid]
        if not done.is_empty and g.intersection(done).area > 1e-4:
            rest = g.difference(done)
            if rid in lab:
                h = holding(rest, lab[rid]) or (max(parts(rest), key=lambda q: q.area) if parts(rest) else None)
            else:
                ps = sorted((q for q in parts(rest) if q.area >= MIN_FACE_M2), key=lambda q: -q.area)
                h = ps[0] if ps else None
                for q in ps[1:] if act == "circulation" else []:  # a circulation part cut off: its own unnamed space
                    nxt += 1
                    nid = f"{code}{lv}-U{nxt:02d}"
                    after[nid] = (q, "circulation", f"circulation (part of {rid} cut off by a room)",
                                  {"room_id": nid, "level": lv, "name": "", "category": "circulation", "tier": 1, "inferred": True, "printed": None})
                    done = shapely.union_all([done, q])
            if h is not None and not h.is_empty:
                g = h
                after[rid] = (g, act, d, nr)
        done = shapely.union_all([done, g])
    # no lost floor (round 3): floor inside the outline in no room and not wall (wall lines, bands, wall bodies) becomes circulation,
    # joined to the circulation it shares the longest open edge with (not along a wall line), else its own unnamed space
    # a room in several parts keeps the part holding its label (else the largest): apply() publishes one polygon per room, so
    # the other parts would vanish (ER1-10 lost 3.8 m2); they go back to the floor below (round 5)
    for rid, (g, act, d, nr) in list(after.items()):
        ps = parts(g) if g is not None else []
        if len(ps) > 1:
            h = (holding(g, lab[rid]) if rid in lab else None) or max(ps, key=lambda q: q.area)
            after[rid] = (h, act, d, nr)
            done = done.difference(shapely.union_all([q for q in ps if not q.equals(h)]).buffer(0.01))
    wallz = shapely.union_all(bodies + [B, W.buffer(0.02)])
    wline = W.buffer(0.05)
    # size correction (round 7, 2026-12-18): a named room's target area is its printed area, else its pre-v2 area; outside
    # SIZE_LO-SIZE_HI x target, and only when the pre-v2 area was closer to the target, a too big room is carved to an
    # axis-aligned rectangle in its face's wall corner nearest the label (rest: circulation if open to it, else a new _(n) room),
    # a too small room grows into adjacent circulation along its longest shared edge (else takes back its pre-v2 shape where free)
    sizes = []
    for rid in sorted(after):
        r = rmap.get(rid)
        g, act, d, nr = after[rid]
        if r is None or g is None or g.is_empty or rid in pool or not r.get("name") or U_ID.search(rid) or r["category"] in CORES:
            continue
        T = r.get("printed") or r.get("pre_area")
        old_a = r.get("pre_area")
        if not T or not old_a or abs(old_a - T) >= abs(g.area - T):
            continue
        if g.area > SIZE_HI * T:
            q = carve(g, lab.get(rid, g.representative_point()), T, W, dn)
            if q is None:
                sizes.append((rid, "too big: no wall corner fits", g.area, g.area, T))
                continue
            after[rid] = (q, act, d + f"; carved to {q.area:.1f} m2 (target {T:.1f})", nr)
            for p in sorted(parts(g.difference(q)), key=lambda p: -p.area):
                if p.area < MIN_FACE_M2:
                    continue  # a sliver: the lost-floor step below
                circ_ids = [k for k, v in after.items() if v[1] == "circulation" and v[0] is not None and v[0].distance(p) < 0.06]
                sh = {k: p.boundary.intersection(after[k][0].buffer(0.06)).difference(wline).length for k in circ_ids}
                k = max(sh, key=sh.get, default=None)
                if k is not None and sh[k] >= 0.3:
                    cg, ca, cd, cn = after[k]
                    others = shapely.union_all([v[0] for k2, v in after.items() if k2 != k and v[0] is not None])
                    u = polys(shapely.union_all([cg, p.buffer(0.03)]).buffer(-0.03).intersection(outline).difference(others))
                    if len(parts(u)) == 1:
                        after[k] = (u, ca, cd + f"; + rest of {rid} (size correction)", cn)
                        continue
                cnt[rid] = cnt.get(rid, 0) + 1
                after[f"{rid}_({cnt[rid]})"] = (p, "new", f"rest of {rid}'s face after the size correction",
                                                {"room_id": f"{rid}_({cnt[rid]})", "level": lv, "name": "", "category": "unassigned",
                                                 "tier": 2, "inferred": True, "printed": None})
            sizes.append((rid, "carved", g.area, q.area, T))
        elif g.area < SIZE_LO * T:
            others = shapely.union_all([v[0] for k2, v in after.items() if k2 != rid and v[0] is not None])
            res = grow(g, lab.get(rid, g.representative_point()), T, {k: v[0] for k, v in after.items() if v[1] == "circulation"
                                                                       and v[0] is not None and v[0].distance(g) < 0.06}, wline, dn)
            if res is not None:
                q, k, cq = res
                cg, ca, cd, cn = after[k]
                after[k] = (cq, ca, cd + f"; - {rid} grown (size correction)", cn)
                after[rid] = (q, act, d + f"; grown to {q.area:.1f} m2 (target {T:.1f})", nr)
                sizes.append((rid, "grown", g.area, q.area, T))
                continue
            og = rot(r["pre_g7"]) if r.get("pre_g7") is not None else None
            q = holding(polys(shapely.union_all([g, og.difference(others).difference(wallz)]).intersection(outline)), lab.get(rid, g.representative_point())) if og is not None else None
            if q is not None and abs(q.area - T) < abs(g.area - T):
                after[rid] = (q, act, d + f"; pre-v2 shape restored where free: {q.area:.1f} m2 (target {T:.1f})", nr)
                sizes.append((rid, "restored", g.area, q.area, T))
            else:
                sizes.append((rid, "too small: no circulation to grow into, nothing free", g.area, g.area, T))
    if sizes:
        done = shapely.union_all([v[0] for v in after.values() if v[0] is not None])
    lost = outline.difference(done.buffer(0.02)).difference(wallz)
    for q in sorted(parts(lost), key=lambda q: -q.area):
        if q.area < LOST_MIN_M2 or width(q) < 0.1:
            continue
        if q.area < MIN_FACE_M2:  # a sliver: joins the neighbour (any room) with the longest open shared edge
            nb = {k: q.boundary.intersection(v[0].buffer(0.06)).difference(wline).length for k, v in after.items()
                  if v[0] is not None and v[0].distance(q) < 0.06}
            k = max(nb, key=nb.get, default=None)
            if k is not None and nb[k] >= 0.2:
                g, act, d, nr = after[k]
                others = shapely.union_all([v[0] for k2, v in after.items() if k2 != k and v[0] is not None])
                u = polys(shapely.union_all([g, q.buffer(0.03)]).buffer(-0.03).intersection(outline).difference(others))
                if len(parts(u)) == 1:
                    after[k] = (u, act, d, nr)
                    done = shapely.union_all([done, q])
            continue
        circ_ids = [k for k, v in after.items() if v[1] == "circulation" and v[0] is not None and v[0].distance(q) < 0.06]
        sh = {k: q.boundary.intersection(after[k][0].buffer(0.06)).difference(wline).length for k in circ_ids}
        k = max(sh, key=sh.get, default=None)
        if k is not None and sh[k] >= 0.3:
            g, act, d, nr = after[k]
            others = shapely.union_all([v[0] for k2, v in after.items() if k2 != k and v[0] is not None])
            u = polys(shapely.union_all([g, q.buffer(0.03)]).buffer(-0.03).intersection(outline).difference(others))
            if len(parts(u)) == 1:
                after[k] = (u, act, d + "; + floor in no room", nr)
                done = shapely.union_all([done, q])
                continue
        nxt += 1
        nid = f"{code}{lv}-U{nxt:02d}"
        after[nid] = (q, "circulation", "circulation (floor in no room)",
                      {"room_id": nid, "level": lv, "name": "", "category": "circulation", "tier": 1, "inferred": True, "printed": None})
        done = shapely.union_all([done, q])
    # QA
    refl = shapely.union_all([W, outline.boundary] + [l for l, _ in cl])
    zone = refl.buffer(ON_WALL_M)

    def share(gs):
        tot = sum(g.boundary.length for g in gs)
        return round(sum(g.boundary.intersection(zone).length for g in gs) / tot, 3) if tot else 1.0
    fin = {rid: v[0] for rid, v in after.items() if v[0] is not None and not v[0].is_empty}
    a_out = [r["room_id"] for r in labelled if r["room_id"] in fin and fin[r["room_id"]].distance(lab[r["room_id"]]) > 0.05
             and orig[r["room_id"]].distance(lab[r["room_id"]]) <= 0.05]  # labels the model polygon held (some model labels lie outside it)
    gl = list(fin.values())
    tr = shapely.STRtree(gl)
    ov = sum(gl[i].intersection(gl[int(j)]).area for i in range(len(gl)) for j in tr.query(gl[i], predicate="intersects") if int(j) > i)
    # coverage of the outline by rooms; wall bodies (faces <= MIN_FACE_W between wall lines, e.g. cavities a model room overlapped)
    # are wall, not missing floor
    covr = round(100 * shapely.union_all(gl + bodies + [B]).buffer(0.15).intersection(outline).area / outline.area, 1) if outline.area else 100.0
    qa = {"share_before": share(list(orig.values())), "share_after": share(gl), "new": len(extra),
          "kept": sum(v[1] == "kept" for v in after.values()), "split": sum(v[1] == "split" for v in after.values()),
          "squared": sum(v[1] == "squared" for v in after.values()), "faces": sum(v[1] == "face" for v in after.values()),
          "labels_outside": a_out, "overlap_m2": round(ov, 2), "coverage_pct": covr,
          "closures": sum(k in ("join", "snap", "extend") for _, k in cl), "sills": sum(k == "door_sill" for _, k in cl),
          "size": [(rid, k, round(a0, 1), round(a1, 1), round(t, 1)) for rid, k, a0, a1, t in sizes]}
    rlog = [(lv, rid, v[1], v[2], orig[rid].area if rid in orig else 0.0, v[0].area if v[0] is not None else 0.0,
             unrot(v[0] if v[0] is not None else orig[rid])) for rid, v in after.items()]
    llog = [(lv, k, unrot(l)) for l, k in cl]
    out = {rid: (unrot(v[0]) if v[0] is not None else None, v[1], v[2], v[3]) for rid, v in after.items()}
    return out, rlog, llog, qa


def one(g):
    """g made valid, its largest polygon."""
    ps = parts(shapely.make_valid(g)) if not g.is_valid else parts(g)
    return max(ps, key=lambda q: q.area) if ps else g


def apply(code, rooms, wl, nodes, to4326, tol=None, skip=(), write=True):
    """Regularise every level of a building in place: rooms (convert's dicts: room_id, level, category, name, g7, geometry;
    'printed' optional) are reshaped, new rooms appended (circulation pieces, unassigned <id>_(n)), merged unnamed spaces
    removed; wl {level: wall lines}; nodes {level: [(kind, Point, link, room_id)]}; to4326(geom). Returns the summary
    {axis_deg, levels: {level: qa}}."""
    import os
    if os.environ.get("REG_DUMP"):  # development: the inputs as convert passes them (pickle, local only)
        import pickle
        Path(os.environ["REG_DUMP"]).mkdir(parents=True, exist_ok=True)
        with open(Path(os.environ["REG_DUMP"]) / f"{code}.pkl", "wb") as fh:
            pickle.dump({"rooms": [{k: v for k, v in r.items() if k != "geometry"} for r in rooms], "wl": wl, "nodes": nodes,
                         "tol": tol, "skip": set(skip)}, fh)
    allw = shapely.union_all(list(wl.values())) if wl else shapely.GeometryCollection()
    theta = axes(allw)
    origin = allw.centroid if not allw.is_empty else shapely.Point(0, 0)
    rows, lines, summ = [], [], {}
    keep, add = [], []
    for lv in sorted({r["level"] for r in rooms}):
        rs = [r for r in rooms if r["level"] == lv]
        if lv in skip or lv not in wl or not rs:
            summ[lv] = {"skipped": "no walls" if lv not in wl else "skipped"}
            keep += rs
            continue
        res, rl, ll, qa = level(lv, rs, wl[lv], nodes.get(lv, []), theta, origin, code)
        for r in rs:
            g, act, _, _ = res[r["room_id"]]
            if g is None:
                continue  # merged unnamed space
            g = one(g)
            r["g7"], r["geometry"], r["regularised"], r["reg_action"] = g, one(to4326(g)), act != "kept", act
            keep.append(r)
        for rid, (g, act, _, nd) in res.items():
            if nd is not None and g is not None and not g.is_empty:
                g = one(g)
                add.append({**nd, "g7": g, "geometry": one(to4326(g)), "regularised": True, "reg_action": act})
        rows += rl
        lines += ll
        qa["fail"] = (qa["share_after"] < QA_FAIL and qa["share_after"] - qa["share_before"] < QA_GAIN) or qa["share_after"] < qa["share_before"]
        summ[lv] = qa
        print(f"regularise {code} L{lv}: boundary on walls {qa['share_before']:.0%} -> {qa['share_after']:.0%}; faces {qa['faces']}, "
              f"split {qa['split']}, squared {qa['squared']}, kept {qa['kept']}, new {qa['new']}; closures {qa['closures']}, sills "
              f"{qa['sills']}; labels outside {len(qa['labels_outside'])}, overlap {qa['overlap_m2']} m2, coverage {qa['coverage_pct']} %"
              + (" FAIL (< 70 % and < +5 points, or worse): old shapes" if qa["fail"] else ""))
    rooms[:] = keep + add
    if write:
        write_log(code, rows, lines, theta, summ)
    return {"axis_deg": round(theta, 2), "levels": summ}


def write_log(code, rows, lines, theta, summ):
    import geopandas as gpd
    OUT.mkdir(parents=True, exist_ok=True)
    gp = OUT / f"{code}_regularise.gpkg"
    if gp.exists():
        gp.unlink()
    rd = gpd.GeoDataFrame([{"level": lv, "room_id": rid, "action": a, "detail": d, "area_before": round(a0, 2), "area_after": round(a1, 2)}
                           for lv, rid, a, d, a0, a1, _ in rows], geometry=[g for *_, g in rows], crs=7854)
    ld = gpd.GeoDataFrame([{"level": lv, "kind": k, "length_m": round(g.length, 2)} for lv, k, g in lines],
                          geometry=[g for *_, g in lines], crs=7854)
    if len(rd):
        rd.to_file(gp, layer="rooms", driver="GPKG")
    if len(ld):
        ld.to_file(gp, layer="lines", driver="GPKG")
    with open(OUT / f"{code}_regularise.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["kind", "level", "id", "action", "detail", "area_before", "area_after", "length_m", "x", "y"])
        w.writerow(["axis", "", "", f"{theta:.2f} deg", "", "", "", "", "", ""])
        for lv, q in summ.items():
            if "share_after" in q:
                w.writerow(["qa", lv, "", "FAIL" if q["fail"] else "pass",
                            f"boundary on walls {q['share_before']:.1%} -> {q['share_after']:.1%}; new {q['new']}; kept {q['kept']}; "
                            f"split {q['split']}; labels outside {len(q['labels_outside'])}; overlap {q['overlap_m2']}; coverage {q['coverage_pct']}",
                            "", "", "", "", ""])
        for lv, rid, a, d, a0, a1, g in rows:
            p = g.representative_point() if g is not None and not g.is_empty else shapely.Point(0, 0)
            w.writerow(["room", lv, rid, a, d, round(a0, 2), round(a1, 2), "", round(p.x, 2), round(p.y, 2)])
        for lv, k, g in lines:
            p = g.interpolate(0.5, normalized=True)
            w.writerow(["line", lv, "", k, "", "", "", round(g.length, 2), round(p.x, 2), round(p.y, 2)])
