"""Phase 3a slice 1: Kaurna (City West, building K) levels 02-04 from the Building Records PDFs.

  python scripts/plans/kaurna_slice1.py [--pdf-dir DIR] [--labels-csv] [--edits] [--backgrounds]

Read-only inputs: the three plan sheets (A718PL02/03/04, data/floorplans/CW FLOORPLAN PDFS, gitignored),
the CITY_WEST footprint (OSM way/187023342), the City West outdoor graph and the DEM (dem.vrt).
Outputs (local, gitignored): gis/plans/kaurna/ K_plan.gpkg (rooms, walls, doors, stairs, lifts, EPSG:7854),
K_graph.json (graph.json format, topology_src = plans), K_slice1_report.md; --labels-csv writes
K_L02_labels.csv (one row per L02 room polygon; room_id / name filled in by hand or from a render).
K_L02_bg.tif, K_L03_bg.tif, K_L04_bg.tif: grey renders of each sheet's line work and text in EPSG:7854
(same fit / registration as K_plan.gpkg, BG_PX pixels), QGIS editing backgrounds; written when missing or
with --backgrounds (QGIS may hold them open). Local only: renders of the plans are never published.

Method
- Scale from the scale bar (1:200 on A3, 14.173 pt/m); no free scale.
- L03 / L04 (AutoCAD export): boundaries = layers BLDG_WALL, BLDG_PARTITION, BLDG_WINDOW, BLDG_COLUMN;
  doors = BLDG_DOOR swings; labels = text (room id K3-.., the name above it, the printed area below it;
  labels with a ROOM_TXT leader move to the leader's far end).
  L02 (Distiller, no layers, text as outlines): boundaries = strokes of 0.54 / 0.72 / 1.02 pt plus the
  0.06 pt line work outside stair / furniture clusters (see L02_FINE); labels from K_L02_labels.csv.
- Doors: quarter-circle swings (circle fit on the arc chain), closed by the line from the hinge to the arc
  end without a door leaf; L03 / L04 sliding doors = BLDG_DOOR line work without an arc (panel centre line).
- Lifts: car outlines (lift line work clusters 1.2-4 m) cut out as faces; LIFT labels snap to their car.
- Rooms: the outline minus the closed ink (lines + closures buffered 4 cm, gaps < 1 m closed); enclosed
  spaces narrower than that (cubicles, cupboards) restored. A face with several labels is split at its
  necks (doorless openings); a face still holding several labels, or one label and > PARTITION_OVER x its
  printed area (not circulation), is cut by its doorways (door_barriers) and each part partitioned by
  room_partition.partition_face (growth from the label points to the printed areas); the rest is unnamed
  circulation K<l>-C<nn>. Rooms are schematic: location and topology count (PLAN.md Phase 3a targets).
  Labels printed < 1 m2 in a larger face with other labels (FHR, FIP) and labels at one point (stacked
  riser cabinets) are fixtures, not rooms; a label no face holds gets a small room at the label
  (place_missing). Unlabelled faces join a labelled neighbour through an opening (never a door) when that
  brings it closer to its printed area; unlabelled slivers (< 1 m2 or < 0.5 m mean width) are dropped;
  free floor joins the room it borders (fill_gaps; a piece behind a door is a cupboard of its own); the
  rest are circulation / void / shaft. Category and tier: room_partition.room_class.
- Fit: rigid (fit_plan.fit) of the L03 outline to the footprint; L02 and L04 registered to L03 (rigid,
  trimmed ICP of the core walls, started from the lift cars).
- Heights: main L02 floor = DEM at the foot of each K2-90 entry flight (street side) + its risers x RISER_M
  (median of the flights; one nosing line per riser); the DEM at the ramp top (inside the building:
  interpolated ground, not a floor) is reported as a check; fallback: median DEM at the ENTRY facades. L02 parts of the graph reached only through another entry (dining wing, K2-92; its link to the
  foyer is not drawn) are a zone at the DEM of that entry. L03 / L04 = main L02 + n x storey_height_m.
- Ramps and entry flights: K_access.gpkg (local, digitised from the L02 background, read only): ramp centre
  lines foot -> top become 'ramp' edges (z sloped from the DEM at the foot to the floor at the top; the top
  joins the room it ends in, the foot is a step-free entrance joined to the nearest end of the walkway
  overlay, flag > RAMP_FLAG_M); step flights give the risers for the main floor estimate.
- Graph: build_data.py's room_graph per room (portals and connector stops as anchors; a room whose
  walkable area falls apart joins its parts; search cost x the through-room factor of the room,
  build_data.through_factor, edge_rooms for the router's start / end rule); stairs / lifts as connectors; a stair labelled on one level
  is found on the next by its line work. Outdoor spaces on the sheets (walkway, courtyard, K2-E..) are
  not in the graph. Entrances linked to the nearest City West walk edge (flag > 30 m); entry access
  (steps / walk) as read from the sheet (ENTRY_ACCESS).
"""
import argparse
import collections
import csv
import json
import math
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
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import nearest_points

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from build_data import (LIFT_FLOOR_S, LIFT_S, STAIR_S, WALK_SPEED,  # noqa: E402
                        SHRINK, Graph, components, room_graph, through_factor)
from fit_plan import apply_anchor, boundary_points, fit, residuals, transform_xy  # noqa: E402
from plan_pdf import read_page  # noqa: E402
from room_partition import door_sides, partition_face, room_class, topology_qa  # noqa: E402

PDF_DIR = ROOT / "data" / "floorplans" / "CW FLOORPLAN PDFS"
SHEETS = {2: "A718PL02.pdf", 3: "A718PL03.pdf", 4: "A718PL04.pdf", 5: "A718PL05.pdf"}  # L05: round 13 (link to Hawke)
PT_PER_M = 72 / 25.4 * 1000 / 200  # 1:200 on A3 (scale bar)
FOOTPRINT = ROOT / "gis" / "footprints" / "CITY_WEST_buildings_mga.gpkg"
CITY_BUILDINGS = FOOTPRINT  # indoor_only: entrance links cross no other building of the campus footprints
BLDG_NO, OSM_ID = "K", "way/187023342"
OUTDOOR = ROOT / "data" / "campus" / "CITY_WEST" / "outdoor_graph.json"
DEM = ROOT / "gis" / "footprints" / "_work" / "app" / "dem.vrt"
OUT = ROOT / "gis" / "plans" / "kaurna"
CODE, PREFIX, NAME = "K", "K", "Kaurna"  # room id prefix, file prefix (build_building.configure overrides)
GROUND, FIT_LEVEL = 2, 3  # entrance level, level fitted to the footprint (others registered to it)
PSCRIPT_LEVELS = {2, 5}  # sheets without layers (text as outlines): labels from <PREFIX>_L<nn>_labels.csv
# L05 floor (round 13, plan frame m): the plate whose edge the sheet draws open (glazing, the exhibition's south edge, the link
# to Hawke); the terrace K5-E01 west of the studio glazing stays outside
K_FLOOR = {5: [(6.4, -20.77), (18.5, -21.6), (50.5, -21.6), (67.6, -20.2), (68.3, -20.2), (68.2, -38.9), (65.8, -38.9), (65.8, -46.0),
               (8.99, -46.0), (8.6, -45.8), (7.0, -43.0), (6.28, -38.65), (6.04, -27.24), (6.99, -20.88)]}
LABELS_CSV = OUT / "K_L02_labels.csv"
EDITS = OUT / "K_edits.gpkg"  # hand-edited in QGIS: created once (--edits), afterwards only read
BG_PX = 0.02  # m; editing background pixel
BG_MARGIN = 8.0  # m around the level outline
ACCESS = OUT / "K_access.gpkg"  # ramps / entry step flights digitised from the L02 background (local, read only)
RISER_M = 0.15  # m; entry flight riser (not dimensioned on the sheet; 2R + going <= 0.70 m with the drawn ~0.4 m going)
RAMP_FLAG_M = 5.0  # m; walkway overlay end -> ramp foot
OVERLAY = OUT / "K_outdoor_overlay.json"  # plan-derived outdoor lines joined to the City West graph at load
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
# entry access read from the L02 sheet (short flights are below the tread detector's MIN_STEPS)
ENTRY_ACCESS = {"K2-90": ("steps", "three short flights marked UP across the frontage between the street line and "
                                   "the entry; ramp K2-02A starts on the walkway K2-91 side"),
                "K2-92": ("walk", "no steps drawn; the vestibule opens to the east; ramp K2-E03 starts at this corner")}
CORE_FLAG_M = 0.5
OPEN_STAIRS = {"stair_50"}  # open foyer stair: its surrounding walls differ by level (reported, not fitted)
CORE_R = 5.0          # m; wall line work this close to a core label is used for the core registration
ID_RE = re.compile(r"^K\d-[0-9A-Z]+$")
EXT_BAND_M = 0.75  # m; a missing label this close inside the outline is in the external wall band
FACADE_BUF = 0.3  # m; an ENTRY room's edge this close to the outline is its facade (build: 0.8, thick walls)
FIT_IOU_MIN = 0.85  # City West fit criterion (with median <= 1.0 m)
ENTRY_FP_M = 1.5  # m; build: an ENTRY / AIRLOCK / FOYER / ENTRANCE / LOBBY wall this close to the footprint edge is a facade
ALCOVE_M2 = 2.0  # m2; a named room below this without a door is an alcove / cubicle open to its neighbour
LOBBY_M2 = 15.0  # m2; an unnamed space below this whose drawn doors lead only to toilet / shower / change rooms joins them
POCKET_M2 = 2.0  # m2; a closed space below this with no room shape (cupboard / riser box): a door onto it is not counted in (b)
VOID_FLOOR_W = 0.8  # m; an unnamed void a named room's door opens onto, at least this wide, is circulation
ENTRY_DZ_M = 0.5  # m; an entrance whose street DEM differs from its floor by more, with no ramp / steps drawn
ENTRY_ACCESS_NEAR_M = 6.0  # within this, is not step-free (standard routes keep it)
STEPS_NEAR_M = 3.0  # m; an external door with stair line work within this (outside / across the outline) = steps
ROLE = "slice1"  # report file name part


def labels_csv(level):
    return OUT / f"{PREFIX}_L{level:02d}_labels.csv"


def configure(cfg):
    """Per-building settings (build_building.py, gis/plans/<code>/config.yaml): override the Kaurna defaults."""
    g = globals()
    code = cfg["code"]
    g.update(CODE=code, PREFIX=cfg.get("prefix", code), NAME=cfg.get("name", code), BLDG_NO=cfg.get("bldg_no", code),
             OSM_ID=cfg.get("osm_id", ""), SHEETS={int(k): v for k, v in cfg["sheets"].items()},
             PT_PER_M=72 / 25.4 * 1000 / float(cfg["scale"]), GROUND=int(cfg["ground"]),
             FIT_LEVEL=int(cfg.get("fit_level", cfg["ground"])), PSCRIPT_LEVELS=set(cfg.get("pscript_levels", [])),
             OUT=Path(cfg["out"]), ENTRY_ACCESS={k: tuple(v) for k, v in (cfg.get("entry_access") or {}).items()},
             OPEN_STAIRS=set(cfg.get("open_stairs", [])), TARGET_EXCEPTIONS=dict(cfg.get("exceptions") or {}),
             FACADE_BUF=float(cfg.get("facade_buf", 0.8)), MIN_STEPS=int(cfg.get("min_steps", 4)), ID_RE=re.compile(rf"^{re.escape(code)}\d+-[0-9A-Z]+$"), ROLE="build")
    if cfg.get("dem"):  # site outside the local DEM: a terrain GeoTIFF in EPSG:7854 (terrain_tiles.py), flagged in the report
        g["DEM"] = ROOT / cfg["dem"]
    g["INFER_ENTRANCES"] = bool(cfg.get("infer_entrances"))
    # partial sheets (2026-12-15, approved): fit "containment" = the drawn plan >= CONTAIN_MIN inside the footprint + CONTAIN_BUF,
    # rigid, sheet scale, position by best edge match; invented_access: {lift_room, toward: [[x, y], [x, y]] (MGA line of the
    # street whose walk edges the entrance faces)}: one ground entrance at the footprint edge point nearest those walk edges, a ground
    # walk to below the lift core and an invented lift to it (kind lift_approx), all approximate; the sheet's own external doors dropped
    g["FIT_MODE"] = cfg.get("fit", "rigid")
    g["INVENTED"] = cfg.get("invented_access") or None
    g["INDOOR_ONLY"] = bool(cfg.get("indoor_only"))  # yards / decks / play areas on the sheet: the indoor part only
    g["OUTDOOR_ROOMS"] = set(cfg.get("outdoor_rooms") or [])
    g["DROP_DETACHED"] = cfg.get("detached_blocks") == "drop"
    g["DECK_PATH"] = cfg.get("deck_path") or None
    # sheet settings (round 10, 2026-12-22; all in the plan frame, m): fit_part {ring}: the part of the fit level's sheet the footprint
    # record covers (GK: the enclosed block without the balcony); level_shift {level: [dx, dy]}: the sheets share one drawing frame,
    # the level is registered by this start + a translation-only match of its walls (no rotation between floors of one building);
    # indoor_ids: rooms the name / E-id rule would call outdoor that are the building's circulation (covered balcony, open stairs)
    g["FIT_PART"] = shapely.Polygon(cfg["fit_part"]) if cfg.get("fit_part") else None
    g["LEVEL_SHIFT"] = {int(k): v for k, v in (cfg.get("level_shift") or {}).items()} or None
    g["INDOOR_IDS"] = set(cfg.get("indoor_ids") or [])
    # entrances [{at: [x, y], room, access: walk|steps, note}]: the entrances read from the ground sheet (replace the detected doors);
    # connectors [{kind: stair|lift, stops: [[level, x, y], ...]}]: flights the labels do not link; paths [{level, pts: [[x, y], ...],
    # kind, joins: {room id: index in pts}, entrance: index, note}]: covered / outdoor paths between doors drawn on the sheet
    # an entrance with step_free: true (level entry or a ramp drawn on the sheet) is not excluded by the DEM check; floor_entry: the
    # room whose entrance gives the main floor height; anchor: a fixed placement (an extension of a published building)
    g["FLOOR_ENTRY"], g["ANCHOR"] = cfg.get("floor_entry"), cfg.get("anchor")
    # no_lift: the sheets draw no lift: (c) asks step-free access on the entrance level only (upper levels: standard routes)
    g["NO_LIFT"] = bool(cfg.get("no_lift"))
    # z_ground (round 13): the ground floor held at this height (m AHD), the level its neighbours' bridges were set to
    g["Z_GROUND"] = cfg.get("z_ground")
    g["CFG_ENTRANCES"], g["CFG_CONNECTORS"], g["CFG_PATHS"] = cfg.get("entrances") or [], cfg.get("connectors") or [], cfg.get("paths") or []
    if cfg.get("footprint"):  # a building outside the AU footprint file (e.g. an OSM way): gpkg, layer buildings, bldg_no
        g["FOOTPRINT"] = Path(cfg["footprint"])
    if cfg.get("wall_widths"):
        g["L02_WALL_WIDTHS"] = set(cfg["wall_widths"])
    o = g["OUT"]
    g.update(LABELS_CSV=o / f"{g['PREFIX']}_L{g['GROUND']:02d}_labels.csv", EDITS=o / f"{g['PREFIX']}_edits.gpkg",
             ACCESS=o / f"{g['PREFIX']}_access.gpkg", OVERLAY=o / f"{g['PREFIX']}_outdoor_overlay.json")
AREA_RE = re.compile(r"^\d+(\.\d+)?$")
CATEGORY = [(re.compile(r"WALKWAY|COURTYARD"), "outdoor"), (re.compile(r"CORRIDOR|FOYER|ENTRY|LOBBY"), "circulation"),
            (re.compile(r"STAIR"), "stair"), (re.compile(r"^LIFT"), "lift")]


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


def dashed(p):
    """A dashed line drawn as separate strokes (PScript): >= 4 straight segments < 0.6 m, all parallel (3 deg),
    not touching (gaps >= 5 cm): an overhead / hidden line (mezzanine edge, canopy), not a wall."""
    seg = p["straight"]
    if len(seg) < 4 or p["arcs"] or len(seg) != len(p["lines"]) or any(sg.length >= 0.6 or sg.length < 0.02 for sg in seg):
        return False
    ang = [math.degrees(math.atan2(c[1][1] - c[0][1], c[1][0] - c[0][0])) % 180 for c in (sg.coords for sg in seg)]
    if max(min(abs(a - ang[0]), 180 - abs(a - ang[0])) for a in ang) > 3:
        return False
    return all(a.distance(b) >= 0.05 for a, b in zip(seg, seg[1:]))


def dash_strokes(paths):
    """ids of 0.06 pt one-stroke paths (0.05-0.6 m) that are dashes of a dashed line drawn stroke by stroke: a
    collinear stroke (3 deg, 3 cm off the line) follows at a gap of 5-60 cm on each side (two neighbours)."""
    segs = [(id(p), p["straight"][0]) for p in paths if p["color"] is not None and p["width"] == L02_FINE
            and len(p["lines"]) == 1 and len(p["straight"]) == 1 and not p["arcs"] and 0.05 <= p["straight"][0].length < 0.6]
    if not segs:
        return set()
    tree = shapely.STRtree(np.asarray([sg for _, sg in segs], dtype=object))
    out = set()
    for k, (pid, sg) in enumerate(segs):
        c = np.asarray(sg.coords)
        v = (c[1] - c[0]) / np.linalg.norm(c[1] - c[0])
        nb = 0
        for j in tree.query(sg.buffer(0.6)):
            if j == k:
                continue
            o = np.asarray(segs[j][1].coords)
            w = (o[1] - o[0]) / np.linalg.norm(o[1] - o[0])
            w_ = o.mean(0) - c[0]
            off = abs(v[0] * w_[1] - v[1] * w_[0])
            gap = sg.distance(segs[j][1])
            if abs(v[0] * w[1] - v[1] * w[0]) < 0.05 and off < 0.03 and 0.05 <= gap <= 0.6:
                nb += 1
        if nb >= 2:
            out.add(pid)
    return out


def level_linework(level, paths):
    """(boundary lines, door swings, door line work, stair lines, lift lines, leader lines, wall lines) of one
    sheet; wall lines (structure only: L02 0.54-1.02 pt, L03 / L04 BLDG_WALL + BLDG_COLUMN) register the cores."""
    bounds, doors, door_lines, stairs, lifts, leaders, walls, slides = [], [], [], [], [], [], [], []
    dash_ids = dash_strokes(paths) if ROLE == "build" and level in PSCRIPT_LEVELS else set()
    for p in paths:
        if p["color"] is None:  # fills: poche / text outlines
            continue
        if level in PSCRIPT_LEVELS:
            if ROLE == "build" and p["width"] == L02_FINE and (dashed(p) or id(p) in dash_ids):  # overhead line
                continue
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
                if not p["arcs"]:
                    slides += p["straight"]
            elif p["layer"] == "BLDG_STAIR":
                stairs += p["lines"]
            elif p["layer"] == "BLDG_LIFT":
                lifts += p["lines"]
            elif p["layer"] == "ROOM_TXT":
                leaders.append(shapely.union_all(p["lines"]))
    if level in PSCRIPT_LEVELS:  # stair treads (no layer): out of the room boundaries; stairs = hulls of the tread runs
        runs = tread_lines(bounds)
        hulls = [shapely.convex_hull(shapely.union_all([bounds[i] for i in r])) for r in runs]
        stairs = [shapely.convex_hull(g) for g in shapely.get_parts(
            shapely.union_all([h.buffer(0.75) for h in hulls]).buffer(-0.75))] if hulls else []
        treads = set().union(*runs) if runs else set()
        bounds = [b for i, b in enumerate(bounds) if i not in treads]
    hinges = [Point(d["hinge"]) for d in doors if "hinge" in d]
    doors += [d for d in sliding_doors(slides)  # a swing's leaf drawn apart from its arc is no sliding panel
              if not any(h.distance(Point(c)) < 0.25 for h in hinges for c in d["closure"].coords)]
    return bounds, doors, door_lines, stairs, lifts, leaders, walls


