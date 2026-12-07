"""Step 00 - inventory of the campus map PDFs and the 3D city model.

Run this FIRST and read _work/inventory/inventory.md. It tells you:
  * per PDF/page: vector vs raster, #filled paths, fill-colour histogram, #text spans,
    candidate building codes, optional content layers (OCGs), GeoPDF georeferencing
  * which campus each PDF probably belongs to (keyword match) -> fill config.yaml `pdfs:`
  * 3D city model: file types, sizes, CRS hints, attribute names, height/storey fields
Also renders a PNG preview per page.
"""
from __future__ import annotations

import collections
import json
import re
from pathlib import Path

from fpcommon import cli, log, pdf_settings, pdf_stem, rgb2hex, wd, run

CAMPUS_KEYWORDS = {
    "CITY_EAST": ["city east", "north terrace", "frome", "cityeast", "city_east"],
    "CITY_WEST": ["city west", "citywest", "city_west", "hindley"],
    "MAWSON_LAKES": ["mawson"],
    "MAGILL": ["magill"],
    "WAITE": ["waite", "urrbrae"],
    "ROSEWORTHY": ["roseworthy"],
    "MOUNT_GAMBIER": ["gambier"],
    "WHYALLA": ["whyalla"],
}


def guess_campus(text: str) -> list[str]:
    t = text.lower()
    return [cid for cid, kws in CAMPUS_KEYWORDS.items() if any(k in t for k in kws)]


def inspect_pdf(cfg, path: Path) -> dict:
    import pymupdf
    s = pdf_settings(cfg, path.name)
    code_re = re.compile(s["code_regex"])
    raw = path.read_bytes()
    info = {"file": str(path.relative_to(cfg["_paths"]["pdf_dir"])), "size_mb": round(len(raw) / 1e6, 2),
            "geopdf_markers": [m for m in ("/GPTS", "/LGIDict", "/Measure", "/VP") if m.encode() in raw]}
    doc = pymupdf.open(path)
    info["pages"] = doc.page_count
    info["metadata"] = {k: v for k, v in (doc.metadata or {}).items() if v}
    try:
        info["layers_ocg"] = [v.get("name") for v in (doc.get_ocgs() or {}).values()]
    except Exception:
        info["layers_ocg"] = []
    info["page_info"] = []
    for pno in range(doc.page_count):
        page = doc[pno]
        page.set_rotation(0)
        dr = page.get_drawings()
        fills = collections.Counter()
        fill_area = collections.defaultdict(float)
        strokes = collections.Counter()
        for d in dr:
            r = d.get("rect")
            if d.get("fill") is not None:
                h = rgb2hex(d["fill"])
                fills[h] += 1
                fill_area[h] += abs(r.width * r.height) if r else 0
            if d.get("color") is not None:
                strokes[rgb2hex(d["color"])] += 1
        spans = []
        for b in page.get_text("dict")["blocks"]:
            for ln in b.get("lines", []):
                for sp in ln["spans"]:
                    if sp["text"].strip():
                        spans.append(sp["text"].strip())
        imgs = page.get_images(full=True)
        codes = sorted({t for t in spans if code_re.match(t)})
        pinfo = {
            "page": pno + 1, "size_pt": [round(page.rect.width), round(page.rect.height)],
            "n_paths": len(dr), "n_filled": sum(fills.values()), "n_images": len(imgs),
            "n_text_spans": len(spans),
            "kind": "vector" if len(dr) > 50 else ("raster/scanned" if imgs else "sparse"),
            "top_fills": [(h, n, round(fill_area[h])) for h, n in fills.most_common(15)],
            "top_strokes": strokes.most_common(8),
            "candidate_codes": codes[:120], "n_candidate_codes": len(codes),
            "text_sample": spans[:60],
        }
        # preview render
        png = wd(cfg, "inventory", f"{pdf_stem(path.name, pno)}.png")
        page.get_pixmap(dpi=72).save(png)
        pinfo["preview"] = str(png)
        info["page_info"].append(pinfo)
        info.setdefault("all_text", []).extend(spans)
    info["campus_guess"] = guess_campus(path.name + " " + " ".join(info.get("all_text", [])[:400]))
    info.pop("all_text", None)
    return info


