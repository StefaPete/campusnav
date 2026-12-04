// Every numbered room in data/search.json is found by number variants and by name.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { searchRooms, findRoom } from '../js/search.js';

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