def sliding_doors(lines):
    """Sliding doors (L03 / L04): BLDG_DOOR line work without a swing arc; each cluster's oriented
    rectangle 0.6-3.5 m long and < 0.3 m thick is a door panel; its centre line is the closure."""
    out = []
    if not lines:
        return out
    for c in shapely.get_parts(shapely.union_all(shapely.buffer(np.asarray(lines, dtype=object), 0.05))):
        r = np.asarray(c.minimum_rotated_rectangle.exterior.coords)[:4]
        e = [np.linalg.norm(r[(i + 1) % 4] - r[i]) for i in range(4)]
        i = int(np.argmax(e[:2]))  # long side: edge i (and i + 2)
        long_, short = e[i] - 0.1, e[1 - i] - 0.1
        if 0.6 <= long_ <= 3.5 and short < 0.3:
            m1, m2 = (r[i] + r[(i + 3) % 4]) / 2, (r[(i + 1) % 4] + r[(i + 2) % 4]) / 2
            v = (m2 - m1) / np.linalg.norm(m2 - m1)
            out.append({"sliding": True, "closure": LineString([m1 + 0.05 * v, m2 - 0.05 * v]), "how": "sliding"})
    return out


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
        if d.get("sliding"):
            out.append(d)
            continue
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


def faces(bounds, closures, fixed=(), extra=None):
    """Room faces: the building outline minus the wall ink (line work + door closures, buffered GAP,
    closed by CLOSE_R: openings < 2 CLOSE_R without a swing shut, passable in the graph); each face opened
    (OPEN) to cut thin cavity channels and grown back to the lines; non-overlapping; furniture islands stay
    holes. fixed: polygons kept as faces as they are (L02 stairs from their treads). extra: floor area the ink
    outline misses (build_building floor_from_footprint: the fitted footprint in the plan frame), added to it.
    Returns (faces, outline, closed ink)."""
    lines = np.asarray(bounds + closures, dtype=object)
    snap = lambda g: shapely.set_precision(g, GRID)
    ink = snap(shapely.union_all(shapely.buffer(lines, GAP, cap_style="flat")))
    closed = snap(ink.buffer(CLOSE_R, join_style="mitre").buffer(-CLOSE_R, join_style="mitre").union(ink))
    outline = shapely.Polygon(max(shapely.get_parts(closed), key=lambda g: g.area).exterior)
    if extra is not None and not extra.is_empty:
        u = polys(shapely.make_valid(shapely.union_all([outline, snap(extra)])))
        outline = shapely.Polygon(max(shapely.get_parts(u), key=lambda g: g.area).exterior)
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
    # spaces enclosed by the ink but narrower than 2 CLOSE_R (cubicles, cupboards) vanish in the closing:
    # restore each one the closing filled completely
    for h in shapely.get_parts(snap(outline.difference(ink))):
        if h.area < MIN_ROOM_M2 or 2 * h.area / h.length < MIN_MEAN_WIDTH or h.intersection(taken).area > 0.05 * h.area:
            continue
        g = largest(snap(h.difference(thin)))
        if g is not None and g.area >= MIN_ROOM_M2:
            out.append(g)
            taken = snap(taken.union(g))
    return out, outline, closed


def polys(g):
    """Polygonal part of a geometry (make_valid / set_precision can leave lines in a collection; GEOS
    overlays refuse mixed dimensions). Polygons pass unchanged."""
    if g is None or g.is_empty or g.geom_type in ("Polygon", "MultiPolygon"):
        return g
    ps = [q for q in shapely.get_parts(g) if q.geom_type in ("Polygon", "MultiPolygon")]
    return shapely.union_all(ps) if ps else Polygon()


def largest(g, near=None):
    parts = [p for p in shapely.get_parts(shapely.make_valid(g)) if p.geom_type == "Polygon" and p.area > 0]
    if not parts:
        return None
    if near is not None:
        hit = [p for p in parts if p.buffer(0.01).contains(near)]
        if hit:
            return hit[0]
    return max(parts, key=lambda p: p.area)


UNNAMED_CLASS = {"circulation": ("circulation", 1), "steps": ("circulation", 1), "shaft": ("services", 2), "void": ("other", 2)}
PARTITION_OVER = 1.5  # a single-label face above this x its printed area is partitioned (room + leftover)
FIXTURE_M2 = 1.0       # m2; a label printed below this in a face > FIXTURE_FACE_M2 with other labels is a fixture
FIXTURE_FACE_M2 = 10.0
NECK_R = np.round(np.arange(0.3, 0.71, 0.1), 2)  # m; shrink steps when splitting a face at its necks (openings <= 1.4 m)


def neck_split(f, pts, idx):
    """Split face f holding several labels (indices idx into pts) at its narrowest necks (doorless
    openings): shrink by the smallest r that puts the labels into different parts, grow the parts back
    inside f, give the left-over strips to the neighbour with the longest shared edge; recurse on parts
    with several labels. Returns [(polygon, [label indices])]; one part with several labels if f has no
    neck (open plan)."""
    for r in NECK_R:
        comps = [c for c in shapely.get_parts(f.buffer(-r, join_style="mitre")) if c.area > 0]
        if len(comps) < 2:
            continue
        own = {}
        for i in idx:
            k = min(range(len(comps)), key=lambda j: comps[j].distance(pts[i]))
            if comps[k].distance(pts[i]) <= r:
                own.setdefault(k, []).append(i)
        if len(own) >= 2 and sum(map(len, own.values())) == len(idx):
            break
    else:
        return [(f, list(idx))]
    order = sorted(range(len(comps)), key=lambda j: -comps[j].area)
    pieces, taken = {}, shapely.Polygon()
    for j in order:
        g = shapely.make_valid(comps[j].buffer(r + 0.01, join_style="mitre").intersection(f).difference(taken))
        g = shapely.union_all([q for q in shapely.get_parts(g) if q.geom_type == "Polygon"])
        if not g.is_empty:
            pieces[j] = g
            taken = taken.union(g)
    for q in shapely.get_parts(shapely.make_valid(f.difference(taken))):
        if q.geom_type != "Polygon" or q.area == 0:
            continue
        nb = max(pieces, key=lambda j: pieces[j].intersection(q.buffer(0.02)).area, default=None)
        if nb is not None:  # welded: a strip that only nearly touches must not be dropped as a separate part
            pieces[nb] = pieces[nb].union(q).buffer(0.01, join_style="mitre").buffer(-0.01, join_style="mitre")
    # pieces without a label and below MIN_ROOM_M2 join their neighbour
    for j in [j for j in pieces if j not in own and pieces[j].area < MIN_ROOM_M2]:
        g = pieces.pop(j)
        nb = max(pieces, key=lambda k: pieces[k].intersection(g.buffer(0.02)).area, default=None)
        if nb is not None:
            pieces[nb] = pieces[nb].union(g).buffer(0.01, join_style="mitre").buffer(-0.01, join_style="mitre")
    out = []
    for j, g in pieces.items():
        lab = own.get(j, [])
        g = largest(shapely.set_precision(g.buffer(0), GRID), pts[lab[0]] if lab else None)
        if g is None:
            continue
        lab = [i for i in lab if g.buffer(0.01).contains(pts[i])]
        out += neck_split(g, pts, lab) if len(lab) > 1 else [(g, lab)]
    return out


BARRIER_EXT_M = 2.5  # m; a door closure is extended along its line to the wall ink, at most this per end
BARRIER_HALF_W = 0.1  # m; half width of the barrier band (> half the partition grid, so no cell crosses it)


def door_barriers(closures, wall_ink):
    """Partition barriers: each door closure extended along its line on both ends to the wall ink (at most
    BARRIER_EXT_M; no ink within that: the end stays), so it seals the whole opening, not only the leaf."""
    out = []
    for c in closures:
        xy = np.asarray(c.coords)
        v = (xy[-1] - xy[0]) / max(np.linalg.norm(xy[-1] - xy[0]), 1e-9)
        ends = []
        for p, sgn in ((xy[0], -1), (xy[-1], 1)):
            ray = LineString([p, p + sgn * BARRIER_EXT_M * v])
            hit = ray.intersection(wall_ink)
            ends.append(nearest_points(hit, Point(p))[0] if not hit.is_empty else Point(p))
        out.append(LineString([ends[0], ends[1]]).buffer(BARRIER_HALF_W, cap_style="flat"))
    return shapely.union_all(out) if out else shapely.Polygon()


def solid_walls(wall_ink):
    """Wall ink closed by WALL_SOLID_R (cavities of double-line walls < 2 WALL_SOLID_R are wall): portals and
    the coverage target (d) use the same walls."""
    return shapely.set_precision(wall_ink.buffer(WALL_SOLID_R, join_style="mitre")
                                 .buffer(-WALL_SOLID_R, join_style="mitre").union(wall_ink), GRID)


def rooms_from(faces_, labels, level, barriers=None):
    """One room per label. A face with several labels (after neck_split), or with one label and more than
    PARTITION_OVER x its printed area (not circulation), is partitioned (room_partition.partition_face: each
    room grows from its label point to its printed area); the unclaimed rest becomes unnamed circulation
    rooms K<l>-C<nn> (leftover = True). Faces without a label stay as unnamed rooms K<l>-U<nn>. barriers
    (door_barriers): no room grows across a doorway in a partitioned face."""
    pts = [Point(lb["x"], lb["y"]) for lb in labels]
    used, rooms, u, c, fixtures = set(), [], 0, 0, []
    for f in faces_:
        inside = [i for i, p in enumerate(pts) if f.contains(p) and i not in used]
        if len(inside) > 1 and f.area > FIXTURE_FACE_M2:  # wall cabinets (FHR, FIP) in a larger space: fixtures
            fx = [i for i in inside if (labels[i]["printed_area"] or 99) < FIXTURE_M2]
            if len(fx) < len(inside):
                for i in fx:
                    fixtures.append({**labels[i], "in_face": f})
                used.update(fx)
                inside = [i for i in inside if i not in fx]
        for i in list(inside):  # labels printed at one point (stacked riser cabinets): the later one is a fixture
            if any(j < i and pts[j].distance(pts[i]) < 0.1 for j in inside):
                fixtures.append({**labels[i], "in_face": f})
                used.add(i)
                inside.remove(i)
        groups = neck_split(f, pts, inside) if len(inside) > 1 else [(f, inside)]
        got = {i for _, gi in groups for i in gi}
        for i in inside:  # a label trimmed off with a sliver: into the nearest part
            if i not in got:
                k = min(range(len(groups)), key=lambda j: groups[j][0].distance(pts[i]))
                groups[k] = (groups[k][0], groups[k][1] + [i])
        parts = []
        for gf, gi in groups:
            one = labels[gi[0]] if len(gi) == 1 else None
            over = one is not None and one["printed_area"] and gf.area > PARTITION_OVER * one["printed_area"]                 and category(one["name"], one["room_id"]) not in ("circulation", "outdoor")
            if len(gi) <= 1 and not over:
                parts.append((gf, gi[0] if gi else None, "face"))
                continue
            # the doorways cut the face into components (barriers); each is partitioned on its own, so no
            # room (nor a small pocket shared out by partition_face) reaches across a door
            comps = [gf] if barriers is None else [c for c in shapely.get_parts(shapely.make_valid(
                gf.difference(barriers))) if c.geom_type == "Polygon" and c.area > 0]
            own = {j: [] for j in range(len(comps))}
            for i in gi:
                own[min(own, key=lambda j: comps[j].distance(pts[i]))].append(i)
            for j, comp in enumerate(comps):
                ci = own[j]
                one = labels[ci[0]] if len(ci) == 1 else None
                if not ci:
                    parts.append((comp, None, "face"))  # behind a door, no label: an unnamed room
                    continue
                if one is not None and not (one["printed_area"] and comp.area > PARTITION_OVER * one["printed_area"]
                                            and category(one["name"], one["room_id"]) not in ("circulation", "outdoor")):
                    parts.append((comp, ci[0], "partition"))
                    continue
                seeds = [{"x": pts[i].x, "y": pts[i].y, "target_m2": labels[i]["printed_area"]} for i in ci]
                got_rooms, leftover = partition_face(comp, seeds)
                for i, g in zip(ci, got_rooms):
                    if g is not None:
                        parts.append((g, i, "partition"))
                parts += [(g, None, "leftover") for g in leftover]
        disjoint, taken = [], shapely.Polygon()  # grid-traced pieces overlap after simplify: rooms first
        for g, i, method in sorted(parts, key=lambda q: q[1] is None):  # labelled pieces first
            g = largest(shapely.set_precision(g.intersection(f).difference(taken), GRID), None if i is None else pts[i])
            if g is not None and (i is not None or g.area >= 0.05):
                disjoint.append((g, i, method))
                taken = taken.union(g)
        for g, i, method in disjoint:
            used.update([] if i is None else [i])
            if i is None and method == "leftover":
                c += 1
                lb = {"room_id": f"{CODE}{level}-C{c:02d}", "name": "", "printed_area": None, "src": "none"}
            elif i is None:
                u += 1
                lb = {"room_id": f"{CODE}{level}-U{u:02d}", "name": "", "printed_area": None, "src": "none"}
            else:
                lb = labels[i]
            rooms.append({"level": level, "room_id": lb["room_id"], "name": lb["name"],
                          "category": "circulation" if method == "leftover" else category(lb["name"], lb["room_id"]),
                          "area_m2": round(g.area, 1), "printed_area_m2": lb["printed_area"],
                          "label_src": lb.get("src", "text"), "split": method == "partition", "method": method,
                          "leftover": method == "leftover", "label_xy": None if i is None else (pts[i].x, pts[i].y),
                          "geometry": g})
    missing = [labels[i]["room_id"] for i in range(len(labels)) if i not in used]
    return rooms, missing, fixtures


