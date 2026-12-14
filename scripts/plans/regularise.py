"""Room regularisation for the web export (import_models.convert), every level of a building, EPSG:7854.

a. dominant axes per building (length-weighted wall segment angles, mod 90)
b. close the wall network: dangling wall ends extended <= EXTEND_M to the next line; collinear gaps <= JOIN_M joined unless a
   door / opening node lies at the gap (then the gap is a door sill: a face boundary only, logged as door_sill, never a wall)
c. polygonise walls + closures + sills + the level outline into faces
d. a labelled room takes the face holding its label, unioned with adjacent faces it covers >= COVER; no usable face: its own
   polygon simplified by SQUARE_M (the jaggedness), every edge run squared to the axes and snapped to a parallel wall line within
   SNAP_M (kept only at IoU >= SQUARE_IOU with the model polygon; else only edges within SQUARE_M are squared)
e. accepted only if: label inside, area 0.67-1.5 x the printed area (else the model area), no overlap (two regularised rooms: the
   smaller is clipped when the overlap is <= TRIM_M2 and <= TRIM_SHARE, else rejected; a kept room overlapped that little is
   trimmed, its jagged edge over the wall), the doors / openings join the same rooms; (c) reachability, entrances and connectors
   unchanged are checked by import_models.convert per level (a level that loses any is reverted)
f. circulation = outline - rooms - walls, shared among the level's circulation spaces
Closure / sill lines and the walls themselves are not changed in the published walls and are not graph obstacles; the graph is
rebuilt from the regularised rooms by convert. Log: gis/plans/fixlist/<code>_regularise.gpkg / .csv.
"""
from __future__ import annotations

import csv
import math
from pathlib import Path

import numpy as np
import shapely
import shapely.ops
from shapely import affinity

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "gis" / "plans" / "fixlist"
EXTEND_M = 4.0
JOIN_M = 1.5
DOOR_AT_M = 0.6  # a door / opening node this close to a gap makes it a door opening
COVER = 0.60
SNAP_M = 0.5
SQUARE_M = 0.3
SQUARE_IOU = 0.80  # a fully squared room must keep this IoU with its model polygon (else only edges within SQUARE_M are squared)
AREA_RANGE = (0.67, 1.5)
AXIS_DEG = 3.0  # segments within this of an axis are axis-parallel
COLLINEAR_M = 0.05
WALL_BODY_W = 0.5  # raw wall faces narrower than this are wall bodies
OVERLAP_M2 = 0.05
TRIM_M2 = 1.0  # a kept room may lose this much (and TRIM_SHARE of its area) where a regularised neighbour overlaps it
TRIM_SHARE = 0.05
CIRC_SIMPLIFY_M = 0.05  # recomputed circulation is simplified by this (file size; the model outlines are staircases)
HOLE_M2 = 20.0  # outline holes smaller than this are gaps between the model rooms (filled); larger ones are courtyards
CIRC = ("circulation",)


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


def width(p):
    return 2 * p.area / p.length if p.length else 0.0


def closures(segs, outline, doors):
    """(lines, log): collinear gap joins / door sills, then dangling-end extensions, in the axis frame."""
    res = []
    dtree = shapely.STRtree(doors) if doors else None

    def at_door(ln):
        return dtree is not None and len(dtree.query(ln, predicate="dwithin", distance=DOOR_AT_M)) > 0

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
                    res.append([shapely.LineString([p, q]), "join"])
            i = j + 1
    wall = shapely.union_all([shapely.LineString(s) for s in segs])
    keep = []
    for ln, kind in res:  # the gap must be free: only its ends touch the walls
        inner = shapely.ops.substring(ln, 0.02, ln.length - 0.02) if ln.length > 0.05 else ln
        if inner.intersects(wall):
            continue
        keep.append((ln, "door_sill" if at_door(ln) else "join"))
    # dangling ends: degree-1 endpoints that touch no other segment
    allx = shapely.union_all([wall, outline.boundary] + [l for l, _ in keep])
    lines = [shapely.LineString(s) for s in segs]
    tree = shapely.STRtree(lines)
    for i, (a, b) in enumerate(segs):
        for e, o in ((b, a), (a, b)):
            pe = shapely.Point(e)
            near = [j for j in tree.query(pe, predicate="dwithin", distance=0.01) if j != i]
            if near:
                continue
            d = np.subtract(e, o)
            d = d / np.hypot(*d)
            ray = shapely.LineString([np.add(e, d * 0.01), np.add(e, d * EXTEND_M)])
            hit = ray.intersection(allx)
            if hit.is_empty:
                continue
            pts = [q for q in shapely.get_parts(shapely.extract_unique_points(hit))]
            q = min(pts, key=lambda q: q.distance(pe))
            ln = shapely.LineString([e, q.coords[0]])
            if ln.length > 0.02:
                keep.append((ln, "door_sill" if at_door(ln) else "extend"))
    return keep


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


