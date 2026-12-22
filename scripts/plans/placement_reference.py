"""Reference for tests/placement.test.mjs (2026-12-22): for each City West building a few room labels as drawn on its sheet, in
true metres (sheet scale bar) and turned to the sheet's north arrow, so the test can tell a wrong scale or direction whatever
built the data. Reads the local label lists (gis/plans/<code>/, data/building_models_json/), writes
tests/fixtures/placement_cw.json (room ids and rough label positions only). A new building needs a line in SHEETS.
    python scripts/plans/placement_reference.py"""
import csv
import itertools
import json
from pathlib import Path

import numpy as np
from pyproj import Transformer

ROOT = Path(__file__).resolve().parents[2]
IND = ROOT / "data" / "campus" / "CITY_WEST" / "indoor"
# code: (scale of the sheets by the scale bar, north arrow: degrees the sheet must be turned anticlockwise, unit scale of the list)
SHEETS = {"K": (200, 90), "DP": (200, -90), "L": (200, 0), "LB": (200, 90), "JS": (200, 90), "S": (300, 35), "ER": (150, 0),
          "SA": (250, -90), "CC": (200, 0), "GK": (200, 0), "H": (200, 90), "HC": (200, 0), "HH": (200, 0), "N": (150, 0), "LS": (150, 0),
          "DB": (200, 0), "Y": (250, 0), "EH": (200, 0), "AU": (200, 90), "HB": (300, 0), "PH": (250, 0), "BH": (300, 0), "BE": (200, 0),
          "CS": (200, 0), "RR": (200, 0), "WL": (200, 0), "EM": (200, 0), "7B": (150, 0)}
PLAN = {"K", "DP", "L", "LB", "JS", "S", "ER", "SA", "CC", "GK", "H", "HC", "HH", "N", "LS", "RR"}  # own lists: metres at the sheet's scale (RR: round 13)
MODELS = ROOT / "data" / "building_models_json" / "CW"  # model lists: metres as if 1:200


def labels(code):
    if code in PLAN:
        fs, k, i = sorted((ROOT / "gis" / "plans" / ("kaurna" if code == "K" else code)).glob("*_labels.csv")), 1.0, "room_id"
    else:
        fs, k, i = sorted((MODELS / code / "labels").glob("*.csv")), SHEETS[code][0] / 200, "id"
    for f in fs:
        with open(f, encoding="utf-8-sig") as fh:
            yield [(r[i], k * complex(float(r["x_m"]), float(r["y_m"]))) for r in csv.DictReader(fh) if r[i] and r["x_m"]]


def main():
    to_m = Transformer.from_crs(4326, 7854, always_xy=True)
    out = {}
    for b in json.loads((IND / "index.json").read_text(encoding="utf-8"))["buildings"]:
        c = b["code"]
        pos = {r["id"]: complex(*to_m.transform(r["lon"], r["lat"])) for r in b["search"]}
        turn = np.exp(1j * np.radians(SHEETS[c][1]))
        best = []
        for rows in labels(c):  # the floor with most labels that agree with one shift (6 degrees grid tilt, scale 1)
            rows = [(i, p * turn) for i, p in dict(rows).items() if i in pos]
            for (_, p0), a in itertools.product(rows, np.radians(np.arange(-2, 11, 1.5))):
                i0 = next(i for i, p in rows if p == p0)
                ok = [(i, p) for i, p in rows if abs((p - p0) * np.exp(1j * a) + pos[i0] - pos[i]) < 2.5]
                if len(ok) > len(best):
                    best = ok
        step = max(1, len(best) // 12)
        o = best[0][1]
        out[c] = {"sheet_scale": SHEETS[c][0], "north_turn_deg": SHEETS[c][1],
                  "rooms": {i: [round((p - o).real, 1), round((p - o).imag, 1)] for i, p in best[::step][:14]}}
        print(c, len(best), "agreeing labels")
    f = ROOT / "tests" / "fixtures" / "placement_cw.json"
    f.parent.mkdir(exist_ok=True)
    f.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
