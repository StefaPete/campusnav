"""Phase 3a slice 1: Kaurna (City West, building K) levels 02-04 from the Building Records PDFs.

  python scripts/plans/kaurna_slice1.py [--pdf-dir DIR] [--labels-csv]

Read-only inputs: the three plan sheets (A718PL02/03/04, data/floorplans/CW FLOORPLAN PDFS, gitignored),
the CITY_WEST footprint (OSM way/187023342), the City West outdoor graph and the DEM (dem.vrt).
Outputs (local, gitignored): gis/plans/kaurna/ K_plan.gpkg (rooms, walls, doors, stairs, lifts, EPSG:7854),
K_graph.json (graph.json format, topology_src = plans), K_slice1_report.md; --labels-csv writes
K_L02_labels.csv (one row per L02 room polygon; room_id / name filled in by hand or from a render).

Method
- Scale from the scale bar (1:200 on A3, 14.173 pt/m); no free scale.
- L03 / L04 (AutoCAD export): boundaries = layers BLDG_WALL, BLDG_PARTITION, BLDG_WINDOW, BLDG_COLUMN;
  doors = BLDG_DOOR swings; labels = text (room id K3-.., the name above it, the printed area below it;
  labels with a ROOM_TXT leader move to the leader's far end).
  L02 (Distiller, no layers, text as outlines): boundaries = strokes of 0.54 / 0.72 / 1.02 pt plus the
  0.06 pt line work outside stair / furniture clusters (see L02_FINE); labels from K_L02_labels.csv.
- Doors: quarter-circle swings (circle fit on the arc chain); the opening is closed by the line from the
  hinge to the arc end without a door leaf.
- Rooms: holes of the union of the boundary lines (buffered 2.5 cm) and the door closures; wall cavities
  (mean width < 0.25 m) and faces < 0.8 m2 dropped; nested holes (inside furniture) dropped.
- Fit: rigid (fit_plan.fit) of the L03 outline to the footprint; L02 and L04 registered to L03 (rigid,
  least squares) on the lift and stair cores.
- Heights: L02 floor = median DEM at the external L02 doors; L03 / L04 = L02 + n x storey_height_m.
- Graph: build_data.py's room_graph per room (doors and connector stops as anchors), stairs / lifts as
  connectors between levels; external doors linked to the nearest City West walk edge (flag > 30 m).
"""
import argparse
import csv
import json
import re
import sys
from datetime import date
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
import shapely
from pyproj import Transformer
from shapely.geometry import LineString, Point
from shapely.ops import nearest_points

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from build_data import (LIFT_FLOOR_S, LIFT_S, OPEN_CATEGORIES, STAIR_S, THROUGH_FACTOR, WALK_SPEED,  # noqa: E402
                        SHRINK, Graph, components, room_graph)
from fit_plan import apply_anchor, boundary_points, fit, residuals, transform_xy  # noqa: E402
from plan_pdf import read_page  # noqa: E402

PDF_DIR = ROOT / "data" / "floorplans" / "CW FLOORPLAN PDFS"
SHEETS = {2: "A718PL02.pdf", 3: "A718PL03.pdf", 4: "A718PL04.pdf"}
PT_PER_M = 72 / 25.4 * 1000 / 200  # 1:200 on A3 (scale bar)
FOOTPRINT = ROOT / "gis" / "footprints" / "CITY_WEST_buildings_mga.gpkg"
BLDG_NO, OSM_ID = "K", "way/187023342"
OUTDOOR = ROOT / "data" / "campus" / "CITY_WEST" / "outdoor_graph.json"
DEM = ROOT / "gis" / "footprints" / "_work" / "app" / "dem.vrt"
OUT = ROOT / "gis" / "plans" / "kaurna"
LABELS_CSV = OUT / "K_L02_labels.csv"
STOREY_HEIGHT_M = 3.8  # scripts/app/config.yaml buildings.storey_height_m (no RL / FFL on the sheets)

BOUND_LAYERS = {"BLDG_WALL", "BLDG_PARTITION", "BLDG_WINDOW", "BLDG_COLUMN"}
L02_WALL_WIDTHS = {0.54, 0.72, 1.02}
L02_FINE = 0.06
GAP = 0.04           # m; line buffer: closes drawing gaps up to 8 cm
GRID = 0.001         # m; precision grid for the polygon overlays
OPEN = 0.15          # m; morphological opening of each face: channels < 0.3 m (wall cavities) split rooms
CLOSE_R = 0.5        # m; morphological closing of the wall ink: openings < 1 m without a swing are closed
PORTAL_BUF = 0.5     # m; rooms buffered by this meet in a portal strip
WALL_SOLID_R = 0.25  # m; wall ink closed by this (cavities of double-line walls are wall, not passage)
MIN_PORTAL_W = 0.6   # m; shortest portal
DOOR_PROBE = 2.0     # m; a swing door joins the first room within this on each side
AREA_FLAG_PCT = 5.0
MIN_STEPS = 7         # tread runs (L02): fewer steps are not a stair flight
MIN_ROOM_M2 = 0.8
MIN_MEAN_WIDTH = 0.25  # m; 2 x area / perimeter below this = wall cavity
DOOR_R = (0.45, 1.3)  # m; door leaf radius
ATTACH = 0.35         # m; rooms this close to a door closure are its sides
OUTSIDE_DOOR_M = 1.0  # m; L02 doors this close to the outline are external
LINK_FLAG_M = 30.0
CORE_FLAG_M = 0.5
OPEN_STAIRS = {"stair_50"}  # open foyer stair: its surrounding walls differ by level (reported, not fitted)
CORE_R = 5.0          # m; wall line work this close to a core label is used for the core registration
ID_RE = re.compile(r"^K\d-[0-9A-Z]+$")
AREA_RE = re.compile(r"^\d+(\.\d+)?$")
CATEGORY = [(re.compile(r"CORRIDOR|FOYER|ENTRY|WALKWAY|LOBBY"), "circulation"), (re.compile(r"STAIR"), "stair"),
            (re.compile(r"^LIFT"), "lift"), (re.compile(r"COURTYARD|^RAMP"), "external")]


# ---------- extraction ----------
def chains(arcs):
    """Consecutive Bezier arcs of one path joined into chains of sample points."""
    out, cur = [], []
    for P in arcs:
        if cur and np.linalg.norm(cur[-1][3] - P[0]) > 0.02:
            out.append(cur)
            cur = []
        cur.append(P)
    if cur:
        out.append(cur)
    return out


def circle_fit(pts):
    A = np.c_[2 * pts, np.ones(len(pts))]
    b = (pts ** 2).sum(1)
    cx, cy, c = np.linalg.lstsq(A, b, rcond=None)[0]
    return np.array([cx, cy]), float(np.sqrt(c + cx ** 2 + cy ** 2))


