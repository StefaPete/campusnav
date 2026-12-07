"""Step 03 - extract building polygons + labels from the campus map PDFs (in PDF pixel space).

"PDF pixel space" = the page rendered at `dpi` with y negated, i.e. exactly the coordinate
system QGIS Georeferencer uses for its .points files (sourceX = col, sourceY = -row).
Outputs per PDF page (or per frame of a page) in _work/pdf/<stem>/ :
  page.png              render at `dpi` of the page / frame -> load in QGIS Georeferencer for GCPs
  pdfspace.gpkg         layers fills_raw (all filled shapes), labels (text spans), buildings
  fill_colours.csv/png  colour histogram incl. how many building-code labels fall inside each
  legend.csv            code -> name pairs parsed from legend/index text
  crops/                one zoomed crop per building polygon (crop_dpi) + contact sheets sheet_NN.png
  codes_visual.csv      (written by hand / Claude: pdf_poly_id, code, name, confidence, note, px, py) -
                        label source when code_regex finds no text codes (codes drawn as outlines);
                        name only for named-only buildings (no code on the map; code empty)
and per campus  out_dir/lookup/<ID>_building_lookup_draft.csv  (existing rows are kept; edit ->
<ID>_building_lookup.csv) and out_dir/qa/<ID>_label_check.md (legend grid vs polygon grid etc.)

Region (pdf_defaults / pdf_overrides, PDF points, y down): clip_pt = map frame; exclude_pt = boxes to
drop (insets); frames = named sub-maps (panels / insets at another scale), each its own stem.
au_fills = fill colours of university buildings -> au_building true; other building fills -> false.
grid_pt = {box, cols, rows} of the map's reference grid, for grid cells per polygon.

Modes (config pdf_defaults.mode / pdf_overrides):
  fill   vector PDF, buildings are filled shapes of certain colours (`building_fills`, or auto)
  stroke vector PDF, buildings are outlines only (`building_strokes`)
  raster scanned / flattened PDF: colour-threshold the render with `building_fills`
"""
from __future__ import annotations

import collections
import re

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import polygonize

from fpcommon import (bldg_key, campus_pdfs, campuses, cli, colour_close, find_pdf, frame_region, hex2rgb, log,
                      pdf_settings, pdf_stem, rgb2hex, run, wd)


# --------------------------------------------------------------------------- vector paths -> polygons
def _bez(p0, p1, p2, p3, n=8):
    t = np.linspace(0, 1, n + 1)[1:, None]
    P = [np.array([p.x, p.y]) for p in (p0, p1, p2, p3)]
    pts = (1 - t) ** 3 * P[0] + 3 * (1 - t) ** 2 * t * P[1] + 3 * (1 - t) * t ** 2 * P[2] + t ** 3 * P[3]
    return [tuple(v) for v in pts]


def path_rings(d) -> list[list[tuple]]:
    rings, cur = [], []

    def flush():
        if len(cur) >= 3:
            rings.append(cur.copy())
        cur.clear()

    for it in d["items"]:
        op = it[0]
        if op == "re":
            flush()
            r = it[1]
            rings.append([(r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)])
            continue
        if op == "qu":
            flush()
            q = it[1]
            rings.append([(q.ul.x, q.ul.y), (q.ur.x, q.ur.y), (q.lr.x, q.lr.y), (q.ll.x, q.ll.y)])
            continue
        if op == "l":
            start, rest = (it[1].x, it[1].y), [(it[2].x, it[2].y)]
        elif op == "c":
            start, rest = (it[1].x, it[1].y), _bez(it[1], it[2], it[3], it[4])
        else:
            continue
        if cur and (abs(cur[-1][0] - start[0]) > 1e-3 or abs(cur[-1][1] - start[1]) > 1e-3):
            flush()
        if not cur:
            cur.append(start)
        cur.extend(rest)
    flush()
    return rings


def rings_to_polygon(rings):
    polys = []
    for r in rings:
        try:
            p = shapely.make_valid(Polygon(r))
        except Exception:
            continue
        if not p.is_empty and p.area > 0:
            polys.append(p)
    if not polys:
        return None
    g = polys[0]
    for p in polys[1:]:                      # even-odd: courtyards become holes
        g = g.symmetric_difference(p)
    g = shapely.make_valid(g)
    parts = [x for x in getattr(g, "geoms", [g]) if x.geom_type in ("Polygon", "MultiPolygon")]
    return shapely.union_all(parts) if parts else None


