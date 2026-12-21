"""Read vector floor-plan PDF pages (City West Building Records sheets) into line work in metres.

Frame: the displayed (rotated) page, origin top-left, x right, y up (y = -page y), metres via the
scale bar (pt_per_m). Curves are sampled; each path keeps its layer (optional content group),
stroke colour / width, fill and whether it is a door-swing candidate (quarter-circle Bezier)."""
from pathlib import Path

try:
    import pymupdf as fitz
except ImportError:  # older PyMuPDF
    import fitz
import numpy as np
import shapely
from shapely.geometry import LineString

CURVE_STEPS = 8
DRAW_AREA = (0.815, 0.06)  # drawing area: x < 0.815 W (left of the title block), y > 0.06 H (below the bar)


def bezier(p0, p1, p2, p3, n=CURVE_STEPS):
    t = np.linspace(0, 1, n + 1)[:, None]
    return (1 - t) ** 3 * p0 + 3 * (1 - t) ** 2 * t * p1 + 3 * (1 - t) * t ** 2 * p2 + t ** 3 * p3


def read_page(pdf: Path, pt_per_m: float):
    """(paths, texts, size_m). paths: dicts layer, color, fill, width (pt), lines [LineString m, curves
    sampled], straight [the non-curve lines], arcs [(p0, p1, p2, p3) m]; texts: dicts text, x, y (m, centre of the span), size (pt)."""
    page = fitz.open(pdf)[0]
    m = page.rotation_matrix  # unrotated page space (drawings, text) -> displayed page, origin (0, 0)
    W, H = page.rect.width, page.rect.height  # page.rect is already the displayed (rotated) size
    k = 1.0 / pt_per_m

    def xy(p):
        q = p * m
        return np.array([q.x * k, -q.y * k])

    paths = []
    for d in page.get_drawings():
        r = d["rect"] * m
        if not (r.x1 < DRAW_AREA[0] * W and r.y0 > DRAW_AREA[1] * H):
            continue
        lines, arcs, straight = [], [], []
        for it in d["items"]:
            if it[0] == "l":
                lines.append(LineString([xy(it[1]), xy(it[2])]))
                straight.append(lines[-1])
            elif it[0] == "c":
                P = [xy(p) for p in it[1:5]]
                arcs.append(P)
                lines.append(LineString(bezier(*P)))
            elif it[0] == "re":
                q = it[1]
                c = [xy(fitz.Point(q.x0, q.y0)), xy(fitz.Point(q.x1, q.y0)), xy(fitz.Point(q.x1, q.y1)),
                     xy(fitz.Point(q.x0, q.y1))]
                lines.append(LineString(c + [c[0]]))
                straight.append(lines[-1])
            elif it[0] == "qu":
                q = it[1]
                c = [xy(q.ul), xy(q.ur), xy(q.lr), xy(q.ll)]
                lines.append(LineString(c + [c[0]]))
                straight.append(lines[-1])
        paths.append({"layer": d.get("layer") or "", "color": d.get("color"), "fill": d.get("fill"),
                      "width": round(d.get("width") or 0, 2), "lines": lines, "straight": straight, "arcs": arcs})
    texts = []
    for b in page.get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            for s in ln["spans"]:
                t = s["text"].strip()
                if t:
                    x0, y0, x1, y1 = s["bbox"]  # unrotated page space, like the drawings
                    cx, cy = xy(fitz.Point((x0 + x1) / 2, (y0 + y1) / 2))
                    texts.append({"text": t, "x": float(cx), "y": float(cy), "size": round(s["size"], 1)})
    return paths, texts, (W * k, H * k)


def door_swings(arcs, max_r=1.6, min_r=0.5):
    """Quarter-circle door swings from Bezier arcs: (hinge, end_a, end_b, radius). The hinge is the
    centre of the circle through the end points whose tangents are the control-point directions."""
    out = []
    for p0, p1, p2, p3 in arcs:
        chord = np.linalg.norm(p3 - p0)
        r = chord / np.sqrt(2)
        if not (min_r <= r <= max_r):
            continue
        mid = (p0 + p3) / 2
        perp = np.array([-(p3 - p0)[1], (p3 - p0)[0]]) / chord
        bulge = bezier(p0, p1, p2, p3, 2)[1]  # curve mid point lies away from the centre
        c1, c2 = mid + perp * chord / 2, mid - perp * chord / 2
        hinge = c1 if np.linalg.norm(bulge - c1) > np.linalg.norm(bulge - c2) else c2
        if abs(np.linalg.norm(bulge - hinge) - r) > 0.08 * r:  # not a circular quarter arc
            continue
        out.append((hinge, p0, p3, r))
    return out


def union_lines(lines):
    return shapely.union_all(np.asarray(lines, dtype=object)) if lines else shapely.GeometryCollection()
