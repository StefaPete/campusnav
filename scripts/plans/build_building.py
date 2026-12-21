"""Phase 3a slice 2b: one City West building from its Building Records plan sheets, same steps as Kaurna.

  python scripts/plans/build_building.py <code> [--labels-csv] [--backgrounds]

Settings: gis/plans/<code>/config.yaml (local, gitignored), for example

  code: DP                     # room id prefix (DP2-43) and AU footprint bldg_no
  name: David Pank
  sheets: {1: A717PL01.pdf, 2: A717PL02.pdf}
  scale: 200                   # 1:n on A3, from the scale bar
  ground: 1                    # entrance level (external doors on its outline, floor z = DEM there)
  fit_level: 2                 # level fitted to the footprint (default: ground); the others are registered to it
  pscript_levels: [1]          # sheets with text as outlines: labels from <code>_L<nn>_labels.csv
  entry_access: {}             # optional {room id: [steps|walk, note]} read from the sheet
  exceptions: {}               # optional {room id: reason}: listed exceptions to the targets
  floor_from_footprint: []     # optional levels whose ink outline misses floor area: extend it by the fitted footprint
  openings: {}                 # optional {level: [[x, y]]} plan-frame openings the sheet does not draw (open stair foot)

Steps (kaurna_slice1.py, configured per building): scale bar, rigid fit to the AU footprint, level registration
on the lift / stair cores (all walls without a common core), faces, room_partition, doors, stairs / lifts, tiers,
routing factors, entrances = external doors on the ground-floor outline (steps when stair line work outside /
across the outline lies within 3 m, else walk), floor z = median street DEM at the entrances + n x
storey_height_m. Outputs (local): gis/plans/<code>/<code>_plan.gpkg, <code>_graph.json, <code>_build_report.md;
kaurna_web.py exports them for the app.
"""
import argparse
import sys
from pathlib import Path

import yaml
import shapely

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
import kaurna_slice1 as eng  # noqa: E402