def to_px(g, s, ox, oy):
    """PDF points (y down) -> render pixels with y negated (QGIS georeferencer convention)."""
    return shapely.transform(g, lambda xy: np.c_[(xy[:, 0] - ox) * s, -(xy[:, 1] - oy) * s])


# --------------------------------------------------------------------------- extraction
def extract_page(cfg, pdf_path, pno: int, S: dict, frame: str | None = None):
    import pymupdf
    doc = pymupdf.open(pdf_path)
    page = doc[pno]
    page.set_rotation(0)
    s = S["dpi"] / 72.0
    box, excl = frame_region(S, frame)
    clip = pymupdf.Rect(*box) & page.rect if box else page.rect
    ox, oy = clip.x0, clip.y0
    page_area_px = clip.width * clip.height * s * s
    stem = pdf_stem(pdf_path.name, pno, frame)
    od = wd(cfg, "pdf", stem, "x").parent
    pix = page.get_pixmap(dpi=S["dpi"], alpha=False, clip=clip)
    # page.png is written only when the render changed: it may be open in the georeferencer, and GCP
    # files refer to its pixels (a frame with GCPs must keep its render: stop instead of overwriting)
    png, pp = pix.tobytes("png"), od / "page.png"
    if not (pp.exists() and pp.read_bytes() == png):
        gcp = [f for f in ("page.png.points", "page.png.aux.xml", "gcps.csv") if (od / f).exists()]
        if pp.exists() and gcp:
            raise SystemExit(f"{stem}: render differs from page.png but GCPs exist ({', '.join(gcp)}) - "
                             "dpi / frame box changed? Restore them or redo the GCPs.")
        pp.write_bytes(png)
    # region filter in pixel space: keep shapes / labels whose representative point is in the frame
    keep_area = to_px(shapely.box(clip.x0, clip.y0, clip.x1, clip.y1), s, ox, oy)
    drop_area = shapely.union_all([to_px(shapely.box(*b), s, ox, oy) for b in excl]) if excl else None

    def in_region(gs):
        pts = gs.representative_point()
        ok = pts.within(keep_area)
        return ok & ~pts.within(drop_area) if drop_area is not None else ok

    # ---- text spans
    lab = []
    lines_txt = []
    for b in page.get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            parts = []
            for sp in ln["spans"]:
                t = sp["text"].strip()
                if not t:
                    continue
                x0, y0, x1, y1 = sp["bbox"]
                parts.append(t)
                lab.append({"text": t, "size": round(sp["size"], 1), "font": sp["font"],
                            "colour": rgb2hex(pymupdf.sRGB_to_rgb(sp["color"])) if isinstance(sp["color"], int) else None,
                            "geometry": to_px(Point((x0 + x1) / 2, (y0 + y1) / 2), s, ox, oy)})
            if parts:
                lines_txt.append(" ".join(parts))
    labels = gpd.GeoDataFrame(lab, geometry="geometry") if lab else gpd.GeoDataFrame(
        columns=["text", "size", "font", "colour", "geometry"], geometry="geometry")
    if len(labels):
        labels = labels[in_region(labels.geometry)].reset_index(drop=True)
    code_re = re.compile(S["code_regex"])
    labels["is_code"] = labels["text"].astype(str).str.match(code_re) if len(labels) else []

    # ---- legend
    leg_re = re.compile(S["legend_regex"])
    legend = {}
    for t in lines_txt:
        m = leg_re.match(t)
        if m and m.group(1) not in legend:
            legend[m.group(1)] = m.group(2).strip()
    pd.DataFrame(sorted(legend.items()), columns=["code", "name"]).to_csv(od / "legend.csv", index=False)

    # ---- shapes
    mode = S["mode"]
    raw = []
    if mode in ("fill", "stroke"):
        for i, d in enumerate(page.get_drawings()):
            want_fill = mode == "fill" and d.get("fill") is not None
            want_stroke = mode == "stroke" and d.get("color") is not None
            if not (want_fill or want_stroke):
                continue
            if want_fill:
                g = rings_to_polygon(path_rings(d))
                if g is None:
                    continue
                raw.append({"seq": i, "fill": rgb2hex(d["fill"]), "stroke": rgb2hex(d.get("color")),
                            "layer": d.get("layer"), "geometry": to_px(g, s, ox, oy)})
            else:
                for r in path_rings(d) + [[(it[1].x, it[1].y), (it[2].x, it[2].y)] for it in d["items"] if it[0] == "l"]:
                    raw.append({"seq": i, "fill": None, "stroke": rgb2hex(d["color"]), "layer": d.get("layer"),
                                "geometry": to_px(LineString(r), s, ox, oy)})
    elif mode == "raster":
        raw = raster_polys(pix, S)
    fills = gpd.GeoDataFrame(raw, geometry="geometry") if raw else gpd.GeoDataFrame(
        columns=["seq", "fill", "stroke", "layer", "geometry"], geometry="geometry")
    if len(fills):
        fills = fills[in_region(fills.geometry)].reset_index(drop=True)
    if mode != "stroke" and len(fills):
        fills["area_px"] = fills.area
        fills = fills[(fills.area_px >= S["min_area_px"]) & (fills.area_px <= S["max_area_frac"] * page_area_px)]

    # ---- colour histogram with label hits (helps choosing building_fills)
    code_pts = labels[labels["is_code"]] if len(labels) else labels
    hist = []
    if mode == "fill" and len(fills):
        fills = fills.reset_index(drop=True)
        hits = collections.Counter()
        if len(code_pts):
            j = gpd.sjoin(code_pts[["geometry"]], fills[["fill", "geometry"]], predicate="within")
            # count each label once per colour (a label can sit on building fill AND campus ground fill)
            j = j.reset_index().drop_duplicates(subset=[j.reset_index().columns[0], "fill"])
            hits = collections.Counter(j["fill"]) if len(j) else collections.Counter()
        for h, grp in fills.groupby("fill"):
            hist.append({"fill": h, "count": len(grp), "median_area_px": round(grp.area_px.median()),
                         "sum_area_px": round(grp.area_px.sum()), "code_labels_inside": hits.get(h, 0)})
        hist = pd.DataFrame(hist).sort_values(["code_labels_inside", "count"], ascending=False)
        hist.to_csv(od / "fill_colours.csv", index=False)
        swatches(hist, od / "fill_colours.png")

    # ---- select building shapes
    if mode == "fill":
        bf = S["building_fills"]
        if bf == "auto":
            bf = auto_fills(hist, len(code_pts))
            log.warning("  %s: AUTO building_fills = %s  (verify in fill_colours.png / page.png!)", stem, bf)
        tol = S["colour_tol"]
        sel = fills[fills["fill"].apply(lambda h: any(colour_close(h, b, tol) for b in bf))] if bf else fills.iloc[0:0]
        geoms = list(sel.geometry)
        au = [g for g, h in zip(sel.geometry, sel["fill"])
              if any(colour_close(h, b, tol) for b in (S.get("au_fills") or []))]
    elif mode == "stroke":
        tol = S["colour_tol"]
        lines = [g for g, c in zip(fills.geometry, fills["stroke"])
                 if any(colour_close(c, b, tol) for b in S["building_strokes"])]
        geoms = [p for p in polygonize(shapely.union_all(lines)) if p.area >= S["min_area_px"]] if lines else []
        au = []
    else:
        geoms = list(fills.geometry)
        au = []

    bld = merge_pieces(geoms)
    # cut shapes at the frame: the PDF clips them visually, but their paths run on (e.g. into the grid ruler)
    bld = gpd.GeoDataFrame(geometry=bld.geometry.intersection(keep_area)) if len(bld) else bld
    bld = bld[bld.area >= S.get("min_building_area_px", 0)].reset_index(drop=True)
    au_u = shapely.union_all(au) if au else None
    bld["au_building"] = [bool(au_u is not None and g.intersection(au_u).area >= 0.5 * g.area) for g in bld.geometry]
    bld = assign_labels(bld, labels, legend, S)
    bld.insert(0, "pdf", pdf_path.name)
    bld.insert(1, "page", pno + 1)
    bld.insert(2, "pdf_poly_id", [f"{stem}_{i:04d}" for i in range(len(bld))])
    bld["code_src"] = np.where(bld["bldg_no"] != "", "text", "")
    bld["code_conf"] = ""
    grid_cells(bld, S, s, ox, oy)
    write_crops(page, bld, s, ox, oy, od / "crops", S)
    vc = od / "codes_visual.csv"
    if (bld["bldg_no"] == "").all() and vc.exists():
        bld = apply_visual_codes(bld, pd.read_csv(vc, dtype=str).fillna(""), stem)
        grid_cells(bld, S, s, ox, oy)

    gp = od / "pdfspace.gpkg"
    gp.unlink(missing_ok=True)
    if len(fills):
        fills.to_file(gp, layer="fills_raw", driver="GPKG")
    if len(labels):
        labels.to_file(gp, layer="labels", driver="GPKG")
    if len(bld):
        bld.to_file(gp, layer="buildings", driver="GPKG")
    log.info("  %s: %d raw shapes, %d buildings (%d labelled), %d text spans, %d legend entries",
             stem, len(fills), len(bld), (bld["bldg_no"].fillna("") != "").sum() if len(bld) else 0,
             len(labels), len(legend))
    return bld, legend


