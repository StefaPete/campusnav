"""Shared helpers for the AU campus building-footprint pipeline.

All scripts accept:  --config config.yaml  [--campus ID ...]
Work CRS is GDA2020 / SA Lambert (EPSG:8059) -> metres, valid state-wide
(covers Whyalla in MGA53 and the Adelaide/Mt Gambier campuses in MGA54).
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
log = logging.getLogger("fp")


class _ErrorCount(logging.Handler):
    def __init__(self):
        super().__init__(logging.ERROR)
        self.n = 0

    def emit(self, record):
        self.n += 1


ERRORS = _ErrorCount()
log.addHandler(ERRORS)


def run(main) -> None:
    """Run a step's main(); exit code 1 if it logged any ERROR (e.g. a missing input)."""
    main()
    sys.exit(1 if ERRORS.n else 0)


# --------------------------------------------------------------------------- config
def load_cfg(path: str | Path | None = None) -> dict:
    p = Path(path) if path else HERE / "config.yaml"
    cfg = yaml.safe_load(p.read_text(encoding="utf-8"))
    root = Path(cfg["paths"]["root"])
    if not root.is_absolute():
        root = (p.resolve().parent / root).resolve()
    P = {"root": root}
    for k, v in cfg["paths"].items():
        if k == "root":
            continue
        v = Path(v)
        P[k] = v if v.is_absolute() else root / v
    for k in ("work_dir", "out_dir", "aoi_dir"):
        P[k].mkdir(parents=True, exist_ok=True)
    cfg["_paths"] = P
    cfg.setdefault("crs_work", "EPSG:8059")
    cfg.setdefault("buffer_m", 100)
    return cfg


def cli(description: str, extra=None):
    ap = argparse.ArgumentParser(description=description)
    ap.add_argument("--config", default=str(HERE / "config.yaml"))
    ap.add_argument("--campus", nargs="*", help="campus ids to process (default: all)")
    ap.add_argument("-v", "--verbose", action="store_true")
    if extra:
        extra(ap)
    a = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    cfg = load_cfg(a.config)
    return a, cfg


def campuses(cfg: dict, only: list[str] | None = None) -> list[dict]:
    cs = cfg["campuses"]
    if not only:                      # default: all campuses except those marked excluded (config: excluded: <reason>)
        return [c for c in cs if not c.get("excluded")]
    if only:
        only_u = {o.upper() for o in only}
        cs = [c for c in cs if c["id"].upper() in only_u]
    return cs


def pdf_settings(cfg: dict, pdf_name: str) -> dict:
    s = dict(cfg.get("pdf_defaults", {}))
    s.update((cfg.get("pdf_overrides") or {}).get(pdf_name, {}) or {})
    return s


# --------------------------------------------------------------------------- paths
def wd(cfg, *parts) -> Path:
    p = cfg["_paths"]["work_dir"].joinpath(*parts)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def aoi_path(cfg, cid: str) -> Path:
    return cfg["_paths"]["aoi_dir"] / f"{cid}_AOI_boundary.gpkg"


def bldg_key(code, name="") -> str:
    """lookup / uid key: the map code (upper case), else N_<SLUG OF NAME> for named-only buildings
    (e.g. 'Hawke Building' -> N_HAWKE_BUILDING), else ''."""
    c = str(code or "").strip().upper()
    if c:
        return c
    s = re.sub(r"[^A-Z0-9]+", "_", str(name or "").upper()).strip("_")
    return f"N_{s}" if s else ""


def pdf_stem(pdf_name: str, page: int, frame: str | None = None) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(pdf_name).stem).strip("_")
    return f"{s}_p{page + 1}" + (f"_{frame}" if frame else "")


def frame_region(S: dict, frame: str | None):
    """(box, excludes) in PDF points (x0, y0, x1, y1; y down) for a page or one of its frames.
    frames: {name: [x0,y0,x1,y1]} or {name: {box: [...], exclude: [[...], ...]}}; without frames
    clip_pt is the box. exclude_pt applies to every frame. box None = whole page."""
    exc = [list(b) for b in (S.get("exclude_pt") or [])]
    if frame:
        f = S["frames"][frame]
        if isinstance(f, dict):
            return list(f["box"]), exc + [list(b) for b in (f.get("exclude") or [])]
        return list(f), exc
    box = S.get("clip_pt")
    return (list(box) if box else None), exc


