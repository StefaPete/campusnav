// Every numbered room in data/search.json is found by number variants and by name.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { search, searchRooms, findRoom } from '../js/search.js';

const rooms = JSON.parse(readFileSync(new URL('../data/search.json', import.meta.url), 'utf8'));
const found = (q, r) => searchRooms(rooms, q, 1000).some((x) => x.id === r.id);

test('search.json lists all 183 numbered rooms', () => {
  assert.equal(rooms.length, 183);
});

test('every room is found by "P2-43", "2-43", "243" and lower-case forms', () => {
  for (const r of rooms) {
    const bare = r.number.slice(1); // "2-43"
    for (const q of [r.number, r.number.toLowerCase(), bare, bare.replace(/-/g, '')]) {
      assert.ok(found(q, r), `${r.number} not found by "${q}"`);
    }
  }
});

test('every named room is found by its name', () => {
  for (const r of rooms.filter((x) => x.name)) assert.ok(found(r.name, r), `${r.number} not found by "${r.name}"`);
});

test('exact number ranks first', () => {
  assert.equal(searchRooms(rooms, '243')[0].number, 'P2-43');
  assert.equal(searchRooms(rooms, 'P1-10')[0].number, 'P1-10');
});

test('findRoom resolves numbers and room ids for deep links', () => {
  assert.equal(findRoom(rooms, 'P1-70').number, 'P1-70');
  assert.equal(findRoom(rooms, 'L1-P1-70').number, 'P1-70');
  assert.equal(findRoom(rooms, 'nope'), undefined);
});

// Phase 2c: building search (synthetic entries: the campus building files are local only).
const buildings = [
  { kind: 'building', code: 'P', name: 'P Building' },
  { kind: 'building', code: 'TX', name: 'Test Centre' },
  { kind: 'building', code: 'QZ', name: 'Storage shed' },
  { kind: 'building', code: '', name: 'Example hall' },
];

test('exact building code ranks first: "P" -> P Building, then rooms', () => {
  const r = search(rooms, buildings, 'P');
  assert.equal(r[0].kind, 'building');
  assert.equal(r[0].code, 'P');
  assert.ok(r.slice(1).every((x) => !x.kind), 'rooms follow');
  assert.ok(r.length > 1);
});

test('code prefixes: rooms before buildings on equal rank', () => {
  const r = search(rooms, [...buildings, { kind: 'building', code: 'PX', name: 'Example lab' }], 'P', 1000);
  assert.equal(r[0].code, 'P');
  assert.ok(r.findIndex((x) => x.code === 'PX') > r.findLastIndex((x) => !x.kind));
});

test('buildings found by code (any case) and by name', () => {
  assert.equal(search(rooms, buildings, 'tx')[0].code, 'TX');
  assert.equal(search(rooms, buildings, 'test cen')[0].code, 'TX');
  assert.ok(search(rooms, buildings, 'example h').some((x) => x.name === 'Example hall'));
});

test('rooms keep their ranking next to buildings', () => {
  assert.equal(search(rooms, buildings, '243')[0].number, 'P2-43');
  assert.equal(search(rooms, buildings, 'P1-10')[0].number, 'P1-10');
  assert.deepEqual(searchRooms(rooms, 'P2-43'), search(rooms, [], 'P2-43'));
});

test('tier-2 rooms match only their exact room id (Phase 3a)', () => {
  const rooms = [
    { id: 'K2-19', number: 'K2-19', name: 'CLNR', level: 2, tier: 2 },
    { id: 'K2-18', number: 'K2-18', name: 'MEETING', level: 2, tier: 1 },
    { id: 'L1-P1-10', number: 'P1-10', name: 'CLNR', level: 1 }, // no tier: tier 1
  ];
  const ids = (q) => searchRooms(rooms, q).map((r) => r.id);
  assert.deepEqual(ids('CLNR'), ['L1-P1-10']);    // not by name
  assert.deepEqual(ids('K2-1'), ['K2-18']);       // not by prefix
  assert.deepEqual(ids('K2-19'), ['K2-19']);      // exact id
  assert.deepEqual(ids('k2 19'), ['K2-19']);
  assert.deepEqual(ids('2-19'), []);              // no building letter: not the exact id
});