def raster_polys(pix, S):
    from rasterio import features
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].astype(int)
    if S["building_fills"] == "auto":
        raise ValueError("mode=raster needs explicit building_fills colours")
    mask = np.zeros(arr.shape[:2], bool)
    for h in S["building_fills"]:
        mask |= np.sqrt(((arr - np.array(hex2rgb(h))) ** 2).sum(-1)) <= S["colour_tol"]
    out = []
    grow = float(S.get("raster_grow_px", 1.5))          # compensates dark outlines around the fill
    for geom, v in features.shapes(mask.astype(np.uint8), mask=mask):
        g = shapely.geometry.shape(geom)
        # drop holes punched by label text / symbols (keep real courtyards > 5 % of the footprint)
        g = Polygon(g.exterior, [r for r in g.interiors if Polygon(r).area > 0.05 * Polygon(g.exterior).area])
        g = g.buffer(grow, join_style="mitre").simplify(0.8)
        g = shapely.transform(g, lambda xy: np.c_[xy[:, 0], -xy[:, 1]])
        out.append({"seq": -1, "fill": "raster", "stroke": None, "layer": None, "geometry": g})
    return out


def auto_fills(hist, n_codes):
    if hist is None or len(hist) == 0:
        return []
    h = hist[~hist["fill"].apply(lambda x: all(v >= 245 for v in hex2rgb(x)))]   # not white
    h = h[h["code_labels_inside"] > 0].sort_values("code_labels_inside", ascending=False)
    chosen, covered = [], 0
    for _, r in h.iterrows():
        chosen.append(r["fill"])
        covered += r["code_labels_inside"]
        if n_codes and covered >= 0.8 * n_codes:
            break
    return chosen


