// The map: one MapLibre map that moves between the start page, a place and
// the photo viewer. The base map is OpenStreetMap, from OpenFreeMap.

/* global maplibregl */
import { glyphPath2D, GROUP_COLORS } from '/vendor/icons.js';

const STYLE = 'https://tiles.openfreemap.org/styles/liberty';
const el = document.createElement('div');
el.className = 'map';

let map, pin, ready = false, wanted, fitted;

// Every place on mivport, loaded for the part of the map in view. Like in the
// mivport client, each group shows from its own zoom, harbours first.
const GROUPS = { harbour: 0, anchoring: 8, service: 10, facility: 12, shore: 13, other: 13 };
let loader, loaded, others = [], loadTimer, asked = 0;
/** fn(bbox, groups) gives the places in the box, as GeoJSON features with a "group" property, and {truncated}. */
export function setPlaceLoader(fn) { loader = fn; }
/** Load again: a place changed. */
export function forgetPlaces() { loaded = null; loadPlaces(); }

function loadPlaces() {
  clearTimeout(loadTimer);
  loadTimer = setTimeout(async () => {
    if (!ready || !loader) return;
    const b = map.getBounds(), zoom = map.getZoom();
    const groups = Object.keys(GROUPS).filter(g => zoom >= GROUPS[g]);
    const box = [Math.max(-180, b.getWest()), Math.max(-90, b.getSouth()), Math.min(180, b.getEast()), Math.min(90, b.getNorth())];
    if (box[0] >= box[2]) return;
    const inside = loaded && !loaded.truncated && loaded.groups.length === groups.length
      && loaded.box[0] <= box[0] && loaded.box[1] <= box[1] && loaded.box[2] >= box[2] && loaded.box[3] >= box[3];
    if (inside) return;
    const mine = ++asked;
    try {
      const { features, truncated } = await loader(box, groups);
      if (mine !== asked) return; // the map has moved on
      loaded = { box, groups, truncated };
      others = features;
      paintOthers();
    } catch (e) { console.warn('places for the map:', e.message); }
  }, 250);
}
function paintOthers() {
  const shown = new Set(wanted.places.map(p => p.id)); // these have their own, larger marker
  map.getSource('others').setData(fc(others.filter(f => !shown.has(f.properties.id)).map(f => ({ type: 'Feature', geometry: f.geometry,
    properties: { id: f.properties.id, name: f.properties.name ?? '', kind: f.properties.kind, group: f.properties.group } }))));
}

// mivport's icons, drawn when the map first asks for one: poi/<group>/<kind>
// in the group's colour, poi/white/<kind> for on top of a blue circle.
const RATIO = 2, SIZE = 24, PAD = 2;
function iconImage(group, kind) {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = SIZE * RATIO;
  const ctx = canvas.getContext('2d'), k = (SIZE - 2 * PAD) / 24;
  ctx.scale(RATIO, RATIO);
  ctx.translate(PAD, PAD);
  ctx.scale(k, k);
  ctx.lineCap = ctx.lineJoin = 'round';
  const path = glyphPath2D(kind, group);
  if (group !== 'white') {
    ctx.strokeStyle = '#fff';
    ctx.lineWidth = 4.4 / k;
    ctx.stroke(path);
  }
  ctx.strokeStyle = group === 'white' ? '#fff' : GROUP_COLORS[group] ?? GROUP_COLORS.other;
  ctx.lineWidth = 2.2 / k;
  ctx.stroke(path);
  return ctx.getImageData(0, 0, canvas.width, canvas.height);
}

const fc = features => ({ type: 'FeatureCollection', features });
const point = (o, id, properties) => ({ type: 'Feature', geometry: { type: 'Point', coordinates: [o.lon, o.lat] }, properties: { id, ...properties } });

