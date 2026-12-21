"""Phase 3a: automatic room partition, room tiers and door topology for floor plans (no manual boundaries).

Rooms are a simplified, schematic representation: each room sits where its label is, has about its printed
area, and connects correctly (doors, openings, stairs, lifts). Exact room outlines are not a goal.

partition_face(face, seeds): capacity-constrained geodesic growth on a grid. Every labelled room grows from
its label point inside the face (it never crosses the face boundary, i.e. walls), cell by cell in order of
walking distance, until it holds its printed area; the cells nobody claims are the leftover space (corridor,
foyer, open area). Several labels in one open-plan face, and a room whose face also holds the corridor (the
"over" case), are both handled by the same rule. A pixel / road-network variant of capacity-constrained
Voronoi diagrams (Balzer & Heck 2008; Eppstein et al. 2017, "pixelate" with shortest paths); compare the
grid room segmentation methods surveyed by Bormann et al. (ICRA 2016).

room_class(name, room_id): category (the app's CATEGORY_COLOURS keys) and tier: 1 = rooms students use
(teaching, study, labs, meeting, academic offices, toilets, amenities, circulation, stairs, lifts, entries),
2 = staff-only / service rooms (stores, plant, comms, cleaners, risers, workrooms). Tier 2 needs location only.

door_sides(chord, regions): the two regions a door (its closure chord) joins, probed on both sides.

Dependencies: numpy, scipy, shapely 2, rasterio (all in environment.yml). No plan data in this file.
"""
from __future__ import annotations

import heapq
import math
import re

import numpy as np
import shapely
from rasterio.features import shapes
from rasterio.transform import Affine
from scipy import ndimage
from shapely.geometry import LineString, Point, Polygon, shape

SQRT2 = math.sqrt(2.0)
NB = [(-1, 0, 1.0), (1, 0, 1.0), (0, -1, 1.0), (0, 1, 1.0),
      (-1, -1, SQRT2), (-1, 1, SQRT2), (1, -1, SQRT2), (1, 1, SQRT2)]


def _grid(face: Polygon, res: float):
    x0, y0, x1, y1 = face.bounds
    nx, ny = max(1, math.ceil((x1 - x0) / res)), max(1, math.ceil((y1 - y0) / res))
    xs = x0 + (np.arange(nx) + 0.5) * res
    ys = y1 - (np.arange(ny) + 0.5) * res  # row 0 at the top (raster order)
    X, Y = np.meshgrid(xs, ys)
    inside = shapely.contains_xy(face, X, Y)
    return inside, Affine(res, 0, x0, 0, -res, y1), X, Y


def partition_face(face: Polygon, seeds: list[dict], res: float = 0.15, min_leftover_m2: float = 5.0):
    """seeds: [{"x", "y", "target_m2" (None: no limit), ...}]. Returns (rooms, leftover):
    rooms[i] = polygon for seeds[i] (None if it got no cell), leftover = list of polygons (unclaimed space,
    pieces >= min_leftover_m2; smaller pockets are shared out cell by cell to the nearest room).
    If the printed areas add up to more than the face, they are scaled down together (relative sizes kept)."""
    inside, tf, X, Y = _grid(face, res)
    n_cells = int(inside.sum())
    if n_cells == 0 or not seeds:
        return [None] * len(seeds), ([face] if n_cells else [])
    cell = res * res
    caps = np.array([math.inf if s.get("target_m2") in (None, 0) else s["target_m2"] / cell for s in seeds])
    known = np.isfinite(caps)
    if known.any() and caps[known].sum() > n_cells:
        caps[known] *= n_cells / caps[known].sum()
    # seed cell: the inside cell nearest the label point
    iy, ix = np.nonzero(inside)
    owner = np.full(inside.shape, -1, dtype=np.int32)
    count = np.zeros(len(seeds), dtype=np.int64)
    heap = []
    for k, s in enumerate(seeds):
        j = int(np.argmin((X[iy, ix] - s["x"]) ** 2 + (Y[iy, ix] - s["y"]) ** 2))
        heapq.heappush(heap, (0.0, k, int(iy[j]), int(ix[j])))
    ny, nx = inside.shape
    while heap:
        d, k, r, c = heapq.heappop(heap)
        if owner[r, c] != -1 or count[k] >= caps[k]:
            continue
        owner[r, c] = k
        count[k] += 1
        for dr, dc, w in NB:
            rr, cc = r + dr, c + dc
            if 0 <= rr < ny and 0 <= cc < nx and inside[rr, cc] and owner[rr, cc] == -1:
                if dr and dc and not (inside[r + dr, c] and inside[r, c + dc]):
                    continue  # no diagonal squeeze through a wall corner
                heapq.heappush(heap, (d + w, k, rr, cc))
    # leftover: connected unclaimed cells; small pockets are shared out to the nearest room cell by cell
    free = inside & (owner == -1)
    lab, n = ndimage.label(free, structure=np.ones((3, 3)))
    if n and (owner >= 0).any():
        sizes = ndimage.sum(free, lab, index=np.arange(1, n + 1))
        small = np.isin(lab, 1 + np.nonzero(sizes < min_leftover_m2 / cell)[0]) & free
        if small.any():
            _, (nr, nc) = ndimage.distance_transform_edt(owner < 0, return_indices=True)
            owner[small] = owner[nr[small], nc[small]]
            lab[small] = 0
    rooms = [_polygonise(owner == k, tf, face, res, Point(s["x"], s["y"])) for k, s in enumerate(seeds)]
    leftover = []
    for p in np.unique(lab[lab > 0]):
        g = _polygonise(lab == p, tf, face, res)
        if g is not None:
            leftover.append(g)
    return rooms, leftover