def merge_pieces(geoms, eps=0.6):
    """union overlapping pieces (shrink-union-grow keeps merely touching buildings apart)."""
    if not geoms:
        return gpd.GeoDataFrame(columns=["geometry"], geometry="geometry")
    u = shapely.union_all([g.buffer(-eps, join_style="mitre") for g in geoms if not g.is_empty])
    parts = [p.buffer(eps, join_style="mitre") for p in getattr(u, "geoms", [u]) if not p.is_empty]
    return gpd.GeoDataFrame(geometry=[p for p in parts if p.area > 0])


def assign_labels(bld, labels, legend, S):
    bld = bld.reset_index(drop=True)
    bld["bldg_no"] = ""
    bld["bldg_name_pdf"] = ""
    bld["n_codes"] = 0
    if not len(bld) or not len(labels):
        return bld
    codes = collections.defaultdict(list)
    names = collections.defaultdict(list)
    sidx = bld.sindex
    for _, L in labels.iterrows():
        pt = L.geometry
        hit = sidx.query(pt, predicate="intersects")
        if L["is_code"]:
            if len(hit) == 0:
                nn, dist = sidx.nearest(pt, max_distance=S["label_max_dist_px"], return_distance=True)
                hit = nn[1][:1] if len(nn[1]) else []
            for i in hit[:1]:
                codes[int(i)].append(L["text"])
        elif len(hit) and len(L["text"]) >= 3 and re.search(r"[A-Za-z]{3}", L["text"]):
            names[int(hit[0])].append((-pt.y, pt.x, L["text"]))
    for i in range(len(bld)):
        cs = list(dict.fromkeys(codes.get(i, [])))
        bld.at[i, "bldg_no"] = ";".join(cs)
        bld.at[i, "n_codes"] = len(cs)
        nm = " ".join(t for _, _, t in sorted(names.get(i, [])))
        if not nm and len(cs) == 1:
            nm = legend.get(cs[0], "")
        bld.at[i, "bldg_name_pdf"] = nm
    # dissolve pieces with the same single code; attach unlabelled pieces touching exactly one labelled piece
    grp = list(range(len(bld)))
    by_code = collections.defaultdict(list)
    for i, c in enumerate(bld["bldg_no"]):
        if c and ";" not in c:
            by_code[c].append(i)
    for idx in by_code.values():
        for i in idx[1:]:
            grp[i] = idx[0]
    for i in range(len(bld)):
        if bld.at[i, "bldg_no"]:
            continue
        nb = [j for j in sidx.query(bld.geometry[i].buffer(1.0), predicate="intersects")
              if j != i and bld.at[j, "bldg_no"]]
        if len({grp[j] for j in nb}) == 1:
            grp[i] = grp[nb[0]]
    bld["grp"] = grp
    out = bld.dissolve(by="grp", aggfunc={"bldg_no": "first", "bldg_name_pdf": "first", "n_codes": "max",
                                          "au_building": "max"})
    return out.reset_index(drop=True)


