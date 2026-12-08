// Phase 2f: writes tests/route_snapshot_outdoor.json (outdoor / mixed fixture routes over graph.json merged with
// the Mawson Lakes outdoor graph). Run only to re-baseline: node tests/route_snapshot_outdoor.mjs
import { readFileSync, writeFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { route } from '../js/router.js';
import { loadMerged, snap } from '../js/outdoor.js';
import { profileData } from '../js/profile.js';

// [lon, lat] points are snapped to the network (step-free: steps excluded); strings are rooms
const OUT_EAST = [138.6205, -34.808], OUT_NORTH = [138.6175, -34.807], OUT_SOUTH = [138.622, -34.81];
const STEPS_TOP = [138.61408, -34.8045], STEPS_FOOT = [138.61403, -34.80466];
export const FIXTURES = [
  [OUT_EAST, 'L2-P2-28', false], [OUT_EAST, 'L2-P2-28', true], [OUT_EAST, 'L3-P3-03', true],
  ['L1-P1-10', OUT_NORTH, false], ['L3-P3-03', OUT_NORTH, false],
  [OUT_NORTH, OUT_SOUTH, false], [OUT_NORTH, OUT_SOUTH, true],
  [STEPS_TOP, STEPS_FOOT, false], [STEPS_TOP, STEPS_FOOT, true],
];
const R = (p) => JSON.parse(readFileSync(new URL(`../data/${p}`, import.meta.url), 'utf8'));
export function mergedGraph() {
  const c = R('campuses.json').campuses.find((x) => x.outdoor_routing && x.pilot); // P + Mawson Lakes
  return loadMerged(R('graph.json'), R(c.outdoor_graph), { groundM: c.pilot.ground_m, levels: R('levels.json').levels });
}
export const place = (g, p, stepFree) => (Array.isArray(p) ? snap(g, p[0], p[1], { stepFree }) : p);
export function snapshot(g) {
  return FIXTURES.map(([from, to, stepFree]) => {
    const r = route(g, place(g, from, stepFree), place(g, to, stepFree), { stepFree });
    if (!r.found) return { from, to, stepFree, found: false, message: r.message };
    const p = profileData(g, r);
    return { from, to, stepFree, found: true, seconds: +r.seconds.toFixed(2), levels: r.levels,
      connectors: r.vertical.map((v) => v.via), steps: r.pieces.some((x) => x.kind === 'steps'),
      length_m: +p.length.toFixed(1), climb_m: +p.climb.toFixed(2), descent_m: +p.descent.toFixed(2) };
  });
}
if (process.argv[1] && import.meta.url.toLowerCase() === pathToFileURL(process.argv[1]).href.toLowerCase()) {
  writeFileSync(new URL('./route_snapshot_outdoor.json', import.meta.url), JSON.stringify(snapshot(mergedGraph()), null, 1) + '\n');
}