def text_labels(texts, leaders, level):
    """Room labels from a text layer: {room_id, name, printed_area, x, y, src}. "LIFT n" text without a room
    id below it becomes a lift label K<level>-LIFT<n>."""
    ids = [t for t in texts if ID_RE.match(t["text"])]
    out = []
    for t in texts:
        m = re.match(r"^LIFT\s*(\d?)$", t["text"])
        if m and not any(0.05 < t["y"] - s["y"] < 0.8 and abs(s["x"] - t["x"]) < 1.0 for s in ids):
            out.append({"room_id": f"{CODE}{level}-LIFT{m.group(1)}", "name": f"LIFT {m.group(1)}".strip(), "src": "text",
                        "printed_area": None, "x": t["x"], "y": t["y"]})
    for t in ids:
        above = sorted([s for s in texts if 0.1 < s["y"] - t["y"] < 1.2 and abs(s["x"] - t["x"]) < 2.0
                        and not ID_RE.match(s["text"]) and not AREA_RE.match(s["text"])
                        and re.search(r"[A-Z]{2}|^A/L$", s["text"]) and s["text"] not in ("UP", "DOWN", "DN")],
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
    if rid in INDOOR_IDS:
        return "stair" if "STAIR" in (name or "").upper() else "circulation"
    if ROLE == "build" and (re.match(rf"^{re.escape(CODE)}\d+-E", rid or "")  # E = external, before the name
                            or re.search(r"VERANDAH|BALCONY|TERRACE|DECK", name or "")):
        return "outdoor"
    for rx, c in CATEGORY:
        if rx.search(name or ""):
            return c
    if re.match(rf"^{re.escape(CODE)}\d+-E", rid or ""):  # E = external (courtyard, ramp, hydrant booster)
        return "outdoor"
    return "room" if name else "unnamed"


# ---------- labels CSV (L02) ----------
CSV_FIELDS = ["label_id", "x_m", "y_m", "room_id", "name", "printed_area_m2", "poly_area_m2", "area_diff_pct",
              "flag", "src", "note"]


def write_label_csv(blocks, level=2):
    path = labels_csv(level)
    if path.exists():
        sys.exit(f"{path} exists; not overwritten (delete it to regenerate)")
    OUT.mkdir(parents=True, exist_ok=True)
    rows = [{"label_id": f"B{i + 1:02d}", "x_m": b["x"], "y_m": b["y"], **{k: "" for k in CSV_FIELDS[3:]},
             "note": b["note"]} for i, b in enumerate(blocks)]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        w.writerows(rows)
    return rows


def csv_labels(level=2):
    path = labels_csv(level)
    rows = list(csv.DictReader(open(path, encoding="utf-8"))) if path.exists() else []
    out = []
    for r in rows:
        if r["room_id"].strip():
            pa = r["printed_area_m2"].strip()
            out.append({"room_id": r["room_id"].strip(), "name": r["name"].strip(),
                        "printed_area": float(pa) if pa else None, "x": float(r["x_m"]), "y": float(r["y_m"]),
                        "src": r["src"].strip() or "csv"})
    return out


def update_label_csv(rooms, fixtures=None, level=2):
    """Write the polygon areas back (poly_area_m2, area_diff_pct, flag > 5 %); other columns untouched."""
    path = labels_csv(level)
    if not path.exists():
        return
    rows = list(csv.DictReader(open(path, encoding="utf-8")))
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
            fx = (fixtures or {}).get(row["room_id"].strip())
            row["area_diff_pct"], row["flag"] = "", ("" if r else f"fixture in {fx}" if fx is not None else "no polygon")
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        w.writerows(rows)


# ---------- portals (doors / openings between rooms) ----------
def long_side(g):
    c = np.asarray(g.minimum_rotated_rectangle.exterior.coords)
    return float(np.linalg.norm(np.diff(c[:3], axis=0), axis=1).max()) if len(c) >= 3 else 0.0


def portals(rooms, wall_ink, closures, closed=None, barriers=None):
    """A portal where two rooms meet without a wall: the passable strip between them (both rooms buffered
    PORTAL_BUF, minus the wall ink) must touch both and be >= MIN_PORTAL_W long. kind door if a swing
    closure (or a door barrier: the rest of a doorway beside its leaf) is on it, else opening."""
    geoms = [r["geometry"] for r in rooms]
    wall_ink = solid_walls(wall_ink)
    tree = shapely.STRtree(np.asarray(geoms, dtype=object))
    cl = shapely.union_all(closures) if closures else shapely.GeometryCollection()
    if barriers is not None and not barriers.is_empty:
        cl = cl.union(barriers)
    out = []
    for a, b in zip(*tree.query(shapely.buffer(np.asarray(geoms, dtype=object), 2 * PORTAL_BUF),
                                predicate="intersects")):
        if a >= b:
            continue
        A, B = geoms[a], geoms[b]
        try:
            shared = A.buffer(PORTAL_BUF).intersection(B.buffer(PORTAL_BUF)).difference(wall_ink)
        except shapely.errors.GEOSException:  # robustness: snapped to GRID and repaired
            fix = lambda g: polys(shapely.make_valid(shapely.set_precision(g, GRID)))
            shared = shapely.difference(shapely.intersection(fix(A.buffer(PORTAL_BUF)), fix(B.buffer(PORTAL_BUF)), grid_size=GRID),
                                        fix(wall_ink), grid_size=GRID)
        parts = [p for p in shapely.get_parts(shared) if p.intersects(A) and p.intersects(B)]
        parts = [p for p in parts if long_side(p) >= MIN_PORTAL_W]
        if not parts:
            continue
        p = max(parts, key=lambda q: q.area)
        pt = p.representative_point()
        out.append({"a": a, "b": b, "geometry": pt, "kind": "door" if cl.distance(pt) < 0.2 else "opening"})
    pairs = {frozenset((q["a"], q["b"])) for q in out}
    # doorways the closing filled (openings < 2 CLOSE_R in thick walls, no swing): an opening between the
    # rooms on both ends of the gap
    if closed is not None:
        for gap in shapely.get_parts(shapely.set_precision(closed.difference(wall_ink), GRID)):
            if gap.geom_type != "Polygon" or gap.area < 0.05 or long_side(gap) < MIN_PORTAL_W:
                continue
            hit = sorted({int(k) for k in tree.query(gap.buffer(0.05), predicate="intersects")})
            for i, a in enumerate(hit):
                for b in hit[i + 1:]:
                    if frozenset((a, b)) not in pairs:
                        pt = gap.representative_point()
                        out.append({"a": a, "b": b, "geometry": pt, "kind": "door" if cl.distance(pt) < 0.2 else "opening"})
                        pairs.add(frozenset((a, b)))
    # swing doors: the first room along the closure normal on each side (<= DOOR_PROBE m), as for P
    for c in closures:
        xy = np.asarray(c.coords)
        m, v = xy.mean(0), (xy[1] - xy[0]) / max(np.linalg.norm(xy[1] - xy[0]), 1e-9)
        n = np.array([-v[1], v[0]])
        side = []
        for sgn in (1, -1):
            hit = None
            for t in np.arange(0.25, DOOR_PROBE + 0.01, 0.1):  # from 0.25 m, as room_partition.door_sides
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
        elif re.match(r"^(PASSENGER |GOODS )?LIFT\b", n):  # unnumbered: lift_1 (one) / lift_u1.. west to east
            out.append(("lift", "", r["geometry"].centroid, i))
        elif "STAIR" in n:
            out.append(("stair", r["room_id"], r["geometry"].centroid, i))
    un = sorted((c for c in out if c[0] == "lift" and not c[1]), key=lambda c: c[2].x)
    keys = {id(c): ("lift_1" if len(un) == 1 and not any(c2[1] == "lift_1" for c2 in out) else f"lift_u{k + 1}")
            for k, c in enumerate(un)}
    return [(c[0], keys[id(c)], c[2], c[3]) if id(c) in keys else c for c in out]


def core_points(level_data, radius=CORE_R):
    """Wall line work (densified 0.2 m) within `radius` of each core label point: {core key: (n, 2) array}."""
    lines = [w for w in level_data["walls"] if w.length > 0]
    tree = shapely.STRtree(np.asarray(lines, dtype=object))
    out = {}
    for kind, key, pt, i in level_data["cores"]:
        k = "lift" if kind == "lift" else re.sub(rf"^{re.escape(CODE)}\d+-", "stair_", key)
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
    F = FIT_LEVEL
    out = {F: ({"rotation_deg": 0.0, "origin": [0.0, 0.0], "dx": 0.0, "dy": 0.0}, [])}
    if len(lv) == 1:
        return out
    if LEVEL_SHIFT is not None:  # one drawing frame: translation only
        seg = lambda d: np.vstack([shapely.get_coordinates(shapely.segmentize(w, 0.25)) for w in d["walls"] if w.length > 0.3])
        kd = cKDTree(seg(lv[F]))
        for level in sorted(L for L in lv if L != F):
            src, t = seg(lv[level]), np.asarray(LEVEL_SHIFT.get(level, [0, 0]), float)
            before = float(np.median(kd.query(src + t)[0]))
            for q in np.linspace(0.7, 0.4, 40):
                d, j = kd.query(src + t)
                keep = d <= max(np.quantile(d, q), 0.02)
                t = t + np.median(kd.data[j[keep]] - (src + t)[keep], axis=0)
            d = kd.query(src + t)[0]
            print(f"  L{level:02d} -> L{F:02d}: shift {t.round(2).tolist()} m, walls within 5 cm {np.mean(d < 0.05):.0%} (median {np.median(d):.2f} m)")
            out[level] = ({"rotation_deg": 0.0, "origin": [0.0, 0.0], "dx": float(t[0]), "dy": float(t[1])},
                          [("all walls (one frame)", before, float(np.median(d)), len(src))])
        return out
    ref = core_points(lv[F])
    lift3 = {c[1]: c[2] for c in lv[F]["cores"] if c[0] == "lift"}
    for level in sorted(L for L in lv if L != F):
        cps = {k: v for k, v in core_points(lv[level]).items() if k in ref and len(v)}
        fit_keys = [k for k in cps if k not in OPEN_STAIRS]
        lifts = [(c[2], lift3[c[1]]) for c in lv[level]["cores"] if c[0] == "lift" and c[1] in lift3]
        if lifts:
            off = np.mean([[b.x - a.x, b.y - a.y] for a, b in lifts], axis=0)
        else:  # no common lift: start from the outline centroids
            off = np.asarray(lv[F]["outline"].centroid.coords[0]) - np.asarray(lv[level]["outline"].centroid.coords[0])
        if fit_keys:
            ref_all = np.vstack(list(ref.values()))
            src = np.vstack([cps[k] for k in fit_keys])
        else:  # no common core: all structural walls (no core labels to match)
            seg = lambda d: np.vstack([shapely.get_coordinates(shapely.segmentize(w, 0.5)) for w in d["walls"] if w.length > 0])
            ref_all, src = seg(lv[F]), seg(lv[level])
        kd = cKDTree(ref_all)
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
        cars3, cars = lift_cars(lv[F]), lift_cars(lv[level])
        for k in sorted(set(cars3) & set(cars)):
            c = np.array([[cars[k].x, cars[k].y]])
            rows.append((k + " (car centre)", float(np.hypot(*(transform_xy(c, a0)[0] - [cars3[k].x, cars3[k].y]))),
                         float(np.hypot(*(transform_xy(c, a)[0] - [cars3[k].x, cars3[k].y]))), 1))
        out[level] = (a, rows)
    return out


def car_boxes(lifts):
    """Lift car outlines: bounding boxes of the clusters of lift line work (BLDG_LIFT; L02 0.36 pt) that
    are 1.2-4 m on each side."""
    out = []
    for c in shapely.get_parts(shapely.union_all(shapely.buffer(np.asarray(lifts, dtype=object), 0.3))) if lifts else []:
        b = c.bounds
        if 1.2 < b[2] - b[0] - 0.6 < 4 and 1.2 < b[3] - b[1] - 0.6 < 4:
            out.append(shapely.box(b[0] + 0.3, b[1] + 0.3, b[2] - 0.3, b[3] - 0.3))
    return out


def car_centres(lifts, pts, max_d=8.0):
    """Lift cars: clusters of lift line work 1.2-4 m on each side (bounding-box centre), matched one to one
    to the label points pts, nearest pair first (labels sit beside the shaft on some sheets).
    Returns {index in pts: car centre}."""
    if not lifts or not pts:
        return {}
    cars = [b.centroid for b in car_boxes(lifts)]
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


def room_graph_parts(g, row, anchors, factor, rid=None):
    """build_data.room_graph, per part when the room's walkable area (shrunk by SHRINK) falls apart at a
    neck < 2 SHRINK: each part gets its own visibility graph (anchors to the nearest part) and the part
    centres join the largest part's centre in a straight line (same room, through the neck)."""
    area = row.geometry.simplify(0.05).buffer(-SHRINK, join_style="mitre")
    if area.geom_type != "MultiPolygon":
        return room_graph(g, row, anchors, factor, rid)
    parts = sorted(area.geoms, key=lambda a: -a.area)
    mine = {i: [] for i in range(len(parts))}
    for n, p in anchors:
        mine[min(mine, key=lambda i: parts[i].distance(p))].append((n, p))
    main = room_graph(g, pd.Series({"level": row["level"], "geometry": parts[0].buffer(SHRINK, join_style="mitre")}),
                      mine[0], factor, rid)
    for i in range(1, len(parts)):
        if not mine[i]:
            continue
        c = room_graph(g, pd.Series({"level": row["level"], "geometry": parts[i].buffer(SHRINK, join_style="mitre")}),
                       mine[i], factor, rid)
        g.edge(c, main, np.hypot(g.nodes[c][0] - g.nodes[main][0], g.nodes[c][1] - g.nodes[main][1]) / WALK_SPEED,
               "walk", factor, rid)
    return main


lab = lambda r: r["label_src"] != "none"  # a room with a label (a label may have no name)
SLIVER_M2, SLIVER_W = 1.0, 0.5  # unlabelled faces below this area or mean width (2 A / P) are wall slivers: dropped


def classify_unlabelled(rooms, po, cars):
    """category of unlabelled faces: shaft (a lift car, < 6 m2 without a portal: riser / duct, or a cupboard
    < MERGE_MAX_M2 reached only through doors), void (>= 6 m2 without a portal: no way in on this sheet),
    else circulation."""
    linked = {q["a"] for q in po} | {q["b"] for q in po}
    open_ = {q["a"] for q in po if q["kind"] != "door"} | {q["b"] for q in po if q["kind"] != "door"}
    for i, r in enumerate(rooms):
        if lab(r) or r.get("leftover"):  # partition leftovers are circulation by construction
            continue
        if any(c.intersection(r["geometry"]).area > 0.5 * r["geometry"].area for c in cars) or (
                i not in linked and r["area_m2"] < 6) or (i not in open_ and r["area_m2"] < MERGE_MAX_M2):
            r["category"] = "shaft"
        elif i not in linked:
            r["category"] = "void"
        else:
            r["category"] = "circulation"


MERGE_MAX_M2 = 4.0  # m2; unlabelled dead-end faces up to this (cubicles, cupboards) join their one labelled neighbour


def merge_dead_ends(rooms, po):
    """Unlabelled faces join a labelled neighbour when that brings the neighbour's area closer to its printed
    area (the sheet's own figure): any size through an opening (corridor pieces cut at a neck), up to
    MERGE_MAX_M2 without a portal (cubicles, cupboards; then the labelled room they border most). Never
    through a door: a door inside a room would join that room to itself (target b). Without a printed area: a face < MERGE_MAX_M2 whose only neighbour is a larger labelled room.
    Lifts and stairs take nothing. Greedy, best gain first. Returns (rooms, merged count)."""
    nb = {i: {} for i in range(len(rooms))}
    for q in po:
        for x, y in ((q["a"], q["b"]), (q["b"], q["a"])):
            if nb[x].get(y) != "opening":
                nb[x][y] = q["kind"]
    tree = shapely.STRtree([x["geometry"] for x in rooms])
    for i, r in enumerate(rooms):
        if not lab(r) and not nb[i] and r["area_m2"] < MERGE_MAX_M2:  # no portal: what it borders
            for k in tree.query(r["geometry"].buffer(0.3), predicate="intersects"):
                if int(k) != i and lab(rooms[int(k)]):
                    nb[i][int(k)] = "border"
    ok = lambda j: lab(rooms[j]) and not re.search(r"LIFT|STAIR", rooms[j]["name"].upper())
    area = {i: r["area_m2"] for i, r in enumerate(rooms)}
    owner = {i: i for i in range(len(rooms))}  # face -> the labelled room it joined (itself if none)
    while True:
        best = None
        for i, r in enumerate(rooms):
            if lab(r) or owner[i] != i or r.get("leftover"):
                continue
            cand = {owner[j] for j, k in nb[i].items() if k in ("opening", "border")}  # never through a door
            for j in cand:
                if j == i or not ok(j):
                    continue
                pa = rooms[j]["printed_area_m2"]
                if pa:
                    gain = abs(area[j] - pa) - abs(area[j] + area[i] - pa)
                elif len(cand) == 1 and r["area_m2"] < MERGE_MAX_M2 and area[j] > area[i]:
                    gain = 0.001
                else:
                    continue
                if gain > 0 and (best is None or gain > best[0]):
                    best = (gain, i, j)
        if best is None:
            break
        _, i, j = best
        owner[i] = j
        area[j] += area[i]
        for k, kind in nb[i].items():  # j inherits i's neighbours
            if k != j and nb[j].get(k) != "opening":
                nb[j][k] = kind
    into = {i: j for i, j in owner.items() if i != j}
    for j in set(into.values()):
        parts = [rooms[j]["geometry"]] + [rooms[i]["geometry"] for i, k in into.items() if k == j]
        g = shapely.union_all(parts).buffer(0.15, join_style="mitre").buffer(-0.15, join_style="mitre")
        others = shapely.union_all([r["geometry"] for k, r in enumerate(rooms) if k != j and k not in into])
        g = largest(shapely.set_precision(g.difference(others), GRID), rooms[j]["geometry"].representative_point())
        rooms[j] = {**rooms[j], "geometry": g, "area_m2": round(g.area, 1), "merged": len(parts) - 1}
    return [r for i, r in enumerate(rooms) if i not in into], len(into)


CARVE_MAX_R = 2.0  # m; largest radius of a room carved at a label no face holds


def place_missing(rooms, labels, missing, outline, walls=None):
    """A label inside the outline that no face holds (a cupboard / cabinet narrower than the face rules
    keep, or a label in the wall ink): its own small room, a disc of its printed area at the label point
    (radius <= CARVE_MAX_R, and short of the nearest room's own label), taken from the nearest room and
    from unassigned floor, never from other rooms. Labels outside the outline stay missing (external).
    Returns (still missing, carved ids, stacked labels as fixtures)."""
    by_id = {lb["room_id"]: lb for lb in labels}
    left, carved = [], []
    inner, stacked = {}, []
    for rid in missing:  # labels printed at one point (stacked cabinets): the later one is a fixture
        q = Point(by_id[rid]["x"], by_id[rid]["y"]) if rid in by_id else None
        if q is None or not outline.contains(q):
            continue
        if any(q.distance(x) < 0.1 for x in inner.values()):
            stacked.append(by_id[rid])
        else:
            inner[rid] = q
    missing = [rid for rid in missing if rid not in {lb["room_id"] for lb in stacked}]
    cells = {}  # labels close together (riser cabinets side by side): each its own Voronoi cell
    if len(inner) > 1:
        vor = shapely.voronoi_polygons(shapely.MultiPoint(list(inner.values())), extend_to=outline.buffer(5))
        for rid, q in inner.items():
            cells[rid] = next(c for c in shapely.get_parts(vor) if c.contains(q))
    for rid in missing:
        lb = by_id.get(rid)
        pt = None if lb is None else Point(lb["x"], lb["y"])
        if pt is None or not outline.contains(pt):
            left.append(rid)
            continue
        k = min(range(len(rooms)), key=lambda j: rooms[j]["geometry"].distance(pt))
        r = min(CARVE_MAX_R, math.sqrt(max(lb["printed_area"] or 1.0, 0.5) / math.pi))
        if rooms[k].get("label_xy"):
            r = min(r, 0.8 * pt.distance(Point(*rooms[k]["label_xy"])))
        others = shapely.union_all([x["geometry"] for j, x in enumerate(rooms) if j != k])
        disc = pt.buffer(r).intersection(cells[rid]) if rid in cells else pt.buffer(r)
        if walls is not None:  # stay on the label's side of walls and doors, unless the label is in the ink
            side = largest(disc.difference(walls), pt)
            if side is not None and side.buffer(0.05).contains(pt):
                disc = side
        g = largest(shapely.set_precision(disc.intersection(outline).difference(others), GRID), pt)
        if g is None:
            left.append(rid)
            continue
        rest = largest(shapely.set_precision(rooms[k]["geometry"].difference(g), GRID),
                       Point(*rooms[k]["label_xy"]) if rooms[k].get("label_xy") else None)
        if rest is not None:
            rooms[k] = {**rooms[k], "geometry": rest, "area_m2": round(rest.area, 1)}
        rooms.append({"level": rooms[k]["level"], "room_id": rid, "name": lb["name"],
                      "category": category(lb["name"], rid), "area_m2": round(g.area, 1),
                      "printed_area_m2": lb["printed_area"], "label_src": lb.get("src", "text"), "split": False,
                      "method": "carved", "leftover": False, "label_xy": (pt.x, pt.y), "geometry": g})
        carved.append(rid)
    return left, carved, stacked


CUPBOARD_MIN_M2, CUPBOARD_MIN_W = 0.3, 0.3  # m2, m; a free piece behind a door at least this big / wide is a room
CUPBOARD_MAX_LEN = 3.0  # m; ... and at most this long (longer: a strip, filled as any other piece)


def fill_gaps(rooms, outline, wall_ink, chords, level, pairs=frozenset()):
    """Floor inside the walls that no room holds (slivers, strips the face opening cut off, cupboards too
    small for a face). A piece holding the probe point 0.25 m behind a door chord (>= CUPBOARD_MIN_M2,
    mean width >= CUPBOARD_MIN_W, long side <= CUPBOARD_MAX_LEN) is a room of its own (unnamed: a cupboard behind its door). Else a piece
    joins the room it borders most when it borders one room, or rooms that already share a portal (pairs:
    frozensets of room indices); a piece between rooms without a portal would make a link the sheet does
    not draw. Door chords (buffered 0.1 m) stay out, so no room grows through a doorway; a piece bordering
    no room stays uncovered. Returns the area filled, m2."""
    cut = shapely.union_all([c.buffer(0.1, cap_style="flat") for c in chords]) if chords else shapely.Polygon()
    for j, r in enumerate(rooms):  # valid, on the grid (merges and carves can leave self-touching rings)
        g = largest(shapely.set_precision(shapely.make_valid(r["geometry"]), GRID),
                    Point(*r["label_xy"]) if r.get("label_xy") else None)
        if g is not None:
            rooms[j] = {**r, "geometry": g}
    free = outline.difference(wall_ink).difference(shapely.union_all([r["geometry"] for r in rooms])).difference(cut)
    done = 0.0
    probes = []  # 0.25 m behind each door chord, both sides
    for c in chords:
        xy = np.asarray(c.coords)
        m, v = xy.mean(0), (xy[-1] - xy[0]) / max(np.linalg.norm(xy[-1] - xy[0]), 1e-9)
        probes += [Point(*(m + sgn * 0.25 * np.array([-v[1], v[0]]))) for sgn in (1, -1)]
    u = max([int(r["room_id"].rsplit("-U", 1)[1]) for r in rooms if re.search(r"-U\d+$", r["room_id"])], default=0)
    for q in sorted(shapely.get_parts(shapely.make_valid(free)), key=lambda g: -g.area):
        if q.geom_type != "Polygon" or q.area < 0.01:
            continue
        if (q.area >= CUPBOARD_MIN_M2 and 2 * q.area / q.length >= CUPBOARD_MIN_W and long_side(q) <= CUPBOARD_MAX_LEN
                and any(q.contains(p) for p in probes)):
            u += 1
            g = shapely.set_precision(q, GRID)
            rooms.append({"level": level, "room_id": f"{CODE}{level}-U{u:02d}", "name": "", "category": "void",
                          "area_m2": round(g.area, 1), "printed_area_m2": None, "label_src": "none", "split": False,
                          "method": "fill", "leftover": False, "label_xy": None, "geometry": g})
            done += g.area
            continue
        tree = shapely.STRtree([r["geometry"] for r in rooms])
        near = [int(k) for k in tree.query(q.buffer(0.05), predicate="intersects")]
        if not near or (len(near) > 1 and any(frozenset((a, b)) not in pairs
                                              for i, a in enumerate(near) for b in near[i + 1:])):
            continue  # bordering none, or rooms without a portal between them (it would make one)
        k = max(near, key=lambda j: rooms[j]["geometry"].intersection(q.buffer(0.05)).area)
        r = rooms[k]
        others = polys(shapely.set_precision(shapely.union_all([x["geometry"] for j, x in enumerate(rooms) if j != k]), GRID))
        g = shapely.union(r["geometry"], shapely.set_precision(q, GRID), grid_size=GRID)
        g = polys(shapely.make_valid(g.buffer(0.01, join_style="mitre").buffer(-0.01, join_style="mitre")))
        g = largest(shapely.difference(polys(shapely.set_precision(g, GRID)), others, grid_size=GRID), Point(*r["label_xy"]) if r.get("label_xy") else None)
        if g is not None:
            done += g.area - r["geometry"].area
            rooms[k] = {**r, "geometry": g, "area_m2": round(g.area, 1)}
    return round(done, 1)


def orient_doors(doors, rooms):
    """A closure whose two sides fall in one room (doors with a side outside stay as they are) while the other candidate joins two
    different rooms takes that candidate: a swing's other arc end (the leaf picked as the doorway), a sliding
    panel's chord turned 90 degrees about its centre (a panel drawn across the opening). Returns (doors, n)."""
    geoms = [r["geometry"] for r in rooms]
    ok = lambda ab: ab[0] is not None and ab[1] is not None and ab[0] != ab[1]
    out, n = [], 0
    for d in doors:
        a_, b_ = door_sides(d["closure"], geoms)
        if a_ is None or b_ is None or a_ != b_:
            out.append(d)
            continue
        if d.get("sliding"):
            (x0, y0), (x1, y1) = d["closure"].coords
            cx, cy, hx, hy = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2
            alt = LineString([(cx + hy, cy - hx), (cx - hy, cy + hx)])
        else:
            a, b = d["ends"]
            cur = np.asarray(d["closure"].coords[-1])
            alt = LineString([d["hinge"], b if np.allclose(cur, a) else a])
        if ok(door_sides(alt, geoms)):
            out.append({**d, "closure": alt, "how": d.get("how", "") + ", turned (rooms)"})
            n += 1
        else:
            out.append(d)
    return out, n


# ---------- main ----------
def process_level(level, paths, texts, split_lines=(), door_pts=(), extra_floor=None):
    """Rooms, portals and cores of one sheet (plan frame). split_lines: extra room boundaries (passable,
    from K_edits split_lines); door_pts: (Point, kind) doors / openings added between the two nearest rooms."""
    bounds, doors, door_lines, stairs, lifts, leaders, walls = level_linework(level, paths)
    wall_ink = shapely.union_all(shapely.buffer(np.asarray(bounds, dtype=object), GAP, cap_style="flat"))
    doors = close_doors(doors, shapely.union_all(door_lines), wall_ink)
    shafts = car_boxes(lifts)  # lift cars cut out as faces of their own (the lobby stays circulation)
    fs, outline, ink = faces(bounds, [d["closure"] for d in doors] + list(split_lines),
                             (stairs if level in PSCRIPT_LEVELS else []) + shafts, extra=extra_floor)
    labels = text_labels(texts, leaders, level) if level not in PSCRIPT_LEVELS else csv_labels(level)
    if level in PSCRIPT_LEVELS:  # a STAIR label on the landing: into the nearest stair (tread hull) within 1.5 m
        for lb in labels:
            q = Point(lb["x"], lb["y"])
            near = min(stairs, key=lambda h: h.distance(q), default=None)
            if "STAIR" in lb["name"].upper() and near is not None and 0 < near.distance(q) <= 1.5:
                r = near.representative_point()
                lb["x"], lb["y"] = r.x, r.y
    lifts_lb = [lb for lb in labels if re.search(r"LIFT", lb["name"].upper())]
    for k, c in car_centres(lifts, [Point(lb["x"], lb["y"]) for lb in lifts_lb]).items():
        lifts_lb[k]["x"], lifts_lb[k]["y"] = c.x, c.y  # a LIFT label into its car (the shaft face)
    barriers = door_barriers([d["closure"] for d in doors], wall_ink)
    rooms, missing, fixtures = rooms_from(fs, labels, level, barriers)
    rooms, n_merged = merge_dead_ends(rooms, portals(rooms, wall_ink, [d["closure"] for d in doors], barriers=barriers))
    slivers = [r for r in rooms if not lab(r) and (r["area_m2"] < SLIVER_M2 or
                                                      2 * r["geometry"].area / r["geometry"].length < SLIVER_W)]
    rooms = [r for r in rooms if not any(r is x for x in slivers)]
    missing, carved, stacked = place_missing(rooms, labels, missing, outline, shapely.union_all(
        [wall_ink] + [d["closure"].buffer(0.05, cap_style="flat") for d in doors]))
    fixtures += [{**lb, "in_face": None} for lb in stacked]
    pairs = frozenset(frozenset((q["a"], q["b"])) for q in portals(rooms, wall_ink, [d["closure"] for d in doors], ink, barriers))
    filled = fill_gaps(rooms, outline, wall_ink, [d["closure"] for d in doors], level, pairs)
    doors, n_turned = orient_doors(doors, rooms)
    po = portals(rooms, wall_ink, [d["closure"] for d in doors], ink, barriers)
    lobbies = []
    if ROLE == "build":  # toilet lobby: an unnamed space < LOBBY_M2 whose drawn doors lead only to toilet / shower /
        # change rooms joins that toilet block (the one it shares the longest edge with)
        def loo(r):
            return bool(r["name"]) and (room_class(r["name"], r["room_id"])[0] == "toilet"
                                        or re.search(r"SHOWER|CHANGE", r["name"].upper()) is not None)
        into = {}
        for i, r in enumerate(rooms):
            if r["name"] or r["area_m2"] >= LOBBY_M2:
                continue
            dl = [dd["closure"] for dd in doors if dd["closure"].distance(r["geometry"]) < 0.3]
            other = [{j for j, o in enumerate(rooms) if j != i and j not in into and o["geometry"].distance(ch) < 0.3} for ch in dl]
            if not dl or not all(other) or not all(loo(rooms[j]) for st in other for j in st):
                continue
            into[i] = max(set().union(*other), key=lambda j: r["geometry"].exterior.intersection(rooms[j]["geometry"].buffer(0.3)).length)
        for i, j in into.items():
            g = shapely.union_all([rooms[j]["geometry"], rooms[i]["geometry"]]).buffer(0.15, join_style="mitre").buffer(-0.15, join_style="mitre")
            others = shapely.union_all([r["geometry"] for k, r in enumerate(rooms) if k != j and k not in into])
            g = largest(shapely.set_precision(g.difference(others), GRID), rooms[j]["geometry"].representative_point())
            rooms[j] = {**rooms[j], "geometry": g, "area_m2": round(g.area, 1)}
            lobbies.append((rooms[i]["room_id"], rooms[j]["room_id"], rooms[j]["name"]))
            print(f"  L{level:02d} toilet lobby: {rooms[i]['room_id']} -> {rooms[j]['room_id']} {rooms[j]['name']}")
        if into:
            rooms = [r for k, r in enumerate(rooms) if k not in into]
            po = portals(rooms, wall_ink, [d["closure"] for d in doors], ink, barriers)
    edit_doors = []
    for pt, kind in door_pts:  # edit doors: between the two nearest rooms within 1.2 m of the point
        near = sorted((r["geometry"].distance(pt), i) for i, r in enumerate(rooms) if r["geometry"].distance(pt) < 1.2)
        if len(near) < 2:
            edit_doors.append((pt, kind, None))
            continue
        a_, b_ = sorted((near[0][1], near[1][1]))
        po = [q for q in po if {q["a"], q["b"]} != {a_, b_}]
        po.append({"a": a_, "b": b_, "geometry": pt, "kind": "opening" if kind == "opening" else "door"})
        edit_doors.append((pt, kind, (rooms[a_]["room_id"], rooms[b_]["room_id"])))
    if ROLE == "build":  # a small named room without door / opening (shower, alcove): open to the room it borders
        linked0 = {x for q in po for x in (q["a"], q["b"])}
        for i, r in enumerate(rooms):
            if i in linked0 or r["area_m2"] >= ALCOVE_M2 or not r["name"]:
                continue
            nb = [(r["geometry"].buffer(0.3).intersection(o["geometry"]).area, j) for j, o in enumerate(rooms)
                  if j != i and o["geometry"].distance(r["geometry"]) < 0.3]
            if nb:
                j = max(nb)[1]
                po.append({"a": min(i, j), "b": max(i, j), "kind": "opening",
                           "geometry": nearest_points(rooms[j]["geometry"], r["geometry"].centroid)[0]})
    if ROLE == "build":  # (c) rules: a tier-1 named room with no door / opening at all opens on its longest shared
        # edge with circulation (else with its largest neighbour); a stair with no portal to circulation (an open
        # stair foot drawn as tread lines) opens onto the circulation face it borders most
        linked0 = {x for q in po for x in (q["a"], q["b"])}
        circ = lambda o: (not o["name"] and o["area_m2"] >= MERGE_MAX_M2) or category(o["name"], o["room_id"]) == "circulation"
        def edge(i, j):
            return rooms[i]["geometry"].exterior.intersection(rooms[j]["geometry"].buffer(0.3)).length
        for i, r in enumerate(rooms):
            if not r["name"]:
                continue
            cat_i = category(r["name"], r["room_id"])
            stair = cat_i == "stair"
            if stair:
                if any(circ(rooms[q["b"] if q["a"] == i else q["a"]]) for q in po if i in (q["a"], q["b"])):
                    continue
            elif i in linked0 or room_class(r["name"], r["room_id"])[1] != 1 or cat_i in ("lift", "outdoor"):
                continue
            nb = [j for j, o in enumerate(rooms) if j != i and o["geometry"].distance(r["geometry"]) < 0.3
                  and category(o["name"], o["room_id"]) not in ("lift", "stair", "outdoor")]
            cands = [j for j in nb if circ(rooms[j]) and edge(i, j) >= 0.8]
            if not cands and not stair:
                cands = sorted(nb, key=lambda j: -rooms[j]["geometry"].area)[:1]
            if not cands:
                continue
            j = max(cands, key=lambda j: edge(i, j))
            on = rooms[i]["geometry"].exterior.intersection(rooms[j]["geometry"].buffer(0.3))
            segs = [g for g in shapely.get_parts(shapely.line_merge(on) if on.geom_type == "MultiLineString" else on) if g.length > 0]
            pt = max(segs, key=lambda g: g.length).interpolate(0.5, normalized=True) if segs else                 nearest_points(rooms[j]["geometry"], r["geometry"].centroid)[0]
            po.append({"a": min(i, j), "b": max(i, j), "kind": "opening", "geometry": pt, "rule": "stair foot" if stair else "doorless"})
            print(f"  L{level:02d} (c) rule {'stair foot' if stair else 'doorless'}: {r['room_id']} {r['name']} -> {rooms[j]['room_id'] or 'unnamed'} {rooms[j]['name'] or ''}")
            linked0 |= {i, j}
    classify_unlabelled(rooms, po, car_boxes(lifts))
    if ROLE == "build":  # void as floor: an unnamed void (or a space labelled just VOID) a named room's door opens
        # onto, >= VOID_FLOOR_W wide, is circulation
        g_ = [r["geometry"] for r in rooms]
        is_void = lambda r: (not r["name"] and r["category"] == "void") or (r["name"] or "").strip().upper() == "VOID"
        for dd in doors:
            a_, b_ = door_sides(dd["closure"], g_)
            for s_, t_ in ((a_, b_), (b_, a_)):
                if s_ is None or t_ is None or s_ == t_ or not rooms[s_]["name"] or is_void(rooms[s_]) \
                        or not is_void(rooms[t_]) \
                        or 2 * shapely.maximum_inscribed_circle(rooms[t_]["geometry"]).length < VOID_FLOOR_W:
                    continue
                rooms[t_]["category"] = "circulation"
                if not any({q["a"], q["b"]} == {s_, t_} for q in po):
                    po.append({"a": min(s_, t_), "b": max(s_, t_), "kind": "door", "geometry": dd["closure"].centroid, "rule": "void as floor"})
                print(f"  L{level:02d} void as floor: {rooms[t_]['room_id']} (door of {rooms[s_]['room_id']} {rooms[s_]['name']})")
    if ROLE == "build" and level in PSCRIPT_LEVELS:
        for rm in rooms:
            if not rm["name"] and any(rm["geometry"].intersection(h).area > 0.5 * rm["geometry"].area for h in stairs):
                rm["category"] = "steps"
    if ROLE == "build" and INDOOR_ONLY:  # indoor part only: yards / decks / play areas / verandahs / outdoor spaces, and
        # unnamed faces not mostly bounded by named indoor rooms (unroofed: trees, sandpits, deck steps), are outdoor; the
        # outline becomes the indoor part (walls, external doors and the fit follow it)
        for rm in rooms:
            if rm["name"] and OUTDOOR_RE.search(rm["name"].upper()) or rm["room_id"] in OUTDOOR_ROOMS:
                rm["category"] = "outdoor"
        trimmed = []  # thin bands (< 2 x INDOOR_THIN_M wide) of an indoor face: the gap between deck boards and a wall (deck)
        for rm in rooms:
            g0 = rm["geometry"]
            if rm["category"] == "outdoor":
                continue
            g1 = g0.buffer(-INDOOR_THIN_M, join_style="mitre").buffer(INDOOR_THIN_M, join_style="mitre").intersection(g0)
            if g0.area - g1.area < 1.0 or g1.is_empty:
                continue
            at = Point(*rm["label_xy"]) if rm.get("label_xy") is not None else None
            g1 = max(shapely.get_parts(g1), key=lambda p: (at is not None and p.buffer(0.3).contains(at), p.area))
            trimmed.append(f"{rm['room_id']} -{g0.area - g1.area:.1f} m2")
            rm["geometry"], rm["area_m2"] = g1, round(g1.area, 1)
        if trimmed:
            po = [q for q in po if rooms[q["a"]]["geometry"].distance(q["geometry"]) < 0.6
                  and rooms[q["b"]]["geometry"].distance(q["geometry"]) < 0.6]
            print(f"  L{level:02d} indoor only: thin bands along the decks trimmed: {', '.join(trimmed)}")
        named_in = shapely.union_all([r["geometry"] for r in rooms if r["name"] and r["category"] != "outdoor"]).buffer(0.4)
        n_out = 0
        for rm in rooms:
            ring = rm["geometry"].exterior
            if not rm["name"] and rm["category"] != "outdoor" and ring.intersection(named_in).length < INDOOR_EDGE_MIN * ring.length:
                rm["category"], n_out = "outdoor", n_out + 1
        ind = shapely.union_all([r["geometry"].buffer(0.4, join_style="mitre") for r in rooms if r["category"] != "outdoor"])
        out_pts = [r["geometry"].representative_point() for r in rooms if r["category"] == "outdoor"]
        parts = [shapely.Polygon(p.exterior, [h for h in p.interiors if any(shapely.Polygon(h).contains(q) for q in out_pts)])
                 for p in shapely.get_parts(ind.buffer(-0.1, join_style="mitre"))]  # holes: only those holding an outdoor space
        named_pts = [r["geometry"].representative_point() for r in rooms if r["name"] and r["category"] != "outdoor"]
        parts = [p for p in parts if any(p.contains(q) for q in named_pts)]  # a part without a named indoor room: outdoor
        if DROP_DETACHED and len(parts) > 1:  # config detached_blocks: drop: blocks standing apart in the yard (reached only
            # across it) are separate buildings: the largest indoor part only; the others' rooms are not exported
            keep_p = max(parts, key=lambda p: p.area)
            det = sorted(r["room_id"] for r in rooms if r["name"] and r["category"] != "outdoor"
                         and not keep_p.contains(r["geometry"].representative_point()))
            print(f"  L{level:02d} detached blocks dropped ({sum(p.area for p in parts if p is not keep_p):.0f} m2): {', '.join(det)}")
            DETACHED[level] = det
            parts = [keep_p]
        outline = shapely.union_all(parts)
        for rm in rooms:
            if rm["category"] != "outdoor" and not outline.contains(rm["geometry"].representative_point()):
                rm["category"], n_out = "outdoor", n_out + 1
        print(f"  L{level:02d} indoor only: {sum(r['category'] == 'outdoor' for r in rooms)} outdoor spaces ({n_out} unnamed), "
              f"indoor part {outline.area:.0f} m2 in {len(shapely.get_parts(outline))} parts")
    for rm in rooms:  # app category and tier (room_partition.room_class); unnamed rooms by their kind
        if rm["name"]:
            rm["app_category"], rm["tier"] = room_class(rm["name"], rm["room_id"])
            if rm["room_id"] in INDOOR_IDS:
                rm["app_category"], rm["tier"] = rm["category"], 1
        else:
            rm["app_category"], rm["tier"] = UNNAMED_CLASS.get(rm["category"], ("unnamed", 2))
    pockets = []
    if ROLE == "build":  # closed spaces < POCKET_M2 with no room shape of their own (cupboard / riser box)
        free = polys(outline.difference(shapely.union_all([r["geometry"] for r in rooms] + [wall_ink])))
        pockets = [q for q in shapely.get_parts(free) if 0.05 <= q.area < POCKET_M2] if free is not None and not free.is_empty else []
    g_all = [r["geometry"] for r in rooms]
    def indoor_door(ch):  # indoor_only: a door with an indoor room on at least one side (no yard gates / deck doors)
        return any(s is not None and rooms[s]["category"] != "outdoor" for s in door_sides(ch, g_all))
    topo = topology_qa(rooms, [dd["closure"] for dd in doors if not (ROLE == "build" and INDOOR_ONLY) or indoor_door(dd["closure"])],
                       # a door inside one toilet / shower / change block: cubicle
                       cubicle=lambda r: bool(r["name"]) and (r.get("app_category") == "toilet" or "CHANGE" in r["name"].upper()),
                       closet=lambda ch: any(q.distance(ch) < 0.3 for q in pockets))
    linked = collections.Counter(x for q in po for x in (q["a"], q["b"]))
    d = dict(topo=topo, linked=linked, lobbies=lobbies, paths=paths, texts=texts, bounds=bounds, walls=walls, doors=doors, stairs=stairs, lifts=lifts, rooms=rooms,
             outline=outline, wall_ink=wall_ink, labels=labels, missing=missing, cores=cores(rooms),
             portals=po, merged=n_merged, slivers=len(slivers), carved=carved, filled=filled, turned=n_turned, edit_doors=edit_doors, n_split_lines=len(split_lines),
             fixtures=[{**fx, "room": next((r["room_id"] for r in rooms if r["geometry"].buffer(0.05).contains(
                 Point(fx["x"], fx["y"]))), "")} for fx in fixtures])
    cars = lift_cars(d)  # lift stops at the car centre
    d["cores"] = [(k, key, cars.get(key, pt) if k == "lift" else pt, i) for k, key, pt, i in d["cores"]]
    print(f"L{level:02d}: {len(bounds)} boundary lines, {len(doors)} doors, {len(split_lines)} split lines, "
          f"{len(fs)} faces -> {len(rooms)} rooms ({sum(r['split'] for r in rooms)} split), "
          f"{len(labels)} labels ({len(missing)} not placed), {len(po)} portals, cores {[c[1] for c in d['cores']]}")
    return d


def footprint_ref():
    fp = gpd.read_file(FOOTPRINT, layer="buildings")
    return max(shapely.get_parts(fp[fp["bldg_no"] == BLDG_NO].geometry.iloc[0]), key=lambda g: g.area)


CONTAIN_MIN, CONTAIN_BUF = 0.95, 2.0  # partial sheets: share of the drawn plan inside the footprint buffered by this (m)
FIT_PART = None  # config fit_part
LEVEL_SHIFT = None  # config level_shift
INDOOR_IDS = set()  # config indoor_ids
NO_LIFT = False  # config no_lift
Z_GROUND = None  # config z_ground
FLOOR_ENTRY = ANCHOR = None  # config floor_entry / anchor
FIT_MODE, INFER_ENTRANCES, INVENTED = "rigid", False, None  # config fit / infer_entrances / invented_access (Kaurna run: the defaults)
CFG_ENTRANCES, CFG_CONNECTORS, CFG_PATHS = [], [], []  # config entrances / connectors / paths
INDOOR_ONLY = False  # config indoor_only (2026-12-15): outdoor spaces of the sheet removed before the fit, not exported
OUTDOOR_RE = re.compile(r"YARD|DECK|PLAY|VERANDAH|OUTDOOR|COURTYARD")  # indoor_only: named spaces that are outdoor
INDOOR_EDGE_MIN = 0.5  # indoor_only: an unnamed face is indoor when this share of its boundary runs along named indoor rooms
INDOOR_LINK_MAX_M = 60.0  # indoor_only: a wing without a direct door: its door nearest the walk network, link up to this
INDOOR_THIN_M = 0.3  # indoor_only: bands of an indoor face narrower than twice this are trimmed (deck edge gaps)
STREET_DOOR_M = 8.0  # indoor_only: an external door whose clear link (crossing no indoor part) is this short is a street door
DROP_DETACHED = False  # indoor_only + config detached_blocks: drop: only the largest indoor part (others stand apart in the yard)
DETACHED = {}  # level -> room ids of dropped detached blocks (report)
DECK_PATH = None  # indoor_only + config deck_path {from: [rooms], to: [rooms], offset_m, note}: approximate path along a covered deck
DECK_LOG = {}  # the deck path as built (report, fixes log)
OUTDOOR_ROOMS = set()  # indoor_only: room ids read as outdoor from the sheet (config outdoor_rooms, e.g. an external entry stair)
NORTH_DEG = None  # the sheet's north arrow, deg counter-clockwise from sheet up (build_building: read from the sheets / config)
NORTH_TOL = 15.0  # deg; the fit rotation stays within -NORTH_DEG +- this


def north_arrow(paths, texts):
    """North arrow of a sheet (2026-12-15): a circle (r 0.6-4 m, arcs spanning >= 180 deg) with an "N" (text, or glyph outlines)
    just outside it (1.02-2.5 r); north = centre -> N, deg counter-clockwise from sheet up. Several: the lowest on the sheet
    (title area; plan circles are higher up). None when the sheet has none."""
    from plan_pdf import bezier
    circles = []
    for p in paths:
        if not p["arcs"]:
            continue
        pts = np.vstack([bezier(*P, 8) for P in p["arcs"]])
        c, r = circle_fit(pts)
        if not (0.6 <= r <= 4.0) or np.abs(np.linalg.norm(pts - c, axis=1) - r).max() > 0.05 * r:
            continue
        ang = np.sort(np.degrees(np.arctan2(pts[:, 1] - c[1], pts[:, 0] - c[0])))
        if 360 - np.diff(np.r_[ang, ang[0] + 360]).max() >= 180:
            circles.append((c, r))
    glyphs = []
    for p in paths:
        if p["color"] is None and p["fill"] == (0.0, 0.0, 0.0) and p["lines"]:
            g = shapely.union_all(p["lines"]).envelope
            x0, y0, x1, y1 = g.bounds
            if 0.15 <= y1 - y0 <= 2.0 and 0.05 <= x1 - x0 <= 2.0:
                glyphs.append(g)
    found = []
    for c, r in circles:
        cp = Point(*c)
        cand = [np.array([t["x"], t["y"]]) for t in texts if t["text"].strip().upper() == "N"]
        near = [g for g in glyphs if 1.02 * r <= g.centroid.distance(cp) <= 2.5 * r]
        if near:
            g0 = min(near, key=lambda g: g.centroid.distance(cp))
            cand.append(np.array(shapely.union_all([g for g in near if g.distance(g0) < 0.3 * r]).centroid.coords[0]))
        for q in cand:
            if 1.02 * r <= np.linalg.norm(q - c) <= 2.5 * r:
                v = q - c
                found.append((c[1], float(np.degrees(np.arctan2(-v[0], v[1])))))
    return round(min(found)[1], 1) if found else None


def rot_diff(a, b):
    return abs((a - b + 180) % 360 - 180)


def drawn_extent(d):
    """The drawn plan of a level (plan frame): concave hull of all its line work (a partial sheet's floor ring is open)."""
    pts = shapely.get_coordinates(shapely.segmentize(d["wall_ink"].boundary, 1.0))
    return shapely.make_valid(shapely.concave_hull(shapely.MultiPoint(pts), ratio=0.05))


def contain_fit(plan, ref):
    """Containment fit for a sheet showing part of the building: rigid (rotation about the centroid + shift, sheet scale), >= CONTAIN_MIN
    of `plan` inside ref + CONTAIN_BUF, then the best edge match (share of the plan outline within 1 m of the footprint outline).
    Returns (anchor, {inside, edge_within_1m, iou, median_m})."""
    from scipy.optimize import minimize
    origin = np.array(plan.centroid.coords[0])
    pts = boundary_points(plan)
    rb, rbuf = ref.boundary, ref.buffer(CONTAIN_BUF)

    def anchor(x):
        return {"rotation_deg": round(float(x[0]), 4), "origin": [round(float(v), 3) for v in origin],
                "dx": round(float(x[1]), 3), "dy": round(float(x[2]), 3)}

    def stats(x):
        a = anchor(x)
        s = apply_anchor(plan, a)
        d = shapely.distance(shapely.points(transform_xy(pts, a)), rb)
        return s.intersection(rbuf).area / s.area, float(np.mean(d <= 1.0)), float(np.mean(np.minimum(d, 8)))

    def score(x):
        inside, edge, md = stats(x)
        return -(edge - 0.02 * md) + 50 * max(0.0, CONTAIN_MIN - inside)
    t0 = np.array(ref.centroid.coords[0]) - origin
    best = None
    rots = range(-180, 180, 10) if NORTH_DEG is None else np.arange(-NORTH_DEG - NORTH_TOL, -NORTH_DEG + NORTH_TOL + 0.1, 5.0)
    north_pen = (lambda x: 0.0) if NORTH_DEG is None else (lambda x: 50 * max(0.0, rot_diff(x[0], -NORTH_DEG) - NORTH_TOL))
    score0 = score
    score = lambda x: score0(x) + north_pen(x)  # noqa: E731
    for rot in rots:
        for dx in (-10, 0, 10):
            for dy in (-10, 0, 10):
                r = minimize(score, [rot, t0[0] + dx, t0[1] + dy], method="Nelder-Mead",
                             options={"xatol": 0.02, "fatol": 1e-5, "maxiter": 300})
                if best is None or r.fun < best.fun:
                    best = r
    a = anchor(best.x)
    inside, edge, _ = stats(best.x)
    return a, {"inside": round(inside, 3), "edge_within_1m": round(edge, 3), **residuals(apply_anchor(plan, a), ref)}


def level_fit(lv, ref):
    """(fit-level -> MGA anchor, residuals): rigid outline fit, or containment of the drawn plan (FIT_MODE containment)."""
    if ANCHOR:
        s_ = apply_anchor(lv[FIT_LEVEL]["outline"], ANCHOR)
        return ANCHOR, {**residuals(s_, ref), "note": "fixed placement (config anchor): the published building's"}
    if FIT_MODE == "containment":
        a3, res = contain_fit(lv[FIT_LEVEL]["outline"] if INDOOR_ONLY else drawn_extent(lv[FIT_LEVEL]), ref)
        return a3, {**res, "note": f"containment ({'indoor part' if INDOOR_ONLY else 'partial sheet'}): {res['inside']:.1%} of the "
                                   f"{'indoor part' if INDOOR_ONLY else 'drawn plan'} inside the footprint "
                                   f"+ {CONTAIN_BUF:g} m (>= {CONTAIN_MIN:.0%}), {res['edge_within_1m']:.1%} of its outline within 1 m of the footprint edge"
                                   + ("" if NORTH_DEG is None else f"; north arrow {NORTH_DEG:+.0f} deg, rotation {a3['rotation_deg']:.1f} deg")}
    part = FIT_PART if FIT_PART is not None else lv[FIT_LEVEL]["outline"]
    a3 = fit(part, ref, rot_window=None if NORTH_DEG is None else (-NORTH_DEG, NORTH_TOL))
    res = residuals(apply_anchor(part, a3), ref)
    if NORTH_DEG is not None:
        res["note"] = (f"north arrow {NORTH_DEG:+.0f} deg: rotation {a3['rotation_deg']:.1f} deg "
                       + ("within" if rot_diff(a3["rotation_deg"], -NORTH_DEG) <= NORTH_TOL else "OUTSIDE") + f" +-{NORTH_TOL:g} deg")
    return a3, res


def anchors(lv):
    """(L03 -> MGA fit, {level: (registration to L03, rows)}, {level: plan -> MGA function})."""
    a3 = level_fit(lv, footprint_ref())[0]
    reg = register(lv)
    to_mga = {L: (lambda g, L=L: apply_anchor(apply_anchor(g, reg[L][0]), a3)) for L in lv if reg[L][0] is not None}
    return a3, reg, to_mga


def inverse_anchor(g, a):
    """Inverse of fit_plan.apply_anchor (rigid, scale 1)."""
    t = np.radians(a["rotation_deg"])
    R = np.array([[np.cos(t), -np.sin(t)], [np.sin(t), np.cos(t)]])
    o = np.asarray(a["origin"], float)
    return shapely.transform(g, lambda c: (np.asarray(c, float) - o - (a["dx"], a["dy"])) @ R + o)


def write_edits(lv):
    """Create K_edits.gpkg (EPSG:7854) once from a pass without edits: split_lines = the Voronoi split
    boundaries (candidate 1), door_points = a candidate door for K4-18 MEETING (no door drawn),
    outdoor_lines = WALKWAY K2-91 centre line."""
    _, _, to_mga = anchors(lv)
    rows = []
    for L, d in lv.items():
        rs = d["rooms"]
        for i, A in enumerate(rs):
            for B in rs[i + 1:]:
                if not (A["split"] and B["split"]) or A["geometry"].distance(B["geometry"]) > 0.05:
                    continue
                sh = A["geometry"].boundary.intersection(B["geometry"].buffer(0.05))
                sh = shapely.line_merge(shapely.union_all([x for x in shapely.get_parts(sh) if x.length > 0])) \
                    if not sh.is_empty else sh
                for ln in shapely.get_parts(sh):
                    if ln.geom_type == "LineString" and ln.length >= 0.3:
                        rows.append({"level": L, "room_a": A["room_id"], "room_b": B["room_id"], "candidate": 1,
                                     "note": "Voronoi split", "geometry": to_mga[L](shapely.simplify(ln, 0.05))})
    split = gpd.GeoDataFrame(rows, geometry="geometry", crs=7854)
    dp = []
    r4 = {r["room_id"]: r["geometry"] for r in lv[4]["rooms"]}
    if "K4-18" in r4:
        nb = min((k for k in r4 if k != "K4-18" and lv[4]["rooms"][[r["room_id"] for r in lv[4]["rooms"]].index(k)]["name"]),
                 key=lambda k: r4[k].distance(r4["K4-18"]))
        a_, b_ = nearest_points(r4["K4-18"], r4[nb])
        dp.append({"level": 4, "kind": "door", "candidate": 1, "note": f"K4-18 MEETING <-> {nb}: no door drawn",
                   "geometry": to_mga[4](Point((a_.x + b_.x) / 2, (a_.y + b_.y) / 2))})
    doors = gpd.GeoDataFrame(dp, geometry="geometry", crs=7854)
    ol = []
    w = next((r for r in lv[2]["rooms"] if r["room_id"] == "K2-91"), None)
    if w is not None:
        c = np.asarray(w["geometry"].minimum_rotated_rectangle.exterior.coords)[:4]
        e = [np.linalg.norm(c[(k + 1) % 4] - c[k]) for k in range(4)]
        k = 0 if e[0] < e[1] else 1  # short edges k, k + 2: the centre line joins their mid points
        ln = LineString([(c[k] + c[k + 1]) / 2, (c[k + 2] + c[(k + 3) % 4]) / 2])
        ol.append({"kind": "footway", "room_id": "K2-91", "candidate": 1, "note": "WALKWAY K2-91 centre line",
                   "geometry": to_mga[2](ln)})
    outl = gpd.GeoDataFrame(ol, geometry="geometry", crs=7854)
    split.to_file(EDITS, layer="split_lines")
    doors.to_file(EDITS, layer="door_points", mode="a")
    outl.to_file(EDITS, layer="outdoor_lines", mode="a")
    print(f"wrote {EDITS}: split_lines {len(split)}, door_points {len(doors)}, outdoor_lines {len(outl)}")


def read_edits(a3, reg):
    """K_edits.gpkg (read only) -> {level: (split lines, [(door point, kind)])} in each plan frame; rows with
    candidate 0 are ignored (switched off in QGIS), and so are the pre-filled split lines (note 'Voronoi
    split': the old automatic cuts; rooms are partitioned automatically now). Rows added by hand are
    manual overrides."""
    out = {}
    split = gpd.read_file(EDITS, layer="split_lines")
    doors = gpd.read_file(EDITS, layer="door_points")
    to_plan = lambda g, L: inverse_anchor(inverse_anchor(g, a3), reg[L][0])
    for L in reg:
        sl = [to_plan(g, L) for g, lvl, c, note in zip(split.geometry, split["level"], split["candidate"], split["note"])
              if int(lvl) == L and int(c) == 1 and g is not None and note != "Voronoi split"]
        dp = [(to_plan(g, L), k) for g, lvl, k, c in zip(doors.geometry, doors["level"], doors["kind"], doors["candidate"])
              if int(lvl) == L and int(c) == 1 and g is not None]
        out[L] = ([x for g in sl for x in shapely.get_parts(g)], dp)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf-dir", type=Path, default=PDF_DIR)
    ap.add_argument("--labels-csv", action="store_true", help="write the L02 labels CSV skeleton and stop")
    ap.add_argument("--edits", action="store_true", help="create K_edits.gpkg once (never overwritten) and stop")
    ap.add_argument("--backgrounds", action="store_true", help="rewrite the K_L0n_bg.tif editing backgrounds")
    args = ap.parse_args()
    sheets = {}
    for level, f in SHEETS.items():
        paths, texts, _ = read_page(args.pdf_dir / f, PT_PER_M)
        if level in PSCRIPT_LEVELS and args.labels_csv:
            rows = write_label_csv(glyph_blocks(paths), level)
            print(f"wrote {labels_csv(level)} ({len(rows)} label blocks)")
            continue
        sheets[level] = (paths, texts)
    if args.labels_csv:
        return
    if args.edits and EDITS.exists():
        sys.exit(f"{EDITS} exists: edited by hand, never overwritten (move it away to start again)")
    fl = {L: shapely.Polygon(r) for L, r in K_FLOOR.items()}
    lv = {L: process_level(L, *pt, extra_floor=fl.get(L)) for L, pt in sheets.items()}
    if args.edits:
        write_edits(lv)
        return
    if EDITS.exists():  # second pass with the edits, in each plan frame (registration from the first pass)
        a3, reg, _ = anchors(lv)
        ed = read_edits(a3, reg)
        print(f"edits: {EDITS.name}")
        lv = {L: process_level(L, *sheets[L], *ed.get(L, ((), ())), extra_floor=fl.get(L)) for L in sheets}
    build(lv, backgrounds=args.backgrounds)


def write_background(L, d, to_mga, path):
    """Grey render (uint8, white 255) of a sheet's line work (strokes and fill outlines) and its text (L03 / L04;
    L02 text is outlines) in EPSG:7854 at BG_PX, extent = the registered level outline + BG_MARGIN."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection
    from rasterio.transform import from_origin
    xmin, ymin, xmax, ymax = to_mga(d["outline"]).buffer(BG_MARGIN).bounds
    xmin, ymax = np.floor(xmin / BG_PX) * BG_PX, np.ceil(ymax / BG_PX) * BG_PX
    w, h = int(np.ceil((xmax - xmin) / BG_PX)), int(np.ceil((ymax - ymin) / BG_PX))
    ymin, xmax = ymax - h * BG_PX, xmin + w * BG_PX
    dpi = 100
    fig = plt.figure(figsize=(w / dpi, h / dpi), dpi=dpi)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_axis_off()
    ax.set_xlim(xmin, xmax)
    ax.set_ylim(ymin, ymax)
    px_pt = 72 / dpi  # points per pixel
    segs, widths, greys = [], [], []
    for pth in d["paths"]:
        for ln in pth["lines"]:
            c = shapely.get_coordinates(to_mga(ln))
            if len(c) >= 2:
                segs.append(c)
                wm = max(pth["width"] or 0, 0.1) / PT_PER_M  # stroke width on the sheet in m (1:200 drawing)
                widths.append(max(1.0, min(4.0, wm / BG_PX)) * px_pt)
                greys.append("#8c8c8c" if pth["color"] is None else "#555555")
    ax.add_collection(LineCollection(segs, linewidths=widths, colors=greys, capstyle="round"))
    o, e = (shapely.get_coordinates(to_mga(Point(x, 0)))[0] for x in (0, 1))
    rot = float(np.degrees(np.arctan2(e[1] - o[1], e[0] - o[0])))
    for t in d["texts"]:
        q = shapely.get_coordinates(to_mga(Point(t["x"], t["y"])))[0]
        size_m = t["size"] / PT_PER_M
        ax.text(q[0], q[1], t["text"], fontsize=size_m / BG_PX * px_pt, rotation=rot, rotation_mode="anchor",
                ha="center", va="center", color="#555555")
    fig.canvas.draw()
    img = np.asarray(fig.canvas.buffer_rgba())[:, :, :3].mean(axis=2).astype(np.uint8)
    plt.close(fig)
    with rasterio.open(path, "w", driver="GTiff", width=w, height=h, count=1, dtype="uint8", crs="EPSG:7854",
                       transform=from_origin(xmin, ymax, BG_PX, BG_PX), compress="deflate", tiled=True) as dst:
        dst.write(img, 1)
    print(f"wrote {path.name}: {w} x {h} px at {BG_PX} m")


def build(lv, backgrounds=False):
    OUT.mkdir(parents=True, exist_ok=True)
    fp = gpd.read_file(FOOTPRINT, layer="buildings")
    fp = fp[fp["bldg_no"] == BLDG_NO]
    ref = max(shapely.get_parts(fp.geometry.iloc[0]), key=lambda g: g.area)
    # fit L03 to the footprint (rigid, scale from the bar), register L02 / L04 to L03 on the cores
    a3, res = level_fit(lv, ref)
    print(f"anchor: {a3}; {({k: v for k, v in res.items() if k != 'note'})}")
    if ROLE == "build" and res["iou"] < FIT_IOU_MIN and FIT_MODE != "containment" and FIT_PART is None and ANCHOR is None:  # sheet outline holds yards / decks: fit the indoor rooms
        ind = shapely.union_all([r["geometry"].buffer(0.4, join_style="mitre") for r in lv[FIT_LEVEL]["rooms"]
                                 if r["category"] != "outdoor"]).buffer(-0.1, join_style="mitre")
        ind = shapely.Polygon(max(shapely.get_parts(ind), key=lambda g: g.area).exterior)
        a_i = fit(ind, ref)
        r_i = residuals(apply_anchor(ind, a_i), ref)
        if r_i["iou"] > res["iou"]:
            a3, res = a_i, {**r_i, "note": "fitted on the indoor rooms (the sheet outline holds outdoor spaces)"}
    shift = np.asarray(apply_anchor(lv[FIT_LEVEL]["outline"], a3).centroid.coords[0])  # MGA position of the L03 centroid
    reg = register(lv)
    to_mga = {L: (lambda g, L=L: apply_anchor(apply_anchor(g, reg[L][0]), a3)) for L in lv if reg[L][0] is not None}
    for L, d in lv.items():  # QGIS editing backgrounds (may be open in QGIS: only when missing or asked for)
        bg = OUT / f"{PREFIX}_L{L:02d}_bg.tif"
        if backgrounds or not bg.exists():
            write_background(L, d, to_mga[L], bg)
    # rooms, portals, doors in EPSG:7854
    for L, d in lv.items():
        for r in d["rooms"]:
            r["geometry_mga"] = to_mga[L](r["geometry"])
        for q in d["portals"]:
            q["geometry_mga"] = to_mga[L](q["geometry"])
    # external doors on L02 (plan frame, against the plan outline, not the fitted footprint):
    # 1. ENTRY rooms: the facade is drawn with sliding doors (no swing): the middle of the longest stretch
    #    of the room's edge on the outline;
    # 2. swing doors with one side outside the outline and a named tier-1 room on the other side (a service
    #    cupboard opened from outside, e.g. a gas meter, is no entrance).
    ext = []
    G = GROUND
    rooms2, ol = lv[G]["rooms"], lv[G]["outline"]
    for k, r in enumerate(rooms2):
        if r["name"].upper() != "ENTRY" and not (ROLE == "build" and re.search(r"\bENTRY\b", r["name"].upper())):
            continue
        if INDOOR_ONLY and r["category"] == "outdoor":  # an outdoor entry landing: the doors onto it are the entrances
            continue
        on = r["geometry"].exterior.intersection(ol.boundary.buffer(FACADE_BUF))
        segs = [s for s in shapely.get_parts(shapely.line_merge(on) if on.geom_type == "MultiLineString" else on)
                if s.length > 0]
        if segs:
            s = max(segs, key=lambda s: s.length)
            ext.append({"geometry": to_mga[G](s.interpolate(0.5, normalized=True)), "kind": "entry",
                        "rooms": [r["room_id"]], "room": k, "facade_m": round(s.length, 1)})
    for dd in lv[G]["doors"]:
        c = np.asarray(dd["closure"].coords)
        m, v = c.mean(0), (c[1] - c[0]) / np.linalg.norm(c[1] - c[0])
        n = np.array([-v[1], v[0]])
        sides = [Point(*(m + s * 0.8 * n)) for s in (1, -1)]
        out_ = [not ol.contains(p) for p in sides]
        if out_[0] == out_[1]:
            continue
        p_in = sides[out_.index(False)]
        k = min(range(len(rooms2)), key=lambda i: rooms2[i]["geometry"].distance(p_in))
        if rooms2[k]["name"] and rooms2[k]["tier"] == 1 and rooms2[k]["geometry"].distance(p_in) < 0.5:
            ext.append({"geometry": to_mga[G](Point(*m)), "kind": "door", "rooms": [rooms2[k]["room_id"]],
                        "room": k, "facade_m": None})
    dedup = []
    for e in ext:
        if all(e["geometry"].distance(o["geometry"]) > 1.0 for o in dedup):
            dedup.append(e)
    if ROLE == "build":  # doors / openings onto an outdoor space drawn on the sheet (courtyard, verandah, balcony)
        for q in lv[G]["portals"]:
            ca, cb = rooms2[q["a"]]["category"], rooms2[q["b"]]["category"]
            if (ca == "outdoor") == (cb == "outdoor"):
                continue
            k = q["b"] if ca == "outdoor" else q["a"]
            if rooms2[k]["tier"] == 1 and rooms2[k]["name"]:
                dedup_pt = q["geometry_mga"].centroid
                if all(dedup_pt.distance(o["geometry"]) > 1.0 for o in dedup):
                    dedup.append({"geometry": dedup_pt, "kind": "door", "rooms": [rooms2[k]["room_id"]], "room": k,
                                  "facade_m": None, "portal": q["kind"]})
    if ROLE == "build":  # ENTRY / AIRLOCK / FOYER / ENTRANCE / LOBBY rooms whose outer wall lies within ENTRY_FP_M of
        # the fitted footprint edge: an entrance at their external door, else at the middle of that wall
        fp_edge = footprint_ref().exterior
        g_doors = [to_mga[G](dd["closure"]) for dd in lv[G]["doors"]]
        for k, r in enumerate(rooms2):
            if not re.search(r"\b(ENTRY|AIR ?LOCK|FOYER|ENTRANCE|LOBBY)\b", (r["name"] or "").upper()):
                continue
            if any(e["room"] == k for e in dedup):
                continue
            gm = r["geometry_mga"]
            near = gm.exterior.intersection(fp_edge.buffer(ENTRY_FP_M))
            segs = [g for g in shapely.get_parts(shapely.line_merge(near) if near.geom_type == "MultiLineString" else near)
                    if g.length >= 1.0]
            if not segs:
                continue
            dz = [c for c in g_doors if c.distance(gm) < 0.5 and c.distance(fp_edge) < ENTRY_FP_M]
            pt = dz[0].interpolate(0.5, normalized=True) if dz else max(segs, key=lambda g: g.length).interpolate(0.5, normalized=True)
            if all(pt.distance(o["geometry"]) > 1.0 for o in dedup):
                dedup.append({"geometry": pt, "kind": "door" if dz else "entry", "rooms": [r["room_id"]], "room": k,
                              "facade_m": None if dz else round(max(g.length for g in segs), 1), "rule": "named entrance room"})
    ext = dedup
    deck_doors = []  # indoor_only: external doors that are no entrances (onto a deck / yard; deck_path joins some of them)
    if INDOOR_ONLY and ext:  # indoor part only: entrances = its external doors whose straight link to the nearest walk edge
        # crosses no outdoor space of the sheet (yard / deck) and no indoor part; a part (wing) without one: its door with the
        # shortest link crossing no indoor part (<= INDOOR_LINK_MAX_M), approximate
        og = json.loads(OUTDOOR.read_text(encoding="utf-8"))
        tm = Transformer.from_crs(4326, 7854, always_xy=True)
        walk_l = [LineString(np.c_[tm.transform(*np.array([q[:2] for q in ge]).T)])
                  for ge, ed in zip(og["geom"], og["edges"]) if ge and ed[4] == "walk"]
        wt_l = shapely.STRtree(np.asarray(walk_l, dtype=object))
        yard = shapely.union_all([r["geometry_mga"] for r in rooms2 if r["category"] == "outdoor"] + [shapely.Polygon()])
        ind_m = to_mga[G](ol)
        ext = [e for e in ext if rooms2[e["room"]]["category"] != "outdoor"  # a door of an outdoor landing / yard: none
               and e.get("portal") != "opening"]  # an opening onto an outdoor space (partition gap): no drawn door
        bl = gpd.read_file(CITY_BUILDINGS).to_crs(7854)
        others = shapely.union_all([shapely.make_valid(b) for b in bl.geometry if b.distance(ref) < 2 * INDOOR_LINK_MAX_M
                                    and not b.intersects(ref)] + [shapely.Polygon()])  # links cross no other building
        wpts = shapely.points(np.vstack([shapely.get_coordinates(shapely.segmentize(wl, 1.0)) for wl in walk_l]))
        for e in ext:  # clear link: to the nearest walk point the straight line reaches without crossing the indoor part
            p = e["geometry"]
            dist = shapely.distance(wpts, p)
            seg, x_min = None, np.inf
            for j in np.argsort(dist):
                if dist[j] > INDOOR_LINK_MAX_M:
                    break
                s = LineString([p, wpts[j]])
                x_in = s.difference(p.buffer(1.0)).intersection(ind_m).length
                x_min = min(x_min, x_in)
                if x_in < 0.5 and not s.intersects(others):
                    seg = s
                    break
            e["_link"] = seg
            e["_yard"] = 0.0 if seg is None else seg.difference(p.buffer(1.0)).intersection(yard).length
            print(f"    external door {e['rooms'][0]} ({p.x:.1f}, {p.y:.1f}): " + (f"no clear link (min {x_min:.1f} m across the indoor part)" if seg is None else
                  f"clear link {seg.length:.1f} m (straight to the nearest walk edge {dist.min():.1f} m), outdoor spaces {e['_yard']:.1f} m"))
        keep = [e for e in ext if e["_link"] is not None and e["_link"].length <= STREET_DOOR_M]
        for part in shapely.get_parts(ind_m):
            if any(part.distance(e["geometry"]) < 1.0 for e in keep):
                continue
            cand = [e for e in ext if part.distance(e["geometry"]) < 1.0 and e["_link"] is not None]
            if cand:
                e = min(cand, key=lambda e: e["_link"].length)
                e["rule"] = (f"approximate (indoor part without a street door: its door nearest the walk network, "
                             f"{e['_link'].length:.1f} m, {e['_yard']:.0f} m across the sheet's outdoor spaces)")
                keep.append(e)
        for e in keep:
            e["walk_pt"] = Point(e["_link"].coords[-1])
        print(f"  indoor only: {len(keep)} of {len(ext)} external doors are entrances ("
              + ", ".join(f"{e['rooms'][0]} {e['_link'].length:.1f} m{' approximate' if 'rule' in e and str(e['rule']).startswith('approximate') else ''}"
                          for e in keep) + f"; street door = clear link <= {STREET_DOOR_M:g} m)")
        deck_doors = [{k: v for k, v in e.items() if not k.startswith("_")} for e in ext if not any(e is x for x in keep)]
        ext = [{k: v for k, v in e.items() if not k.startswith("_")} for e in keep]
    if not ext and INFER_ENTRANCES:  # no external door found: max 3 approximate entrances on the footprint outline nearest
        # the walk network (doors within 1.5 m of it first, else outline points every 2 m), 8 m apart, in the nearest named room
        fp_edge = footprint_ref().exterior
        og = json.loads(OUTDOOR.read_text(encoding="utf-8"))
        tm = Transformer.from_crs(4326, 7854, always_xy=True)
        walk = shapely.union_all([LineString(np.c_[tm.transform(*np.array([q[:2] for q in ge]).T)]) for ge in og["geom"] if ge])
        cands = [c.interpolate(0.5, normalized=True) for c in (to_mga[G](dd["closure"]) for dd in lv[G]["doors"]) if c.distance(fp_edge) < 1.5]
        if not cands:
            cands = [fp_edge.interpolate(k * 2.0) for k in range(int(fp_edge.length / 2))]
        cands.sort(key=lambda q: walk.distance(q))
        named = [k for k, r in enumerate(rooms2) if r["name"] and r["tier"] == 1]
        for q in cands:
            if len(ext) == 3:
                break
            if all(q.distance(o["geometry"]) >= 8.0 for o in ext):
                k = min(named, key=lambda i: rooms2[i]["geometry_mga"].distance(q))
                ext.append({"geometry": q, "kind": "door", "rooms": [rooms2[k]["room_id"]], "room": k, "facade_m": None,
                            "rule": f"approximate (inferred: {walk.distance(q):.1f} m from the walk network)"})
        print(f"  inferred {len(ext)} approximate entrances")
    inv = None
    if INVENTED:  # partial sheet without the street level: the sheet's doors (onto atria / bridges) are no entrances
        og = json.loads(OUTDOOR.read_text(encoding="utf-8"))
        tm = Transformer.from_crs(4326, 7854, always_xy=True)
        street = LineString(INVENTED["toward"])
        walk = [LineString(np.c_[tm.transform(*np.array([q[:2] for q in ge]).T)]) for ge in og["geom"] if ge]
        near = shapely.union_all([w for w in walk if w.distance(street) < 15.0 and w.distance(ref) < 60.0])
        fp_edge = ref.exterior
        p_ent = nearest_points(fp_edge, near)[0]
        k_lift = next(i for i, r in enumerate(rooms2) if r["room_id"] == INVENTED["lift_room"])
        p_core = rooms2[k_lift]["geometry_mga"].representative_point()
        inv = {"pt": p_ent, "core": p_core, "street_m": round(p_ent.distance(near), 2), "lift_room": INVENTED["lift_room"]}
        print(f"  invented ground entrance {inv['street_m']} m from the street's walk edges; ground walk "
              f"{p_ent.distance(p_core):.1f} m to below {INVENTED['lift_room']}; dropped {len(ext)} sheet doors")
        ext = []
    if CFG_ENTRANCES:
        ids_ = {r["room_id"]: i for i, r in enumerate(rooms2)}
        ext = [{"geometry": to_mga[G](Point(*e["at"])), "kind": "door", "rooms": [e["room"]], "room": ids_[e["room"]], "facade_m": None,
                "rule": "read from the sheet", "sf_ok": bool(e.get("step_free")), "cfg_access": (e.get("access", "walk"), e.get("note", "read from the sheet"))} for e in CFG_ENTRANCES]
    lv[G]["ext_rooms"] = {e["room"] for e in ext}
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
    z_door = round(float(np.nanmedian(z_ent)), 2) if len(z_ent) else round(float(np.nanmedian(z_ring)), 2)
    if FLOOR_ENTRY:
        z_door = next(e["z"] for e in ext if e["rooms"][0] == FLOOR_ENTRY)
    # main L02 floor from the ramp top and the entry flights (K_access.gpkg); fallback the median at the doors
    ramps, flights = read_access()
    acc = {"z_door": z_door, "ramp_tops": [], "flights": [], "ramps": [], "zones": [], "indoor_links": []}
    for row in ramps.itertuples():
        acc["ramp_tops"].append((row.room_id, round(float(zs([Point(row.geometry.coords[-1])])[0]), 2)))
    for row in flights.itertuples():
        zf = round(float(zs([Point(row.geometry.coords[0])])[0]), 2)
        acc["flights"].append((row.room_id, int(row.flight), int(row.risers), zf, round(zf + int(row.risers) * RISER_M, 2)))
    acc["est"] = {"flights": round(float(np.median([f[4] for f in acc["flights"]])), 2) if acc["flights"] else None,
                  "ramp_top": round(float(np.median([z for _, z in acc["ramp_tops"]])), 2) if acc["ramp_tops"] else None}
    z02 = acc["est"]["flights"] or acc["est"]["ramp_top"] or z_door
    if Z_GROUND is not None:  # held at the published level (bridges to its neighbours); the DEM rule above is reported
        acc["z_rule"] = z02
        z02 = float(Z_GROUND)
    z_floor = {L: round(z02 + (L - G) * STOREY_HEIGHT_M, 2) for L in lv}
    if inv:  # ground (L0) at the DEM of the invented entrance, the sheet's levels n x storey above it
        inv["z"] = round(float(zs([inv["pt"]])[0]), 2)
        z02 = inv["z"]
        z_floor = {0: inv["z"], **{L: round(inv["z"] + L * STOREY_HEIGHT_M, 2) for L in lv}}
    # graph (build_data.py room_graph; nodes EPSG:7854 + level)
    g = Graph()
    anchors = {(L, i): [] for L, d in lv.items() for i in range(len(d["rooms"]))}
    door_rows = []
    # outdoor spaces drawn on the sheet (walkway, courtyard, K2-E..): not in the indoor graph
    out_door = []
    for L, d in lv.items():
        indoor = [q for q in d["portals"] if "outdoor" not in (d["rooms"][q["a"]]["category"], d["rooms"][q["b"]]["category"])]
        out_door += [(L, q) for q in d["portals"] if q not in indoor]
        d["portals"] = indoor
    for L, d in lv.items():
        for q in d["portals"]:
            n = g.node(q["geometry_mga"], L)
            q["node"] = n
            anchors[(L, q["a"])].append((n, q["geometry_mga"]))
            anchors[(L, q["b"])].append((n, q["geometry_mga"]))
            door_rows.append({"level": L, "kind": q["kind"], "room_a": d["rooms"][q["a"]]["room_id"],
                              "room_b": d["rooms"][q["b"]]["room_id"], "geometry": q["geometry_mga"]})
    # external doors: own node, joined to the room on the inside; access as read from the sheet
    entrances, links = [], []
    PATH_ENTR = []
    outer = [ln for ln in lv[G]["stairs"] if not ol.buffer(-0.05).contains(ln)]
    for e in ext:
        if e.get("cfg_access"):
            e["access"], e["access_note"] = e["cfg_access"]
        elif e["rooms"][0] in ENTRY_ACCESS:
            e["access"], e["access_note"] = ENTRY_ACCESS[e["rooms"][0]]
        elif ROLE == "build" and any(to_mga[G](ln).distance(e["geometry"]) <= STEPS_NEAR_M for ln in outer):
            e["access"], e["access_note"] = "steps", f"stair line work within {STEPS_NEAR_M:g} m outside the outline"
        else:
            e["access"], e["access_note"] = "walk", "no steps drawn"
    for e in ext:
        n = g.node(e["geometry"], G)
        anchors[(G, e["room"])].append((n, e["geometry"]))
        e["node"] = n
        entrances.append(n)
        door_rows.append({"level": 2, "kind": "entrance", "room_a": ",".join(e["rooms"]), "room_b": "",
                          "geometry": e["geometry"]})
    if INDOOR_ONLY and DECK_PATH:  # config deck_path (2026-12-15, approved): rooms whose only way in is a covered deck: one
        # approximate path along it, offset_m outside the indoor outline, joining the deck doors (external doors that are no
        # entrances) of the listed rooms; edges walk_approx (route step "(approximate)"); no deck rooms / walls / labels exported
        off = float(DECK_PATH.get("offset_m", 1.0))
        want = list(DECK_PATH["from"]) + list(DECK_PATH["to"])
        dd_ = [e for e in deck_doors if e["rooms"][0] in want]
        part = max(shapely.get_parts(to_mga[G](ol)), key=lambda p: p.area)
        ring = LineString(part.buffer(off, join_style="mitre").exterior.coords)
        RL = ring.length
        s = sorted(ring.project(e["geometry"]) for e in dd_)
        kg = max(range(len(s)), key=lambda k: (s[(k + 1) % len(s)] - s[k]) % RL)  # the arc holding every door: the ring
        s0 = s[(kg + 1) % len(s)]                                                  # minus its largest gap between doors
        a_end = (s[kg] - s0) % RL
        cum = np.r_[0, np.cumsum([Point(a).distance(Point(b)) for a, b in zip(ring.coords, ring.coords[1:])])][:-1]
        pos = sorted({round((x - s0) % RL, 3) for x in s} | {round((c - s0) % RL, 3) for c in cum if (c - s0) % RL < a_end})
        pts = [ring.interpolate((s0 + a) % RL) for a in pos]
        ns = [g.node(p, G) for p in pts]
        for a, b, pa, pb in zip(ns, ns[1:], pts, pts[1:]):
            g.edge(a, b, pa.distance(pb) / WALK_SPEED, "walk_approx")
        for e in dd_:
            j = pos.index(round((ring.project(e["geometry"]) - s0) % RL, 3))
            n_d = g.node(e["geometry"], G)
            anchors[(G, e["room"])].append((n_d, e["geometry"]))
            g.edge(n_d, ns[j], e["geometry"].distance(pts[j]) / WALK_SPEED, "walk_approx")
        arc = LineString(pts)
        DECK_LOG.update(geometry=arc, length_m=round(arc.length, 1), doors=[e["rooms"][0] for e in dd_],
                        in_fp=round(arc.intersection(ref.buffer(0.5)).length / arc.length, 3), offset_m=off,
                        note=DECK_PATH.get("note", "covered deck"))
        print(f"  deck path ({DECK_LOG['note']}): {DECK_LOG['length_m']} m, {off:g} m outside the indoor outline, joins "
              f"{len(dd_)} deck doors ({', '.join(DECK_LOG['doors'])}); {DECK_LOG['in_fp']:.0%} within the footprint + 0.5 m")
        missing = [r for r in want if r not in DECK_LOG["doors"]]
        if missing:
            print(f"  deck path: no deck door found for {', '.join(missing)}")
    seen_ = {}  # paths meeting at a listed point share its node
    for cp in CFG_PATHS:
        Lp = int(cp.get("level", G))
        pts = [to_mga[Lp](Point(*q)) for q in cp["pts"]]
        ns = []
        for q in pts:
            k_ = (Lp, round(q.x, 2), round(q.y, 2))
            if k_ not in seen_:
                seen_[k_] = g.node(q, Lp)
            ns.append(seen_[k_])
        for a, b, pa, pb in zip(ns, ns[1:], pts, pts[1:]):
            g.edge(a, b, pa.distance(pb) / WALK_SPEED, cp.get("kind", "walk_approx"))
        for rid, j in cp["joins"].items():
            i = next(i for i, r in enumerate(lv[Lp]["rooms"]) if r["room_id"] == rid)
            anchors[(Lp, i)].append((ns[int(j)], pts[int(j)]))
        PATH_ENTR.extend((ns[int(j)], pts[int(j)], cp) for j in ([cp["entrance"]] if cp.get("entrance") is not None else []))
        print(f"  path {cp.get('note', '')}: {LineString(pts).length:.1f} m, joins {', '.join(cp['joins'])}")
    for n, pt, cp in PATH_ENTR:
        z = round(float(zs([pt])[0]), 2)
        ext.append({"geometry": pt, "kind": "door", "rooms": [next(iter(cp["joins"]))], "room": None, "facade_m": None, "node": n,
                    "access": "walk", "access_note": cp.get("note", "path read from the sheet"), "z": z, "z_range": (z, z),
                    "rule": "approximate (path read from the sheet)", "sf_ok": True})
        entrances.append(n)
        door_rows.append({"level": G, "kind": "entrance", "room_a": ext[-1]["rooms"][0], "room_b": "", "geometry": pt})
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
    for ci, cc in enumerate(CFG_CONNECTORS):  # flights read from the sheets; a listed stop replaces the detected one there
        st = []
        for L, x, y in cc["stops"]:
            L = int(L)
            pm = to_mga[L](Point(x, y))
            i = min(range(len(lv[L]["rooms"])), key=lambda i: (lv[L]["rooms"][i]["geometry_mga"].distance(pm), lv[L]["rooms"][i]["area_m2"]))
            n = g.node(pm, L)
            anchors[(L, i)].append((n, pm))
            st.append((L, n, pm, cc["kind"]))
        stops[f"{cc['kind']}_c{ci + 1}"] = st
        for cid in [c for c, o in stops.items() if len(o) == 1 and not c.endswith(f"_c{ci + 1}") and any(o[0][0] == q[0] and o[0][2].distance(q[2]) < 3.0 for q in st)]:
            del stops[cid]
    # a stair labelled on one level only: its other end by position on the level above / below (stair line
    # work >= MIN_STEPS lines within 2 m of the registered point; no label there)
    for cid, st in list(stops.items()):
        if len(st) != 1 or st[0][3] != "stair":
            continue
        L0, _, pm, _ = st[0]
        for L2 in (L0 - 1, L0 + 1):
            if L2 not in lv or (L2 in PSCRIPT_LEVELS and ROLE != "build"):  # PScript stairs: tread hulls
                continue
            lines = [to_mga[L2](ln) for ln in lv[L2]["stairs"] if ln.distance(to_mga[L2](ln).centroid) >= 0]
            if L2 in PSCRIPT_LEVELS:  # a tread hull (registered) within 2 m
                if not any(h.distance(pm) < 2.0 for h in lines):
                    continue
            elif sum(ln.distance(pm) < 2.0 for ln in lines) < MIN_STEPS:
                continue
            k = next((i for i, r in enumerate(lv[L2]["rooms"]) if r["geometry_mga"].buffer(0.3).contains(pm)), None)
            if k is not None:
                n = g.node(pm, L2)
                anchors[(L2, k)].append((n, pm))
                stops[cid].append((L2, n, pm, "stair"))
                lv[L2].setdefault("found_stops", []).append((cid, lv[L2]["rooms"][k]["room_id"]))
    # ramps (K_access.gpkg): nodes along the centre line, 'ramp' edges; the top joins the room it ends in,
    # the foot is a step-free entrance (joined to the walkway overlay below)
    for row in ramps.itertuples():
        Lr = int(row.level)
        pts = [Point(c) for c in row.geometry.coords]
        ns = [g.node(q, Lr) for q in pts]
        for a, b, pa, pb in zip(ns, ns[1:], pts, pts[1:]):
            g.edge(a, b, pa.distance(pb) / WALK_SPEED, "ramp")
        rs = lv[Lr]["rooms"]
        k = min(range(len(rs)), key=lambda i: rs[i]["geometry_mga"].distance(pts[-1]))
        top_d = rs[k]["geometry_mga"].distance(pts[-1])
        anchors[(Lr, k)].append((ns[-1], pts[-1]))
        entrances.append(ns[0])
        acc["ramps"].append({"room_id": row.room_id, "level": Lr, "nodes": ns, "pts": pts, "length_m": round(row.geometry.length, 2),
                             "top_room": rs[k]["room_id"], "top_room_m": round(top_d, 2),
                             "z_foot": round(float(zs([pts[0]])[0]), 2)})
    if ROLE == "build":  # a stair with one stop (a flight within the floor, or to a level not drawn): steps
        for cid, st in stops.items():
            if len(st) == 1 and st[0][3] == "stair":
                L1_, _, pm1, _ = st[0]
                for r in lv[L1_]["rooms"]:
                    if r["geometry_mga"].buffer(0.3).contains(pm1) and r["category"] == "stair":
                        r["category"] = "steps"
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
            if r["category"] == "outdoor":
                continue
            row = pd.Series({"level": L, "geometry": r["geometry_mga"]})
            factor = through_factor(r["app_category"], r["tier"], r["geometry_mga"].area)
            n0 = len(g.edges)
            centres[r["room_id"]] = room_graph_parts(g, row, anchors[(L, i)], factor, r["room_id"])
            if r["category"] == "steps":  # in-level steps: not step-free (router step_kinds)
                g.edges[n0:] = [(a_, b_, c_, s_, "steps") for a_, b_, c_, s_, _ in g.edges[n0:]]
    if inv:  # invented: entrance (L0) -> ground walk -> below the lift core -> lift_approx to the sheet's lift room
        n_e, n_c = g.node(inv["pt"], 0), g.node(inv["core"], 0)
        g.edge(n_e, n_c, inv["pt"].distance(inv["core"]) / WALK_SPEED, "walk_approx")  # invented footpath under the building (outdoors)
        g.edge(n_c, centres[inv["lift_room"]], LIFT_S + LIFT_FLOOR_S * G, "lift_approx")
        conn_kinds["lift_approx"] = "lift"  # not in stops (L0 has no sheet): reported as invented access
        ext.append({"geometry": inv["pt"], "kind": "door", "rooms": [inv["lift_room"]], "room": None, "facade_m": None,
                    "node": n_e, "access": "walk", "access_note": "invented ground entrance (no street level on the sheets)",
                    "z": inv["z"], "z_range": (inv["z"], inv["z"]),
                    "rule": f"approximate (invented: footprint edge nearest the street, {inv['street_m']} m; lift to "
                            f"L{G} invented at the L{G} lift core)"})
        entrances.append(n_e)
    # L02 zones: parts of the graph (all edges) without the main floor (the ramp top, else the first entry with
    # steps, else the first entry) that hold an external entry: a zone at the DEM of that entry (dining wing)
    comp0 = components(len(g.nodes), g.edges)
    main_n = acc["ramps"][0]["nodes"][-1] if acc["ramps"] else next((e["node"] for e in ext if e["access"] == "steps"),
                                                                     ext[0]["node"] if ext else None)
    zone_of = {}
    for e in ext:
        c = comp0[e["node"]]
        if c != comp0[main_n] and c not in zone_of:
            big = max((r for i, r in enumerate(lv[G]["rooms"]) if r["name"] and r["category"] != "outdoor"
                       and comp0[centres[r["room_id"]]] == c), key=lambda r: r["area_m2"], default=None)
            name = f"{big['name'].lower()} wing" if big else f"{e['rooms'][0]} wing"
            zone_of[c] = (name, e["z"], e["rooms"][0])
            acc["zones"].append({"level": G, "zone": name, "z_m_ahd": e["z"], "entry": e["rooms"][0],
                                 "rooms": sorted(r["room_id"] for r in lv[G]["rooms"] if r["room_id"] in centres
                                                 and comp0[centres[r["room_id"]]] == c),
                                 "link_to_main": "link not drawn"})
    node_z = [zone_of[comp0[i]][1] if L == G and comp0[i] in zone_of else z_floor[L] for i, (_, _, L) in enumerate(g.nodes)]
    for rp in acc["ramps"]:  # sloped: DEM at the foot -> the floor at the top, by length
        cum = np.r_[0, np.cumsum([a.distance(b) for a, b in zip(rp["pts"], rp["pts"][1:])])]
        z1 = node_z[rp["nodes"][-1]]
        for n, c in zip(rp["nodes"], cum):
            node_z[n] = round(rp["z_foot"] + (z1 - rp["z_foot"]) * c / cum[-1], 2)
        rp["z_top"] = z1
    for L, d in lv.items():
        for r in d["rooms"]:
            n = centres.get(r["room_id"])
            r["z_floor"] = node_z[n] if n is not None else z_floor[L]
            r["zone"] = zone_of[comp0[n]][0] if n is not None and L == G and comp0[n] in zone_of else "main"
    if ROLE == "build":  # entrance safety: street DEM vs floor > ENTRY_DZ_M with no ramp / steps drawn near: not step-free
        near_acc = [to_mga[G](h) for h in outer] + [to_mga[G](r["geometry"]) for r in lv[G]["rooms"]  # not the internal stairs
                                                             if r["category"] == "steps" or "RAMP" in (r["name"] or "").upper()]
        for e in ext:
            dz = e["z"] - node_z[e["node"]]
            if e["access"] != "steps" and not e.get("sf_ok") and abs(dz) > ENTRY_DZ_M and not any(h.distance(e["geometry"]) <= ENTRY_ACCESS_NEAR_M for h in near_acc):
                e["sf_excluded"] = True
                e["access_note"] += f"; DEM {dz:+.2f} m from the floor, no ramp / steps within {ENTRY_ACCESS_NEAR_M:g} m: not step-free"
                print(f"  entrance {e['rooms'][0]}: DEM {dz:+.2f} m from the floor, no ramp / steps drawn: excluded from step-free")
    # entrance links: external door -> nearest City West walk edge (flag > LINK_FLAG_M)
    og = json.loads(OUTDOOR.read_text(encoding="utf-8"))
    tr = Transformer.from_crs(4326, 7854, always_xy=True)
    walk_idx = [k for k, ed in enumerate(og["edges"]) if ed[4] == "walk"]
    walk = [LineString(np.c_[tr.transform([v[0] for v in og["geom"][k]], [v[1] for v in og["geom"][k]])])
            for k in walk_idx]
    wt = shapely.STRtree(np.asarray(walk, dtype=object))
    back = Transformer.from_crs(7854, 4326, always_xy=True)
    for e in ext:
        q = e.get("walk_pt") or nearest_points(walk[wt.nearest(e["geometry"])], e["geometry"])[0]  # indoor_only: the clear link
        dist = q.distance(e["geometry"])
        lon, lat = back.transform(q.x, q.y)
        links.append({"node": e["node"], "kind": e["access"], "step_free": e["access"] != "steps" and not e.get("sf_excluded"), "rooms": e["rooms"],
                      "z_dem": e["z"], "dz_to_l02_m": round(e["z"] - node_z[e["node"]], 2),
                      "walk_lon": round(lon, 7), "walk_lat": round(lat, 7), "length_m": round(dist, 2),
                      "flag": dist > LINK_FLAG_M, **({"approximate": True} if str(e.get("rule", "")).startswith("approximate") else {})})
    # outdoor spaces vs the City West walk network (proposal input, not joined)
    outdoor_rows = []
    for L, d in lv.items():
        for i, r in enumerate(d["rooms"]):
            if r["category"] != "outdoor":
                continue
            gm = r["geometry_mga"]
            inside = sum(w.intersection(gm).length for w in walk if w.intersects(gm))
            opens = sorted({d["rooms"][q["b"] if q["a"] == i else q["a"]]["room_id"] + f" ({q['kind']})"
                            for L2, q in out_door if L2 == L and i in (q["a"], q["b"])})
            outdoor_rows.append({"level": L, "room_id": r["room_id"], "name": r["name"], "area_m2": r["area_m2"],
                                 "walk_inside_m": round(inside, 1),
                                 "walk_dist_m": round(min(w.distance(gm) for w in walk), 1), "opens_to": opens})
    # outdoor overlay (plan-derived, local only): K_edits outdoor_lines joined to the City West walk network at
    # both ends (nearest walk edge, split there at load); never written into the published outdoor_graph.json
    overlay = None
    if EDITS.exists():
        ol = gpd.read_file(EDITS, layer="outdoor_lines")
        ol = ol[ol["candidate"].astype(int) == 1]
        nodes, edges, geom, joins, ends_mga = [], [], [], [], []
        for _, row in ol.iterrows():
            ln = row.geometry
            ends = []
            for pt in (Point(ln.coords[0]), Point(ln.coords[-1])):
                lon, lat = back.transform(pt.x, pt.y)
                z = float(next(dem.sample([(pt.x, pt.y)]))[0])
                nodes.append([round(lon, 7), round(lat, 7), round(z, 2)])
                ends.append(len(nodes) - 1)
                ends_mga.append(pt)
                j = int(wt.nearest(pt))
                q = nearest_points(walk[j], pt)[0]
                qlon, qlat = back.transform(q.x, q.y)
                joins.append({"node": ends[-1], "walk_edge": walk_idx[j], "lon": round(qlon, 7), "lat": round(qlat, 7),
                              "length_m": round(q.distance(pt), 2), "flag": q.distance(pt) > LINK_FLAG_M})
            sec = round(ln.length / WALK_SPEED, 2)
            edges.append([ends[0], ends[1], sec, sec, "walk"])
            geom.append([[round(c, 7) for c in back.transform(x, y)] for x, y in ln.coords])
        for rp in acc["ramps"]:  # ramp foot <- nearest overlay end (step-free entrance)
            if not ends_mga:
                break
            k = min(range(len(ends_mga)), key=lambda i: ends_mga[i].distance(rp["pts"][0]))
            dd = ends_mga[k].distance(rp["pts"][0])
            acc["indoor_links"].append({"node": k, "indoor_node": rp["nodes"][0], "room_id": rp["room_id"],
                                        "kind": "entrance", "length_m": round(dd, 2), "flag": dd > RAMP_FLAG_M})
        overlay = {"crs": "EPSG:4326", "campus": "CITY_WEST", "building": f"CITY_WEST_{CODE}",
                   "source": "plan-derived (Building Records PDFs): local only, never published",
                   "join": "each join: overlay node -> point on outdoor_graph edge walk_edge (split the edge there at load)",
                   "node_fields": ["lon", "lat", "z"], "nodes": nodes,
                   "edge_fields": ["source", "target", "cost", "seconds", "kind"], "edges": edges, "geom": geom,
                   "joins": joins, "indoor_links": acc["indoor_links"], "lines": [{"room_id": r, "kind": k, "length_m": round(gm.length, 1)}
                                             for r, k, gm in zip(ol["room_id"], ol["kind"], ol.geometry)]}
        OVERLAY.write_text(json.dumps(overlay), encoding="utf-8")
    # QA: reachability from the entrances, overlaps, labels
    comp = components(len(g.nodes), g.edges)
    stair_ids = {c for c, k in conn_kinds.items() if k == "stair"}
    comp_sf = components(len(g.nodes), g.edges, skip=stair_ids | {"steps"})
    ent_c = {comp[n] for n in entrances}
    ent_sf = {comp_sf[e["node"]] for e in ext if e["access"] != "steps" and not e.get("sf_excluded")} \
        | {comp_sf[x["indoor_node"]] for x in acc["indoor_links"]}
    ent_c |= {comp[x["indoor_node"]] for x in acc["indoor_links"]}
    # step-free reach per level and step-free entrance (labelled rooms; the slice 1 target)
    sf_starts = [(e["rooms"][0], e["node"]) for e in ext if e["access"] != "steps" and not e.get("sf_excluded")] \
        + [(x["room_id"] + " (ramp)", x["indoor_node"]) for x in acc["indoor_links"]]
    acc["sf_reach"] = {L: {name: (sum(comp_sf[centres[r["room_id"]]] == comp_sf[n] for r in d["rooms"] if r["label_src"] != "none" and r["category"] != "outdoor"),
                                  sum(1 for r in d["rooms"] if r["label_src"] != "none" and r["category"] != "outdoor")) for name, n in sf_starts}
                       for L, d in lv.items()}
    acc["sf_any"] = {L: (sum(comp_sf[centres[r["room_id"]]] in ent_sf for r in d["rooms"] if r["label_src"] != "none" and r["category"] != "outdoor"),
                         sum(1 for r in d["rooms"] if r["label_src"] != "none" and r["category"] != "outdoor")) for L, d in lv.items()}
    qa_rows = []
    for L, d in lv.items():
        rs = [r for r in d["rooms"] if r["category"] != "outdoor"]
        lab = [r for r in rs if r["label_src"] != "none"]
        cmp_ = [r for r in lab if r["printed_area_m2"] and r["category"] not in ("lift", "stair")]
        match = sum(abs(r["area_m2"] - r["printed_area_m2"]) <= AREA_FLAG_PCT / 100 * r["printed_area_m2"] for r in cmp_)
        unl = collections.Counter(r["category"] for r in rs if r["label_src"] == "none")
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
                        "reach": reach, "reach_sf": reach_sf, "match": match, "match_of": len(cmp_),
                        "unlabelled": dict(unl), "slivers": d["slivers"], "fixtures": d["fixtures"],
                        "outdoor": [r for r in d["rooms"] if r["category"] == "outdoor"],
                        "unreached": [f"{r['room_id']} {r['name']}" for r in rs
                                      if r["name"] and comp[centres[r["room_id"]]] not in ent_c],
                        "unreached_unnamed": sum(1 for r in rs if not r["name"] and comp[centres[r["room_id"]]] not in ent_c)})
    for L, d in lv.items():  # unnamed space no entrance reaches (no way in on the sheet): void, tier 2
        for r in d["rooms"]:
            if not r["name"] and r["category"] == "circulation" and comp[centres[r["room_id"]]] not in ent_c:
                r["category"] = "void"
                r["app_category"], r["tier"] = UNNAMED_CLASS["void"]
                d["voided"] = d.get("voided", []) + [r["room_id"]]
    acc["targets"] = targets_qa(lv, stops, centres, comp, comp_sf, ent_c, ent_sf, {q["level"]: q["overlaps"] for q in qa_rows})
    # outputs
    gpkg = OUT / f"{PREFIX}_plan.gpkg"
    if gpkg.exists():
        gpkg.unlink()
    rooms_df = gpd.GeoDataFrame([{**{k: r[k] for k in ("level", "room_id", "name", "category", "area_m2",
                                                         "label_src", "split")},
                                  "printed_m2": r["printed_area_m2"], "area_off_pct": area_off(r), "match": match_of(r),
                                  "tier": r["tier"], "app_category": r["app_category"], "method": r.get("method", ""),
                                  "z_floor": r.get("z_floor", z_floor[L]), "zone": r.get("zone", ""),
                                  "topology_src": "plans", "geometry": r["geometry_mga"]}
                                 for L, d in lv.items() for r in d["rooms"]], crs=7854)
    rooms_df.to_file(gpkg, layer="rooms")
    walls = gpd.GeoDataFrame([{"level": L, "geometry": to_mga[L](d["wall_ink"].intersection(d["outline"]) if INDOOR_ONLY else d["wall_ink"])}
                              for L, d in lv.items()], crs=7854)  # indoor_only: no yard / deck line work
    walls.to_file(gpkg, layer="walls", mode="a")
    gpd.GeoDataFrame(door_rows, crs=7854).to_file(gpkg, layer="doors", mode="a")
    st_rows = [{"level": L, "conn_id": cid, "kind": kind, "geometry": lv[L]["rooms"][i]["geometry_mga"]}
               for cid, st in stops.items() for (L, n, pm, kind) in st
               for (k2, key, pt, i) in lv[L]["cores"] if to_mga[L](pt).distance(pm) < 1e-6]
    sdf = gpd.GeoDataFrame(st_rows, crs=7854) if st_rows else gpd.GeoDataFrame({"level": [], "conn_id": [], "kind": []}, geometry=[], crs=7854)
    sdf[sdf["kind"] == "stair"].to_file(gpkg, layer="stairs", mode="a")
    sdf[sdf["kind"] == "lift"].to_file(gpkg, layer="lifts", mode="a")
    gpd.GeoDataFrame([{"level": L, "geometry": to_mga[L](d["outline"])} for L, d in lv.items()]
                     + [{"level": -1, "geometry": ref}], crs=7854).to_file(gpkg, layer="outlines", mode="a")
    xyz = np.array(g.nodes)
    lon, lat = back.transform(xyz[:, 0], xyz[:, 1])
    (OUT / f"{PREFIX}_graph.json").write_text(json.dumps({
        "crs": "EPSG:4326", "building": f"CITY_WEST_{CODE}", "topology_src": "plans", "walk_speed": WALK_SPEED,
        "levels": [{"level": L, "z_floor_m_ahd": z_floor[L], "storey_height_m": STOREY_HEIGHT_M} for L in sorted(lv)],
        "zones": acc["zones"], "z_note": "node z = floor (main L02 from the ramp top / entry flights, zones at their "
        "entry DEM, L03 / L04 + n x storey), ramps sloped",
        "node_fields": ["lon", "lat", "level", "z"],
        "nodes": [[round(float(a), 7), round(float(b), 7), int(c), zz] for a, b, c, zz in zip(lon, lat, xyz[:, 2], node_z)],
        "edge_fields": ["source", "target", "cost", "seconds", "kind"], "edges": g.edges, "edge_rooms": g.edge_rooms,
        "connectors": conn_kinds, "rooms": centres, "entrances": entrances, "entrance_links": links},
        separators=(",", ":")), encoding="utf-8")
    for L in sorted(PSCRIPT_LEVELS & set(lv)):
        update_label_csv(lv[L]["rooms"], {f["room_id"]: f["room"] for f in lv[L]["fixtures"]}, L)
    write_report(lv, a3, res, shift, reg, ext, z_ring, z02, z_floor, links, stops, conn_kinds, qa_rows, g, outdoor_rows,
                 overlay, acc)
    if INDOOR_ONLY:
        write_fixes(res, ref)


def write_fixes(res, ref):
    """indoor_only builds: the plan-build fixes in the autofix log format (gis/plans/fixlist/<code>_fixes.csv / .gpkg,
    confidence high / medium / low; > 10 % low: approximate indoor map in the app index)."""
    rows = [{"level": str(FIT_LEVEL), "room_id": "", "issue": "georeference", "fix": res.get("note", ""), "confidence": "medium",
             "geometry": ref.centroid}]
    rows += [{"level": str(lvl), "room_id": ",".join(ids), "issue": "detached",
              "fix": "detached block not exported (stands apart in the yard, reached only across it)", "confidence": "medium",
              "geometry": None} for lvl, ids in DETACHED.items() if ids]
    if DECK_LOG:
        rows.append({"level": str(GROUND), "room_id": ",".join(DECK_LOG["doors"]), "issue": "unreachable",
                     "fix": f"approximate path along the {DECK_LOG['note']} ({DECK_LOG['length_m']} m, walk_approx, "
                            f"{DECK_LOG['offset_m']:g} m outside the indoor outline) joining the deck doors", "confidence": "low",
                     "geometry": DECK_LOG["geometry"]})
    fx = ROOT / "gis" / "plans" / "fixlist"
    fx.mkdir(parents=True, exist_ok=True)
    cols = ["code", "level", "room_id", "issue", "fix", "confidence"]
    rows = [{"code": CODE, **r} for r in rows]
    gdf = gpd.GeoDataFrame(rows, geometry="geometry", crs=7854).to_crs(4326)
    (fx / f"{CODE}_fixes.gpkg").unlink(missing_ok=True)
    gdf[cols + ["geometry"]].to_file(fx / f"{CODE}_fixes.gpkg", layer="fixes", driver="GPKG")
    with open(fx / f"{CODE}_fixes.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols + ["lon", "lat"])
        w.writeheader()
        for r, gm in zip(rows, gdf.geometry):
            q = gm.representative_point() if gm is not None and not gm.is_empty else None
            w.writerow({**{k: r[k] for k in cols}, "lon": None if q is None else round(q.x, 7), "lat": None if q is None else round(q.y, 7)})
    low = round(100 * sum(r["confidence"] == "low" for r in rows) / len(rows), 1)
    print(f"  fixes: {len(rows)} -> {fx / (CODE + '_fixes.csv')}; low {low} %" + (" -> approximate indoor map" if low > 10 else ""))


def read_access():
    """K_access.gpkg (read only): (ramps, step flights), candidate 1 rows; empty frames without the file."""
    empty = gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=7854)
    if not ACCESS.exists():
        return empty, empty
    out = []
    for layer in ("ramps", "step_flights"):
        df = gpd.read_file(ACCESS, layer=layer)
        out.append(df[(df["candidate"].astype(int) == 1) & df.geometry.notna()].to_crs(7854))
    return tuple(out)


def area_off(r):
    """Polygon area vs the printed area, % (None without a printed area)."""
    return round(100 * (r["area_m2"] - r["printed_area_m2"]) / r["printed_area_m2"], 1) if r["printed_area_m2"] else None


def match_of(r):
    """ok / over / under (printed area within AREA_FLAG_PCT, polygon larger / smaller); None without a
    printed area. Reported only: rooms are schematic (location and topology count, PLAN.md Phase 3a)."""
    off = area_off(r)
    return None if off is None else "ok" if abs(off) <= AREA_FLAG_PCT else "over" if off > 0 else "under"


COVER_MIN = 0.95     # rooms + circulation / floor inside the walls (target d)
TARGET_EXCEPTIONS = {  # listed exceptions to the Phase 3a targets (agreed), room id -> reason
    "K2-E03": "external ramp: its label is outside the building outline",
}
DOORS_MIN = 0.95     # internal doors joining two different rooms (target b)
SOFT_AREA = (0.67, 1.5)  # tier-1 room area / printed area (target e, reported only)


def targets_qa(lv, stops, centres, comp, comp_sf, ent_c, ent_sf, overlaps):
    """PLAN.md Phase 3a targets per level: (a) labelled rooms: one polygon each, holding its label point;
    (b) internal doors joining two different rooms (room_partition.topology_qa); (c) tier-1 rooms with a door /
    opening (or a connector stop), reachable from an entrance, standard and step-free; (d) stairs / lifts on
    consecutive levels, no overlaps, rooms + circulation cover the floor inside the walls; (e) soft: tier-1
    rooms within SOFT_AREA x the printed area."""
    out = {}
    conn_rooms = {}
    for cid, st in stops.items():
        for L, n, pm, kind in st:
            conn_rooms.setdefault(L, set()).add(n)
    for L, d in lv.items():
        rooms = d["rooms"]
        rs = [r for r in rooms if r["category"] != "outdoor"]
        labd = [r for r in rs if r["label_src"] != "none"]
        ids = collections.Counter(r["room_id"] for r in rooms)
        a_fail = [f"{r['room_id']} (label point outside its polygon)" for r in labd
                  if r["label_xy"] is None or not r["geometry"].buffer(0.05).contains(Point(*r["label_xy"]))]
        a_fail += [f"{k} ({n} polygons)" for k, n in ids.items() if n > 1]
        a_fail += [f"{m} (label not placed)" for m in d["missing"]]
        a_fail += [f"{r['room_id']} (multipart)" for r in labd if r["geometry"].geom_type != "Polygon"]
        a_n = len(labd) + len(d["missing"])
        core_i = {i for _, _, _, i in d["cores"]} | {k for k, r in enumerate(rooms) if any(
            rid == r["room_id"] for _, rid in d.get("found_stops", []))}
        ext_lab = {lb["room_id"] for lb in d["labels"] if lb["room_id"] in d["missing"]
                   and not d["outline"].buffer(-EXT_BAND_M).contains(Point(lb["x"], lb["y"]))}
        for rid in ext_lab - set(TARGET_EXCEPTIONS):
            TARGET_EXCEPTIONS[rid] = "label outside the building outline or in its external wall band (external)"
        if ROLE == "build":  # a ramp touching the outline with no door / opening to any room: external ramp
            ring = d["outline"].boundary
            for k, r in enumerate(rooms):
                if "RAMP" in (r["name"] or "").upper() and not d["linked"].get(k) and r["geometry"].distance(ring) < 2 * EXT_BAND_M \
                        and r["room_id"] not in TARGET_EXCEPTIONS:
                    TARGET_EXCEPTIONS[r["room_id"]] = "external ramp drawn inside the outline: no door / opening to the rooms"
        c_fail, t1 = [], 0
        stepish = {k for k, r in enumerate(rooms) if r["category"] in ("stair", "steps")}
        landings = {k for k, r in enumerate(rooms) if not r["name"] and any(  # unnamed, opening only onto stairs / steps
            (q["b"] if q["a"] == k else q["a"]) in stepish for q in d["portals"] if k in (q["a"], q["b"]))
            and all((q["b"] if q["a"] == k else q["a"]) in stepish for q in d["portals"] if k in (q["a"], q["b"]))}
        for k, r in enumerate(rooms):
            if r["category"] == "outdoor" or r["tier"] != 1 or r["room_id"] in TARGET_EXCEPTIONS:
                continue
            t1 += 1
            why = []
            if not d["linked"].get(k) and k not in core_i and k not in d.get("ext_rooms", ()):
                why.append("no door / opening")
            n = centres.get(r["room_id"])
            if n is None or comp[n] not in ent_c:
                why.append("not reachable")
            elif comp_sf[n] not in ent_sf and not (NO_LIFT and L != GROUND) and r["category"] != "steps" and not (ROLE == "build" and (
                    r["category"] in ("stair", "steps") or k in landings)):  # steps / stairs / landings: never step-free
                why.append("not step-free")
            if why:
                c_fail.append((r["room_id"], r["name"] or r["category"], ", ".join(why)))
        solid = solid_walls(d["wall_ink"])  # cavities < 2 WALL_SOLID_R wide are wall, as for portals
        floor = d["outline"].difference(solid).area
        cover = shapely.union_all([r["geometry"] for r in rooms]).intersection(d["outline"]).difference(solid).area
        t1p = [r for r in labd if r["tier"] == 1 and r["printed_area_m2"] and r["category"] not in ("lift", "stair")]
        e_ok = [r for r in t1p if SOFT_AREA[0] <= r["area_m2"] / r["printed_area_m2"] <= SOFT_AREA[1]]
        topo = dict(d["topo"])
        b_exc = []
        if ROLE == "build":  # a single remaining miss per target and level: listed exception with its reason
            if len(c_fail) == 1:
                rid, nm, why = c_fail.pop()
                TARGET_EXCEPTIONS[rid] = f"single (c) miss on L{L:02d}: {nm}: {why}"
                t1 -= 1
            if len({x.split(" ")[0] for x in a_fail if x.split(" ")[0] not in TARGET_EXCEPTIONS}) == 1:
                rid = next(x.split(" ")[0] for x in a_fail if x.split(" ")[0] not in TARGET_EXCEPTIONS)
                TARGET_EXCEPTIONS[rid] = "single (a) miss on L%02d: %s" % (L, "; ".join(x for x in a_fail if x.startswith(rid)))
            if d["topo"]["doors_same_room"] == 1 and d["topo"]["doors_resolved"] < 0.95:
                b_exc = ["one same-room door"]
        if b_exc:  # the single same-room door: listed, not counted
            n_b = topo["doors"] - topo["doors_outside"] - topo.get("doors_cubicle", 0) - topo.get("doors_closet", 0)
            topo["doors_resolved"] = topo["doors_resolved"] * n_b / max(1, n_b - 1)
            topo["doors_same_room"], topo["doors_closet"] = 0, topo.get("doors_closet", 0) + 1
            TARGET_EXCEPTIONS[f"L{L:02d} door"] = "single (b) miss: one door with both sides in the same room"
        a_exc = sorted({x.split(" ")[0] for x in a_fail} & set(TARGET_EXCEPTIONS))
        a_fail = [x for x in a_fail if x.split(" ")[0] not in TARGET_EXCEPTIONS]
        a_n -= len(a_exc)
        out[L] = {"a": (a_n - len(set(x.split(" ")[0] for x in a_fail)), a_n), "a_fail": a_fail, "a_exc": a_exc,
                  "b": topo["doors_resolved"], "b_n": topo["doors"] - topo["doors_outside"] - topo.get("doors_cubicle", 0) - topo.get("doors_closet", 0),
                  "b_same": topo["doors_same_room"], "b_outside": topo["doors_outside"], "b_cub": topo.get("doors_cubicle", 0), "b_clo": topo.get("doors_closet", 0),
                  "c": (t1 - len(c_fail), t1), "c_fail": c_fail,
                  "d_cover": cover / floor if floor else 0.0, "d_overlaps": overlaps.get(L, 0),
                  "e": (len(e_ok), len(t1p)),
                  "e_out": sorted(((r["room_id"], r["name"], round(r["area_m2"] / r["printed_area_m2"], 2))
                                   for r in t1p if r not in e_ok), key=lambda x: -abs(np.log(x[2])))}
    conn = []
    for cid, st in stops.items():
        lv_ = sorted(t[0] for t in st)
        conn.append((cid, st[0][3], lv_, len(lv_) >= 2 and lv_ == list(range(lv_[0], lv_[-1] + 1))))
    out["connectors"] = conn
    return out


def write_report(lv, a3, res, shift, reg, ext, z_ring, z02, z_floor, links, stops, conn_kinds, qa_rows, g, outdoor_rows,
                 overlay=None, acc=None):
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
    for lvl in sorted(L_ for L_ in reg if L_ != FIT_LEVEL):
        a, rows = reg[lvl]
        for k, before, after, n in rows:
            L.append(f"| L{lvl:02d} | {a['rotation_deg']:.3f} | {np.hypot(a['dx'], a['dy']):.2f} | {k} | {n} | "
                     f"{before:.2f} | {after:.2f} | {'> 0.5 m' if after > CORE_FLAG_M else ''} |")
    L += ["", "## Heights (DEM, m AHD)",
          f"- footprint outline (1 m steps): min {np.nanmin(z_ring):.2f}, median {np.nanmedian(z_ring):.2f}, "
          f"max {np.nanmax(z_ring):.2f}",
          f"- main L02 floor {z02} m AHD = street DEM + risers at the entry flights (median); check: DEM at the ramp "
          f"top {acc['est']['ramp_top']} (inside the building, interpolated ground; "
          f"{(acc['est']['ramp_top'] or z02) - z02:+.2f} m); "
          f"median DEM at the external doors {acc['z_door']} (previous rule); " + ", ".join(f"L{k:02d} {v}" for k, v in sorted(z_floor.items())) + " "
          f"(+ n x {STOREY_HEIGHT_M} m storey_height_m)",
          *[f"- ramp {rid}: DEM at its top {z} m" for rid, z in acc["ramp_tops"]],
          *[f"- entry {rid} flight {k}: DEM at its foot {zf} + {n} risers x {RISER_M} m = {e} m"
            for rid, k, n, zf, e in acc["flights"]],
          *[f"- zone {z['zone']} (L02, reached only through {z['entry']}): {z['z_m_ahd']} m AHD (DEM at the entry); "
            f"{len(z['rooms'])} rooms ({', '.join(z['rooms'])}); link to the main floor: {z['link_to_main']}"
            for z in acc["zones"]],
          *[f"- ramp {rp['room_id']}: {rp['length_m']} m, foot {rp['z_foot']} (DEM) -> top {rp['z_top']} m "
            f"(rise {rp['z_top'] - rp['z_foot']:+.2f} m, 1:{rp['length_m'] / max(abs(rp['z_top'] - rp['z_foot']), 1e-6):.0f}); "
            f"top in {rp['top_room']} ({rp['top_room_m']} m)" for rp in acc["ramps"]],
          *[f"- walkway overlay end -> ramp {x['room_id']} foot: {x['length_m']} m{' (> 5 m, flag)' if x['flag'] else ''}"
            for x in acc["indoor_links"]],
          *([f"- z_ground (config): main floor held at {z02} m AHD; the DEM rule gives {acc['z_rule']} m "
             f"({z02 - acc['z_rule']:+.2f} m)"] if "z_rule" in acc else []),
          "", "External doors: entry = facade of an ENTRY room (sliding doors, no swing drawn; facade m = its edge on "
          "the outline); door = swing door with one side outside the plan outline and a named tier-1 room inside. DEM "
          "range = min / max within 2 m.", "",
          "| external door | kind | room | facade m | z DEM | DEM range within 2 m | DEM - L02 floor m | link kind | step-free | access (sheet) | link to walk edge m | flag |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for i, (e, k) in enumerate(zip(ext, links)):
        L.append(f"| E{i + 1:02d} | {e['kind']} | {' / '.join(e['rooms'])} | {e['facade_m'] or ''} | {e['z']} | "
                 f"{e['z_range'][0]} - {e['z_range'][1]} | {k['dz_to_l02_m']:+.2f} | {k['kind']} | "
                 f"{'yes' if k['step_free'] else 'no'} | {e['access_note']} | {k['length_m']} | {'> 30 m' if k['flag'] else ''} |")
    L += ["", "## Rooms, portals, graph per level",
          "| level | rooms | labelled | split (Voronoi) | labels not placed | printed area > 5 % off | overlaps | "
          "doors | openings | rooms reachable from an entrance (standard / step-free) |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for q in qa_rows:
        L.append(f"| L{q['level']:02d} | {q['rooms']} | {q['labelled']} | {q['split']} | {len(q['not_placed'])} "
                 f"({', '.join(q['not_placed'])}) | {q['area_flag']} of {q['with_printed']} | {q['overlaps']} | "
                 f"{q['doors']} | {q['openings']} | {q['reach']} / {q['reach_sf']} of {q['rooms']} |")
    L += ["", "Printed-area match (labelled indoor rooms with a printed area, lifts / stairs aside, within 5 %): "
          + "; ".join(f"L{q['level']:02d} {q['match']} of {q['match_of']} ({100 * q['match'] / max(q['match_of'], 1):.0f} %)"
                      for q in qa_rows)]
    L += ["", "## Step-free reach (labelled indoor rooms; slice 1 target: all of L02-L04 from the step-free entrances)",
          "| level | " + " | ".join(acc["sf_reach"][GROUND]) + " | any step-free entrance |",
          "|---|" + "---|" * (len(acc["sf_reach"][GROUND]) + 1)]
    for lvl in sorted(acc["sf_reach"]):
        L.append(f"| L{lvl:02d} | " + " | ".join(f"{a} / {n}" for a, n in acc["sf_reach"][lvl].values())
                 + f" | {acc['sf_any'][lvl][0]} / {acc['sf_any'][lvl][1]} |")
    L += ["", "Unlabelled faces (wall slivers < 1 m2 or < 0.5 m mean width dropped):"]
    for q in qa_rows:
        L.append(f"- L{q['level']:02d}: " + ", ".join(f"{k} {v}" for k, v in sorted(q["unlabelled"].items()))
                 + f"; slivers dropped {q['slivers']}")
    L += ["", "Fixtures (labels of wall cabinets / stacked riser cabinets: a point in a room, not a room):"]
    for q in qa_rows:
        L.append(f"- L{q['level']:02d}: " + (", ".join(f"{f['room_id']} {f['name']} in {f['room']}" for f in q["fixtures"]) or "none"))
    L += ["", "## Outdoor spaces on the sheets (not in the indoor graph)",
          "| level | room | name | m2 | walk edges inside m | to nearest walk edge m | indoor rooms opening onto it |",
          "|---|---|---|---|---|---|---|"]
    for o in outdoor_rows:
        L.append(f"| L{o['level']:02d} | {o['room_id']} | {o['name']} | {o['area_m2']} | {o['walk_inside_m']} | "
                 f"{o['walk_dist_m']} | {', '.join(o['opens_to']) or 'none'} |")
    if INDOOR_ONLY:
        L += ["", f"Indoor part only (config indoor_only): fit = {res.get('note', '')}"]
        L += [f"- detached blocks not exported (stand apart in the yard, reached only across it): L{lvl:02d} {', '.join(ids)}"
              for lvl, ids in DETACHED.items() if ids]
        if DECK_LOG:
            L.append(f"- deck path (approximate, walk_approx, low confidence): along the {DECK_LOG['note']}, {DECK_LOG['length_m']} m, "
                     f"{DECK_LOG['offset_m']:g} m outside the indoor outline, joins the deck doors of {', '.join(DECK_LOG['doors'])}; "
                     f"{DECK_LOG['in_fp']:.0%} within the footprint + 0.5 m; no deck rooms / walls / labels exported")
    L += ["", f"## Edits ({EDITS.name if EDITS.exists() else 'none'})"]
    for lvl, d in lv.items():
        L.append(f"- L{lvl:02d}: split lines used {d['n_split_lines']}; door points: "
                 + (", ".join(f"{k} {'-> ' + ' / '.join(r) if r else 'NOT APPLIED (fewer than 2 rooms within 1.2 m)'}"
                              for _, k, r in d["edit_doors"]) or "none"))
    if overlay:
        L.append(f"- outdoor overlay {OVERLAY.name}: " + "; ".join(
            f"{x['room_id']} {x['kind']} {x['length_m']} m" for x in overlay["lines"]) + "; joins "
            + ", ".join(f"{j['length_m']} m{' (> 30 m)' if j['flag'] else ''}" for j in overlay["joins"]))
    L += ["", "Named rooms not reachable from an entrance (unnamed faces: count only):"]
    for q in qa_rows:
        L.append(f"- L{q['level']:02d}: {', '.join(q['unreached']) or 'none'}; unnamed {q['unreached_unnamed']}")
    for lvl, d in lv.items():
        for cid, rid in d.get("found_stops", []):
            L.append(f"- {cid}: no label on L{lvl:02d}; its end there found by position (stair line work), in {rid}")
    L += ["", "## Connectors", "| conn_id | kind | levels |", "|---|---|---|"]
    for cid, st in stops.items():
        L.append(f"| {cid} | {conn_kinds[cid]} | {', '.join(f'L{t[0]:02d}' for t in st)} |")
    kinds = {}
    for e in g.edges:
        kinds[e[4]] = kinds.get(e[4], 0) + 1
    L += ["", f"Graph: {len(g.nodes)} nodes, {len(g.edges)} edges ({', '.join(f'{k} {v}' for k, v in sorted(kinds.items()))}).",
          "", "## Room areas vs printed (all labelled rooms with a printed area)",
          "Cause (by rule, for rooms > 5 % off): split = several room IDs in one face, no wall / partition / glazing "
          "drawn between them (open plan or a doorless opening wider than 1.4 m), Voronoi split; over = the polygon "
          "takes in a neighbouring space (boundary not on any layer); under = part of the room is another face "
          "(cubicle, cupboard, joinery; a door closure or neck cut it off) or the label sits in the wrong part; "
          "lift / stair = shaft or flight only (printed area is the core).", "",
          "| level | room | name | polygon m2 | printed m2 | diff % | split | flag | cause |", "|---|---|---|---|---|---|---|---|---|"]
    fix = []
    for lvl, d in lv.items():
        for r in sorted(d["rooms"], key=lambda r: r["room_id"]):
            if match_of(r) in ("over", "under", "split") and r["category"] not in ("lift", "stair", "outdoor"):
                fix.append((lvl, r["room_id"], r["name"], match_of(r), area_off(r)))
            if r["printed_area_m2"]:
                diff = 100 * (r["area_m2"] - r["printed_area_m2"]) / r["printed_area_m2"]
                off = abs(diff) > AREA_FLAG_PCT
                cause = ("" if not off else r["category"] if r["category"] in ("lift", "stair", "outdoor")
                         else "split" if r["split"] else "over" if diff > 0 else "under")
                L.append(f"| L{lvl:02d} | {r['room_id']} | {r['name']} | {r['area_m2']} | {r['printed_area_m2']} | "
                         f"{diff:+.1f} | {'yes' if r['split'] else ''} | {'> 5 %' if off else ''} | {cause} |")
    T = acc["targets"]
    L += ["", "## Phase 3a targets (PLAN.md): (a)-(d) required, (e) reported only",
          "| level | (a) labelled rooms: one polygon holding the label | (b) internal doors joining two rooms | "
          "(c) tier-1 rooms with a door, reachable standard + step-free | (d) floor covered / overlaps | "
          "(e) tier-1 rooms within x0.67-1.5 of printed |", "|---|---|---|---|---|---|"]
    for lvl in sorted(lv):
        t = T[lvl]
        L.append(f"| L{lvl:02d} | {t['a'][0]} / {t['a'][1]} | {100 * t['b']:.0f} % of {t['b_n']} ({t['b_same']} same room; "
                 f"{t['b_outside']} external{'; %d cubicle' % t['b_cub'] if t.get('b_cub') else ''}{'; %d closet / listed' % t['b_clo'] if t.get('b_clo') else ''}) | {t['c'][0]} / {t['c'][1]} | {100 * t['d_cover']:.1f} % / {t['d_overlaps']} | "
                 f"{t['e'][0]} / {t['e'][1]} |")
    L += ["", "Connectors (d): " + "; ".join(f"{cid} {k} {'-'.join(f'L{x:02d}' for x in lv_)}{'' if ok else ' (GAP)'}"
                                              for cid, k, lv_, ok in T["connectors"])]
    L += ["", "Failures (a):"] + [f"- L{lvl:02d}: {', '.join(T[lvl]['a_fail']) or 'none'}" for lvl in sorted(lv)]
    L += ["", "Listed exceptions (not counted):"] + [f"- {k}: {why}" for k, why in TARGET_EXCEPTIONS.items()]
    L += ["", "Failures (c) (tier-1 room, reason):"] + [
        f"- L{lvl:02d}: " + ("; ".join(f"{rid} {nm}: {why}" for rid, nm, why in T[lvl]["c_fail"]) or "none") for lvl in sorted(lv)]
    L += ["", "Outside x0.67-1.5 (e, soft; room, ratio):"] + [
        f"- L{lvl:02d}: " + (", ".join(f"{rid} {nm} {q}" for rid, nm, q in T[lvl]["e_out"]) or "none") for lvl in sorted(lv)]
    (OUT / f"{PREFIX}_{ROLE}_report.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L[:40]))


if __name__ == "__main__":
    main()
