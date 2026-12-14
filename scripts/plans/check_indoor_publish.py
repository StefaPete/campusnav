"""Publication rule for plan-derived indoor data (2026-12-09), run by scripts/project_check.ps1.

  python -I scripts/plans/check_indoor_publish.py <committable file list (one per line)>

PASS when: no plan inputs, renders or local plan outputs are committable (data/floorplans/, gis/plans/, *.tif, PDF
renders); indoor web files are committable only under data/campus/CITY_WEST/indoor/ and only as index.json,
<code>_graph.json, <code>_rooms.geojson, <code>_walls.geojson, <code>_outdoor_overlay.json; all their coordinates are
EPSG:4326 lon / lat near Adelaide (no plan-sheet coordinates); tier-2 rooms carry no room id or name and are neither
searchable nor in a graph's room index. Prints one line: PASS|FAIL <detail>.
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INDOOR = "data/campus/CITY_WEST/indoor/"
NAME_RE = re.compile(r"^(index\.json|[A-Z0-9]+_(graph\.json|rooms\.geojson|walls\.geojson|outdoor_overlay\.json))$")
LON, LAT = (129.0, 141.5), (-38.5, -25.5)  # South Australia


def coords(o):
    if isinstance(o, (list, tuple)):
        if len(o) >= 2 and all(isinstance(v, (int, float)) for v in o[:2]):
            yield o[0], o[1]
        else:
            for v in o:
                yield from coords(v)


def main():
    files = [ln.strip() for ln in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines() if ln.strip()]
    bad = [f for f in files if re.match(r"^(data/floorplans/|gis/plans/)", f) or f.lower().endswith((".tif", ".tiff"))
           or (re.search(r"/indoor/", f) and not f.startswith(INDOOR))]
    bad += [f for f in files if f.startswith(INDOOR) and not NAME_RE.match(f[len(INDOOR):])]
    n_rooms = n_t2 = 0
    for f in [f for f in files if f.startswith(INDOOR) and NAME_RE.match(f[len(INDOOR):])]:
        d = json.loads((ROOT / f).read_text(encoding="utf-8"))
        pts = []
        if f.endswith(".geojson"):
            for ft in d["features"]:
                pts += list(coords(ft["geometry"]["coordinates"]))
        elif f.endswith("_graph.json") or f.endswith("_overlay.json"):
            pts += [(n[0], n[1]) for n in d["nodes"]] + list(coords(d.get("geom", [])))
        else:
            for b in d["buildings"]:
                pts += list(coords(b["bounds"])) + [p for lv in b["levels"] for p in coords(lv["outline"]["coordinates"])]
                pts += [(r["lon"], r["lat"]) for r in b["search"]]
                bad += [f"{f}: tier-2 search entry {r['id']}" for r in b["search"] if r.get("tier") == 2]
        off = [p for p in pts if not (LON[0] <= p[0] <= LON[1] and LAT[0] <= p[1] <= LAT[1])]
        if off:
            bad.append(f"{f}: {len(off)} coordinates not EPSG:4326 lon / lat")
        if f.endswith("_rooms.geojson"):
            t1 = {ft["properties"]["room_id"] for ft in d["features"] if ft["properties"]["tier"] == 1}
            t2 = [ft for ft in d["features"] if ft["properties"]["tier"] == 2]
            n_rooms += len(d["features"])
            n_t2 += len(t2)
            bad += [f"{f}: tier-2 room with an id / name" for ft in t2 if ft["properties"]["room_id"] or ft["properties"]["name"]][:1]
            g = ROOT / f.replace("_rooms.geojson", "_graph.json")
            if g.exists():
                extra = set(json.loads(g.read_text(encoding="utf-8"))["rooms"]) - t1
                if extra:
                    bad.append(f"{g.name}: room index holds non-tier-1 ids ({len(extra)})")
    print(("FAIL " + "; ".join(bad[:8])) if bad else
          f"PASS no plan inputs / renders / local outputs committable; indoor files EPSG:4326 only; {n_rooms} rooms, "
          f"{n_t2} tier 2 as generic blocks")


if __name__ == "__main__":
    main()
