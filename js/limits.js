// Phase 2d map limits per campus (PLAN.md "Phase 2d"): min zoom per campus and viewport, centre clamped to the
// campus outer boundary (campuses.json bbox = aoi_dem), relaxed limits while flying between campuses, start
// campus. Pure maths plus a small controller that takes the map as a parameter (node tests use a fake map).
// The same min-zoom rule is in scripts/app/build_app_data.py (min_zoom_for: basemap coverage).

export const TILE = 512;            // MapLibre world size at zoom 0 (px)
export const RELAXED_MIN_ZOOM = 10; // while flying between campuses
export const MAX_ZOOM = 22;         // MapLibre default, unchanged

const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), hi);

/** lon / lat -> Web Mercator world fraction [x, y] (0..1, y down). */
export function merc(lon, lat) {
  const s = Math.sin((lat * Math.PI) / 180);
  return [(lon + 180) / 360, 0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)];
}

/** Lowest zoom for a campus outline bbox [w, s, e, n] in a w x h px viewport: the bbox fills at least half the
 * width and half the height, capped where the whole bbox still fits (whole campus visible). 0 for no viewport. */
export function minZoomFor(bbox, w, h) {
  if (!(w > 0 && h > 0)) return 0;
  const [x0, y0] = merc(bbox[0], bbox[3]), [x1, y1] = merc(bbox[2], bbox[1]);
  const bw = (x1 - x0) * TILE, bh = (y1 - y0) * TILE;
  const half = Math.max(Math.log2(w / 2 / bw), Math.log2(h / 2 / bh));
  const fit = Math.min(Math.log2(w / bw), Math.log2(h / bh));
  return Math.max(0, Math.min(half, fit));
}

/** Centre clamped into box [w, s, e, n], zoom into [minZoom, maxZoom]. */
export function clampView(box, [lng, lat], zoom, minZoom, maxZoom = MAX_ZOOM) {
  return { center: [clamp(lng, box[0], box[2]), clamp(lat, box[1], box[3])], zoom: clamp(zoom, minZoom, maxZoom) };
}

export const bboxCentre = (b) => [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2];

/** Start campus: a room link (?from / ?to: rooms exist only in P) -> the pilot campus; else ?campus=<ID>; else the
 * remembered campus; else the default. Unknown or disabled IDs are skipped. */
export function startCampus({ params, stored, ids, pilot, fallback }) {
  const ok = (id) => (id && ids.includes(id) ? id : null);
  if ((params.get('from') || params.get('to')) && ok(pilot)) return pilot;
  return ok(params.get('campus')?.toUpperCase()) ?? ok(stored) ?? ok(fallback) ?? ids[0] ?? null;
}

/** Limits on a MapLibre map (or a fake with the same methods): set(campus) applies the campus's limits now;
 * flyTo(campus) flies with relaxed limits (min zoom 10, no clamp) and restores them on the flight's moveend, also
 * when the user interrupts it (map.stop fires moveend); a newer flight makes the older one's moveend stale.
 * Min zoom follows the container size (resize, orientation change). */
export function createLimits(map, { LngLat, maxZoom = MAX_ZOOM } = {}) {
  let campus = null, relaxed = false, flight = 0;
  const size = () => { const c = map.getContainer(); return [c.clientWidth, c.clientHeight]; };
  const minZoom = () => (campus ? minZoomFor(campus.aoi_bbox, ...size()) : 0);
  const constrain = (center, zoom) => {
    if (relaxed || !campus) return { center, zoom: clamp(zoom, relaxed ? RELAXED_MIN_ZOOM : 0, maxZoom) };
    const v = clampView(campus.bbox, [center.lng, center.lat], zoom, minZoom(), maxZoom);
    return { center: new LngLat(v.center[0], v.center[1]), zoom: v.zoom };
  };
  function apply() {
    map.setMinZoom(relaxed ? RELAXED_MIN_ZOOM : minZoom());
    map.setTransformConstrain((c, z) => constrain(c, z)); // a new function: MapLibre re-applies the constraint
  }
  map.on('resize', () => { if (!relaxed) apply(); });
  return {
    get campus() { return campus; },
    get relaxed() { return relaxed; },
    minZoom,
    constrain,
    set(c) { campus = c; relaxed = false; flight++; apply(); },
    flyTo(c, options = {}) {
      const id = ++flight;
      campus = c;
      relaxed = true;
      apply();
      map.flyTo({ center: bboxCentre(c.aoi_bbox), zoom: minZoom(), ...options });
      const restore = () => { if (id === flight) { relaxed = false; apply(); } };
      if (map.isMoving()) map.once('moveend', restore); else restore(); // reduced motion: jumped, already there
    },
  };
}