def _polygonise(mask, tf, face, res, near: Point | None = None):
    if not mask.any():
        return None
    parts = [shape(g) for g, v in shapes(mask.astype(np.uint8), mask=mask, transform=tf) if v == 1]
    g = shapely.make_valid(shapely.union_all(parts).intersection(face))
    g = g.simplify(res, preserve_topology=True)
    polys = [q for q in shapely.get_parts(shapely.make_valid(g)) if q.geom_type == "Polygon" and q.area > 0]
    if not polys:
        return None
    if near is not None:
        hit = [q for q in polys if q.buffer(res).contains(near)]
        if hit:
            return max(hit, key=lambda q: q.area)
    return max(polys, key=lambda q: q.area)


def snap_neighbours(polys: list, tol: float):
    """Shared edges of grid-traced neighbours: each polygon snapped to the union of the others (gaps and
    slivers below tol closed). Order kept; None stays None."""
    out = list(polys)
    for i, g in enumerate(out):
        if g is None:
            continue
        others = shapely.union_all([q for j, q in enumerate(out) if j != i and q is not None])
        if not others.is_empty:
            out[i] = shapely.make_valid(shapely.snap(g, others, tol).difference(others)) if g.intersects(others) \
                else shapely.snap(g, others, tol)
    return out


# ---------- room classes and tiers ----------
# (pattern on the upper-case room name, category, tier); first match wins. Categories = js/app.js
# CATEGORY_COLOURS keys. Tier 1: students use or are sent there; tier 2: staff-only / service.
ROOM_CLASSES = [
    (r"\bPRAYER\b", "amenity", 1),  # before MALE / FEMALE
    (r"\bCASE STUDY\b", "teaching", 1),  # before STUDY
    (r"\bPOST ?GRADS?\b", "office", 1),
    (r"\bSERVICES? ACCESS\b", "services", 2),  # before the accessible toilet's ACCESS
    (r"\bLIFT\b", "lift", 1), (r"\bSTAIR", "stair", 1),
    (r"\b(WC|TOILET|AMENIT|ACCESSIBLE|ACCESS$|ACC\.?\s*WC|UNISEX|MALE|FEMALE|SHOWER|CHANGE ROOM|PARENT)", "toilet", 1),
    (r"\b(CORRIDOR|FOYER|ENTRY|ENTRANCE|LOBBY|WALKWAY|ATRIUM|CIRC|PASSAGE|AIRLOCK|A/L$|VESTIBULE|RAMP|REFUGE)",
     "circulation", 1),
    (r"\b(LECTURE|THEATRE|TUTORIAL|SEMINAR|CLASSROOM|TEACHING|COLLAB|WORKSHOP ROOM|FLEXIBLE LEARN|LEARNING|"
     r"PROJECT ROOM)", "teaching", 1),
    (r"\b(COMPUTER|PC POOL|IT SUITE|LAB|LABORATORY|STUDIO|MAKERSPACE|GALLERY)", "lab", 1),
    (r"\b(MEETING|CONFERENCE|BOARD|INTERVIEW|CONSULT|HUDDLE|POD)", "meeting", 1),
    (r"\b(STUDY|LIBRARY|LOUNGE|COMMON|BREAKOUT|CAFE|DINING|SERVERY|KITCHENETTE|PRAYER|QUIET|FIRST AID|MUSEUM|GREEN ROOM|"
     r"RECEPTION|ENQUIR|SERVICE DESK|STUDENT|LOCKER|BIKE|WELLBEING|SICK|HUB|TECHNOLOGY|LIBRARY DESK)", "amenity", 1),
    (r"\b(OFFICE|ACADEMIC|LECTURER|PROFESSOR|HDR|POSTGRAD|WORKSTATION|OPEN PLAN)", "office", 1),
    (r"\b(STORE|STORAGE|CUPBOARD|ARCHIVE|FILE|RECORDS|COLD ?ROOM|COOL ?ROOM|COMPACTUS)", "storage", 2),
    (r"\b(COMMS|SWITCH|ELECT|ELEC|RISER|DUCT|PLANT|SERVICES|MECH|HYDRANT|FIP|FHR|BOOSTER|DATA|SERVER|UPS|"
     r"CLEAN|CLNR|JANITOR|BIN|WASTE|GARBAGE|LOADING|DOCK|MAINT|SUB.?STATION|GAS|PUMP|TANK|LIFT MOTOR|VOID|SHAFT|"
     r"UTILITY|SPRINKLER|TRANSFORMER|MOTOR|SERVICE|COMMUNICATION|RACK|A/?V\b|AUDIO VISUAL|DIMMER|BMS|EWIS|MECP|MSB|SVR)",
     "services", 2),
    (r"\b(KITCHEN|STAFF|WORKROOM|WORK ROOM|PRINT|COPY|MAIL|POST ROOM|PANTRY|SECURITY)", "other", 2),
    (r"\b(BALCONY|TERRACE|VERANDAH|DECK|PORCH|COURTYARD|ROOF)", "outdoor", 2),
]
_CLASSES = [(re.compile(p), c, t) for p, c, t in ROOM_CLASSES]


