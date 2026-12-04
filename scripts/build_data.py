"""Build campusnav data from the P Building GeoPackage.

  python scripts/build_data.py --candidates
      Write door/opening/entrance candidates (doors_review) and stair/lift
      connectors (connectors) to gis/edits.gpkg for human review in QGIS.
      Runs once: refuses to touch an existing edits.gpkg.

Paths come from config.yaml (relative to the repo root). Processing is in
EPSG:7854.
"""
import argparse
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORK_CRS = "EPSG:7854"

CLUSTER_GAP = 0.15   # m; door linework within 2x this joins one cluster
ROOM_SNAP = 0.1      # m; rooms this close to door linework can be its sides
SIDE_MARGIN = 0.2    # m; 3rd room this much nearer than the 2nd -> ambiguous
ENTRANCE_SNAP = 1.0  # m; single-room doors this close to the outline are entrances
SEAM_TOL = 0.05      # m; rooms this close share a seam (no wall between)
BARRIER_TOL = 0.05   # m; seam parts this close to wall/door linework are closed
MIN_OPENING = 0.8    # m; shortest open seam kept as an opening

# Vertical connector rooms (AGENTS.md building facts); LIFT PLANT P1-01 excluded.
CONNECTORS = {
    "P1-02": ("lift", "lift"),
    "P1-81": ("stair_west", "stair"),
    "P1-80": ("stair_east", "stair"),
    "P2-45": ("stair_central", "stair"),
    "P3-01": ("stair_central", "stair"),
}
# L2 stops with no labelled room: proposed at the L1 connector position.
PROPOSED_L2 = ["P1-02", "P1-81", "P1-80"]


def load_config():
    cfg_path = ROOT / "config.yaml"
    if not cfg_path.exists():
        sys.exit("config.yaml missing: copy config.example.yaml")
    cfg = yaml.safe_load(cfg_path.read_text())
    return {k: ROOT / v for k, v in {**cfg["inputs"], **cfg["outputs"]}.items()}


def read(gpkg, layer):
    gdf = gpd.read_file(gpkg, layer=layer)
    assert gdf.crs.to_string() == WORK_CRS, f"{layer}: unexpected CRS {gdf.crs}"
    return gdf


def room_refs(rooms):
    """room_id, or a stable placeholder for unnamed spaces."""
    fallback = "L" + rooms["level"].astype(str) + "-space" + rooms.index.astype(str)
    return rooms["room_id"].fillna(fallback)


def door_candidates(doors, rooms, outline):
    """One candidate per cluster of door linework, with the rooms on each side.

    Sides are rooms touched by the linework, ranked by distance to the cluster
    centre (the swing sits in one side, the other is across the wall)."""
    blobs = shapely.get_parts(shapely.union_all(doors.buffer(CLUSTER_GAP).values))
    blobs = gpd.GeoDataFrame(geometry=blobs, crs=doors.crs)
    hit = gpd.sjoin(doors[["geometry"]], blobs, predicate="intersects")
    rows = []
    for _, members in hit.groupby("index_right"):
        lines = shapely.union_all(doors.geometry.loc[members.index].values)
        centre = lines.convex_hull.centroid
        touched = rooms[rooms.distance(lines) <= ROOM_SNAP]
        near = touched.distance(centre).sort_values()
        refs = rooms.loc[near.index, "ref"].tolist()
        rect = shapely.get_coordinates(lines.minimum_rotated_rectangle)
        size = np.hypot(*np.diff(rect, axis=0).T).max()
        kind, note = "door", ""
        if len(refs) == 1:
            if lines.distance(outline.boundary) <= ENTRANCE_SNAP:
                kind = "entrance"
            else:
                note = "one side only"
        elif not refs:
            note = "no room within snap"
        elif len(refs) > 2 and near.iloc[2] - near.iloc[1] < SIDE_MARGIN:
            note = "ambiguous sides: " + ", ".join(refs)
        if size > 4.0:
            note = (note + "; " if note else "") + "large cluster, may merge doors"
        rows.append(dict(kind=kind, room_a=refs[0] if refs else None,
                         room_b=refs[1] if len(refs) > 1 else None,
                         n_rooms=len(refs), width_m=round(float(size), 2),
                         n_parts=len(members), note=note,
                         geometry=centre))
    return rows


