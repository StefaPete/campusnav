"""A large scan -> smaller .laz files with the same surfaces, on the PC that holds it (first step for scans over a few hundred MB).

Points in the same small cube (voxel) become one: mean place and colour, near measurements count more than far ones. Points measured from
farther than max_range are left out (the scanner's camera colours only up to 30 m). Coordinates stay the scan's own.
Memory: about 30 bytes per point kept, whatever the size of the scan.
Usage: python scripts/pointcloud/prepare.py FILE.laz [FILE.laz ...] [--out gis/plans/P_scan/_prep] [--voxel 0.015] [--max-range 30]
"""
import argparse
import json
import time
from pathlib import Path

import laspy
import numpy as np

TILE = 16.0  # m; voxels are merged tile by tile
NO_COLOUR = 8192  # Aura gives points its camera did not see this red, green and blue; they count for the shape only


def merge(p, c, w, voxel):
    """One point per voxel: weighted mean of place (float32) and colour (uint16), summed weight."""
    o = np.floor(p.min(0) / voxel) * voxel
    k = np.floor((p - o) / voxel).astype(np.int64)
    n = k.max(0) + 1
    order = np.argsort((k[:, 0] * n[1] + k[:, 1]) * n[2] + k[:, 2], kind='stable')
    key = ((k[:, 0] * n[1] + k[:, 1]) * n[2] + k[:, 2])[order]
    first = np.flatnonzero(np.r_[True, key[1:] != key[:-1]])
    w = w[order]
    s = np.add.reduceat(w, first)
    q = np.stack([np.add.reduceat((p[order, a] - o[a]) * w, first) / s + o[a] for a in range(3)], 1).astype(np.float32)
    r = np.stack([np.add.reduceat(c[order, a].astype(np.float32) * w, first) / s for a in range(3)], 1)
    return q, np.clip(np.round(r), 0, 65535).astype(np.uint16), s.astype(np.float32)


class Tiles:
    def __init__(self, voxel):
        self.voxel, self.done, self.new, self.waiting = voxel, {}, {}, 0

    def add(self, p, c, w):
        t = np.floor(p[:, :2] / TILE).astype(np.int32)
        key = (t[:, 0].astype(np.int64) << 32) + t[:, 1]
        o = np.argsort(key, kind='stable')
        cut = np.flatnonzero(np.r_[True, np.diff(key[o]) != 0, True])
        for a, b in zip(cut, cut[1:]):
            i = o[a:b]
            self.new.setdefault((int(t[i[0], 0]), int(t[i[0], 1])), []).append((p[i], c[i], w[i]))
        self.waiting += len(p)

    def settle(self):
        for t, parts in self.new.items():
            if t in self.done:
                parts.append(self.done[t])
            self.done[t] = merge(*(np.concatenate([q[j] for q in parts]) for j in range(3)), self.voxel)
        self.new, self.waiting = {}, 0

    def count(self):
        return sum(len(v[0]) for v in self.done.values()) + self.waiting


def gather(f, voxel, max_range):
    """Reads a scan as exported and merges it: (tiles, points in the file, points used, CRS)."""
    t0, tiles, raw, kept = time.time(), Tiles(voxel), 0, 0
    with laspy.open(f) as r:
        h = r.header
        names = set(h.point_format.dimension_names)
        if 'red' not in names:
            raise SystemExit(f'{f}: no colour in this file, use the colourised one')
        total = h.point_count
        print(f'{f.name}: {total / 1e6:.0f} M points, {f.stat().st_size / 1e9:.2f} GB', flush=True)
        for i, ch in enumerate(r.chunk_iterator(6_000_000)):
            raw += len(ch)
            rgb = np.stack([np.asarray(ch.red), np.asarray(ch.green), np.asarray(ch.blue)], 1)
            dist = np.asarray(ch['Range'], np.float32) if 'Range' in names else np.full(len(ch), 5, np.float32)
            k = (rgb.max(1) > 0) & (dist <= max_range)
            if k.any():
                p = np.stack([np.asarray(ch.x)[k], np.asarray(ch.y)[k], np.asarray(ch.z)[k]], 1).astype(np.float64)
                w = 1 / (0.5 + dist[k]) ** 2 * np.where((rgb[k] == NO_COLOUR).all(1), 1e-6, 1).astype(np.float32)
                q = merge(p, rgb[k], w, voxel)
                kept += int(k.sum())
                tiles.add(*q)
            if tiles.waiting > 25_000_000:
                tiles.settle()
            if i % 8 == 7:
                print(f'  {raw / total:4.0%}  {tiles.count() / 1e6:6.1f} M points so far, {time.time() - t0:.0f} s', flush=True)
        crs = h.parse_crs()
    tiles.settle()
    return tiles, raw, kept, crs


def prepare(f, out, voxel, max_range, part_mb):
    t0 = time.time()
    tiles, raw, kept, crs = gather(f, voxel, max_range)
    n = tiles.count()
    out.mkdir(parents=True, exist_ok=True)
    stem = f.stem
    for old in out.glob(f'{stem}_part*.laz'):
        old.unlink()
    per_file, parts, batch, size = int(part_mb * 1e6 / 9), [], [], 0
    order = sorted(tiles.done)
    for j, t in enumerate(order):
        batch.append(tiles.done.pop(t))
        size += len(batch[-1][0])
        if size >= per_file or j == len(order) - 1:
            p, c = np.concatenate([b[0] for b in batch]), np.concatenate([b[1] for b in batch])
            head = laspy.LasHeader(point_format=2, version='1.2')
            head.scales, head.offsets = [0.001] * 3, [0, 0, 0]
            las = laspy.LasData(head)
            las.x, las.y, las.z = p[:, 0].astype(np.float64), p[:, 1].astype(np.float64), p[:, 2].astype(np.float64)
            las.red, las.green, las.blue = c.T
            g = out / f'{stem}_part{len(parts) + 1}.laz'
            las.write(g)
            parts.append({'file': g.name, 'points': len(p), 'mb': round(g.stat().st_size / 1e6, 1)})
            print(f'  wrote {g.name}: {len(p) / 1e6:.1f} M points, {parts[-1]["mb"]} MB', flush=True)
            batch, size = [], 0
    info = {'source': f.name, 'points': raw, 'used': kept, 'kept': n, 'voxel_m': voxel, 'max_range_m': max_range,
            'crs': crs.to_string() if crs else None, 'seconds': round(time.time() - t0), 'parts': parts}
    (out / f'{stem}_prep.json').write_text(json.dumps(info, indent=1), encoding='utf-8')
    print(f'done: {raw / 1e6:.0f} M -> {n / 1e6:.1f} M points in {len(parts)} file(s), {info["seconds"]} s', flush=True)


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('files', nargs='+', type=Path)
    ap.add_argument('--out', type=Path, default=Path(__file__).resolve().parents[2] / 'gis/plans/P_scan/_prep')
    ap.add_argument('--voxel', type=float, default=0.015)
    ap.add_argument('--max-range', type=float, default=30.0)
    ap.add_argument('--part-mb', type=float, default=330)
    a = ap.parse_args()
    for f in a.files:
        prepare(f, a.out, a.voxel, a.max_range, a.part_mb)