def room_class(name: str | None, room_id: str | None = None):
    """(category, tier) from the room name. Unnamed rooms: ('unnamed', 2); E-prefixed ids are external; a named
    room matching no pattern is ('other', 1): searchable (tier 2 only for the storage / services / staff patterns)."""
    n = (name or "").upper()
    for rx, c, t in _CLASSES:
        if rx.search(n):
            return c, t
    if re.match(r"^[A-Z]+\d-E", room_id or ""):
        return "external", 2
    return ("other", 1) if n else ("unnamed", 2)


# ---------- door topology ----------
def door_sides(chord: LineString, regions: list, probes=(0.25, 0.5, 0.9, 1.4)):
    """Indices of the regions on the two sides of a door chord (first region hit along the normal at the
    chord's midpoint, probing outwards); None for a side that hits nothing (outside the building)."""
    (x0, y0), (x1, y1) = chord.coords[0], chord.coords[-1]
    mx, my = (x0 + x1) / 2, (y0 + y1) / 2
    L = math.hypot(x1 - x0, y1 - y0) or 1.0
    nx_, ny_ = -(y1 - y0) / L, (x1 - x0) / L
    tree = shapely.STRtree([g if g is not None else Polygon() for g in regions])
    sides = []
    for sgn in (1, -1):
        hit = None
        for d in probes:
            p = Point(mx + sgn * d * nx_, my + sgn * d * ny_)
            idx = [int(i) for i in tree.query(p, predicate="within")]
            if idx:
                hit = idx[0]
                break
        sides.append(hit)
    return tuple(sides)


def topology_qa(rooms: list[dict], doors: list[LineString], tier_of=lambda r: r.get("tier", 2), cubicle=lambda r: False,
                closet=lambda ch: False):
    """rooms: [{"room_id", "geometry", "tier", "label_xy"}]; doors: closure chords. Returns a dict with:
    doors_resolved (share joining two different rooms), doors_outside (one side outside), label_inside
    (share of labelled rooms whose polygon holds the label point, tier 1 / all), and the door pairs. cubicle(room):
    a door with both sides in such a room (toilet / shower / change block) is a cubicle door, not counted;
    closet(chord): a same-room door onto a closed space with no room shape (cupboard / riser box), not counted."""
    geoms = [r["geometry"] for r in rooms]
    pairs, same, outside, cub, clo = [], 0, 0, 0, 0
    for ch in doors:
        a, b = door_sides(ch, geoms)
        if a is None or b is None:
            outside += 1
        elif a == b and cubicle(rooms[a]):
            cub += 1
        elif a == b and closet(ch):
            clo += 1
        elif a == b:
            same += 1
        else:
            pairs.append((rooms[a]["room_id"], rooms[b]["room_id"]))
    lab = [r for r in rooms if r.get("label_xy") is not None]
    inside = [r for r in lab if r["geometry"] is not None and r["geometry"].buffer(0.05).contains(Point(*r["label_xy"]))]
    t1 = [r for r in lab if tier_of(r) == 1]
    t1_in = [r for r in inside if tier_of(r) == 1]
    return {"doors": len(doors), "doors_resolved": len(pairs) / max(1, len(doors) - outside - cub - clo), "doors_cubicle": cub, "doors_closet": clo,
            "doors_same_room": same, "doors_outside": outside,
            "label_inside_all": len(inside) / max(1, len(lab)), "label_inside_tier1": len(t1_in) / max(1, len(t1)),
            "pairs": pairs}
