"""Rigid fit (rotation + translation, scale 1) of a floor-plan outline to a building footprint.

  python scripts/fit_plan.py
      P Building defaults: pilot L1 outline (config.yaml inputs.indoor_gpkg, layer floor_outlines,
      level 1) -> OSM way/80334987 from the footprint pipeline's OSM cache; writes gis/p_anchor.json.

  python scripts/fit_plan.py --plan PLAN.gpkg --plan-layer L --plan-where level=1 \\
      --ref REF.gpkg --ref-layer osm_buildings --ref-id way/123 --out gis/X_anchor.json
      Any plan / footprint pair (Phase 3 building plans).

  python scripts/fit_plan.py --diagnose [--prescale 1.0266] [--compare GPKG LAYER FIELD ID]
      Diagnostic only, writes nothing: rigid vs free-scale (similarity) fit against the
      reference (and --compare footprints), also for the plan divided by --prescale.
      Anchors are always rigid (scale 1).

Method: start at the centroid offset with the rotation candidates from the principal axes
(axis difference + k x 90 deg) and 0 deg; trimmed ICP (90 % of the points) on the plan outline
densified every 0.5 m against the footprint boundary; the start with the best IoU wins.
Residuals: distance of each plan outline sample point (0.5 m) to the footprint boundary
(median, RMS, max), symmetric Hausdorff of the densified boundaries, IoU, centroid offset.

The anchor JSON holds the transform p' = R(rotation_deg) (p - origin) + origin + (dx, dy) in the
plan CRS, the reference footprint (WKT, plan CRS) and the residuals before / after. build_data.py
applies it (apply_anchor) to every geometry it reads; `enabled: false` there builds the raw position.
"""
import argparse
import json
import sys
from datetime import date
from pathlib import Path

import geopandas as gpd
import numpy as np
import shapely
import yaml

ROOT = Path(__file__).resolve().parent.parent
STEP = 0.5     # m; outline densification for ICP and residuals
TRIM = 0.9     # quantile of residuals kept per ICP iteration
ITERS = 60
LIMITS = {"median_m": 0.5, "rms_m": 1.0, "iou_min": 0.95}


def boundary_points(geom, step=STEP):
    """Points every `step` m along all rings (exterior and holes) of a polygonal geometry."""
    rings = [r for p in shapely.get_parts(geom) for r in [p.exterior, *p.interiors]]
    return np.vstack([shapely.get_coordinates(shapely.segmentize(r, step))[:-1] for r in rings])


def transform_xy(xy, a):
    """Apply an anchor dict (rotation_deg, origin, dx, dy, optional scale; default 1) to an (n, 2) array."""
    t = np.radians(a["rotation_deg"])
    R = a.get("scale", 1.0) * np.array([[np.cos(t), -np.sin(t)], [np.sin(t), np.cos(t)]])
    o = np.asarray(a["origin"], float)
    return (np.asarray(xy, float) - o) @ R.T + o + (a["dx"], a["dy"])


def apply_anchor(geom, a):
    """Apply an anchor transform to a shapely geometry (or array of geometries); z untouched."""
    return shapely.transform(geom, lambda c: transform_xy(c, a))


def residuals(plan, ref):
    """Residual statistics of a plan outline against a reference footprint (same CRS, metres)."""
    p = boundary_points(plan)
    d = shapely.distance(shapely.points(p), ref.boundary)
    d_back = shapely.distance(shapely.points(boundary_points(ref)), plan.boundary)
    return {"median_m": round(float(np.median(d)), 3), "rms_m": round(float(np.sqrt((d ** 2).mean())), 3),
            "max_m": round(float(d.max()), 3), "hausdorff_m": round(float(max(d.max(), d_back.max())), 3),
            "iou": round(plan.intersection(ref).area / plan.union(ref).area, 4),
            "centroid_dx_m": round(ref.centroid.x - plan.centroid.x, 3),
            "centroid_dy_m": round(ref.centroid.y - plan.centroid.y, 3)}


def within_limits(r, limits=LIMITS):
    return r["median_m"] <= limits["median_m"] and r["rms_m"] <= limits["rms_m"] and r["iou"] >= limits["iou_min"]


def principal_angle(geom):
    xy = boundary_points(geom)
    w, v = np.linalg.eigh(np.cov((xy - xy.mean(0)).T))
    return np.degrees(np.arctan2(v[1, -1], v[0, -1]))