def inspect_citymodel(cfg) -> dict:
    root = cfg["_paths"]["citymodel_dir"]
    if not root.exists():
        return {"error": f"{root} not found"}
    files = [p for p in root.rglob("*") if p.is_file()]
    by_ext = collections.Counter(p.suffix.lower() for p in files)
    out = {"root": str(root), "n_files": len(files),
           "by_ext": dict(by_ext), "total_mb": round(sum(p.stat().st_size for p in files) / 1e6, 1),
           "samples": []}
    seen = set()
    for p in sorted(files, key=lambda x: x.stat().st_size):
        ext = p.suffix.lower()
        if ext in seen:
            continue
        seen.add(ext)
        smp = {"file": str(p.relative_to(root)), "mb": round(p.stat().st_size / 1e6, 2)}
        try:
            head = p.open("rb").read(4000).decode("utf-8", "ignore")
            if ext in (".gml", ".xml", ".citygml"):
                smp["srsName"] = re.findall(r'srsName="([^"]+)"', head)[:3]
                smp["has_storeys"] = "storeysAboveGround" in p.read_text("utf-8", "ignore")[:5_000_000]
                smp["head"] = head[:800]
            elif ext in (".json", ".cityjson", ".jsonl"):
                smp["head"] = head[:800]
            elif ext in (".gpkg", ".shp", ".fgb", ".geojson", ".gdb", ".kml"):
                import pyogrio
                info = pyogrio.read_info(p)
                smp.update({"crs": info.get("crs"), "geometry_type": info.get("geometry_type"),
                            "fields": list(info.get("fields", [])), "features": info.get("features")})
            elif ext in (".prj", ".txt", ".md", ".mtl", ".xyz"):
                smp["head"] = head[:800]
            else:
                smp["note"] = "binary - mesh/other; see s05_citymodel.py supported formats"
        except Exception as e:  # pragma: no cover
            smp["error"] = repr(e)
        out["samples"].append(smp)
    return out


def main():
    a, cfg = cli(__doc__)
    pdir = cfg["_paths"]["pdf_dir"]
    pdfs = sorted(pdir.rglob("*.pdf")) if pdir.exists() else []
    log.info("found %d PDFs under %s", len(pdfs), pdir)
    inv = {"pdfs": [], "citymodel": None}
    for p in pdfs:
        log.info("inspect %s", p.name)
        try:
            inv["pdfs"].append(inspect_pdf(cfg, p))
        except Exception as e:
            inv["pdfs"].append({"file": p.name, "error": repr(e)})
    inv["citymodel"] = inspect_citymodel(cfg)
    jpath = wd(cfg, "inventory", "inventory.json")
    jpath.write_text(json.dumps(inv, indent=2, default=str), encoding="utf-8")

    # markdown summary
    L = ["# Inventory\n", "## Campus map PDFs\n",
         "| file | pages | kind | filled paths | text spans | codes | GeoPDF | campus guess |",
         "|---|---|---|---|---|---|---|---|"]
    for d in inv["pdfs"]:
        if "error" in d:
            L.append(f"| {d['file']} | ERROR {d['error']} |||||||")
            continue
        for pi in d["page_info"]:
            L.append(f"| {d['file']} | {pi['page']}/{d['pages']} | {pi['kind']} | {pi['n_filled']} | "
                     f"{pi['n_text_spans']} | {pi['n_candidate_codes']} | {','.join(d['geopdf_markers']) or '-'} | "
                     f"{','.join(d['campus_guess']) or '?'} |")
    L.append("\n### Fill colours per page (hex, count, bbox-area pt²)\n")
    for d in inv["pdfs"]:
        for pi in d.get("page_info", []):
            L.append(f"- **{d['file']} p{pi['page']}**: " + ", ".join(f"`{h}`×{n}" for h, n, _ in pi["top_fills"][:10]))
            L.append(f"  - codes: {' '.join(pi['candidate_codes'][:60])}")
    L.append("\n## 3D city model\n```json\n" + json.dumps(inv["citymodel"], indent=1, default=str)[:6000] + "\n```")
    L.append("\n## Suggested `pdfs:` mapping\n```yaml")
    for d in inv["pdfs"]:
        L.append(f"# {d.get('file')}: {d.get('campus_guess')}")
    L.append("```")
    md = wd(cfg, "inventory", "inventory.md")
    md.write_text("\n".join(L), encoding="utf-8")
    log.info("wrote %s and %s", md, jpath)


if __name__ == "__main__":
    run(main)