def opening_candidates(rooms, barriers):
    """Open seams: near-touching room boundaries with no wall or door on them."""
    rows = []
    closed = shapely.union_all(barriers.buffer(BARRIER_TOL).values)
    pairs = gpd.sjoin(rooms[["geometry"]], rooms[["geometry"]], predicate="dwithin",
                      distance=SEAM_TOL)
    pairs = pairs[pairs.index < pairs["index_right"]]
    for a, b in zip(pairs.index, pairs["index_right"]):
        seam = rooms.geometry[a].boundary.intersection(rooms.geometry[b].buffer(SEAM_TOL))
        open_part = shapely.line_merge(shapely.union_all([seam.difference(closed)]))
        for part in shapely.get_parts(open_part):
            if part.length >= MIN_OPENING:
                rows.append(dict(kind="opening", room_a=rooms.at[a, "ref"],
                                 room_b=rooms.at[b, "ref"], n_rooms=2,
                                 width_m=round(part.length, 2), n_parts=0, note="",
                                 geometry=part.interpolate(0.5, normalized=True)))
    return rows


def connector_candidates(vc, rooms):
    vc = vc[vc["number"].isin(CONNECTORS)]
    rows = []
    for _, c in vc.iterrows():
        conn_id, kind = CONNECTORS[c["number"]]
        rows.append(dict(conn_id=conn_id, kind=kind, level=int(c["level"]),
                         room_id=c["room_id"], source="vertical_connectors",
                         status="auto", note="", geometry=c.geometry))
    for number in PROPOSED_L2:
        c = vc[vc["number"] == number].iloc[0]
        conn_id, kind = CONNECTORS[number]
        l2 = rooms[(rooms["level"] == 2) & rooms.contains(c.geometry)]
        inside = l2["ref"].iloc[0] if len(l2) else None
        note = f"L2 stop above {number}; " + (f"inside {inside}" if inside else "not inside any L2 room")
        rows.append(dict(conn_id=conn_id, kind=kind, level=2, room_id=inside,
                         source="proposed", status="proposed", note=note, geometry=c.geometry))
    return gpd.GeoDataFrame(rows, crs=vc.crs)


def candidates(cfg):
    out = cfg["edits_gpkg"]
    if out.exists():
        sys.exit(f"{out} exists; it is human-edited and is never overwritten")
    src = cfg["indoor_gpkg"]
    rooms = read(src, "rooms")
    rooms["ref"] = room_refs(rooms)
    walls = read(src, "walls")
    doors = read(src, "doors_linework")
    outlines = read(src, "floor_outlines")

    rows = []
    for level, lv_rooms in rooms.groupby("level"):
        lv_doors = doors[doors["level"] == level]
        outline = outlines.geometry[outlines["level"] == level].iloc[0]
        barriers = pd.concat([walls[walls["level"] == level].geometry, lv_doors.geometry])
        for r in door_candidates(lv_doors, lv_rooms, outline) + opening_candidates(lv_rooms, barriers):
            rows.append(dict(level=int(level), **r))
    review = gpd.GeoDataFrame(rows, crs=WORK_CRS)
    review = review.sort_values(["level", "kind"], kind="stable").reset_index(drop=True)
    prefix = review["kind"].map({"door": "D", "entrance": "E", "opening": "O"})
    review.insert(0, "cand_id", "L" + review["level"].astype(str) + "-" + prefix
                  + (review.groupby(["level", "kind"]).cumcount() + 1).map("{:03d}".format))
    review["status"] = "auto"

    conns = connector_candidates(read(src, "vertical_connectors"), rooms)

    review.to_file(out, layer="doors_review", driver="GPKG")
    conns.to_file(out, layer="connectors", driver="GPKG", mode="a")

    print(f"wrote {out}")
    counts = review.groupby(["level", "kind"]).size().unstack(fill_value=0)
    counts["connectors"] = conns.groupby("level").size()
    print(counts.fillna(0).astype(int).to_string())
    flagged = review[review["note"] != ""]
    print(f"\nflagged for review: {len(flagged)}")
    print(flagged.groupby(["level", flagged["note"].str.split(";|:").str[0]]).size().to_string())
    print("\nconnectors:")
    print(conns.drop(columns="geometry").to_string(index=False))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--candidates", action="store_true", help="write gis/edits.gpkg for review (once)")
    args = p.parse_args()
    cfg = load_config()
    if args.candidates:
        candidates(cfg)
    else:
        sys.exit("only --candidates is implemented so far (PLAN.md step 3 adds the build)")


if __name__ == "__main__":
    main()