def icp(src, ref_line, origin, rot0, t0, free_scale=False):
    """Trimmed point-to-boundary ICP; returns (rotation_deg, dx, dy, scale) about origin.
    free_scale: similarity (Umeyama) instead of rigid; diagnostic only."""
    th = np.radians(rot0)
    R = np.array([[np.cos(th), -np.sin(th)], [np.sin(th), np.cos(th)]])  # includes the scale
    t = np.asarray(t0, float)
    for _ in range(ITERS):
        cur = (src - origin) @ R.T + origin + t
        tgt = shapely.get_coordinates(shapely.line_interpolate_point(
            ref_line, shapely.line_locate_point(ref_line, shapely.points(cur))))
        r = np.linalg.norm(cur - tgt, axis=1)
        keep = r <= np.quantile(r, TRIM)
        A, B = cur[keep], tgt[keep]
        ma, mb = A.mean(0), B.mean(0)
        U, S, Vt = np.linalg.svd((A - ma).T @ (B - mb))
        D = np.diag([1, np.sign(np.linalg.det(Vt.T @ U.T))])
        dR = Vt.T @ D @ U.T
        if free_scale:
            dR = dR * (np.trace(np.diag(S) @ D) / ((A - ma) ** 2).sum())
        R, t = dR @ R, dR @ (origin + t - ma) + mb - origin
    return (float(np.degrees(np.arctan2(R[1, 0], R[0, 0]))), float(t[0]), float(t[1]),
            float(np.sqrt(abs(np.linalg.det(R)))))


def fit(plan, ref, free_scale=False, rot_window=None):
    """Best rigid anchor of `plan` onto `ref` (both shapely polygons in one metric CRS).
    free_scale: similarity fit with a 'scale' key (diagnostic only; anchors stay rigid).
    rot_window: (centre_deg, tol_deg), e.g. from the sheet's north arrow: only starts and results within it (best overall
    when none ends within it)."""
    origin = np.array(plan.centroid.coords[0])
    t0 = np.array(ref.centroid.coords[0]) - origin
    diff = principal_angle(ref) - principal_angle(plan)
    starts = sorted({0.0, *[round((diff + k * 90 + 180) % 360 - 180, 6) for k in range(4)]})
    if rot_window is not None:
        c, tol = rot_window
        off = lambda a: abs((a - c + 180) % 360 - 180)  # noqa: E731
        starts = sorted({round(c, 6), *[s for s in starts if off(s) <= tol]})
    src, line = boundary_points(plan), shapely.get_parts(ref.boundary)
    line = line[0] if len(line) == 1 else shapely.line_merge(ref.boundary)
    best = None
    for rot0 in starts:
        rot, dx, dy, scale = icp(src, line, origin, rot0, t0, free_scale)
        a = {"rotation_deg": round(rot, 4), "origin": [round(float(v), 3) for v in origin],
             "dx": round(dx, 3), "dy": round(dy, 3)}
        if free_scale:
            a["scale"] = round(scale, 5)
        iou = residuals(apply_anchor(plan, a), ref)["iou"]
        inside = rot_window is None or off(rot) <= rot_window[1]
        if best is None or (inside, iou) > best[0]:
            best = ((inside, iou), a)
    return best[1]


def shape_stats(g):
    """Area, perimeter and the sides of the minimum rotated rectangle (length >= width)."""
    r = shapely.get_coordinates(shapely.minimum_rotated_rectangle(g))
    sides = sorted(np.linalg.norm(np.diff(r[:3], axis=0), axis=1), reverse=True)
    return {"area_m2": round(g.area, 1), "perimeter_m": round(g.exterior.length if g.geom_type == "Polygon"
                                                              else g.boundary.length, 1),
            "length_m": round(float(sides[0]), 2), "width_m": round(float(sides[1]), 2)}


def diagnose(plan, refs, prescale):
    """Print rigid vs free-scale fits of plan (as is and divided by prescale) against each reference."""
    from shapely import affinity
    plans = {"plan": plan}
    if prescale and prescale != 1:
        plans[f"plan / {prescale}"] = affinity.scale(plan, 1 / prescale, 1 / prescale, origin="centroid")
    print("\nshape (minimum rotated rectangle):")
    for k, g in {**plans, **refs}.items():
        st = shape_stats(g)
        print(f"  {k:22} " + ", ".join(f"{x} {v}" for x, v in st.items()))
    for rk, ref in refs.items():
        rs = shape_stats(ref)
        for pk, g in plans.items():
            ps = shape_stats(g)
            print(f"\n{pk} vs {rk}: sqrt(area ratio) {np.sqrt(g.area / ref.area):.4f}, perimeter ratio "
                  f"{ps['perimeter_m'] / rs['perimeter_m']:.4f}, length ratio {ps['length_m'] / rs['length_m']:.4f}, "
                  f"width ratio {ps['width_m'] / rs['width_m']:.4f}")
            for free in (False, True):
                a = fit(g, ref, free_scale=free)
                r = residuals(apply_anchor(g, a), ref)
                print(f"  {'similarity' if free else 'rigid':10} scale {a.get('scale', 1.0):.5f} rotation "
                      f"{a['rotation_deg']:+.3f} deg dx {a['dx']:+.3f} dy {a['dy']:+.3f} m | "
                      + ", ".join(f"{x} {v}" for x, v in r.items() if not x.startswith("centroid")))