def swings(path):
    """Door swings of one path: (hinge, closure LineString, radius)."""
    from plan_pdf import bezier
    out = []
    for ch in chains(path["arcs"]):
        pts = np.vstack([bezier(*P, 6) for P in ch])
        hinge, r = circle_fit(pts)
        if not (DOOR_R[0] <= r <= DOOR_R[1]):
            continue
        a, b = ch[0][0], ch[-1][3]
        va, vb = a - hinge, b - hinge
        sweep = np.degrees(np.arccos(np.clip(va @ vb / (np.linalg.norm(va) * np.linalg.norm(vb)), -1, 1)))
        if not (60 <= sweep <= 120):
            continue
        leaf = None
        for ln in path["lines"]:
            c = np.asarray(ln.coords)
            if len(c) != 2:
                continue
            for p, q in ((c[0], c[1]), (c[1], c[0])):
                if np.linalg.norm(p - hinge) < 0.1 * r + 0.03:
                    if np.linalg.norm(q - a) < 0.1 * r + 0.03:
                        leaf = "a"
                    elif np.linalg.norm(q - b) < 0.1 * r + 0.03:
                        leaf = "b"
        end = b if leaf == "a" else a if leaf == "b" else None
        out.append({"hinge": hinge, "r": r, "ends": (a, b), "end": end})
    return out


def level_linework(level, paths):
    """(boundary lines, door swings, door line work, stair lines, lift lines, leader lines, wall lines) of one
    sheet; wall lines (structure only: L02 0.54-1.02 pt, L03 / L04 BLDG_WALL + BLDG_COLUMN) register the cores."""
    bounds, doors, door_lines, stairs, lifts, leaders, walls = [], [], [], [], [], [], []
    for p in paths:
        if p["color"] is None:  # fills: poche / text outlines
            continue
        if level == 2:
            if p["width"] in L02_WALL_WIDTHS:
                bounds += p["lines"]
                walls += p["lines"]
            elif p["width"] == L02_FINE:
                sw = swings(p) if p["arcs"] else []
                door_lines += p["straight"]
                if sw:
                    doors += sw
                else:
                    bounds += p["lines"]
            elif p["width"] == 0.36:
                lifts += p["lines"]
        else:
            if p["layer"] in BOUND_LAYERS:
                bounds += p["lines"]
                if p["layer"] in ("BLDG_WALL", "BLDG_COLUMN"):
                    walls += p["lines"]
            elif p["layer"] == "BLDG_DOOR":
                doors += swings(p)
                door_lines += p["straight"]
            elif p["layer"] == "BLDG_STAIR":
                stairs += p["lines"]
            elif p["layer"] == "BLDG_LIFT":
                lifts += p["lines"]
            elif p["layer"] == "ROOM_TXT":
                leaders.append(shapely.union_all(p["lines"]))
    if level == 2:  # stair treads (no layer): out of the room boundaries; stairs = hulls of the tread runs
        runs = tread_lines(bounds)
        hulls = [shapely.convex_hull(shapely.union_all([bounds[i] for i in r])) for r in runs]
        stairs = [shapely.convex_hull(g) for g in shapely.get_parts(
            shapely.union_all([h.buffer(0.75) for h in hulls]).buffer(-0.75))] if hulls else []
        treads = set().union(*runs) if runs else set()
        bounds = [b for i, b in enumerate(bounds) if i not in treads]
    return bounds, doors, door_lines, stairs, lifts, leaders, walls


def tread_lines(lines):
    """Stair tread runs [set of line indices]: parallel straight pieces (>= 0.1 m; treads are cut by
    handrails) whose offsets step regularly by 0.2-0.4 m over overlapping spans, >= MIN_STEPS steps."""
    groups = {}
    for i, ln in enumerate(lines):
        c = np.asarray(ln.coords)
        if len(c) != 2 or ln.length < 0.1:
            continue
        ang = float(np.degrees(np.arctan2(c[1][1] - c[0][1], c[1][0] - c[0][0]))) % 180
        groups.setdefault(round(ang / 2) % 90, []).append((i, c))
    out = []
    for k, g in groups.items():
        t = np.radians(k * 2)
        d, n = np.array([np.cos(t), np.sin(t)]), np.array([-np.sin(t), np.cos(t)])
        items = sorted(((float(c.mean(0) @ n), *sorted(float(q @ d) for q in c), i) for i, c in g))
        runs = []  # [last offset, lo, hi, steps, members]
        for off, a0, a1, i in items:
            for r in runs:
                if a0 < r[2] and a1 > r[1] and (abs(off - r[0]) < 0.02 or 0.2 <= off - r[0] <= 0.4):
                    r[3] += off - r[0] >= 0.2
                    r[0], r[1], r[2] = off, min(r[1], a0), max(r[2], a1)
                    r[4].append(i)
                    break
            else:
                runs.append([off, a0, a1, 1, [i]])
        out += [set(r[4]) for r in runs if r[3] >= MIN_STEPS and r[2] - r[1] <= 4.0]
    return out


def close_doors(doors, door_lines, bounds_ink):
    """Closure line per swing: hinge to the end without a leaf. The leaf end is the one whose hinge-end
    mid point has door line work on it (the leaf); else the leaf found in the swing's own path; else the
    closure goes to the end nearer the boundary ink."""
    out = []
    for d in doors:
        mids = [Point((d["hinge"] + e) / 2) for e in d["ends"]]
        dl = [door_lines.distance(m) for m in mids]
        if min(dl) < 0.08 and max(dl) > 0.15:
            end, how = d["ends"][1] if dl[0] < dl[1] else d["ends"][0], "leaf"
        elif d["end"] is not None:
            end, how = d["end"], "leaf (path)"
        else:
            da, db = (bounds_ink.distance(Point(e)) for e in d["ends"])
            end, how = (d["ends"][0] if da <= db else d["ends"][1]), "nearer wall"
        out.append({**d, "closure": LineString([d["hinge"], end]), "how": how})
    return out