def sides(geoms, p, tol, link=None):
    if link:
        hit = [r for r in link if r in geoms]
        if hit:
            return frozenset(hit[:2])
    s = sorted((g.distance(p), rid) for rid, g in geoms.items() if g.distance(p) <= tol)
    return frozenset(rid for _, rid in s[:2])


def level(lv, rooms, wl, nodes, theta, origin, tol):
    """Regularise one level in place (rooms: dicts with g7). Returns (room log rows, line log rows)."""
    rot = lambda g: affinity.rotate(g, -theta, origin=origin)
    unrot = lambda g: affinity.rotate(g, theta, origin=origin)
    W = rot(wl)
    segs = segments(W)
    orig = {r["room_id"]: rot(r["g7"]) for r in rooms}
    outline = polys(shapely.union_all(list(orig.values()) + [W.buffer(0.1)]).buffer(0.3).buffer(-0.3))
    outline = polys(shapely.union_all([shapely.Polygon(p.exterior, [h for h in p.interiors if shapely.Polygon(h).area >= HOLE_M2])
                                       for p in shapely.get_parts(outline)]))  # gaps between the model rooms are inside
    dn = [(k, rot(p), link) for k, p, link, _ in nodes if k in ("door", "opening")]
    lab = {rid: rot(p) for k, p, _, rid in nodes if k == "room" and rid in orig}
    cl = closures(segs, outline, [p for _, p, _ in dn])
    raw = [f for f in shapely.get_parts(shapely.polygonize(shapely.get_parts(shapely.node(W))))]
    bodies = shapely.union_all([f for f in raw if width(f) <= WALL_BODY_W] + [W.buffer(0.05, quad_segs=2)])
    net = shapely.node(shapely.union_all([W, outline.boundary] + [l for l, _ in cl]))
    faces = [f for f in shapely.get_parts(shapely.polygonize(shapely.get_parts(net)))
             if outline.contains(f.representative_point()) and width(f) > WALL_BODY_W]
    ft = shapely.STRtree(faces) if faces else None
    rlog, llog = [], [(lv, k, unrot(l)) for l, k in cl]
    circ = [r for r in rooms if r["category"] in CIRC]
    cand = [r for r in rooms if r["category"] not in CIRC]
    prop, how = {}, {}
    taken = {}
    for r in cand:
        rid, o = r["room_id"], orig[r["room_id"]]
        lp = lab.get(rid) or o.representative_point()
        lab[rid] = lp
        hit = [int(i) for i in ft.query(lp, predicate="within")] if ft is not None else []
        if hit and faces[hit[0]].area < 4 * max(o.area, r.get("printed") or 0, 1.0):
            got = {hit[0]}
            grow = True
            while grow:
                grow = False
                cur = shapely.union_all([faces[i] for i in got])
                for i in ft.query(cur, predicate="intersects"):
                    i = int(i)
                    if i in got or faces[i].intersection(cur).length < 0.05:
                        continue
                    if o.intersection(faces[i]).area >= COVER * faces[i].area:
                        got.add(i)
                        grow = True
            prop[rid] = shapely.union_all([faces[i] for i in got]).buffer(0)
            how[rid] = f"face ({len(got)} face{'s' if len(got) > 1 else ''})"
            for i in got:
                taken.setdefault(i, []).append(rid)
    for i, ids in taken.items():  # one face, two labels: neither takes it
        if len(ids) > 1:
            for rid in ids:
                prop.pop(rid, None)
                how[rid] = f"face shared with {', '.join(x for x in ids if x != rid)}"

    def check(r, g):
        rid = r["room_id"]
        ref = r.get("printed") or orig[rid].area
        why = []
        if not g.contains(lab[rid]):
            why.append("label outside")
        ratio = g.area / ref if ref else 0
        if not AREA_RANGE[0] <= ratio <= AREA_RANGE[1]:
            why.append(f"area {g.area:.1f} m2 = {ratio:.2f} x {'printed' if r.get('printed') else 'model'} {ref:.1f}")
        return why, ratio

    acc, fails = {}, {}
    for r in cand:
        rid = r["room_id"]
        tries = []
        if rid in prop:
            tries.append(("face", prop[rid]))
        tries.append(("squared", square(orig[rid], segs)))
        for kind, g in tries:
            why, _ = check(r, g)
            if not why:
                acc[rid] = (kind if kind == "squared" else how[rid], g)
                break
            fails.setdefault(rid, []).append(f"{kind}: {'; '.join(why)}")
    cids = {c["room_id"] for c in circ}

    def resolve():
        """Reject regularised rooms that overlap another room's final shape; a kept room overlapped a little (its jagged edge
        over the wall: <= TRIM_M2 and <= TRIM_SHARE, label still inside) is trimmed instead. Returns {kept room: (shape, lost)}."""
        for _ in range(10):
            ids_ = sorted(acc, key=lambda k: acc[k][1].area)  # two regularised rooms overlapping: the smaller is clipped a little
            for rid in ids_:                                  # by the larger, else it is rejected
                if rid not in acc:
                    continue
                g = acc[rid][1]
                big = [o for o in acc if o != rid and acc[o][1].area >= g.area and g.intersection(acc[o][1]).area > OVERLAP_M2]
                if not big:
                    continue
                cut = shapely.union_all([acc[o][1] for o in big])
                ov = g.intersection(cut).area
                g2 = polys(g.difference(cut))
                r = next(x for x in cand if x["room_id"] == rid)
                if ov <= min(TRIM_M2, TRIM_SHARE * g.area) and g2.geom_type == "Polygon" and not check(r, g2)[0]:
                    acc[rid] = (f"{acc[rid][0]}, clipped {ov:.2f} m2 by {', '.join(big)}", g2)
                else:
                    acc.pop(rid)
                    fails.setdefault(rid, []).append(f"overlap with {', '.join(big)} {ov:.2f} m2")
            trim = {}
            for rid in (x for x in orig if x not in cids and x not in acc):
                cut = [acc[a][1] for a in acc if acc[a][1].intersects(orig[rid])]
                if cut:
                    k2 = polys(orig[rid].difference(shapely.union_all(cut)))
                    lost = orig[rid].area - k2.area
                    if OVERLAP_M2 < lost <= min(TRIM_M2, TRIM_SHARE * orig[rid].area) and k2.contains(lab[rid]):
                        trim[rid] = (k2, lost)
            cur = {rid: acc[rid][1] if rid in acc else trim[rid][0] if rid in trim else orig[rid] for rid in orig if rid not in cids}
            ids_ = list(cur)
            tr = shapely.STRtree([cur[k] for k in ids_])
            bad = set()
            for rid in list(acc):
                g = acc[rid][1]
                for j in tr.query(g, predicate="intersects"):
                    o = ids_[int(j)]
                    if o != rid and g.intersection(cur[o]).area > OVERLAP_M2:
                        bad.add(rid)
                        fails.setdefault(rid, []).append(f"overlap with {o} {g.intersection(cur[o]).area:.2f} m2")
                        break
            if not bad:
                return trim
            for rid in bad:
                acc.pop(rid)
        return trim

    def shape_of(rid, trim):
        return acc[rid][1] if rid in acc else trim[rid][0] if rid in trim else orig[rid]

    def circulation(trim):
        rm = shapely.union_all([shape_of(rid, trim) for rid in orig if rid not in cids])
        free = polys(outline.difference(rm).difference(bodies).buffer(-0.1).buffer(0.1))
        core = {c["room_id"]: free.intersection(orig[c["room_id"]]) for c in circ}
        rest = free.difference(shapely.union_all(list(core.values()))) if core else shapely.Polygon()
        out = {k: [v] for k, v in core.items()}
        for part in shapely.get_parts(rest):
            if part.area < 0.2 or not core:
                continue
            best = max(core, key=lambda k: (part.buffer(0.05).intersection(core[k]).area, -part.distance(core[k])))
            if part.distance(core[best]) <= 1.0:
                out[best].append(part)
        return {k: polys(shapely.union_all(v)) for k, v in out.items()}

    for _ in range(5):  # doors join the same rooms (sides by position, as convert links them)
        trim = resolve()
        cg = circulation(trim)
        new = {rid: shape_of(rid, trim) for rid in orig if rid not in cids}
        new.update({k: (v if not v.is_empty else orig[k]) for k, v in cg.items()})
        moved = set()
        for k, p, link in dn:
            t = tol[k]
            a, b = sides(orig, p, t, link), sides(new, p, t, link)
            if a != b:
                for rid in (a | b):
                    if rid in acc:
                        moved.add(rid)
                        fails.setdefault(rid, []).append(f"{k} at {p.x - origin.x:.1f},{p.y - origin.y:.1f} joins {sorted(b)} not {sorted(a)}")
        if not moved:
            break
        for rid in moved:
            acc.pop(rid)
    final = {}
    for r in rooms:
        rid = r["room_id"]
        if r["category"] in CIRC:
            g = new.get(rid)
            if g is None or g.is_empty:
                rlog.append((lv, rid, "kept", "circulation: no free space left (original kept)", orig[rid].area, orig[rid].area, unrot(orig[rid])))
                continue
            g = polys(g.simplify(CIRC_SIMPLIFY_M))
            final[rid] = g
            rlog.append((lv, rid, "circulation", "outline - rooms - walls", orig[rid].area, g.area, unrot(g)))
        elif rid in acc:
            final[rid] = acc[rid][1]
            rlog.append((lv, rid, "regularised", acc[rid][0], orig[rid].area, acc[rid][1].area, unrot(acc[rid][1])))
        else:
            why = " | ".join(dict.fromkeys(fails.get(rid, ["no face"])))
            if rid in trim:
                final[rid] = trim[rid][0]
                why = f"trimmed {trim[rid][1]:.2f} m2 under regularised neighbours; {why}"
            rlog.append((lv, rid, "kept", why, orig[rid].area, final.get(rid, orig[rid]).area, unrot(final.get(rid, orig[rid]))))
    for r in rooms:
        if r["room_id"] in final:
            g = unrot(final[r["room_id"]])
            if g.geom_type != "Polygon":
                g = max(shapely.get_parts(g), key=lambda q: q.area)
            r["g7"] = g
            r["regularised"] = True
    return rlog, llog


