// Light-grey basemap (Protomaps v4 schema), hillshade and contours from local files only.
// overview.pmtiles (z0-10, Greater Adelaide) + campus.pmtiles (z11-15, around the campuses),
// terrain.pmtiles (Terrarium raster-dem from the SA Government DEM; hillshade) and terrain_3d.pmtiles
// (the same plus a gap-filled skirt around the data, for the 3D terrain without edge cliffs).
const FONT = ['Noto Sans Regular'];
const FONT_MEDIUM = ['Noto Sans Medium'];
export const ATTRIBUTION = {
  basemap: '<a href="https://protomaps.com">Protomaps</a> © <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>',
  terrain: 'Elevation: ELVIS / Geoscience Australia; © Government of South Australia (DEW / Location SA)',
};

// one entry per basemap layer; source-layer from the Protomaps schema
const BASE = [
  { id: 'earth', type: 'fill', 'source-layer': 'earth', paint: { 'fill-color': '#f3f2ee' } },
  { id: 'landcover', type: 'fill', 'source-layer': 'landcover', paint: {
    'fill-color': ['match', ['get', 'kind'], ['forest', 'scrub'], '#e1e6da', ['grassland', 'farmland'], '#ebeee3', '#f3f2ee'],
    'fill-opacity': 0.8 } },
  { id: 'landuse', type: 'fill', 'source-layer': 'landuse', paint: {
    'fill-color': ['match', ['get', 'kind'],
      ['park', 'nature_reserve', 'wood', 'forest', 'grass', 'golf_course', 'garden', 'playground', 'pitch', 'cemetery'], '#e2e8d8',
      ['university', 'college', 'school', 'hospital'], '#ecebe5',
      ['pedestrian', 'parking'], '#eceae6', '#f3f2ee'] } },
  { id: 'water', type: 'fill', 'source-layer': 'water', filter: ['==', ['geometry-type'], 'Polygon'],
    paint: { 'fill-color': '#d4dde2' } },
  { id: 'water-line', type: 'line', 'source-layer': 'water', filter: ['==', ['geometry-type'], 'LineString'],
    paint: { 'line-color': '#d4dde2', 'line-width': 1 } },
  { hillshade: true },
  { id: 'roads-casing', type: 'line', 'source-layer': 'roads', minzoom: 12,
    filter: ['in', ['get', 'kind'], ['literal', ['highway', 'major_road', 'minor_road']]],
    layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': '#d9d6cf', 'line-width': ['interpolate', ['exponential', 1.6], ['zoom'], 12, 1.5, 18, 22] } },
  { id: 'roads', type: 'line', 'source-layer': 'roads', filter: ['!=', ['get', 'kind'], 'rail'],
    layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: {
      'line-color': ['match', ['get', 'kind'], 'highway', '#ffffff', 'major_road', '#ffffff', 'path', '#e2dfd8', '#fbfbf9'],
      'line-width': ['interpolate', ['exponential', 1.6], ['zoom'],
        8, ['match', ['get', 'kind'], 'highway', 1.2, 'major_road', 0.6, 0.2],
        18, ['match', ['get', 'kind'], 'highway', 20, 'major_road', 18, 'minor_road', 12, 'path', 3, 6]],
    } },
  { id: 'rail', type: 'line', 'source-layer': 'roads', filter: ['==', ['get', 'kind'], 'rail'],
    paint: { 'line-color': '#c4c1ba', 'line-width': 1, 'line-dasharray': [3, 2] } },
  { id: 'buildings', type: 'fill', 'source-layer': 'buildings', minzoom: 14,
    paint: { 'fill-color': '#e5e3de', 'fill-outline-color': '#d3d0c9' } },
  { id: 'road-labels', type: 'symbol', 'source-layer': 'roads', minzoom: 14, filter: ['has', 'name'],
    layout: { 'symbol-placement': 'line', 'text-field': ['get', 'name'], 'text-font': FONT, 'text-size': 11 },
    paint: { 'text-color': '#7d7a73', 'text-halo-color': '#ffffff', 'text-halo-width': 1.5 } },
  { id: 'places', type: 'symbol', 'source-layer': 'places', filter: ['in', ['get', 'kind'], ['literal', ['locality', 'neighbourhood']]],
    layout: { 'text-field': ['get', 'name'], 'text-font': ['match', ['get', 'kind'], 'locality', ['literal', FONT_MEDIUM], ['literal', FONT]],
      'text-size': ['match', ['get', 'kind'], 'locality', 13, 11],
      'icon-image': ['step', ['zoom'], 'townspot', 11, ''], 'icon-size': 0.6,
      'text-variable-anchor': ['top', 'bottom', 'left', 'right'], 'text-radial-offset': 0.6 },
    paint: { 'text-color': '#5f5c56', 'text-halo-color': '#ffffff', 'text-halo-width': 1.5 } },
];
export const HILLSHADE_EXAGGERATION = 0.35; // faded out below the campus fit zoom (js/app.js, Phase 2g)
const SPLIT_ZOOM = 11; // overview below, campus extract from here (outside the campus extract: fills only)

export function basemapStyle(dataUrl) {
  const pm = (f) => `pmtiles://${dataUrl(f)}`;
  const sources = {
    overview: { type: 'vector', url: pm('basemap/overview.pmtiles'), attribution: ATTRIBUTION.basemap },
    campus: { type: 'vector', url: pm('basemap/campus.pmtiles'), attribution: ATTRIBUTION.basemap },
    dem: { type: 'raster-dem', url: pm('terrain.pmtiles'), encoding: 'terrarium', tileSize: 512, attribution: ATTRIBUTION.terrain },
    dem3d: { type: 'raster-dem', url: pm('terrain_3d.pmtiles'), encoding: 'terrarium', tileSize: 512 },
  };
  const layers = [{ id: 'background', type: 'background', paint: { 'background-color': '#d4dde2' } }];
  for (const l of BASE) {
    if (l.hillshade) {
      layers.push({ id: 'hillshade', type: 'hillshade', source: 'dem',
        paint: { 'hillshade-exaggeration': HILLSHADE_EXAGGERATION, 'hillshade-shadow-color': '#7f7b72', 'hillshade-highlight-color': '#ffffff' } });
      continue;
    }
    const fillOnly = l.type === 'fill';
    layers.push({ ...l, id: `${l.id}-o`, source: 'overview', ...(fillOnly ? {} : { maxzoom: SPLIT_ZOOM }) });
    layers.push({ ...l, id: `${l.id}-c`, source: 'campus', minzoom: Math.max(SPLIT_ZOOM, l.minzoom ?? 0) });
  }
  return {
    version: 8,
    glyphs: `${dataUrl('basemap/glyphs/')}{fontstack}/{range}.pbf`,
    sprite: dataUrl('basemap/sprites/grayscale'),
    sources,
    layers,
  };
}

// contours (data/campus/<ID>/contours.geojson); index contours thicker and labelled
export function contourLayers() {
  return [
    { id: 'contours', type: 'line', source: 'contours', minzoom: 13, paint: {
      'line-color': '#a89a85', 'line-opacity': 0.55, 'line-width': ['case', ['get', 'index'], 0.9, 0.4] } },
    { id: 'contour-labels', type: 'symbol', source: 'contours', minzoom: 15, filter: ['get', 'index'],
      layout: { 'symbol-placement': 'line', 'text-field': ['concat', ['to-string', ['get', 'ele']], ' m'],
        'text-font': FONT, 'text-size': 10 },
      paint: { 'text-color': '#8f8170', 'text-halo-color': '#ffffff', 'text-halo-width': 1.2 } },
  ];
}