def faces(bounds, closures, fixed=()):
    """Room faces: the building outline minus the wall ink (line work + door closures, buffered GAP,
    closed by CLOSE_R: openings < 2 CLOSE_R without a swing shut, passable in the graph); each face opened
    (OPEN) to cut thin cavity channels and grown back to the lines; non-overlapping; furniture islands stay
    holes. fixed: polygons kept as faces as they are (L02 stairs from their treads).
    Returns (faces, outline, closed ink)."""
    lines = np.asarray(bounds + closures, dtype=object)
    snap = lambda g: shapely.set_precision(g, GRID)
    ink = snap(shapely.union_all(shapely.buffer(lines, GAP, cap_style="flat")))
    closed = snap(ink.buffer(CLOSE_R, join_style="mitre").buffer(-CLOSE_R, join_style="mitre").union(ink))
    outline = shapely.Polygon(max(shapely.get_parts(closed), key=lambda g: g.area).exterior)
    thin = snap(shapely.union_all(shapely.buffer(lines, 0.005, cap_style="flat")))
    fixed = [snap(f.intersection(outline)) for f in fixed]
    out, taken = list(fixed), snap(shapely.union_all(fixed)) if fixed else shapely.Polygon()
    for h in sorted(shapely.get_parts(outline.difference(closed).difference(taken)), key=lambda g: -g.area):
        for part in shapely.get_parts(h.buffer(-OPEN, join_style="mitre").buffer(OPEN, join_style="mitre")):
            if part.area < MIN_ROOM_M2 or 2 * part.area / part.length < MIN_MEAN_WIDTH:
                continue
            g = largest(snap(snap(part.buffer(GAP, join_style="mitre")).intersection(snap(h.buffer(GAP))))
                        .difference(thin).difference(taken))
            if g is not None and g.area >= MIN_ROOM_M2:
                out.append(snap(g))
                taken = snap(taken.union(out[-1]))
    return out, outline, closed


def largest(g, near=None):
    parts = [p for p in shapely.get_parts(shapely.make_valid(g)) if p.geom_type == "Polygon" and p.area > 0]
    if not parts:
        return None
    if near is not None:
        hit = [p for p in parts if p.buffer(0.01).contains(near)]
        if hit:
            return hit[0]
    return max(parts, key=lambda p: p.area)


def rooms_from(faces_, labels, level):
    """One room per label: a face with several labels is split between them (Voronoi of the label points,
    clipped to the face; split = True). Faces without a label stay as unnamed rooms."""
    pts = [Point(lb["x"], lb["y"]) for lb in labels]
    used, rooms, u = set(), [], 0
    for f in faces_:
        inside = [i for i, p in enumerate(pts) if f.contains(p) and i not in used]
        if len(inside) <= 1:
            parts = [(f, inside[0] if inside else None, False)]
        else:
            cells = shapely.get_parts(shapely.voronoi_polygons(shapely.MultiPoint([pts[i] for i in inside]),
                                                               extend_to=f))
            parts = []
            for i in inside:
                cell = next(c for c in cells if c.contains(pts[i]))
                g = largest(cell.intersection(f), pts[i])
                if g is not None:
                    parts.append((g, i, True))
        for g, i, split in parts:
            used.update([] if i is None else [i])
            if i is None:
                u += 1
                lb = {"room_id": f"K{level}-U{u:02d}", "name": "", "printed_area": None, "src": "none"}
            else:
                lb = labels[i]
            rooms.append({"level": level, "room_id": lb["room_id"], "name": lb["name"],
                          "category": category(lb["name"], lb["room_id"]), "area_m2": round(g.area, 1),
                          "printed_area_m2": lb["printed_area"], "label_src": lb.get("src", "text"),
                          "split": split, "geometry": g})
    missing = [labels[i]["room_id"] for i in range(len(labels)) if i not in used]
    return rooms, missing


def text_labels(texts, leaders, level):
    """Room labels from a text layer: {room_id, name, printed_area, x, y, src}. "LIFT n" text without a room
    id below it becomes a lift label K<level>-LIFT<n>."""
    ids = [t for t in texts if ID_RE.match(t["text"])]
    out = []
    for t in texts:
        m = re.match(r"^LIFT\s*(\d)$", t["text"])
        if m and not any(0.05 < t["y"] - s["y"] < 0.8 and abs(s["x"] - t["x"]) < 1.0 for s in ids):
            out.append({"room_id": f"K{level}-LIFT{m.group(1)}", "name": f"LIFT {m.group(1)}", "src": "text",
                        "printed_area": None, "x": t["x"], "y": t["y"]})
    for t in ids:
        above = sorted([s for s in texts if 0.1 < s["y"] - t["y"] < 1.2 and abs(s["x"] - t["x"]) < 2.0
                        and not ID_RE.match(s["text"]) and not AREA_RE.match(s["text"])
                        and re.search(r"[A-Z]{2}", s["text"]) and s["text"] not in ("UP", "DOWN")],
                       key=lambda s: s["y"])
        below = [s for s in texts if 0.05 < t["y"] - s["y"] < 0.8 and abs(s["x"] - t["x"]) < 1.5
                 and AREA_RE.match(s["text"])]
        name = " ".join(s["text"] for s in reversed(above[:2])) if above else ""
        x, y = t["x"], t["y"]
        p = Point(x, y)
        for ld in leaders:
            if ld.distance(p) < 1.5:
                far = max(shapely.get_coordinates(ld), key=lambda c: Point(c).distance(p))
                x, y = float(far[0]), float(far[1])
        out.append({"room_id": t["text"], "name": name, "src": "text",
                    "printed_area": float(below[0]["text"]) if below else None, "x": x, "y": y})
    return out


def glyph_blocks(paths):
    """L02 (text as outlines): label blocks = clusters of small black glyph fills. A block with a leader
    (a 0.06 pt line path starting at the block, >= 2 m long) is placed at the leader's far end."""
    boxes = []
    for p in paths:
        if p["color"] is None and p["fill"] == (0.0, 0.0, 0.0) and p["lines"]:
            g = shapely.union_all(p["lines"]).envelope
            x0, y0, x1, y1 = g.bounds
            if 0.08 <= (y1 - y0) <= 0.33 and 0.02 <= (x1 - x0) <= 0.45:  # letter-sized (no dots / hatch)
                boxes.append(g)
    blocks = shapely.get_parts(shapely.union_all(shapely.buffer(np.asarray(boxes, dtype=object), 0.12)))
    leaders = [shapely.union_all(p["straight"]) for p in paths
               if p["color"] is not None and p["width"] == L02_FINE and not p["arcs"] and p["straight"]]
    out = []
    for b in blocks:
        n = sum(1 for g in boxes if b.contains(g.centroid))
        x0, y0, x1, y1 = b.bounds
        if n >= 3 and x1 - x0 < 6.0 and y1 - y0 < 2.0:  # bigger: not one label (hatch / symbols)
            c, note = b.centroid, ""
            for ld in leaders:
                v = shapely.get_coordinates(ld)
                if b.distance(ld) < 0.25 and ld.length >= 2.0 and b.buffer(0.25).contains(Point(v[0]))                         != b.buffer(0.25).contains(Point(v[-1])):
                    far = max(v, key=lambda q: b.distance(Point(q)))
                    c, note = Point(far), "leader end"
            out.append({"x": round(c.x, 2), "y": round(c.y, 2), "note": note})
    return sorted(out, key=lambda o: (-o["y"], o["x"]))


def category(name, rid):
    for rx, c in CATEGORY:
        if rx.search(name or ""):
            return c
    if re.match(r"^K\d-E", rid or ""):
        return "external"
    return "room" if name else "unnamed"