def apply(code, rooms, wl, nodes, to4326, tol, skip=(), write=True):
    """Regularise every level of a building in place: rooms (convert's dicts: room_id, level, category, g7, geometry; 'printed'
    optional), wl {level: wall lines}, nodes [(kind, Point, link, room_id)] per level as {level: [...]}, to4326(geom).
    skip: levels left as they are. Returns {level: {regularised, kept, circulation, closures, sills}}."""
    allw = shapely.union_all(list(wl.values())) if wl else shapely.GeometryCollection()
    theta = axes(allw)
    origin = allw.centroid if not allw.is_empty else shapely.Point(0, 0)
    rows, lines, summ = [], [], {}
    for lv in sorted({r["level"] for r in rooms}):
        rs = [r for r in rooms if r["level"] == lv]
        if lv in skip or lv not in wl or not rs:
            summ[lv] = {"skipped": "reachability (c) worse" if lv in skip else "no walls"}
            continue
        rl, ll = level(lv, rs, wl[lv], nodes.get(lv, []), theta, origin, tol)
        for r in rs:
            if r.get("regularised"):
                r["geometry"] = to4326(r["g7"])
        rows += rl
        lines += ll
        summ[lv] = {"regularised": sum(x[2] == "regularised" for x in rl), "kept": sum(x[2] == "kept" for x in rl),
                    "circulation": sum(x[2] == "circulation" for x in rl), "closures": sum(x[1] in ("join", "extend") for x in ll),
                    "sills": sum(x[1] == "door_sill" for x in ll)}
    if write:
        write_log(code, rows, lines, theta, skip)
    return {"axis_deg": round(theta, 2), "levels": summ}


def write_log(code, rows, lines, theta, skip):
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
        w.writerow(["axis", "", "", f"{theta:.2f} deg", f"levels reverted for (c): {sorted(skip)}" if skip else "", "", "", "", "", ""])
        for lv, rid, a, d, a0, a1, g in rows:
            p = g.representative_point() if not g.is_empty else shapely.Point(0, 0)
            w.writerow(["room", lv, rid, a, d, round(a0, 2), round(a1, 2), "", round(p.x, 2), round(p.y, 2)])
        for lv, k, g in lines:
            p = g.interpolate(0.5, normalized=True)
            w.writerow(["line", lv, "", k, "", "", "", round(g.length, 2), round(p.x, 2), round(p.y, 2)])
