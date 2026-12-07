// Room and building search.
// Rooms: data/search.json entries ({id, number, name, level, ...}); "P2-43", "p2 43", "2-43" and
// "243" all match room P2-43; names match by substring.
// Buildings (Phase 2c): entries {kind: 'building', code, name, ...} of the enabled campus (public data:
// no code, OSM name only); an exact code or name ranks before everything ("P" -> P Building, then rooms); code prefixes rank with room numbers,
// names with room names, rooms first on equal rank.

const key = (s) => String(s ?? '').toLowerCase().replace(/[^a-z0-9]/g, '');

export function searchRooms(rooms, query, limit = 12) {
  return search(rooms, [], query, limit);
}

// Rooms and buildings in one ranked list; building entries keep kind: 'building'.
export function search(rooms, buildings, query, limit = 12) {
  const q = key(query);
  const words = query.toLowerCase().trim();
  if (!q) return [];
  const hits = [];
  for (const b of buildings) {
    const k = key(b.code);
    const rank = (k && k === q) || key(b.name) === q ? -1 : k && k.startsWith(q) ? 1
      : b.name && b.name.toLowerCase().includes(words) ? 2 : -2;
    if (rank > -2) hits.push([rank, 1, b.code || b.name, b]);
  }
  for (const r of rooms) {
    const k = key(r.number);
    const rank = k === q || k.slice(1) === q ? 0
      : k.startsWith(q) || k.slice(1).startsWith(q) ? 1
        : r.name.toLowerCase().includes(words) ? 2 : -1;
    if (rank >= 0) hits.push([rank, 0, r.number, r]);
  }
  // rank, then rooms before buildings, then by number / code
  hits.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2].localeCompare(b[2], 'en', { numeric: true }));
  return hits.slice(0, limit).map((h) => h[3]);
}

// Room entry for a number or room id from a URL (?from=P1-70); first match wins.
export function findRoom(rooms, value) {
  if (!value) return undefined;
  return rooms.find((r) => r.id === value) ?? rooms.find((r) => key(r.number) === key(value));
}
