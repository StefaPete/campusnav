// Size, direction and floor heights of the City West buildings against their plan sheets (2026-12-22: sheets read at the wrong
// scale and buildings fitted upside down had passed every routing check). Reference: scripts/plans/placement_reference.py.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';

const D = new URL('../data/campus/CITY_WEST/', import.meta.url);
const J = (f) => JSON.parse(readFileSync(new URL(f, D)));
const skip = !existsSync(new URL('indoor/index.json', D)) && 'no City West indoor data';
const ix = skip ? [] : J('indoor/index.json').buildings;
const ref = JSON.parse(readFileSync(new URL('./fixtures/placement_cw.json', import.meta.url)));
const M = 6371008.8 * Math.PI / 180, KX = M * Math.cos(-34.923 * Math.PI / 180);

// least-squares similarity sheet -> map: {scale, turn (degrees anticlockwise)}
function similarity(pairs) {
  const n = pairs.length, mean = (k) => pairs.reduce((s, p) => s + p[k], 0) / n, [mx, my, mu, mv] = [0, 1, 2, 3].map(mean);
  let a = 0, b = 0, d = 0;
  for (const [x, y, u, v] of pairs) {
    a += (x - mx) * (u - mu) + (y - my) * (v - mv);
    b += (x - mx) * (v - mv) - (y - my) * (u - mu);
    d += (x - mx) ** 2 + (y - my) ** 2;
  }
  return { scale: Math.hypot(a, b) / d, turn: Math.atan2(b, a) * 180 / Math.PI };
}

test('every City West building has the size and direction of its plan sheet (scale bar +-12 %, north arrow +-15 degrees)', { skip }, (t) => {
  const bad = [];
  for (const b of ix) {
    const r = ref[b.code];
    if (!r) { bad.push(`${b.code}: no reference (add it to scripts/plans/placement_reference.py)`); continue; }
    const at = new Map(b.search.map((s) => [s.id, s]));
    const pairs = Object.entries(r.rooms).filter(([id]) => at.has(id)).map(([id, [x, y]]) => [x, y, at.get(id).lon * KX, at.get(id).lat * M]);
    if (pairs.length < 3) { bad.push(`${b.code}: only ${pairs.length} reference rooms are searchable`); continue; }
    const s = similarity(pairs);
    t.diagnostic(`${b.code}: x${s.scale.toFixed(2)}, ${s.turn.toFixed(0)} deg (${pairs.length} rooms)`);
    if (Math.abs(s.scale - 1) > 0.12 || Math.abs(s.turn) > 15) bad.push(`${b.code}: x${s.scale.toFixed(2)}, ${s.turn.toFixed(0)} deg`);
  }
  assert.deepEqual(bad, []);
});

test('street entrances open on a floor within 3 m of the street', { skip }, () => {
  const o = J('outdoor_graph.json').nodes, bad = [];
  for (const b of ix) {
    const g = J(`indoor/${b.graph}`), z = new Map(g.levels.map((l) => [l.level, l.z_floor_m_ahd]));
    for (const l of g.entrance_links) {
      const n = g.nodes[l.node];
      if (!z.has(n[2])) continue; // an invented ground stop (SA)
      let q = null, best = Infinity;
      for (const p of o) { const d = Math.hypot((p[0] - l.walk_lon) * KX, (p[1] - l.walk_lat) * M); if (d < best) { best = d; q = p; } }
      const dz = z.get(n[2]) - q[2];
      if (Math.abs(dz) > 3) bad.push(`${b.code} L${n[2]} ${dz.toFixed(1)} m`);
    }
  }
  assert.deepEqual(bad, []);
});

test('bridges: level, between lobbies, and HH step-free over Barbara Hanrahan\'s lift; ramps carry the floors\' difference', { skip }, () => {
  const by = new Map(ix.map((b) => [b.code, J(`indoor/${b.graph}`)]));
  const all = ix.flatMap((b) => (b.bridges ?? []).map((x) => ({ ...x, from: b.code })));
  // HH-BH L3-L5, Y-BH L3-L4 (2 each), WL-GK L3-L5 (2 each), EM-RR L3-L5, RR-GK L4-L5, H-BH L5; ramps RR-H and H-K L5
  // (scripts/plans/bridges.py)
  assert.deepEqual(all.map((x) => `${x.from}-${x.to} L${x.level}${x.kind === 'ramp' ? ' ramp' : ''}`).sort(), ['EM-RR L3', 'EM-RR L4',
    'EM-RR L5', 'H-BH L5', 'H-K L5 ramp', 'HH-BH L3', 'HH-BH L4', 'HH-BH L5', 'RR-GK L4', 'RR-GK L5', 'RR-H L5 ramp',
    'WL-GK L3', 'WL-GK L3', 'WL-GK L4', 'WL-GK L4', 'WL-GK L5', 'WL-GK L5', 'Y-BH L3', 'Y-BH L3', 'Y-BH L4', 'Y-BH L4']);
  for (const x of all) {
    const a = by.get(x.from).nodes[x.node], b = by.get(x.to).nodes[x.to_node];
    assert.equal(a[2], b[2]);
    if (x.kind === 'ramp') { // the floors differ by less than a storey, at no more than 1:8, as rise_m says
      assert.ok(Math.abs(b[3] - a[3] - x.rise_m) < 0.01 && Math.abs(x.rise_m) < 2.5 && Math.abs(x.rise_m) * 8 <= x.length_m, `ramp ${x.rise_m} m`);
    } else assert.ok(Math.abs(a[3] - b[3]) < 0.5, 'level');
    assert.ok(Math.abs(Math.hypot((a[0] - b[0]) * KX, (a[1] - b[1]) * M) - x.length_m) < 0.5 && x.length_m < 20, `${x.length_m} m`);
  }
});