# --------------------------------------------------------------------------- grid cells, crops, visual codes
def grid_cells(bld, S, s, ox, oy):
    """grid = cell of the representative point, grid_cells = all cells the polygon touches (map grid)."""
    G = S.get("grid_pt")
    bld["grid"], bld["grid_cells"] = "", ""
    if not G or not len(bld):
        return
    x0, y0, x1, y1 = G["box"]
    cols, rows = [str(c) for c in G["cols"]], [str(r) for r in G["rows"]]
    cw, rh = (x1 - x0) / len(cols), (y1 - y0) / len(rows)

    def cell(X, Y):
        i, j = int((X - x0) // cw), int((Y - y0) // rh)
        return f"{rows[j]}{cols[i]}" if 0 <= i < len(cols) and 0 <= j < len(rows) else "?"

    for k, g in bld.geometry.items():
        gp = shapely.transform(g, lambda xy: np.c_[xy[:, 0] / s + ox, -xy[:, 1] / s + oy])   # -> PDF points
        p = gp.representative_point()
        bld.at[k, "grid"] = cell(p.x, p.y)
        cs = set()
        for i in range(len(cols)):
            for j in range(len(rows)):
                if gp.intersects(shapely.box(x0 + i * cw, y0 + j * rh, x0 + (i + 1) * cw, y0 + (j + 1) * rh)):
                    cs.add(f"{rows[j]}{cols[i]}")
        bld.at[k, "grid_cells"] = " ".join(sorted(cs))


def write_crops(page, bld, s, ox, oy, d, S):
    """one zoomed crop per polygon (outline in red, id drawn on) + 3x3 contact sheets for reading codes."""
    import shutil
    import pymupdf
    from PIL import Image, ImageDraw
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    dpi = S.get("crop_dpi", 300)
    k = dpi / 72.0
    tiles = []
    rp = bld.geometry.representative_point()      # anchors codes_visual.csv rows if ids shift between runs
    pd.DataFrame({"pdf_poly_id": bld["pdf_poly_id"], "px": rp.x.round(1), "py": rp.y.round(1),
                  "au_building": bld["au_building"], "grid_cells": bld.get("grid_cells", "")}).to_csv(d / "index.csv", index=False)
    for _, b in bld.iterrows():
        gp = shapely.transform(b.geometry, lambda xy: np.c_[xy[:, 0] / s + ox, -xy[:, 1] / s + oy])
        X0, Y0, X1, Y1 = gp.bounds
        pad = max(18.0, 0.3 * max(X1 - X0, Y1 - Y0))
        r = pymupdf.Rect(X0 - pad, Y0 - pad, X1 + pad, Y1 + pad) & page.rect
        pix = page.get_pixmap(dpi=dpi, alpha=False, clip=r)
        im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        dr = ImageDraw.Draw(im)
        for poly in getattr(gp, "geoms", [gp]):
            dr.line([((x - r.x0) * k, (y - r.y0) * k) for x, y in poly.exterior.coords], fill=(230, 0, 0), width=2)
        short = b["pdf_poly_id"].rsplit("_", 1)[1]
        dr.rectangle([0, 0, 13 * len(short) + 8, 26], fill=(255, 255, 0))
        dr.text((4, 2), short, fill=(0, 0, 0), font_size=22)
        im.save(d / f"{b['pdf_poly_id']}.png")
        tiles.append(im)
    T, n = 460, 3
    for si in range(0, len(tiles), n * n):
        sheet = Image.new("RGB", (n * T, n * T), (255, 255, 255))
        for q, im in enumerate(tiles[si:si + n * n]):
            im = im.copy()
            im.thumbnail((T - 6, T - 6))
            sheet.paste(im, ((q % n) * T + 3, (q // n) * T + 3))
        sheet.save(d / f"sheet_{si // (n * n) + 1:02d}.png")


def apply_visual_codes(bld, vc, stem):
    """codes read from the crops (codes_visual.csv) -> bldg_no; pieces with the same single code dissolve.
    Rows are matched by their px/py point (from crops/index.csv) inside the polygon, else by pdf_poly_id
    (ids follow the merge order and can shift when the extraction settings change)."""
    m, miss = {}, []
    sidx = bld.sindex
    for _, r in vc.iterrows():
        k = None
        if str(r.get("px", "")).strip() and str(r.get("py", "")).strip():
            hit = sidx.query(Point(float(r["px"]), float(r["py"])).buffer(1.0), predicate="intersects")
            k = bld.index[hit[0]] if len(hit) == 1 else None
        if k is None:
            ids = bld.index[bld["pdf_poly_id"] == r["pdf_poly_id"]]
            k = ids[0] if len(ids) and not str(r.get("px", "")).strip() else None
        if k is None:
            miss.append(r["pdf_poly_id"])
        else:
            m[k] = r
    if miss:
        log.warning("  %s: codes_visual.csv rows matching no polygon (re-read crops?): %s", stem, miss)
    for k, b in bld.iterrows():
        r = m.get(k)
        if r is not None:       # confidence also for unlabelled reads (label check lists low / medium ones)
            bld.at[k, "code_conf"] = str(r.get("confidence", "")).strip().lower()
        if r is not None and r["code"].strip():
            bld.at[k, "bldg_no"] = ";".join(c.strip() for c in r["code"].split(";") if c.strip())
            bld.at[k, "code_src"] = "visual"
        elif r is not None and str(r.get("name", "")).strip():      # named-only building (no code on the map)
            # several names on one shape: 'A;B' like codes H;J (s07: one row per name, shared_geom)
            bld.at[k, "bldg_name_pdf"] = ";".join(n.strip() for n in str(r["name"]).split(";") if n.strip())
            bld.at[k, "code_src"] = "visual_name"
    bld["n_codes"] = [len([c for c in x.split(";") if c]) for x in bld["bldg_no"]]
    # pieces with the same single code, or the same single name of a named-only building, dissolve
    single = pd.Series([bldg_key(c, nm if src == "visual_name" and ";" not in nm else "") if n <= 1 else None
                        for c, nm, n, src in zip(bld["bldg_no"], bld["bldg_name_pdf"], bld["n_codes"], bld["code_src"])],
                       index=bld.index).replace("", None)
    grp = single.fillna(pd.Series([f"_{i}" for i in range(len(bld))], index=bld.index))
    rows = []   # explicit group + union (GeoDataFrame.dissolve(sort=False) misaligned geometry and attributes)
    for _, g in bld.groupby(grp, sort=False):
        r = g.iloc[0].to_dict()
        r.update(pdf_poly_id=";".join(g["pdf_poly_id"]), n_codes=int(g["n_codes"].max()),
                 au_building=bool(g["au_building"].any()),
                 code_conf="low" if "low" in set(g["code_conf"]) else r["code_conf"],
                 geometry=shapely.union_all(g.geometry.values))
        rows.append(r)
    out = gpd.GeoDataFrame(rows, geometry="geometry", crs=bld.crs)
    log.info("  %s: visual codes for %d of %d polygons", stem, (out["bldg_no"] != "").sum(), len(out))
    return out


def swatches(hist, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    h = hist.head(30)
    fig, ax = plt.subplots(figsize=(7, 0.32 * len(h) + 0.6))
    for k, (_, r) in enumerate(h.iterrows()):
        ax.add_patch(plt.Rectangle((0, -k), 1, 0.85, color=r["fill"], ec="k", lw=0.3))
        ax.text(1.15, -k + 0.4, f"{r['fill']}  n={r['count']}  codes inside={r['code_labels_inside']}  "
                                 f"median area={r['median_area_px']}px²", va="center", fontsize=8)
    ax.set_xlim(0, 8)
    ax.set_ylim(-len(h), 1)
    ax.axis("off")
    fig.savefig(path, dpi=110, bbox_inches="tight")
    plt.close(fig)


def main():
    def extra(ap):
        ap.add_argument("--all-pdfs", action="store_true", help="explore every PDF (ignores campus mapping)")
    a, cfg = cli(__doc__, extra)
    if a.all_pdfs:
        for p in sorted(cfg["_paths"]["pdf_dir"].rglob("*.pdf")):
            S = pdf_settings(cfg, p.name)
            for f in (S.get("frames") or {None: None}):
                extract_page(cfg, p, int(S.get("page", 1)) - 1, S, f)
        return
    lookup_dir = cfg["_paths"]["out_dir"] / "lookup"
    lookup_dir.mkdir(parents=True, exist_ok=True)
    for c in campuses(cfg, a.campus):
        items = campus_pdfs(cfg, c)
        if not items:
            log.warning("%s: no pdfs configured - skip", c["id"])
            continue
        rows, blds = {}, []
        for name, pno, frame in items:
            S = pdf_settings(cfg, name)
            log.info("%s: %s page %d%s", c["id"], name, pno + 1, f" frame {frame}" if frame else "")
            bld, legend = extract_page(cfg, find_pdf(cfg, name), pno, S, frame)
            blds.append(bld)
            for code, nm in legend.items():
                rows.setdefault(code, {"campus_id": c["id"], "bldg_no": code, "bldg_name": nm})
            for _, b in bld.iterrows():
                for code in filter(None, str(b["bldg_no"]).split(";")):
                    r = rows.setdefault(code, {"campus_id": c["id"], "bldg_no": code, "bldg_name": ""})
                    if not r["bldg_name"]:
                        r["bldg_name"] = b["bldg_name_pdf"]
                if b.get("code_src") == "visual_name":                   # named-only: empty bldg_no
                    for nm in filter(None, str(b["bldg_name_pdf"]).split(";")):
                        rows.setdefault(bldg_key("", nm), {"campus_id": c["id"], "bldg_no": "", "bldg_name": nm})
        lk = write_lookup_draft(lookup_dir / f"{c['id']}_building_lookup_draft.csv", c["id"], rows)
        label_check(cfg, c, pd.concat(blds, ignore_index=True), lk)


# keep: yes (default when empty) | no = drop in s07 (e.g. NOT_A_BUILDING), listed in QA_report.md
LOOKUP_COLS = ["campus_id", "bldg_no", "bldg_name", "grid", "floors_override", "keep", "notes"]


def write_lookup_draft(p, cid, rows):
    """rows found in this run are added; rows already in the draft (e.g. a transcribed legend) are kept."""
    old = pd.read_csv(p, dtype=str).fillna("") if p.exists() else pd.DataFrame(columns=LOOKUP_COLS)
    have = {bldg_key(c, n) for c, n in zip(old["bldg_no"], old["bldg_name"])}
    new = pd.DataFrame([r for k, r in rows.items() if k not in have], columns=["campus_id", "bldg_no", "bldg_name"])
    df = pd.concat([old, new], ignore_index=True).fillna("")
    for col in LOOKUP_COLS:
        if col not in df.columns:
            df[col] = ""
    df["campus_id"] = cid
    df = df[LOOKUP_COLS + [x for x in df.columns if x not in LOOKUP_COLS]]
    df = df.iloc[sorted(range(len(df)), key=lambda i: bldg_key(df["bldg_no"].iat[i], df["bldg_name"].iat[i]))]
    df.to_csv(p, index=False)
    return df


def label_check(cfg, c, bld, lk):
    """cross-check codes (and names of named-only buildings) against the legend: grid cell, low-confidence
    reads, codes without polygon, university polygons without code or name -> out_dir/qa/<ID>_label_check.md (reviewed at Gate 3)."""
    if not len(bld):
        return
    named = bld["code_src"] == "visual_name"                 # named-only buildings (no map code)
    has = bld[(bld["bldg_no"] != "") | named]
    # legend = named rows (transcribed / parsed); codes s03 only added from the map have no name yet;
    # key = code, or N_<SLUG> for a named-only building (fpcommon.bldg_key)
    leg = {bldg_key(r["bldg_no"], r["bldg_name"]): r for _, r in lk.iterrows() if str(r["bldg_name"]).strip()}
    by_code = {}
    for _, b in has.iterrows():
        for code in (b["bldg_no"].split(";") if b["bldg_no"] else
                     [bldg_key("", nm) for nm in str(b["bldg_name_pdf"]).split(";") if nm]):
            by_code.setdefault(code, []).append(b)
    grid_mis, not_in_leg = [], []
    for code, bs in sorted(by_code.items()):
        if code not in leg:
            not_in_leg.append(f"`{code}` ({', '.join(b['pdf_poly_id'] for b in bs)})")
            continue
        g = str(leg[code].get("grid", "")).strip()
        if g and not any(g in str(b["grid_cells"]).split() for b in bs):
            grid_mis.append(f"`{code}` legend {g}, polygon cells {'; '.join(b['grid_cells'] for b in bs)} "
                            f"({', '.join(b['pdf_poly_id'] for b in bs)})")
    low = [f"`{b['pdf_poly_id']}` {b['code_conf']}: read `{b['bldg_no'] or b['bldg_name_pdf'] or '-'}` cells {b['grid_cells']}"
           for _, b in bld[bld["code_conf"].isin(["low", "medium"])].sort_values("code_conf").iterrows()]
    no_poly = [f"`{k}` {r['bldg_name']} ({r.get('grid', '')})" for k, r in sorted(leg.items()) if k not in by_code]
    au_nocode = [f"`{b['pdf_poly_id']}` cells {b['grid_cells']}"
                 for _, b in bld[(bld["au_building"]) & (bld["bldg_no"] == "") & ~named].iterrows()]
    L = [f"# Label check - {c['name']} ({c['id']})\n",
         f"- polygons: {len(bld)} (university {int(bld['au_building'].sum())}, other {int((~bld['au_building']).sum())})",
         f"- with code: {len(has) - int(named.sum())} (text {int((bld['code_src'] == 'text').sum())}, visual {int((bld['code_src'] == 'visual').sum())}); "
         f"named-only (no code): {int(named.sum())}",
         f"- legend entries: {len(leg)}\n"]
    found = []
    for title, items in (("Grid-cell mismatches (legend vs polygon)", grid_mis), ("Low- and medium-confidence reads", low),
                         ("Codes read but not in the legend", not_in_leg), ("Legend codes with no polygon", no_poly),
                         ("University polygons without a code or name", au_nocode)):
        L.append(f"## {title} ({len(items)})")
        L += [f"- {x}" for x in items] or ["- none"]
        L.append("")
        found += [{"section": title, "item": x} for x in items]
    qd = cfg["_paths"]["out_dir"] / "qa"
    qd.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(found, columns=["section", "item"]).to_csv(qd / f"{c['id']}_label_check.csv", index=False)   # -> s08
    (qd / f"{c['id']}_label_check.md").write_text("\n".join(L), encoding="utf-8")
    log.info("%s: label check: %d coded / %d polygons, %d grid mismatches, %d legend codes without polygon, "
             "%d university polygons without code", c["id"], len(has), len(bld), len(grid_mis), len(no_poly), len(au_nocode))


if __name__ == "__main__":
    run(main)
