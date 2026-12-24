"""Shared by the point cloud scripts: config, the app's floor plan in the app's own local metres."""
import json
import math
from pathlib import Path

import geopandas as gpd
import numpy as np
import yaml
from shapely import contains_xy, prepare
from shapely.affinity import affine_transform
from shapely.geometry import Polygon
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parents[2]
M_PER_DEG = 6371008.8 * math.pi / 180  # as js/router.js


def load_config(path=None):
    return yaml.safe_load(Path(path or Path(__file__).with_name('config.yaml')).read_text(encoding='utf-8'))


def rot(a):
    return np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])


class Plan:
    """Rooms, walls and building outlines in metres east / north of the building's centre, the way the app measures (degrees x a constant)."""

    def __init__(self, cfg):
        read = lambda k: (ROOT / cfg['plan'][k]).read_text(encoding='utf-8')
        self.cfg, b = cfg, json.loads(read('levels'))['bounds']
        self.lon0, self.lat0 = round((b[0] + b[2]) / 2, 7), round((b[1] + b[3]) / 2, 7)
        self.kx, self.ky = M_PER_DEG * math.cos(math.radians(self.lat0)), M_PER_DEG
        local = lambda k: self._local(gpd.read_file(ROOT / cfg['plan'][k]))
        self.rooms, self.walls, self.outlines = local('rooms'), local('walls'), local('outlines')
        self.graph = json.loads(read('graph'))
        self.outline = self.inside(buffer=0.3)

    def _local(self, g):
        g = g.to_crs(4326)
        g['geometry'] = g.geometry.map(lambda s: affine_transform(s, [self.kx, 0, 0, self.ky, -self.lon0 * self.kx, -self.lat0 * self.ky]))
        return g.set_crs(None, allow_override=True)

    def nodes(self):
        n = np.array([[a, b, l] for a, b, l, *_ in self.graph['nodes']], float)
        return np.c_[(n[:, 0] - self.lon0) * self.kx, (n[:, 1] - self.lat0) * self.ky, n[:, 2]]

    def public(self, level, buffer=None):
        """The rooms whose inside may be published."""
        c, r = self.cfg, self.rooms
        r = r[(r.level == level) & (r.category.isin(c['keep_categories']) | r.room_id.isin(c['keep_rooms'])) & ~r.room_id.isin(c['drop_rooms'])]
        return r.union_all().buffer(c['keep_buffer_m'] if buffer is None else buffer) if len(r) else None

    def shown(self, level):
        """{room id: polygon} of the rooms the photo view shows with walls and furniture: the public ones and config.yaml's view_rooms."""
        c, r = self.cfg, self.rooms
        r = r[(r.level == level) & ((r.category.isin(c['keep_categories']) | r.room_id.isin(c['keep_rooms'])) & ~r.room_id.isin(c['drop_rooms']) | r.room_id.isin(c['view_rooms']))]
        return dict(zip(r.room_id, r.geometry))

    def inside(self, level=None, buffer=0.15):
        """The building without its open-air parts, one floor or all."""
        r = self.rooms[~self.rooms.category.isin(self.cfg['open_air_categories'])]
        return (r if level is None else r[r.level == level]).union_all().buffer(0.4).buffer(buffer - 0.4)


    def storey(self, level, buffer=0.3, corners='round'):
        """A floor as it stands there from outside: its rooms, the stairs and lifts that come up from the floor below, no holes; 0.3: with its wall."""
        r = self.rooms[~self.rooms.category.isin(self.cfg['open_air_categories'])]
        g = r[(r.level == level) | ((r.level == level - 1) & (r.category == 'stair'))].union_all()
        g = g.buffer(0.6, join_style=corners).buffer(buffer - 0.6, join_style=corners)
        return unary_union([Polygon(p.exterior) for p in getattr(g, 'geoms', [g]) if p.area > 4])


class Zone:
    """Fast test 'is this point in the polygon?' for many millions of points: a picture of the polygon, 5 cm per pixel."""

    def __init__(self, poly, px=0.05):
        x0, y0, x1, y1 = poly.bounds
        self.x0, self.y0, self.px = x0 - px, y0 - px, px
        w, h = int((x1 - x0) / px) + 3, int((y1 - y0) / px) + 3
        X, Y = np.meshgrid(self.x0 + (np.arange(w) + 0.5) * px, self.y0 + (np.arange(h) + 0.5) * px)
        prepare(poly)
        self.im = contains_xy(poly, X, Y)

    def __call__(self, x, y):
        i, j = np.floor((x - self.x0) / self.px).astype(np.int32), np.floor((y - self.y0) / self.px).astype(np.int32)
        k = (i >= 0) & (j >= 0) & (i < self.im.shape[1]) & (j < self.im.shape[0])
        out = np.zeros(np.shape(x), bool)
        out[k] = self.im[j[k], i[k]]
        return out
