// Room search over data/search.json entries ({id, number, name, level, ...}).
// "P2-43", "p2 43", "2-43" and "243" all match room P2-43; names match by substring.

const key = (s) => s.toLowerCase().replace(/[^a-z0-9]/g, '');

export function searchRooms(rooms, query, limit = 12) {
  const q = key(query);
  const words = query.toLowerCase().trim();
  if (!q) return [];
  const hits = [];
  for (const r of rooms) {
    const k = key(r.number);
    const rank = k === q || k.slice(1) === q ? 0
      : k.startsWith(q) || k.slice(1).startsWith(q) ? 1
        : r.name.toLowerCase().includes(words) ? 2 : -1;
    if (rank >= 0) hits.push([rank, r]);
  }
  hits.sort((a, b) => a[0] - b[0] || a[1].number.localeCompare(b[1].number));
  return hits.slice(0, limit).map(([, r]) => r);
}

// Room entry for a number or room id from a URL (?from=P1-70); first match wins.
export function findRoom(rooms, value) {
  if (!value) return undefined;
  return rooms.find((r) => r.id === value) ?? rooms.find((r) => key(r.number) === key(value));
}