def load(code):
    d = ROOT / "gis" / "plans" / code
    cfg = yaml.safe_load((d / "config.yaml").read_text(encoding="utf-8"))
    cfg.setdefault("code", code)
    cfg.setdefault("out", str(d))
    return cfg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("code")
    ap.add_argument("--pdf-dir", type=Path, default=eng.PDF_DIR)
    ap.add_argument("--labels-csv", action="store_true", help="write the label CSV skeletons (PScript levels) and stop")
    ap.add_argument("--backgrounds", action="store_true", help="rewrite the <code>_L0n_bg.tif backgrounds")
    args = ap.parse_args()
    if args.code == "K":
        sys.exit("Kaurna: python scripts/plans/kaurna_slice1.py (its edits and access layers)")
    cfg = load(args.code)
    eng.configure(cfg)
    sheets, sheets_arrow = {}, []
    for level, f in eng.SHEETS.items():
        paths, texts, _ = eng.read_page(args.pdf_dir / f, eng.PT_PER_M)
        if args.labels_csv:
            if level in eng.PSCRIPT_LEVELS:
                rows = eng.write_label_csv(eng.glyph_blocks(paths), level)
                print(f"wrote {eng.labels_csv(level)} ({len(rows)} label blocks)")
            continue
        clip = (cfg.get("clip") or {}).get(level)  # keep only the line work inside this ring (inset drawings, neighbours)
        if clip:
            c = shapely.Polygon(clip)
            sheets_arrow.append(eng.north_arrow(paths, texts))
            paths = [q for q in ({**q, "lines": [x for x in q["lines"] if c.covers(x)], "straight": [x for x in q["straight"] if c.covers(x)],
                                  "arcs": [a for a in q["arcs"] if all(c.covers(shapely.Point(p)) for p in a)]} for q in paths) if q["lines"]]
            texts = [t for t in texts if c.covers(shapely.Point(t["x"], t["y"]))]
        # line work wholly inside a ring: furniture, seat rows, ramp arrows (erase: all; erase_fine: thin lines only, walls stay)
        for ring, w_max in [(r, 99) for r in (cfg.get("erase") or {}).get(level, [])] + [(r, 0.4) for r in (cfg.get("erase_fine") or {}).get(level, [])]:
            c = shapely.Polygon(ring)
            paths = [q for q in paths if q["width"] > w_max or q["color"] is None] + [q for q in ({**q, "lines": [x for x in q["lines"] if not c.covers(x)], "straight": [x for x in q["straight"] if not c.covers(x)],
                                  "arcs": [a for a in q["arcs"] if not all(c.covers(shapely.Point(p)) for p in a)]} for q in paths
                                  if not (q["width"] > w_max or q["color"] is None)) if q["lines"]]
        for ln in (cfg.get("walls") or {}).get(level, []):  # extra wall lines (centre line of a thick solid wall drawn as an outline)
            g = shapely.LineString(ln)
            paths.append({"layer": "", "color": (0.0, 0.0, 0.0), "fill": None, "width": 0.72, "lines": [g], "straight": [g], "arcs": []})
        sheets[level] = (paths, texts)
    if args.labels_csv:
        return
    # north arrow (2026-12-15): config north_deg, else read from the sheets (the most common reading); the fit rotation is held
    # within -north +- NORTH_TOL
    reads = [n for n in (eng.north_arrow(*sheets[L]) for L in sheets) if n is not None] + [n for n in sheets_arrow if n is not None]
    if cfg.get("north_deg") is not None:
        eng.NORTH_DEG = float(cfg["north_deg"])
    elif reads:
        eng.NORTH_DEG = max(set(round(n) for n in reads), key=lambda n: sum(round(x) == n for x in reads))
    print(f"north arrow: {eng.NORTH_DEG} deg (sheets: {reads or 'none'})")
    # openings read from the plan where the sheet draws none (an open stair foot): {level: [[x, y(, kind)]]} in
    # the plan frame, added between the two nearest rooms (as an edits-layer door point would be)
    op = {int(L): [(shapely.Point(p[0], p[1]), p[2] if len(p) > 2 else "opening") for p in pts]
          for L, pts in (cfg.get("openings") or {}).items()}
    # floor: {level: [rings]} floor area whose edge the sheet draws open (balcony rails, glazing, gallery fronts), added to the
    # outline; dividers: {level: [[[x, y], [x, y]], ...]} passable room boundaries (balcony edge, stair foot)
    fl = {int(L): shapely.union_all([shapely.Polygon(r) for r in rs]) for L, rs in (cfg.get("floor") or {}).items()}
    dv = {int(L): [shapely.LineString(q) for q in ls] for L, ls in (cfg.get("dividers") or {}).items()}
    lv = {L: eng.process_level(L, *pt, split_lines=dv.get(L, ()), door_pts=op.get(L, ()), extra_floor=fl.get(L)) for L, pt in sheets.items()}
    ff = [int(L) for L in cfg.get("floor_from_footprint") or [] if int(L) in lv]
    if ff:  # the ink outline misses floor area (facade glazing not on a wall layer): second pass with the
        # fitted AU footprint in the level's plan frame, clipped to the sheet's line work, added to the outline
        a3, reg, _ = eng.anchors(lv)
        ref = eng.footprint_ref()
        for L in ff:
            if reg[L][0] is None:
                continue
            fp = eng.inverse_anchor(eng.inverse_anchor(ref, a3), reg[L][0])
            # partial sheet (fit: containment): the drawn extent within the footprint, not the footprint's undrawn rest
            clip = eng.drawn_extent(lv[L]) if eng.FIT_MODE == "containment" else shapely.box(*lv[L]["wall_ink"].bounds)
            lv[L] = eng.process_level(L, *sheets[L], door_pts=op.get(L, ()), extra_floor=fp.intersection(clip))
            print(f"L{L:02d}: floor outline extended by the fitted footprint ({lv[L]['outline'].area:.0f} m2)")
    eng.build(lv, backgrounds=args.backgrounds)


if __name__ == "__main__":
    main()
