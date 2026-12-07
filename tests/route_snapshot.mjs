// Writes tests/route_snapshot.json (seconds, levels, connectors of the fixture routes)
// from the current data/graph.json. Run only to re-baseline: node tests/route_snapshot.mjs
import { readFileSync, writeFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { loadGraph, route } from '../js/router.js';

export const FIXTURES = [
  ['L1-P1-10', 'L2-P2-28', false], ['L1-P1-52', 'L3-P3-03', false],
  ['L1-P1-14', 'L2-P2-41', true], ['L1-P1-10', 'L3-P3-03', true],
];
export function snapshot(graph) {
  return FIXTURES.map(([from, to, stepFree]) => {
    const r = route(graph, from, to, { stepFree });
    return r.found
      ? { from, to, stepFree, found: true, seconds: +r.seconds.toFixed(3), levels: r.levels, connectors: r.vertical.map((v) => v.via) }
      : { from, to, stepFree, found: false, message: r.message };
  });
}
if (process.argv[1] && import.meta.url.toLowerCase() === pathToFileURL(process.argv[1]).href.toLowerCase()) {
  const g = loadGraph(JSON.parse(readFileSync(new URL('../data/graph.json', import.meta.url), 'utf8')));
  writeFileSync(new URL('./route_snapshot.json', import.meta.url), JSON.stringify(snapshot(g), null, 1) + '\n');
}