def find_pdf(cfg, pdf_name: str) -> Path:
    d = cfg["_paths"]["pdf_dir"]
    p = d / pdf_name
    if p.exists():
        return p
    hits = list(d.rglob(pdf_name))
    if not hits:
        raise FileNotFoundError(f"{pdf_name} not found under {d}")
    return hits[0]


def campus_pdfs(cfg, campus: dict) -> list[tuple[str, int, str | None]]:
    """[(pdf_name, page_index, frame), ...] for a campus. pdfs entries: 'name.pdf' or 'name.pdf:2'
    (1-based page). A PDF with `frames` in its settings yields one item per frame (own stem + GCPs)."""
    pages = []
    for e in campus.get("pdfs") or []:
        if isinstance(e, dict):
            pages.append((e["file"], int(e.get("page", 1)) - 1))
        elif ":" in str(e) and str(e).rsplit(":", 1)[1].isdigit():
            n, pg = str(e).rsplit(":", 1)
            pages.append((n, int(pg) - 1))
        else:
            pages.append((str(e), int(pdf_settings(cfg, str(e)).get("page", 1)) - 1))
    out = []
    for n, pno in pages:
        frames = pdf_settings(cfg, n).get("frames") or {}
        out += [(n, pno, f) for f in frames] if frames else [(n, pno, None)]
    return out


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, default=str), encoding="utf-8")


def read_json(path: Path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


# --------------------------------------------------------------------------- geometry
def hex2rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def rgb2hex(c) -> str | None:
    if c is None:
        return None
    if max(c) <= 1.0:
        c = [round(v * 255) for v in c]
    return "#{:02x}{:02x}{:02x}".format(*[int(v) for v in c[:3]])


def colour_close(a: str, b: str, tol: float) -> bool:
    ra, rb = hex2rgb(a), hex2rgb(b)
    return sum((x - y) ** 2 for x, y in zip(ra, rb)) ** 0.5 <= tol


def iou(a, b) -> float:
    if a is None or b is None or a.is_empty or b.is_empty:
        return 0.0
    u = a.union(b).area
    return a.intersection(b).area / u if u > 0 else 0.0


def clean(g):
    """make_valid + keep polygonal parts only."""
    import shapely
    from shapely.geometry import MultiPolygon, Polygon, GeometryCollection
    if g is None or g.is_empty:
        return g
    if not g.is_valid:
        g = shapely.make_valid(g)
    if isinstance(g, GeometryCollection) and not isinstance(g, MultiPolygon):
        polys = [p for p in g.geoms if isinstance(p, (Polygon, MultiPolygon))]
        g = shapely.union_all(polys) if polys else Polygon()
    return g


def dem_tiles(cfg) -> list[tuple[str, tuple]]:
    """DEM GeoTIFFs inside the zips of paths.dem_dir, read in place via /vsizip/ (never extracted):
    [(gdal path, (minx, miny, maxx, maxy) in the tile CRS)], one entry per tile name (zips overlap)."""
    import zipfile
    import rasterio
    seen = {}
    d = cfg["_paths"].get("dem_dir")
    for z in sorted(d.glob("*.zip")) if d and d.exists() else []:
        for n in zipfile.ZipFile(z).namelist():
            if n.lower().endswith(".tif") and Path(n).name not in seen:
                path = f"/vsizip/{z.resolve().as_posix()}/{n}"
                with rasterio.open(path) as r:
                    seen[Path(n).name] = (path, tuple(r.bounds), r.crs.to_string())
    return [(p, b) for p, b, _ in seen.values()]


def dem_coverage(cfg, crs):
    """union of the DEM tile extents (assumed EPSG:7854 tiles) in crs."""
    import shapely
    from shapely.geometry import box
    import geopandas as gpd
    t = dem_tiles(cfg)
    if not t:
        return shapely.Polygon()
    return gpd.GeoSeries([shapely.union_all([box(*b) for _, b in t])], crs=7854).to_crs(crs).iloc[0]