def main():
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text()) if (ROOT / "config.yaml").exists() else {}
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--plan", default=cfg.get("inputs", {}).get("indoor_gpkg", "gis/P_Building_indoor.gpkg"))
    p.add_argument("--plan-layer", default="floor_outlines")
    p.add_argument("--plan-where", default="level=1", help="FIELD=VALUE selecting the plan outline")
    p.add_argument("--ref", default="gis/footprints/_work/osm/MAWSON_LAKES_osm_levels.gpkg")
    p.add_argument("--ref-layer", default="osm_buildings")
    p.add_argument("--ref-id", default="way/80334987")
    p.add_argument("--ref-id-field", default="osm_id")
    p.add_argument("--ref-attribution", default="(c) OpenStreetMap contributors, ODbL 1.0")
    p.add_argument("--out", default="gis/p_anchor.json")
    p.add_argument("--disabled", action="store_true", help="write enabled: false (build the raw position)")
    p.add_argument("--diagnose", action="store_true",
                   help="print rigid vs free-scale (similarity) fits; writes nothing (anchors stay rigid)")
    p.add_argument("--prescale", type=float, default=1.0266,
                   help="--diagnose: also test the plan divided by this factor (the P pilot's scale-up)")
    p.add_argument("--compare", nargs=4, action="append", default=[], metavar=("GPKG", "LAYER", "FIELD", "ID"),
                   help="--diagnose: extra reference footprint, e.g. an MS building")
    a = p.parse_args()

    plan_df = gpd.read_file(ROOT / a.plan, layer=a.plan_layer)
    field, value = a.plan_where.split("=", 1)
    sel = plan_df[plan_df[field].astype(str) == value]
    if sel.empty:
        sys.exit(f"no plan outline with {a.plan_where}")
    plan, crs = sel.geometry.union_all(), plan_df.crs
    ref_df = gpd.read_file(ROOT / a.ref, layer=a.ref_layer)
    ref_df = ref_df[ref_df[a.ref_id_field] == a.ref_id]
    if ref_df.empty:
        sys.exit(f"{a.ref_id} not in {a.ref} / {a.ref_layer}")
    ref = ref_df.to_crs(crs).geometry.union_all()

    if a.diagnose:
        refs = {a.ref_id: ref}
        for f, layer, field, rid in a.compare:
            df = gpd.read_file(ROOT / f, layer=layer)
            df = df[df[field].astype(str) == rid]
            if df.empty:
                sys.exit(f"{rid} not in {f} / {layer}")
            refs[rid] = df.to_crs(crs).geometry.union_all()
        diagnose(plan, refs, a.prescale)
        return
    anchor = fit(plan, ref)
    before, after = residuals(plan, ref), residuals(apply_anchor(plan, anchor), ref)
    out = {
        "description": "Rigid re-anchor (scale 1) of a floor plan onto a building footprint, written by "
                       "scripts/fit_plan.py; applied by scripts/build_data.py. "
                       "p' = R(rotation_deg) (p - origin) + origin + (dx, dy).",
        "enabled": not a.disabled,
        "crs": crs.to_string(),
        **anchor,
        "shift_m": round(float(np.hypot(anchor["dx"], anchor["dy"])), 3),
        "plan": {"source": f"{Path(a.plan).as_posix()} layer {a.plan_layer} where {a.plan_where}",
                 "area_m2": round(plan.area, 1)},
        "reference": {"id": a.ref_id, "source": f"{a.ref_layer} ({a.ref_id_field})", "attribution": a.ref_attribution,
                      "area_m2": round(ref.area, 1), "wkt": shapely.to_wkt(ref, rounding_precision=2)},
        "fit": {"method": "principal-axes start + trimmed ICP (point to boundary), best IoU",
                "sample_step_m": STEP, "trim_quantile": TRIM, "iterations": ITERS},
        "limits": LIMITS,
        "residuals": {"before": before, "after": after},
        "created": date.today().isoformat(),
    }
    (ROOT / a.out).write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {a.out}: rotation {anchor['rotation_deg']:+.3f} deg about {anchor['origin']}, "
          f"dx {anchor['dx']:+.3f} dy {anchor['dy']:+.3f} m")
    for k, r in (("before", before), ("after", after)):
        print(f"  {k:6}: " + ", ".join(f"{x} {v}" for x, v in r.items()))
    if not within_limits(after):
        sys.exit(f"fit outside the limits {LIMITS}")


if __name__ == "__main__":
    main()