function start() {
  maplibregl.setWorkerUrl('/vendor/maplibre-gl-csp-worker.js');
  map = new maplibregl.Map({ container: el, style: STYLE, center: [11, 56], zoom: 4, dragRotate: false, pitchWithRotate: false, cooperativeGestures: false, attributionControl: { compact: true } });
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'top-right');
  map.addControl(new maplibregl.ScaleControl());
  map.touchZoomRotate.disableRotation();
  map.on('styleimagemissing', e => {
    const [poi, group, kind] = e.id.split('/');
    if (poi === 'poi' && !map.hasImage(e.id)) map.addImage(e.id, iconImage(group, kind), { pixelRatio: RATIO });
  });
  map.on('load', () => {
    for (const s of ['others', 'outlines', 'photos', 'places']) map.addSource(s, { type: 'geojson', data: fc([]) });
    const groupColor = ['match', ['get', 'group'], ...Object.entries(GROUP_COLORS).flat(), GROUP_COLORS.other];
    map.addLayer({ id: 'others', type: 'symbol', source: 'others', layout: {
      'icon-image': ['concat', 'poi/', ['get', 'group'], '/', ['get', 'kind']], 'icon-allow-overlap': true, 'icon-ignore-placement': true,
      'icon-size': ['interpolate', ['linear'], ['zoom'], 5, 0.5, 7, 0.55, 10, 0.75, 13, 0.9, 16, 1.05] } });
    map.addLayer({ id: 'other-names', type: 'symbol', source: 'others', minzoom: 11,
      layout: { 'text-field': ['get', 'name'], 'text-font': ['Noto Sans Regular'], 'text-size': 11, 'text-anchor': 'top', 'text-offset': [0, 1] },
      paint: { 'text-color': groupColor, 'text-halo-color': '#fff', 'text-halo-width': 1.5 } });
    map.addLayer({ id: 'outline-fill', type: 'fill', source: 'outlines', filter: ['==', ['geometry-type'], 'Polygon'], paint: { 'fill-color': '#1d64a8', 'fill-opacity': 0.12 } });
    map.addLayer({ id: 'outline', type: 'line', source: 'outlines', paint: { 'line-color': '#1d64a8', 'line-width': 2 } });
    map.addLayer({ id: 'places', type: 'circle', source: 'places', paint: {
      'circle-radius': ['interpolate', ['linear'], ['sqrt', ['get', 'n']], 0, 11, 25, 20],
      'circle-color': '#1d64a8', 'circle-opacity': 0.85, 'circle-stroke-color': '#fff', 'circle-stroke-width': 2 } });
    map.addLayer({ id: 'place-icons', type: 'symbol', source: 'places', layout: {
      'icon-image': ['concat', 'poi/white/', ['get', 'kind']], 'icon-allow-overlap': true, 'icon-ignore-placement': true,
      'icon-size': ['interpolate', ['linear'], ['sqrt', ['get', 'n']], 0, 0.65, 25, 1.1] } });
    map.addLayer({ id: 'photos', type: 'circle', source: 'photos', paint: {
      'circle-radius': ['case', ['get', 'main'], 9, 6],
      'circle-color': ['match', ['get', 'state'], 'pick', '#188038', 'done', '#1d64a8', 'skip', '#8a9097', '#e8710a'],
      'circle-stroke-color': '#fff', 'circle-stroke-width': 2 } });
    map.addLayer({ id: 'place-names', type: 'symbol', source: 'places',
      layout: { 'text-field': ['get', 'text'], 'text-font': ['Noto Sans Regular'], 'text-size': 13, 'text-anchor': 'top',
        'text-offset': [0, 1.2], 'text-optional': true, 'symbol-sort-key': ['-', 0, ['get', 'n']] },
      paint: { 'text-color': '#10243a', 'text-halo-color': '#fff', 'text-halo-width': 2 } });
    for (const layer of ['photos', 'places', 'others']) {
      map.on('mouseenter', layer, () => { map.getCanvas().style.cursor = 'pointer'; });
      map.on('mouseleave', layer, () => { map.getCanvas().style.cursor = ''; });
    }
    map.on('click', e => {
      if (wanted.pin) {
        pin.setLngLat(e.lngLat);
        wanted.pin.onMove(e.lngLat.lat, e.lngLat.lng);
        return;
      }
      const [hit] = map.queryRenderedFeatures(e.point, { layers: ['places', 'photos', 'place-names', 'others', 'other-names'] });
      if (!hit) return;
      const id = hit.properties.id;
      if (hit.source === 'others') wanted.onOther?.(id);
      else (hit.source === 'photos' ? wanted.onPhoto : wanted.onPlace)?.(id);
    });
    map.on('moveend', loadPlaces);
    ready = true;
    el.dataset.ready = '';
    paint();
  });
}

function paint() {
  if (!ready || !wanted) return;
  const { key, places, photos, main, outlines = [], scrollZoom } = wanted;
  map.getSource('outlines').setData(fc(outlines.map(geometry => ({ type: 'Feature', geometry, properties: {} }))));
  map.getSource('places').setData(fc(places.map(p => point(p, p.id, { n: p.n ?? 0, kind: p.kind ?? '', text: p.n ? `${p.label} (${p.n})` : p.label }))));
  map.getSource('photos').setData(fc([...photos].sort((a, b) => (a.id === main) - (b.id === main))
    .map(p => point(p, p.id, { state: p.state, main: p.id === main }))));
  paintOthers();
  loadPlaces();
  pin?.remove();
  pin = null;
  if (wanted.pin) {
    pin = new maplibregl.Marker({ draggable: true, color: '#d93025' }).setLngLat([wanted.pin.lon, wanted.pin.lat]).addTo(map);
    pin.on('dragend', () => { const at = pin.getLngLat(); wanted.pin?.onMove(at.lat, at.lng); });
  }
  // Elsewhere the wheel should scroll the page, not zoom the map.
  map.cooperativeGestures[scrollZoom ? 'disable' : 'enable']();
  if (main) { // the small map: credits behind the (i) button
    const credits = el.querySelector('.maplibregl-ctrl-attrib');
    credits?.classList.remove('maplibregl-compact-show');
    credits?.removeAttribute('open');
  }
  if (fitted === key) return; // keep where the user moved it
  const all = [...places, ...photos, ...(wanted.pin ? [wanted.pin] : [])];
  if (!all.length) return;
  fitted = key;
  const box = new maplibregl.LngLatBounds();
  for (const p of all) box.extend([p.lon, p.lat]);
  map.resize();
  map.fitBounds(box, { padding: Math.min(60, el.clientHeight / 5), maxZoom: 15.5, animate: false });
}

/**
 * The map element, set to show this. Put it in the page where it should be.
 *   key      the view moves to fit everything only when this changes
 *   places   {id, kind, label, lat, lon, n: photos}; photos {id, lat, lon, state}; main: id of the photo to stress
 *   outlines GeoJSON geometries
 *   pin      {lat, lon, onMove(lat, lon)}: a pin to drag, or to move with a click
 */
export function showMap(view) {
  wanted = view;
  try {
    if (!map) start();
    paint();
  } catch (e) {
    console.warn(e);
    el.textContent = 'The map cannot be shown in this browser.';
  }
  return el;
}
