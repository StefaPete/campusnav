"""Shared by the point cloud scripts: config, the app's plan in the work CRS, the app's local metre frame."""
import json
import math
from pathlib import Path

import geopandas as gpd
import numpy as np
import yaml

ROOT = Path(__file__).resolve().parents[2]
M_PER_DEG = 6371008.8 * math.pi / 180  # as js/router.js


def load_config(path=None):
    return yaml.safe_load(Path(path or Path(__file__).with_name('config.yaml')).read_text(encoding='utf-8'))


def load_plan(cfg):
    p = cfg['plan']
    rooms = gpd.read_file(ROOT / p['rooms']).to_crs(cfg['work_crs'])
    walls = gpd.read_file(ROOT / p['walls']).to_crs(cfg['work_crs'])
    levels = json.loads((ROOT / p['levels']).read_text(encoding='utf-8'))
    graph = json.loads((ROOT / p['graph']).read_text(encoding='utf-8'))
    return rooms, walls, levels, graph


def keep_zone(rooms, cfg, level, buffer=None):
    r = rooms[(rooms.level == level) & (rooms.category.isin(cfg['keep_categories']) | rooms.room_id.isin(cfg['keep_rooms']))
              & ~rooms.room_id.isin(cfg['drop_rooms'])]
    return r.union_all().buffer(cfg['keep_buffer_m'] if buffer is None else buffer) if len(r) else None


class Frame:
    """Local metres east / north of the building's centre, the way the app measures (degrees x a constant)."""

    def __init__(self, bounds, crs):
        from pyproj import Transformer
        self.lon0, self.lat0 = round((bounds[0] + bounds[2]) / 2, 7), round((bounds[1] + bounds[3]) / 2, 7)
        self.kx, self.ky = M_PER_DEG * math.cos(math.radians(self.lat0)), M_PER_DEG
        self.t = Transformer.from_crs(crs, 4326, always_xy=True)
        # over a building the change from grid to local metres is linear to < 1 mm: fit it once, apply it to millions of points
        inv = Transformer.from_crs(4326, crs, always_xy=True)
        self.origin = np.array(inv.transform(self.lon0, self.lat0))
        g = self.origin + np.array([[a, b] for a in (-60, 0, 60) for b in (-60, 0, 60)], float)
        A = np.c_[g - self.origin, np.ones(len(g))]
        self.M, *_ = np.linalg.lstsq(A, self.exact(g), rcond=None)
        assert np.abs(A @ self.M - self.exact(g)).max() < 0.002

    def exact(self, xy):
        lon, lat = self.t.transform(xy[:, 0], xy[:, 1])
        return np.c_[(np.asarray(lon) - self.lon0) * self.kx, (np.asarray(lat) - self.lat0) * self.ky]

    def local(self, xy):
        return (xy - self.origin) @ self.M[:2] + self.M[2]

    def from_lonlat(self, lon, lat):
        return np.c_[(np.asarray(lon) - self.lon0) * self.kx, (np.asarray(lat) - self.lat0) * self.ky]