# ---------- labels CSV (L02) ----------
CSV_FIELDS = ["label_id", "x_m", "y_m", "room_id", "name", "printed_area_m2", "poly_area_m2", "area_diff_pct",
              "flag", "src", "note"]


def write_label_csv(blocks):
    if LABELS_CSV.exists():
        sys.exit(f"{LABELS_CSV} exists; not overwritten (delete it to regenerate)")
    OUT.mkdir(parents=True, exist_ok=True)
    rows = [{"label_id": f"B{i + 1:02d}", "x_m": b["x"], "y_m": b["y"], **{k: "" for k in CSV_FIELDS[3:]},
             "note": b["note"]} for i, b in enumerate(blocks)]
    with open(LABELS_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        w.writerows(rows)
    return rows


def csv_labels():
    rows = list(csv.DictReader(open(LABELS_CSV, encoding="utf-8"))) if LABELS_CSV.exists() else []
    out = []
    for r in rows:
        if r["room_id"].strip():
            pa = r["printed_area_m2"].strip()
            out.append({"room_id": r["room_id"].strip(), "name": r["name"].strip(),
                        "printed_area": float(pa) if pa else None, "x": float(r["x_m"]), "y": float(r["y_m"]),
                        "src": r["src"].strip() or "csv"})
    return out


def update_label_csv(rooms):
    """Write the polygon areas back (poly_area_m2, area_diff_pct, flag > 5 %); other columns untouched."""
    rows = list(csv.DictReader(open(LABELS_CSV, encoding="utf-8")))
    by_id = {r["room_id"]: r for r in rooms}
    for row in rows:
        r = by_id.get(row["room_id"].strip())
        row["poly_area_m2"] = f"{r['area_m2']:.1f}" if r else ""
        pa = row["printed_area_m2"].strip()
        if r and pa:
            diff = 100 * (r["area_m2"] - float(pa)) / float(pa)
            row["area_diff_pct"] = f"{diff:+.1f}"
            row["flag"] = "area > 5 %" if abs(diff) > AREA_FLAG_PCT else ""
        elif row["room_id"].strip():
            row["area_diff_pct"], row["flag"] = "", "no polygon" if not r else ""
    with open(LABELS_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        w.writerows(rows)


# ---------- portals (doors / openings between rooms) ----------
def long_side(g):
    c = np.asarray(g.minimum_rotated_rectangle.exterior.coords)
    return float(np.linalg.norm(np.diff(c[:3], axis=0), axis=1).max()) if len(c) >= 3 else 0.0


def portals(rooms, wall_ink, closures):
    """A portal where two rooms meet without a wall: the passable strip between them (both rooms buffered
    PORTAL_BUF, minus the wall ink) must touch both and be >= MIN_PORTAL_W long. kind door if a swing
    closure is on it, else opening."""
    geoms = [r["geometry"] for r in rooms]
    wall_ink = shapely.set_precision(wall_ink.buffer(WALL_SOLID_R, join_style="mitre")
                                     .buffer(-WALL_SOLID_R, join_style="mitre").union(wall_ink), GRID)
    tree = shapely.STRtree(np.asarray(geoms, dtype=object))
    cl = shapely.union_all(closures) if closures else shapely.GeometryCollection()
    out = []
    for a, b in zip(*tree.query(shapely.buffer(np.asarray(geoms, dtype=object), 2 * PORTAL_BUF),
                                predicate="intersects")):
        if a >= b:
            continue
        A, B = geoms[a], geoms[b]
        shared = A.buffer(PORTAL_BUF).intersection(B.buffer(PORTAL_BUF)).difference(wall_ink)
        parts = [p for p in shapely.get_parts(shared) if p.intersects(A) and p.intersects(B)]
        parts = [p for p in parts if long_side(p) >= MIN_PORTAL_W]
        if not parts:
            continue
        p = max(parts, key=lambda q: q.area)
        pt = p.representative_point()
        out.append({"a": a, "b": b, "geometry": pt, "kind": "door" if cl.distance(pt) < 0.2 else "opening"})
    # swing doors: the first room along the closure normal on each side (<= DOOR_PROBE m), as for P
    pairs = {frozenset((q["a"], q["b"])) for q in out}
    for c in closures:
        xy = np.asarray(c.coords)
        m, v = xy.mean(0), (xy[1] - xy[0]) / max(np.linalg.norm(xy[1] - xy[0]), 1e-9)
        n = np.array([-v[1], v[0]])
        side = []
        for sgn in (1, -1):
            hit = None
            for t in np.arange(0.1, DOOR_PROBE + 0.01, 0.1):
                q = Point(*(m + sgn * t * n))
                k = [i for i in tree.query(q, predicate="intersects")]
                if k:
                    hit = int(k[0])
                    break
            side.append(hit)
        if None not in side and side[0] != side[1] and frozenset(side) not in pairs:
            out.append({"a": min(side), "b": max(side), "geometry": Point(*m), "kind": "door"})
            pairs.add(frozenset(side))
    return out


# ---------- registration ----------
def rigid_lsq(src, dst):
    """Rigid (rotation + translation) least squares src -> dst; an anchor dict about the src mean."""
    ms, md = src.mean(0), dst.mean(0)
    U, _, Vt = np.linalg.svd((src - ms).T @ (dst - md))
    D = np.diag([1, np.sign(np.linalg.det(Vt.T @ U.T))])
    R = Vt.T @ D @ U.T
    return {"rotation_deg": float(np.degrees(np.arctan2(R[1, 0], R[0, 0]))), "origin": ms.tolist(),
            "dx": float(md[0] - ms[0]), "dy": float(md[1] - ms[1])}


def cores(rooms):
    """Lift and stair cores: [(kind, key, point, room index)]; lifts keyed LIFT1 / LIFT2 by name."""
    out = []
    for i, r in enumerate(rooms):
        n = (r["name"] or "").upper()
        m = re.match(r"^LIFT\s*(\d)", n)
        if m:
            out.append(("lift", f"lift_{m.group(1)}", r["geometry"].centroid, i))
        elif "STAIR" in n:
            out.append(("stair", r["room_id"], r["geometry"].centroid, i))
    return out


def core_points(level_data, radius=CORE_R):
    """Wall line work (densified 0.2 m) within `radius` of each core label point: {core key: (n, 2) array}."""
    lines = [w for w in level_data["walls"] if w.length > 0]
    tree = shapely.STRtree(np.asarray(lines, dtype=object))
    out = {}
    for kind, key, pt, i in level_data["cores"]:
        k = "lift" if kind == "lift" else re.sub(r"^K\d-", "stair_", key)
        if k in out:
            continue  # lift_1 / lift_2 share one shaft block
        idx = tree.query(pt.buffer(radius))
        segs = [shapely.segmentize(lines[j], 0.2) for j in idx]
        pts = np.vstack([shapely.get_coordinates(sg) for sg in segs]) if segs else np.empty((0, 2))
        out[k] = pts[np.hypot(*(pts - [pt.x, pt.y]).T) <= radius] if len(pts) else pts
    return out


def register(lv):
    """L02 / L04 -> L03, rigid: trimmed ICP of the wall line work around the lift and stair cores (CORE_R),
    started from the mean lift-car offset. Per core: median nearest-wall distance before (start) / after.
    Returns {level: (anchor, [(core, before m, after m, points)])}."""
    from scipy.spatial import cKDTree
    ref = core_points(lv[3])
    ref_all = np.vstack(list(ref.values()))
    kd = cKDTree(ref_all)
    lift3 = {c[1]: c[2] for c in lv[3]["cores"] if c[0] == "lift"}
    out = {3: ({"rotation_deg": 0.0, "origin": [0.0, 0.0], "dx": 0.0, "dy": 0.0}, [])}
    for level in (2, 4):
        cps = {k: v for k, v in core_points(lv[level]).items() if k in ref and len(v)}
        fit_keys = [k for k in cps if k not in OPEN_STAIRS]
        lifts = [(c[2], lift3[c[1]]) for c in lv[level]["cores"] if c[0] == "lift" and c[1] in lift3]
        off = np.mean([[b.x - a.x, b.y - a.y] for a, b in lifts], axis=0) if lifts else np.zeros(2)
        src = np.vstack([cps[k] for k in fit_keys])
        origin = src.mean(0)
        R, t = np.eye(2), off.copy()
        for _ in range(60):
            cur = (src - origin) @ R.T + origin + t
            d, j = kd.query(cur)
            keep = d <= np.quantile(d, 0.8)
            A, B = cur[keep], ref_all[j[keep]]
            ma, mb = A.mean(0), B.mean(0)
            U, _, Vt = np.linalg.svd((A - ma).T @ (B - mb))
            D = np.diag([1, np.sign(np.linalg.det(Vt.T @ U.T))])
            dR = Vt.T @ D @ U.T
            R, t = dR @ R, dR @ (origin + t - ma) + mb - origin
        a = {"rotation_deg": float(np.degrees(np.arctan2(R[1, 0], R[0, 0]))), "origin": origin.tolist(),
             "dx": float(t[0]), "dy": float(t[1])}
        a0 = {"rotation_deg": 0.0, "origin": origin.tolist(), "dx": float(off[0]), "dy": float(off[1])}
        rows = []
        for k, pts in cps.items():
            if k == "lift":
                continue
            k3 = cKDTree(ref[k])
            rows.append((k + ("" if k in fit_keys else " (not in the fit)"),
                         float(np.median(k3.query(transform_xy(pts, a0))[0])),
                         float(np.median(k3.query(transform_xy(pts, a))[0])), len(pts)))
        cars3, cars = lift_cars(lv[3]), lift_cars(lv[level])
        for k in sorted(set(cars3) & set(cars)):
            c = np.array([[cars[k].x, cars[k].y]])
            rows.append((k + " (car centre)", float(np.hypot(*(transform_xy(c, a0)[0] - [cars3[k].x, cars3[k].y]))),
                         float(np.hypot(*(transform_xy(c, a)[0] - [cars3[k].x, cars3[k].y]))), 1))
        out[level] = (a, rows)
    return out


def car_centres(lifts, pts, max_d=8.0):
    """Lift cars: clusters of lift line work 1.2-4 m on each side (bounding-box centre), matched one to one
    to the label points pts, nearest pair first (labels sit beside the shaft on some sheets).
    Returns {index in pts: car centre}."""
    if not lifts or not pts:
        return {}
    cars = []
    for c in shapely.get_parts(shapely.union_all(shapely.buffer(np.asarray(lifts, dtype=object), 0.3))):
        b = c.bounds
        if 1.2 < b[2] - b[0] - 0.6 < 4 and 1.2 < b[3] - b[1] - 0.6 < 4:
            cars.append(c.envelope.centroid)
    pairs = sorted((p.distance(c), i, j) for i, p in enumerate(pts) for j, c in enumerate(cars) if p.distance(c) <= max_d)
    out, used = {}, set()
    for _, i, j in pairs:
        if i not in out and j not in used:
            out[i] = cars[j]
            used.add(j)
    return out


def lift_cars(level_data):
    """Lift car centre per lift (its room's label point snapped to the car)."""
    lab = [c for c in level_data["cores"] if c[0] == "lift"]
    got = car_centres(level_data["lifts"], [c[2] for c in lab])
    return {lab[i][1]: p for i, p in got.items()}


def room_graph_parts(g, row, anchors, factor):
    """build_data.room_graph, per part when the room's walkable area (shrunk by SHRINK) falls apart at a
    neck < 2 SHRINK: each part gets its own visibility graph (anchors to the nearest part) and the part
    centres join the largest part's centre in a straight line (same room, through the neck)."""
    area = row.geometry.simplify(0.05).buffer(-SHRINK, join_style="mitre")
    if area.geom_type != "MultiPolygon":
        return room_graph(g, row, anchors, factor)
    parts = sorted(area.geoms, key=lambda a: -a.area)
    mine = {i: [] for i in range(len(parts))}
    for n, p in anchors:
        mine[min(mine, key=lambda i: parts[i].distance(p))].append((n, p))
    main = room_graph(g, pd.Series({"level": row["level"], "geometry": parts[0].buffer(SHRINK, join_style="mitre")}),
                      mine[0], factor)
    for i in range(1, len(parts)):
        if not mine[i]:
            continue
        c = room_graph(g, pd.Series({"level": row["level"], "geometry": parts[i].buffer(SHRINK, join_style="mitre")}),
                       mine[i], factor)
        g.edge(c, main, np.hypot(g.nodes[c][0] - g.nodes[main][0], g.nodes[c][1] - g.nodes[main][1]) / WALK_SPEED,
               "walk", factor)
    return main


# ---------- main ----------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf-dir", type=Path, default=PDF_DIR)
    ap.add_argument("--labels-csv", action="store_true", help="write the L02 labels CSV skeleton and stop")
    args = ap.parse_args()
    lv = {}
    for level, f in SHEETS.items():
        paths, texts, _ = read_page(args.pdf_dir / f, PT_PER_M)
        if level == 2 and args.labels_csv:
            rows = write_label_csv(glyph_blocks(paths))
            print(f"wrote {LABELS_CSV} ({len(rows)} label blocks)")
            return
        bounds, doors, door_lines, stairs, lifts, leaders, walls = level_linework(level, paths)
        wall_ink = shapely.union_all(shapely.buffer(np.asarray(bounds, dtype=object), GAP, cap_style="flat"))
        doors = close_doors(doors, shapely.union_all(door_lines), wall_ink)
        fs, outline, ink = faces(bounds, [d["closure"] for d in doors], stairs if level == 2 else ())
        labels = text_labels(texts, leaders, level) if level != 2 else csv_labels()
        if level == 2:  # a STAIR label on the landing: into the nearest stair (tread hull) within 1.5 m
            for lb in labels:
                q = Point(lb["x"], lb["y"])
                near = min(stairs, key=lambda h: h.distance(q), default=None)
                if "STAIR" in lb["name"].upper() and near is not None and 0 < near.distance(q) <= 1.5:
                    r = near.representative_point()
                    lb["x"], lb["y"] = r.x, r.y
        lifts_lb = [lb for lb in labels if re.search(r"LIFT", lb["name"].upper())]
        for k, c in car_centres(lifts, [Point(lb["x"], lb["y"]) for lb in lifts_lb]).items():
            lifts_lb[k]["x"], lifts_lb[k]["y"] = c.x, c.y  # a LIFT label into its car (the shaft face)
        rooms, missing = rooms_from(fs, labels, level)
        lv[level] = dict(bounds=bounds, walls=walls, doors=doors, stairs=stairs, lifts=lifts, rooms=rooms,
                         outline=outline, wall_ink=wall_ink, labels=labels, missing=missing, cores=cores(rooms),
                         portals=portals(rooms, wall_ink, [d["closure"] for d in doors]))
        cars = lift_cars(lv[level])  # lift stops at the car centre (the shaft is not a face of its own)
        lv[level]["cores"] = [(k, key, cars.get(key, pt) if k == "lift" else pt, i) for k, key, pt, i in lv[level]["cores"]]
        print(f"L{level:02d}: {len(bounds)} boundary lines, {len(doors)} door swings, "
              f"{len(fs)} faces -> {len(rooms)} rooms ({sum(r['split'] for r in rooms)} split), "
              f"{len(labels)} labels ({len(missing)} not placed), {len(lv[level]['portals'])} portals, "
              f"cores {[c[1] for c in lv[level]['cores']]}")
    build(lv)


def build(lv):
    OUT.mkdir(parents=True, exist_ok=True)
    fp = gpd.read_file(FOOTPRINT, layer="buildings")
    fp = fp[fp["bldg_no"] == BLDG_NO]
    ref = max(shapely.get_parts(fp.geometry.iloc[0]), key=lambda g: g.area)
    # fit L03 to the footprint (rigid, scale from the bar), register L02 / L04 to L03 on the cores
    a3 = fit(lv[3]["outline"], ref)
    res = residuals(apply_anchor(lv[3]["outline"], a3), ref)
    shift = np.asarray(apply_anchor(lv[3]["outline"], a3).centroid.coords[0])  # MGA position of the L03 centroid
    reg = register(lv)
    to_mga = {L: (lambda g, L=L: apply_anchor(apply_anchor(g, reg[L][0]), a3)) for L in lv if reg[L][0] is not None}
    # rooms, portals, doors in EPSG:7854
    for L, d in lv.items():
        for r in d["rooms"]:
            r["geometry_mga"] = to_mga[L](r["geometry"])
        for q in d["portals"]:
            q["geometry_mga"] = to_mga[L](q["geometry"])
    # external doors on L02 (plan frame, against the plan outline, not the fitted footprint):
    # 1. ENTRY rooms: the facade is drawn with sliding doors (no swing): the middle of the longest stretch
    #    of the room's edge on the outline;
    # 2. swing doors with one side outside the outline and a named room on the other side.
    ext = []
    rooms2, ol = lv[2]["rooms"], lv[2]["outline"]
    for k, r in enumerate(rooms2):
        if r["name"].upper() != "ENTRY":
            continue
        on = r["geometry"].exterior.intersection(ol.exterior.buffer(0.3))
        segs = [s for s in shapely.get_parts(shapely.line_merge(on) if on.geom_type == "MultiLineString" else on)
                if s.length > 0]
        if segs:
            s = max(segs, key=lambda s: s.length)
            ext.append({"geometry": to_mga[2](s.interpolate(0.5, normalized=True)), "kind": "entry",
                        "rooms": [r["room_id"]], "room": k, "facade_m": round(s.length, 1)})
    for dd in lv[2]["doors"]:
        c = np.asarray(dd["closure"].coords)
        m, v = c.mean(0), (c[1] - c[0]) / np.linalg.norm(c[1] - c[0])
        n = np.array([-v[1], v[0]])
        sides = [Point(*(m + s * 0.8 * n)) for s in (1, -1)]
        out_ = [not ol.contains(p) for p in sides]
        if out_[0] == out_[1]:
            continue
        p_in = sides[out_.index(False)]
        k = min(range(len(rooms2)), key=lambda i: rooms2[i]["geometry"].distance(p_in))
        if rooms2[k]["name"] and rooms2[k]["geometry"].distance(p_in) < 0.5:
            ext.append({"geometry": to_mga[2](Point(*m)), "kind": "door", "rooms": [rooms2[k]["room_id"]],
                        "room": k, "facade_m": None})
    dedup = []
    for e in ext:
        if all(e["geometry"].distance(o["geometry"]) > 1.0 for o in dedup):
            dedup.append(e)
    ext = dedup
    # heights: DEM at the external doors; spread along the footprint outline
    dem = rasterio.open(DEM)
    zs = lambda pts: np.array([v[0] if -1000 < v[0] < 5000 else np.nan for v in dem.sample([(p.x, p.y) for p in pts])])
    disk = [(dx, dy) for dx in np.arange(-2, 2.1, 0.5) for dy in np.arange(-2, 2.1, 0.5) if dx * dx + dy * dy <= 4]
    for e, z in zip(ext, zs([e["geometry"] for e in ext])):
        e["z"] = round(float(z), 2)
        zd = zs([Point(e["geometry"].x + dx, e["geometry"].y + dy) for dx, dy in disk])
        e["z_range"] = (round(float(np.nanmin(zd)), 2), round(float(np.nanmax(zd)), 2))
    ring = shapely.segmentize(ref.exterior, 1.0)
    z_ring = zs([Point(c) for c in shapely.get_coordinates(ring)])
    z_ent = np.array([e["z"] for e in ext], dtype=float)
    z02 = round(float(np.nanmedian(z_ent)), 2) if len(z_ent) else round(float(np.nanmedian(z_ring)), 2)
    z_floor = {L: round(z02 + (L - 2) * STOREY_HEIGHT_M, 2) for L in lv}
    # graph (build_data.py room_graph; nodes EPSG:7854 + level)
    g = Graph()
    anchors = {(L, i): [] for L, d in lv.items() for i in range(len(d["rooms"]))}
    door_rows = []
    for L, d in lv.items():
        for q in d["portals"]:
            n = g.node(q["geometry_mga"], L)
            q["node"] = n
            anchors[(L, q["a"])].append((n, q["geometry_mga"]))
            anchors[(L, q["b"])].append((n, q["geometry_mga"]))
            door_rows.append({"level": L, "kind": q["kind"], "room_a": d["rooms"][q["a"]]["room_id"],
                              "room_b": d["rooms"][q["b"]]["room_id"], "geometry": q["geometry_mga"]})
    # external doors: own node, joined to the room on the inside
    entrances, links = [], []
    for e in ext:
        n = g.node(e["geometry"], 2)
        anchors[(2, e["room"])].append((n, e["geometry"]))
        e["node"] = n
        entrances.append(n)
        door_rows.append({"level": 2, "kind": "entrance", "room_a": ",".join(e["rooms"]), "room_b": "",
                          "geometry": e["geometry"]})
    # connectors: lifts by name, stairs matched level to level by position (< 3 m, registered frame)
    stops = {}
    for L in sorted(lv):
        for kind, key, pt, i in lv[L]["cores"]:
            if kind == "lift":
                cid = key
            else:
                cid = None
                pm = to_mga[L](pt)
                for c2, st in stops.items():
                    if c2.startswith("stair") and st[-1][0] == L - 1 and st[-1][2].distance(pm) < 3.0:
                        cid = c2
                cid = cid or f"stair_{key.split('-')[1]}"
            pm = to_mga[L](pt)
            n = g.node(pm, L)
            anchors[(L, i)].append((n, pm))
            stops.setdefault(cid, []).append((L, n, pm, kind))
    conn_kinds = {}
    for cid, st in stops.items():
        st.sort(key=lambda t: t[0])
        conn_kinds[cid] = st[0][3]
        for (l1, a, _, kind), (l2, b, _, _) in zip(st, st[1:]):
            fl = l2 - l1
            g.edge(a, b, STAIR_S * fl if kind == "stair" else LIFT_S + LIFT_FLOOR_S * fl, cid)
    centres = {}
    for L, d in lv.items():
        for i, r in enumerate(d["rooms"]):
            row = pd.Series({"level": L, "geometry": r["geometry_mga"]})
            factor = 1.0 if r["category"] in OPEN_CATEGORIES else THROUGH_FACTOR
            centres[r["room_id"]] = room_graph_parts(g, row, anchors[(L, i)], factor)
    # entrance links: external door -> nearest City West walk edge (flag > LINK_FLAG_M)
    og = json.loads(OUTDOOR.read_text(encoding="utf-8"))
    tr = Transformer.from_crs(4326, 7854, always_xy=True)
    walk = [LineString(np.c_[tr.transform([v[0] for v in gm], [v[1] for v in gm])])
            for gm, ed in zip(og["geom"], og["edges"]) if ed[4] == "walk"]
    wt = shapely.STRtree(np.asarray(walk, dtype=object))
    back = Transformer.from_crs(7854, 4326, always_xy=True)
    for e in ext:
        j = wt.nearest(e["geometry"])
        q = nearest_points(walk[j], e["geometry"])[0]
        dist = q.distance(e["geometry"])
        lon, lat = back.transform(q.x, q.y)
        links.append({"node": e["node"], "kind": e["kind"], "rooms": e["rooms"], "z_dem": e["z"],
                      "walk_lon": round(lon, 7), "walk_lat": round(lat, 7), "length_m": round(dist, 2),
                      "flag": dist > LINK_FLAG_M})
    # QA: reachability from the entrances, overlaps, labels
    comp = components(len(g.nodes), g.edges)
    stair_ids = {c for c, k in conn_kinds.items() if k == "stair"}
    comp_sf = components(len(g.nodes), g.edges, skip=stair_ids)
    ent_c, ent_sf = {comp[n] for n in entrances}, {comp_sf[n] for n in entrances}
    qa_rows = []
    for L, d in lv.items():
        rs = d["rooms"]
        lab = [r for r in rs if r["label_src"] != "none"]
        reach = sum(comp[centres[r["room_id"]]] in ent_c for r in rs)
        reach_sf = sum(comp_sf[centres[r["room_id"]]] in ent_sf for r in rs)
        geoms = [r["geometry_mga"] for r in rs]
        ov = sum(geoms[i].intersection(geoms[j]).area > 0.01 for i in range(len(geoms)) for j in range(i + 1, len(geoms))
                 if geoms[i].intersects(geoms[j]))
        flagged = [r for r in lab if r["printed_area_m2"] and abs(r["area_m2"] - r["printed_area_m2"]) > AREA_FLAG_PCT / 100 * r["printed_area_m2"]]
        qa_rows.append({"level": L, "rooms": len(rs), "labelled": len(lab), "split": sum(r["split"] for r in rs),
                        "labels": len(d["labels"]), "not_placed": d["missing"], "area_flag": len(flagged),
                        "with_printed": sum(1 for r in lab if r["printed_area_m2"]), "overlaps": ov,
                        "doors": sum(q["kind"] == "door" for q in d["portals"]),
                        "openings": sum(q["kind"] == "opening" for q in d["portals"]),
                        "reach": reach, "reach_sf": reach_sf,
                        "unreached": [f"{r['room_id']} {r['name']}" for r in rs
                                      if r["name"] and comp[centres[r["room_id"]]] not in ent_c],
                        "unreached_unnamed": sum(1 for r in rs if not r["name"] and comp[centres[r["room_id"]]] not in ent_c)})
    # outputs
    gpkg = OUT / "K_plan.gpkg"
    if gpkg.exists():
        gpkg.unlink()
    rooms_df = gpd.GeoDataFrame([{**{k: r[k] for k in ("level", "room_id", "name", "category", "area_m2",
                                                         "printed_area_m2", "label_src", "split")},
                                  "area_diff_pct": round(100 * (r["area_m2"] - r["printed_area_m2"]) / r["printed_area_m2"], 1)
                                  if r["printed_area_m2"] else None, "z_floor": z_floor[L],
                                  "topology_src": "plans", "geometry": r["geometry_mga"]}
                                 for L, d in lv.items() for r in d["rooms"]], crs=7854)
    rooms_df.to_file(gpkg, layer="rooms")
    walls = gpd.GeoDataFrame([{"level": L, "geometry": to_mga[L](d["wall_ink"])} for L, d in lv.items()], crs=7854)
    walls.to_file(gpkg, layer="walls", mode="a")
    gpd.GeoDataFrame(door_rows, crs=7854).to_file(gpkg, layer="doors", mode="a")
    st_rows = [{"level": L, "conn_id": cid, "kind": kind, "geometry": lv[L]["rooms"][i]["geometry_mga"]}
               for cid, st in stops.items() for (L, n, pm, kind) in st
               for (k2, key, pt, i) in lv[L]["cores"] if to_mga[L](pt).distance(pm) < 1e-6]
    sdf = gpd.GeoDataFrame(st_rows, crs=7854)
    sdf[sdf["kind"] == "stair"].to_file(gpkg, layer="stairs", mode="a")
    sdf[sdf["kind"] == "lift"].to_file(gpkg, layer="lifts", mode="a")
    gpd.GeoDataFrame([{"level": L, "geometry": to_mga[L](d["outline"])} for L, d in lv.items()]
                     + [{"level": -1, "geometry": ref}], crs=7854).to_file(gpkg, layer="outlines", mode="a")
    xyz = np.array(g.nodes)
    lon, lat = back.transform(xyz[:, 0], xyz[:, 1])
    (OUT / "K_graph.json").write_text(json.dumps({
        "crs": "EPSG:4326", "building": "CITY_WEST_K", "topology_src": "plans", "walk_speed": WALK_SPEED,
        "levels": [{"level": L, "z_floor_m_ahd": z_floor[L], "storey_height_m": STOREY_HEIGHT_M} for L in sorted(lv)],
        "node_fields": ["lon", "lat", "level"],
        "nodes": [[round(float(a), 7), round(float(b), 7), int(c)] for a, b, c in zip(lon, lat, xyz[:, 2])],
        "edge_fields": ["source", "target", "cost", "seconds", "kind"], "edges": g.edges,
        "connectors": conn_kinds, "rooms": centres, "entrances": entrances, "entrance_links": links},
        separators=(",", ":")), encoding="utf-8")
    update_label_csv(lv[2]["rooms"])
    write_report(lv, a3, res, shift, reg, ext, z_ring, z02, z_floor, links, stops, conn_kinds, qa_rows, g)


def write_report(lv, a3, res, shift, reg, ext, z_ring, z02, z_floor, links, stops, conn_kinds, qa_rows, g):
    L = [f"# Kaurna (CITY_WEST K) slice 1 - L02-L04 from the plan PDFs ({date.today()})", "",
         "Local QA report (gis/plans/kaurna/, gitignored). Plan geometry is derived from the Building Records "
         "PDFs: do not publish.", "",
         "## Fit (L03 outline -> OSM way/187023342, rigid, scale 1:200 from the bar)",
         f"- rotation {a3['rotation_deg']:.2f} deg; translation plan frame -> MGA: the L03 outline centroid lands at "
         f"E {shift[0]:.2f} / N {shift[1]:.2f} m (the plan frame has its own origin, so this is a placement, not a "
         f"correction)",
         f"- residuals: median {res['median_m']} m, RMS {res['rms_m']} m, max {res['max_m']} m, Hausdorff "
         f"{res['hausdorff_m']} m, IoU {res['iou']}", "",
         "## Registration of L02 / L04 to L03 (rigid ICP of the walls within 5 m of the lift / stair cores)",
         "Core offset = median distance from the level's core walls to the L03 core walls; before = mean lift-car offset only (translation; "
         "0 for the cars by construction), after = registered.", "",
         "| level | rotation deg | translation m | core | wall points | offset before m | offset after m | flag |",
         "|---|---|---|---|---|---|---|---|"]
    for lvl in (2, 4):
        a, rows = reg[lvl]
        for k, before, after, n in rows:
            L.append(f"| L{lvl:02d} | {a['rotation_deg']:.3f} | {np.hypot(a['dx'], a['dy']):.2f} | {k} | {n} | "
                     f"{before:.2f} | {after:.2f} | {'> 0.5 m' if after > CORE_FLAG_M else ''} |")
    L += ["", "## Heights (DEM, m AHD)",
          f"- footprint outline (1 m steps): min {np.nanmin(z_ring):.2f}, median {np.nanmedian(z_ring):.2f}, "
          f"max {np.nanmax(z_ring):.2f}",
          f"- L02 floor = median DEM at the external doors = {z02} m AHD; L03 {z_floor[3]}, L04 {z_floor[4]} "
          f"(+ n x {STOREY_HEIGHT_M} m storey_height_m)",
          "", "External doors: entry = facade of an ENTRY room (sliding doors, no swing drawn; facade m = its edge on "
          "the outline); door = swing door with one side outside the plan outline and a named room inside. DEM "
          "range = min / max within 2 m.", "",
          "| external door | kind | room | facade m | z DEM | DEM range within 2 m | link to walk edge m | flag |",
          "|---|---|---|---|---|---|---|---|"]
    for i, (e, k) in enumerate(zip(ext, links)):
        L.append(f"| E{i + 1:02d} | {e['kind']} | {' / '.join(e['rooms'])} | {e['facade_m'] or ''} | {e['z']} | "
                 f"{e['z_range'][0]} - {e['z_range'][1]} | {k['length_m']} | {'> 30 m' if k['flag'] else ''} |")
    L += ["", "## Rooms, portals, graph per level",
          "| level | rooms | labelled | split (Voronoi) | labels not placed | printed area > 5 % off | overlaps | "
          "doors | openings | rooms reachable from an entrance (standard / step-free) |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for q in qa_rows:
        L.append(f"| L{q['level']:02d} | {q['rooms']} | {q['labelled']} | {q['split']} | {len(q['not_placed'])} "
                 f"({', '.join(q['not_placed'])}) | {q['area_flag']} of {q['with_printed']} | {q['overlaps']} | "
                 f"{q['doors']} | {q['openings']} | {q['reach']} / {q['reach_sf']} of {q['rooms']} |")
    L += ["", "Named rooms not reachable from an entrance (unnamed faces: count only):"]
    for q in qa_rows:
        L.append(f"- L{q['level']:02d}: {', '.join(q['unreached']) or 'none'}; unnamed {q['unreached_unnamed']}")
    L += ["", "## Connectors", "| conn_id | kind | levels |", "|---|---|---|"]
    for cid, st in stops.items():
        L.append(f"| {cid} | {conn_kinds[cid]} | {', '.join(f'L{t[0]:02d}' for t in st)} |")
    kinds = {}
    for e in g.edges:
        kinds[e[4]] = kinds.get(e[4], 0) + 1
    L += ["", f"Graph: {len(g.nodes)} nodes, {len(g.edges)} edges ({', '.join(f'{k} {v}' for k, v in sorted(kinds.items()))}).",
          "", "## Room areas vs printed (all labelled rooms with a printed area)",
          "| level | room | name | polygon m2 | printed m2 | diff % | split | flag |", "|---|---|---|---|---|---|---|---|"]
    for lvl, d in lv.items():
        for r in sorted(d["rooms"], key=lambda r: r["room_id"]):
            if r["printed_area_m2"]:
                diff = 100 * (r["area_m2"] - r["printed_area_m2"]) / r["printed_area_m2"]
                L.append(f"| L{lvl:02d} | {r['room_id']} | {r['name']} | {r['area_m2']} | {r['printed_area_m2']} | "
                         f"{diff:+.1f} | {'yes' if r['split'] else ''} | {'> 5 %' if abs(diff) > AREA_FLAG_PCT else ''} |")
    (OUT / "K_slice1_report.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L[:40]))


if __name__ == "__main__":
    main()
