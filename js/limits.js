// Phase 2d map limits per campus (PLAN.md "Phase 2d", min zoom rule Phase 2g): min zoom per campus and viewport, centre clamped to the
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

// Phase 2g: the visible map area excludes the desktop side panel (css --panel-w 360 px + 12 px margin), the
// mobile bottom sheet at its default height (1/3, viewports <= 600 px wide; 2026-12-17) and the landscape-phone side
// panel (33 % of the width, height <= 500 px, 601-1000 px wide). Same constants in scripts/app/build_app_data.py
// (visible_area).
export const PANEL_PX = 372;
export const MOBILE_MAX_W = 600;
export const SHEET_FRAC = 1 / 3;
export const SIDE_MAX_H = 500;
export const SIDE_MAX_W = 1000;
export const SIDE_FRAC = 0.33;
export const MIN_ZOOM_EXTRA = 2.0;  // default of campuses.json min_zoom_extra_levels (config.yaml)
export const START_MARGIN = 0.25;   // a campus opens at its fit zoom minus this (some room around it)

/** Visible map area [w, h] (px) of a w x h viewport: without the side panel (desktop) or the sheet (mobile). */
export function visibleArea(w, h) {
  if (w <= MOBILE_MAX_W) return [w, h * (1 - SHEET_FRAC)];
  if (h <= SIDE_MAX_H && w <= SIDE_MAX_W) return [w * (1 - SIDE_FRAC), h];
  return [Math.max(1, w - PANEL_PX), h];
}

/** Zoom at which a campus outline bbox [w, s, e, n] just fits the visible area of a w x h px viewport. */
export function fitZoomFor(bbox, w, h) {
  if (!(w > 0 && h > 0)) return 0;
  const [x0, y0] = merc(bbox[0], bbox[3]), [x1, y1] = merc(bbox[2], bbox[1]);
  const [vw, vh] = visibleArea(w, h);
  return Math.min(Math.log2(vw / ((x1 - x0) * TILE)), Math.log2(vh / ((y1 - y0) * TILE)));
}

/** Lowest zoom (Phase 2g): the fit zoom minus `extra` levels (2.0: the campus spans a quarter of the visible
 * area along its limiting axis). 0 for no viewport. */
export function minZoomFor(bbox, w, h, extra = MIN_ZOOM_EXTRA) {
  if (!(w > 0 && h > 0)) return 0;
  return Math.max(0, fitZoomFor(bbox, w, h) - extra);
}

/** Centre clamped into box [w, s, e, n], zoom into [minZoom, maxZoom]. */
export function clampView(box, [lng, lat], zoom, minZoom, maxZoom = MAX_ZOOM) {
  return { center: [clamp(lng, box[0], box[2]), clamp(lat, box[1], box[3])], zoom: clamp(zoom, minZoom, maxZoom) };
}

export const bboxCentre = (b) => [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2];

/** Start campus: a link to a P room (?from / ?to; isPilotRoom) -> the pilot campus; coordinate links
 * (?from=lat,lng / ?to=lat,lng, Phase 2h) and links to rooms of another campus's indoor building (Phase 3a slice 2a,
 * e.g. ?campus=CITY_WEST&from=K2-52) -> ?campus=<ID>, else the pilot campus; else ?campus=<ID>; else the
 * remembered campus; else the default. Unknown or disabled IDs are skipped. */
const COORD = /^\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*$/;
export function startCampus({ params, stored, ids, pilot, fallback, isPilotRoom = () => true }) {
  const ok = (id) => (id && ids.includes(id) ? id : null);
  const ends = ['from', 'to'].map((k) => params.get(k)).filter(Boolean);
  if (ends.length && ends.every((v) => COORD.test(v) || !isPilotRoom(v)) && ok(params.get('campus')?.toUpperCase())) return ok(params.get('campus').toUpperCase());
  if (ends.length && ok(pilot)) return pilot;
  return ok(params.get('campus')?.toUpperCase()) ?? ok(stored) ?? ok(fallback) ?? ids[0] ?? null;
}

/** Limits on a MapLibre map (or a fake with the same methods): set(campus) applies the campus's limits now;
 * flyTo(campus) flies with relaxed limits (min zoom 10, no clamp) and restores them on the flight's moveend, also
 * when the user interrupts it (map.stop fires moveend); a newer flight makes the older one's moveend stale.
 * Min zoom follows the container size (resize, orientation change). */
export function createLimits(map, { LngLat, maxZoom = MAX_ZOOM, extra = MIN_ZOOM_EXTRA, onApply } = {}) {
  let campus = null, relaxed = false, flight = 0;
  const size = () => { const c = map.getContainer(); return [c.clientWidth, c.clientHeight]; };
  const minZoom = () => (campus ? minZoomFor(campus.aoi_bbox, ...size(), extra) : 0);
  const fitZoom = () => (campus ? fitZoomFor(campus.aoi_bbox, ...size()) : 0);
  const startZoom = () => Math.max(minZoom(), fitZoom() - START_MARGIN);
  const constrain = (center, zoom) => {
    if (relaxed || !campus) return { center, zoom: clamp(zoom, relaxed ? RELAXED_MIN_ZOOM : 0, maxZoom) };
    const v = clampView(campus.bbox, [center.lng, center.lat], zoom, minZoom(), maxZoom);
    return { center: new LngLat(v.center[0], v.center[1]), zoom: v.zoom };
  };
  function apply() {
    map.setMinZoom(relaxed ? RELAXED_MIN_ZOOM : minZoom());
    map.setTransformConstrain((c, z) => constrain(c, z)); // a new function: MapLibre re-applies the constraint
    onApply?.();
  }
  map.on('resize', () => { if (!relaxed) apply(); });
  return {
    get campus() { return campus; },
    get relaxed() { return relaxed; },
    minZoom,
    fitZoom,
    startZoom,
    constrain,
    set(c) { campus = c; relaxed = false; flight++; apply(); },
    flyTo(c, options = {}) {
      const id = ++flight;
      campus = c;
      relaxed = true;
      apply();
      map.flyTo({ center: bboxCentre(c.aoi_bbox), zoom: startZoom(), ...options });
      const restore = () => { if (id === flight) { relaxed = false; apply(); } };
      if (map.isMoving()) map.once('moveend', restore); else restore(); // reduced motion: jumped, already there
    },
  };
}
