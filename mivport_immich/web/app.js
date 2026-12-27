// The review page. The server holds everything; this draws it and sends changes.

import { showMap, setPlaceLoader, forgetPlaces } from '/map.js';
import { initUpload, openUploads, checkUploads } from '/upload.js';
import { initPlace, placeInfo, placesIn, loadAccount, account, login, logout } from '/place.js';

const $ = id => document.getElementById(id);
const UNCLEAR = '?';
let S;            // state from the server
let current;      // id of the open group: a place id or UNCLEAR
let shown = [];   // photos on screen, in order, for the viewer
let info = {};    // the open place's info panel: {id, el}

/** h('button.cls', {onclick, ...}, child, ...): text is always set as text, never HTML. */
function h(tag, props = {}, ...kids) {
  const [name, ...cls] = tag.split('.');
  const el = document.createElement(name);
  if (cls.length) el.className = cls.join(' ');
  for (const [k, v] of Object.entries(props)) {
    if (k in el && !k.startsWith('aria')) el[k] = v; else el.setAttribute(k, v);
  }
  el.append(...kids.flat().filter(k => k != null && k !== false));
  return el;
}

async function api(path, body) {
  const res = await fetch(path, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  }).catch(() => { throw new Error('The review program is not running. Start it again, then reload.'); });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error);
  return data;
}

let toastTimer;
function toast(text, undo) {
  clearTimeout(toastTimer);
  $('toast').replaceChildren(text, ...(undo ? [h('button', { onclick: () => { $('toast').replaceChildren(); undo(); } }, 'Undo')] : []));
  toastTimer = setTimeout(() => $('toast').replaceChildren(), undo ? 9000 : 5000);
}
/** Wrap an event handler: errors are shown, not lost. */
const run = fn => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message); } };

const kindName = k => k.replaceAll('_', ' ');
const photosN = n => `${n} photo${n === 1 ? '' : 's'}`;
const day = p => new Date(p.taken_at).toLocaleDateString(undefined, { day: 'numeric', month: 'long', year: 'numeric' });
const src = (p, size) => `/photo/${size}/${p.id}`;

// ---------- groups ----------

function groups() {
  const by = new Map();
  for (const p of S.photos) {
    const id = p.place ?? UNCLEAR;
    if (!by.has(id)) by.set(id, []);
    by.get(id).push(p);
  }
  return by;
}
const label = id => id === UNCLEAR ? 'Unclear' : S.places[id].label;

/** The photos of one group that the Show filter lets through. */
function visible(photos) {
  const show = $('show').value;
  if (show === 'all') return photos;
  if (show !== 'todo') return photos.filter(p => p.state === show);
  // To review: a place stays, with its picked and skipped photos, until its last photo is decided.
  return photos.some(p => !p.state) ? photos.filter(p => p.state !== 'done') : [];
}

/** The groups as listed on the left: [id, photos]. */
function listed() {
  const by = groups();
  const sort = { count: (a, b) => b[1].length - a[1].length,
    new: (a, b) => b[1].at(-1).taken_at.localeCompare(a[1].at(-1).taken_at),
    name: (a, b) => label(a[0]).localeCompare(label(b[0])) }[$('sort').value];
  return [...by].filter(([id, ps]) => id === current || visible(ps).length)
    .sort((a, b) => (b[0] === UNCLEAR) - (a[0] === UNCLEAR) || sort(a, b));
}

function drawNav() {
  $('groups').replaceChildren(...listed().map(([id, ps]) => {
    const picked = ps.filter(p => p.state === 'pick').length, todo = ps.filter(p => !p.state).length;
    return h('li', {}, h('button', { 'aria-current': id === current, onclick: () => open(id) },
      h('span', {}, label(id)), h('span.n', { title: 'Photos to review' }, todo || '✓'),
      h('span.dim', {}, id === UNCLEAR ? 'choose between places' : kindName(S.places[id].kind)),
      h('span.dim.n', {}, picked ? `${picked} picked` : '')));
  }));
  const n = s => S.photos.filter(p => p.state === s).length;
  $('total').textContent = `${n('pick')} picked, ${n('skip')} skipped, ${n('')} to review, ${n('done')} uploaded`;
}

const todoIn = id => (groups().get(id) ?? []).filter(p => !p.state).length;

/** Do a change; if it decides the last photo of the open place, go on to the next place with photos to review. */
async function thenNext(change) {
  const from = current, before = from ? todoIn(from) : 0, order = listed().map(([id]) => id);
  await change();
  if (!before || current !== from || todoIn(from)) return false;
  const at = order.indexOf(from);
  const next = [...order.slice(at + 1), ...order.slice(0, at)].find(todoIn) ?? null;
  $('viewer').close();
  open(next);
  return { from, text: next ? `${label(from)} is done. Next: ${label(next)}` : `${label(from)} is done. Nothing left to review in this list.` };
}

function open(id) {
  current = id;
  info = {}; // load it fresh from mivport
  drawNav();
  drawMain();
  $('main').scrollTop = 0;
}

function drawMain() {
  if (S.setup) return drawSetup();
  const photos = visible(groups().get(current) ?? []);
  const main = $('main');
  if (!current) {
    main.replaceChildren(h('h2', {}, 'Where your photos were taken'),
      h('p.dim', {}, 'Click a blue circle to see its photos. Orange dots are unclear photos. The other icons are places on mivport without photos here; zoom in for more types.'), overviewMap());
    return;
  }
  if (!photos.length) {
    main.replaceChildren(h('h2', {}, label(current)), h('p.dim', {}, 'Nothing left here with this filter.'));
    return;
  }
  const visits = [...Map.groupBy(photos, p => p.visit).values()].reverse(); // newest first
  shown = visits.flat();
  const place = S.places[current];
  const todo = photos.filter(p => !p.state);
  main.replaceChildren(
    h('div.bar', {},
      h('div', {}, h('h2', {}, label(current)),
        h('p.dim', {}, place
          ? [`${kindName(place.kind)}, ${photosN(photos.length)}, ${visits.length} visit${visits.length === 1 ? '' : 's'}. `,
            h('a', { href: `https://www.openstreetmap.org/?mlat=${place.lat}&mlon=${place.lon}#map=16/${place.lat}/${place.lon}`, target: '_blank', rel: 'noreferrer' }, 'Open in OpenStreetMap')]
          : 'These photos are close to more than one place. Choose the right one for each visit.')),
      place && todo.length > 0 && h('button', { onclick: run(() => set(todo, { state: 'skip' }, `Skipped ${photosN(todo.length)}`)) }, 'Skip all unpicked here'),
      place && !S.hidden.some(x => x.id === current) && h('button', { onclick: run(hidePlace) }, 'Never suggest this place')),
    place ? h('div.top', {}, placeMap(), infoOf(current)) : placeMap(),
    ...visits.map(section));
}

// The info panel is kept while its place is open, so picking photos does not reload it.
function infoOf(id) {
  if (info.id !== id) info = { id, el: placeInfo(id, S.mivport_url) };
  return info.el;
}

// ---------- maps ----------

const located = photos => photos.filter(p => p.lat != null);
const outlineCache = new Map();

/** Show places and photos; the outlines are added once they are here. */
function mapOf(view, big) {
  view = { onOther: otherPlace, ...view };
  const ids = view.places.map(p => p.id), key = ids.join();
  const el = showMap({ ...view, outlines: outlineCache.get(key) ?? [] });
  el.classList.toggle('big', big);
  if (!big && ids.length && !outlineCache.has(key)) {
    outlineCache.set(key, []);
    api('/api/outlines?' + new URLSearchParams(ids.map(id => ['place', id]))).then(shapes => {
      outlineCache.set(key, shapes);
      redrawMap();
    }).catch(() => outlineCache.delete(key)); // only decoration
  }
  return el;
}

/** A place without photos here, clicked on the map. */
function otherPlace(id) {
  const dlg = $('other');
  dlg.replaceChildren(h('div.bar', {}, h('h2', {}, 'Place on mivport'), h('button', { onclick: () => dlg.close() }, 'Close')), placeInfo(id, S.mivport_url));
  if (!dlg.open) dlg.showModal();
}

function overviewMap() {
  const by = groups(), show = $('show').value;
  return mapOf({ key: 'all ' + show, onPlace: open, onPhoto: () => open(UNCLEAR),
    places: [...by].filter(([id]) => id !== UNCLEAR).map(([id, ps]) => ({ ...S.places[id], n: visible(ps).length })).filter(p => p.n),
    photos: located(visible(by.get(UNCLEAR) ?? [])) }, true);
}

const placesOf = photos => [...new Set(photos.flatMap(p => p.place ? [p.place] : p.options))].map(id => S.places[id]);

function placeMap() {
  return mapOf({ key: 'place ' + current, places: placesOf(shown), photos: located(shown),
    onPhoto: id => view(shown.find(p => p.id === id)) }, false);
}

function viewerMap(p) {
  return mapOf({ key: 'photo ' + p.id, main: p.id, places: placesOf([p]), photos: located([p]) }, false);
}

/** Bring the map up to date where it already is. */
function redrawMap() {
  if ($('viewer').open) viewerMap(viewing);
  else if (!current) overviewMap();
  else if (shown.length) placeMap();
}

function section(photos) {
  const todo = photos.filter(p => !p.state);
  const first = day(photos[0]), last = day(photos.at(-1));
  const options = [...new Set(photos.flatMap(p => p.options))];
  return h('section', {},
    h('div.bar', {},
      h('h3', {}, first === last ? first : `${first} to ${last}`, h('span.dim', {}, `  ${photosN(photos.length)}`)),
      current === UNCLEAR && options.map(id => h('button', { onclick: run(() => move(photos, S.places[id])) },
        `${S.places[id].label} (${kindName(S.places[id].kind)})`)),
      h('button', { onclick: run(() => choosePlace(photos)) }, current === UNCLEAR ? 'Other place' : 'Change place'),
      todo.length > 0 && h('button', { onclick: run(() => set(todo, { state: 'skip' }, `Skipped ${photosN(todo.length)}`)) }, 'Skip the rest')),
    h('div.grid', {}, photos.map(tile)));
}

/** The whole photo, at its own shape. The space is kept free before it loads, so the page does not jump. */
function picture(p) {
  const img = h('img', { loading: 'lazy', alt: '' });
  const shape = (w, t) => { if (w && t) img.style.aspectRatio = `${w} / ${t}`; };
  shape(p.width ?? 4, p.height ?? 3);
  img.onload = () => shape(img.naturalWidth, img.naturalHeight);
  img.src = src(p, $('size').value === 'small' ? 'thumbnail' : 'preview');
  return img;
}

function tile(p) {
  const done = p.state === 'done';
  const el = h('figure.tile' + (done ? '.done' : ''), { id: 'p-' + p.id },
    h('button.open', { onclick: () => view(p), 'aria-label': `Open photo from ${day(p)}` },
      picture(p),
      p.people > 0 && h('span.people', {}, `${p.people} ${p.people === 1 ? 'person' : 'people'}`)),
    done ? onMivport(p) : h('div.do', {},
      h('button.is-pick', { onclick: run(() => toggle(p, 'pick')) }, 'Pick'),
      h('button.is-skip', { onclick: run(() => toggle(p, 'skip')) }, 'Skip')));
  if (!done) mark(el, p);
  return el;
}
const onMivport = p => h('div.on', {}, 'On mivport', h('button.small', { onclick: run(async () => {
  if (!confirm('Remove this photo from mivport for good? It goes back to your photos to review.')) return;
  $('viewer').close();
  try { await reload('/api/upload/remove', { photo: p.id }, 'Removed from mivport'); } finally { await checkUploads(); }
}) }, 'Remove'));
function mark(el, p) {
  el.classList.toggle('pick', p.state === 'pick');
  el.classList.toggle('skip', p.state === 'skip');
  el.querySelector('.is-pick').setAttribute('aria-pressed', p.state === 'pick');
  el.querySelector('.is-skip').setAttribute('aria-pressed', p.state === 'skip');
}

// ---------- changes ----------

/** Save a change to some photos. With a message, redraw and offer undo; else only update their tiles. */
async function set(photos, change, message) {
  const before = photos.map(p => [p, p.state]);
  const done = await thenNext(async () => {
    await api('/api/choose', { ids: photos.map(p => p.id), ...change });
    for (const p of photos) Object.assign(p, change);
  });
  if (!done) drawNav();
  checkUploads().catch(() => {}); // the number on the Upload button
  if (message || done) {
    if (!done) drawMain();
    toast(done ? done.text : message, run(async () => {
      for (const s of new Set(before.map(b => b[1]))) {
        const ps = before.filter(b => b[1] === s).map(b => b[0]);
        await api('/api/choose', { ids: ps.map(p => p.id), state: s });
        for (const p of ps) p.state = s;
      }
      if (done) open(done.from); else { drawNav(); drawMain(); }
    }));
  } else {
    for (const p of photos) { const el = $('p-' + p.id); if (el && p.state !== 'done') mark(el, p); }
    redrawMap();
  }
}

async function toggle(p, state) {
  if (p.state === 'done') return;
  if (state === 'pick' && p.state !== 'pick' && !p.place) {
    const place = await choosePlace([p]);
    if (!place) return;
  }
  await set([p], { state: p.state === state ? '' : state });
}

async function move(all, place) {
  const photos = all.filter(p => p.state !== 'done'); // those are already published
  if (!photos.length) throw new Error('These photos are already on mivport.');
  const viewer = $('viewer').open;
  const change = async () => {
    await api('/api/choose', { ids: photos.map(p => p.id), place: place.id });
    S.places[place.id] ??= place;
    for (const p of photos) { p.place = place.id; p.options = []; }
  };
  // In the viewer the photo stays open, still to be picked or skipped.
  const done = viewer ? (await change(), false) : await thenNext(change);
  if (!done) { drawNav(); drawMain(); }
  toast(`Moved ${photosN(photos.length)} to ${place.label}.` + (done ? ` ${done.text}` : ''));
}

/** Lets the user choose a nearby place, then moves the photos there. Resolves to the place or null. */
async function choosePlace(photos) {
  const near = await api('/api/nearby?photo=' + encodeURIComponent(photos[0].id));
  const dlg = $('chooser');
  return new Promise((resolve, reject) => {
    let done = false;
    const list = h('ul');
    const draw = q => {
      const hits = near.filter(n => `${n.label} ${kindName(n.kind)}`.toLowerCase().includes(q.toLowerCase()));
      list.replaceChildren(...hits.map(n => h('li', {}, h('button', {
        onclick: async () => {
          done = true;
          dlg.close();
          try { await move(photos, n); resolve(n); } catch (e) { reject(e); }
        } }, h('span', {}, n.label), h('span.dim', {}, kindName(n.kind)), h('span.dim', {}, `${n.distance_m} m`)))));
      if (!hits.length) list.append(h('li.dim', {}, 'No place found within 1.5 km. Types set to Off in Settings are not listed.'));
    };
    dlg.replaceChildren(
      h('div.bar', {}, h('h2', {}, `Place for ${photosN(photos.length)}`), h('button', { onclick: () => dlg.close() }, 'Cancel')),
      h('input', { type: 'search', placeholder: 'Filter by name or type', 'aria-label': 'Filter places', oninput: e => draw(e.target.value) }),
      list);
    draw('');
    dlg.onclose = () => { if (!done) resolve(null); };
    dlg.showModal();
  });
}

/** A change that can move many photos: the server answers with the new state. */
async function reload(path, body, message) {
  S = await api(path, body);
  if (uploads) markUploads();
  if (current && current !== UNCLEAR && !S.places[current]) current = null;
  drawNav(); drawMain();
  if (message) toast(message);
}

// Photos on mivport count as a state of their own on this page.
let uploads = null; // photo id -> queued, done or failed
function markUploads() {
  let changed = false;
  for (const p of S.photos) {
    const state = uploads[p.id] === 'done' ? 'done' : p.state === 'done' ? '' : p.state;
    if (state !== p.state) { p.state = state; changed = true; }
  }
  return changed;
}

async function hidePlace() {
  const id = current, name = label(id);
  await reload('/api/hide', { place: id, hide: true });
  toast(`${name} is no longer suggested`, run(() => reload('/api/hide', { place: id, hide: false })));
}

// ---------- viewer ----------

let viewing, seq = []; // seq: the photos as they were when the viewer opened
function view(p) {
  viewing = p;
  const dlg = $('viewer');
  if (!dlg.open) seq = shown;
  const i = seq.indexOf(p), at = p.place && S.places[p.place];
  const caption = h('textarea', { value: p.caption, maxLength: 500, disabled: p.state === 'done', placeholder: 'Caption (optional, public)', 'aria-label': 'Caption',
    onchange: run(() => set([p], { caption: caption.value.trim() })) });
  dlg.replaceChildren(
    h('div.pic' + (p.state === 'skip' ? '.skip' : ''), {}, h('img', { src: src(p, 'preview'), alt: '' })),
    h('div.side', {},
      h('div.bar', {}, h('span.dim', {}, `${i + 1} of ${seq.length}`), h('button', { onclick: () => dlg.close() }, 'Close')),
      h('div', {}, h('h3', {}, at ? at.label : 'Place not chosen'), h('p.dim', {}, at ? kindName(at.kind) : 'Close to more than one place')),
      p.state !== 'done' && h('button', { onclick: run(async () => { await choosePlace([p]); view(p); }) }, at ? 'Change place' : 'Choose place'),
      p.state === 'done' ? onMivport(p) : h('div.pair' + (p.state ? '.' + p.state : ''), {},
        h('button.is-pick', { 'aria-pressed': p.state === 'pick', onclick: run(() => decide('pick')) }, 'Pick'),
        h('button.is-skip', { 'aria-pressed': p.state === 'skip', onclick: run(() => decide('skip')) }, 'Skip')),
      caption,
      located([p]).length > 0 && viewerMap(p),
      h('p.dim', {}, new Date(p.taken_at).toLocaleString(), h('br'), p.file),
      p.people > 0 && h('p', {}, `Immich found ${p.people} ${p.people === 1 ? 'person' : 'people'} in this photo.`),
      h('a', { href: `${S.immich_url}/photos/${p.id}`, target: '_blank', rel: 'noreferrer' }, 'Open in Immich'),
      h('button', { onclick: run(() => privateZone(p)) }, 'Private zone here…'),
      h('p.dim', {}, 'Keys: arrows to move, P to pick, S to skip')));
  if (!dlg.open) dlg.showModal();
  dlg.focus(); // the button that had it was just replaced
  if (seq[i + 1]) new Image().src = src(seq[i + 1], 'preview');
}
const step = d => { const p = seq[seq.indexOf(viewing) + d]; if (p) view(p); };

/** Pick or skip, then go on to the next photo. */
async function decide(state) {
  const p = viewing, before = p.state;
  await toggle(p, state);
  if (viewing !== p || !$('viewer').open) return;
  view(p);
  if (!p.state || p.state === before) return;
  // On to the next photo still to review, from the start again after the last.
  const i = seq.indexOf(p), next = [...seq.slice(i + 1), ...seq.slice(0, i)].find(x => !x.state);
  if (next) view(next); else step(1);
}

document.addEventListener('keydown', e => {
  if (!$('viewer').open || document.querySelector('dialog[open]:not(#viewer)')) return;
  if (e.target.matches('textarea, input') || e.ctrlKey || e.metaKey || e.altKey) return;
  const act = { ArrowLeft: () => step(-1), ArrowRight: () => step(1), p: run(() => decide('pick')), s: run(() => decide('skip')) }[e.key];
  if (act) { e.preventDefault(); act(); }
});
$('viewer').addEventListener('close', () => {
  if (current && !groups().has(current)) open(listed().map(([id]) => id).find(todoIn) ?? null); // every photo was moved away
  else drawMain();
});

async function privateZone(p) {
  const answer = prompt('Photos within this many metres of this one will never be suggested or uploaded:', '500');
  if (answer === null) return;
  await reload('/api/zones/add', { photo: p.id, name: `Zone ${S.zones.length + 1}`, radius_m: Number(answer) });
  $('viewer').close();
  toast('Private zone added. You can remove it in Settings.');
}

// ---------- Immich ----------

function immichForm() {
  const isNew = !S.immich_url;
  const url = h('input', { type: 'url', value: S.immich_url, placeholder: 'https://immich.example.org', required: true });
  const key = h('input', { type: 'password', autocomplete: 'off', placeholder: isNew ? '' : 'Saved. Leave empty to keep it.' });
  const button = h('button.main-action', { type: 'submit' }, isNew ? 'Connect' : 'Save');
  return h('form.immich', { noValidate: true, onsubmit: run(async e => {
    e.preventDefault();
    button.disabled = true;
    try { await api('/api/immich', { url: url.value, key: key.value.trim() }); } finally { button.disabled = false; }
    $('prefs').close();
    S.setup = 'scan';
    S.immich_url = url.value;
    current = null;
    await firstScan();
  }) },
    h('label', {}, 'Address', url),
    h('label', {}, 'API key', key),
    h('p.dim', {}, 'To make a key, open Immich, click your picture, then Account settings, API keys, New API key. Give it these permissions: asset.read, asset.view, asset.download and user.read. The key is saved on this computer only.'),
    h('div.bar', {}, h('span'), button));
}

let scanError = '';
/** What the page shows until the first photos are in. */
function drawSetup() {
  $('main').replaceChildren(...(S.setup === 'connect'
    ? [h('div.setup', {}, h('h2', {}, 'Connect to Immich'),
        h('p', {}, 'Your photos are matched to places here on this computer. Nothing is published until you choose photos and upload them.'), immichForm())]
    : [h('div.setup', {}, h('h2', {}, scanError ? 'Could not read your photos' : 'Reading your photos'),
        h('p', {}, scanError || 'The first time can take a few minutes.'),
        scanError && h('button', { onclick: run(firstScan) }, 'Try again'))]));
}

/** Read Immich again, showing how far it is. */
async function scan() {
  let on = true;
  const timer = setInterval(async () => {
    const { text } = await api('/api/progress').catch(() => ({}));
    if (on && text) $('total').textContent = text;
  }, 700);
  try { await reload('/api/scan', {}); } finally { on = false; clearInterval(timer); drawNav(); }
}

async function firstScan() {
  scanError = '';
  drawSetup();
  try {
    await scan();
    toast(S.photos.length ? `Found ${photosN(S.photos.length)} at places on mivport` : 'None of your photos were taken near a place on mivport');
  } catch (e) { scanError = e.message; drawSetup(); }
}

// ---------- settings ----------

function settings() {
  const dlg = $('prefs');
  const rows = S.kinds.map(k => ({ k,
    mode: h('select', { 'aria-label': `${kindName(k.name)}: mode` }, ['auto', 'manual', 'off'].map(m =>
      h('option', { value: m, selected: m === k.mode }, m[0].toUpperCase() + m.slice(1)))),
    radius: h('input', { type: 'number', min: 1, max: 5000, value: k.radius_m, 'aria-label': `${kindName(k.name)}: distance in metres` }) }));
  const save = run(async () => {
    const kinds = {};
    for (const { k, mode, radius } of rows) {
      if (mode.value !== k.mode || Number(radius.value) !== k.radius_m) kinds[k.name] = { mode: mode.value, radius_m: Number(radius.value) };
    }
    if (Object.keys(kinds).length) await reload('/api/kinds', { kinds }, 'Saved and matched again');
    dlg.close();
  });
  const again = fn => run(async () => { await fn(); settings(); });
  dlg.replaceChildren(
    h('div.bar', {}, h('h2', {}, 'Settings'), h('button', { onclick: () => dlg.close() }, 'Close')),
    h('h3', {}, 'Immich'), immichForm(),
    h('h3', {}, 'Types of places'),
    h('p.dim', {}, 'Auto: suggested for photos nearby. Manual: only listed when you change a place. Off: never. The distance is used for places without an outline.'),
    h('table', {}, h('tr', {}, ['Type', 'Mode', 'Distance (m)', 'Matched photos'].map(t => h('th', {}, t))),
      rows.map(({ k, mode, radius }) => h('tr', {}, h('td', {}, kindName(k.name)), h('td', {}, mode), h('td', {}, radius), h('td', {}, k.photos || '')))),
    h('h3', {}, 'Never suggested'),
    S.hidden.length ? h('ul', {}, S.hidden.map(x => h('li', {}, x.label,
      h('button', { onclick: again(() => reload('/api/hide', { place: x.id, hide: false })) }, 'Suggest again')))) : h('p.dim', {}, 'No places.'),
    h('h3', {}, 'Private zones'),
    S.zones.length ? h('ul', {}, S.zones.map((z, n) => h('li', {}, `${z.name}, ${z.radius_m} m`,
      h('button', { onclick: again(() => reload('/api/zones/remove', { n })) }, 'Remove')))) : h('p.dim', {}, 'None. Open a photo to add one around it.'),
    h('div.bar.foot', {}, h('span'), h('button.main-action', { onclick: save }, 'Save types')));
  if (!dlg.open) dlg.showModal();
}

// ---------- start ----------

$('settings').onclick = settings;
try { $('size').value = localStorage.getItem('size') ?? 'medium'; } catch { /* storage is off */ }
$('main').dataset.size = $('size').value;
$('size').onchange = () => {
  try { localStorage.setItem('size', $('size').value); } catch { /* storage is off */ }
  $('main').dataset.size = $('size').value;
  drawMain();
};
initPlace({ h, run, toast, api, showMap, redraw: () => drawMain(),
  /** A place changed on mivport (or, without an id, the login did). */
  changed: async id => {
    forgetPlaces();
    if (id) { outlineCache.clear(); await reload('/api/refresh', { place: id }); } else { info = {}; drawMain(); }
  },
  account: () => { $('account').textContent = account() ? `${account().username}: log out` : 'Log in to mivport'; } });
initUpload({ h, run, toast, api, account, state: () => S, reload,
  update: photos => { uploads = photos; if (markUploads()) { drawNav(); if (!$('viewer').open) drawMain(); } } });
$('upload').onclick = run(openUploads);
setPlaceLoader(placesIn);
$('account').onclick = run(() => account() ? logout() : login());
$('overview').onclick = () => open(null);
$('show').onchange = $('sort').onchange = () => { drawNav(); drawMain(); };
/** A button that says it is busy while it works. */
const busy = (b, fn) => run(async () => {
  const text = b.textContent;
  b.disabled = true; b.textContent = 'Checking…';
  try { await fn(); } finally { b.disabled = false; b.textContent = text; }
});
$('scan').onclick = busy($('scan'), async () => {
  const had = S.photos.length;
  await scan();
  toast(S.photos.length > had ? `${photosN(S.photos.length - had)} more to look at` : 'No new matching photos');
});
$('recheck').onclick = busy($('recheck'), async () => {
  info = {}; outlineCache.clear(); forgetPlaces();
  await reload('/api/recheck', {});
  await checkUploads();
  toast([S.changed ? `${S.changed} place${S.changed === 1 ? '' : 's'} changed on mivport` : 'No places changed on mivport',
    S.gone && `${photosN(S.gone)} no longer there, back to review`].filter(Boolean).join('. '));
});
run(async () => {
  S = await api('/api/state');
  drawNav(); drawMain();
  await checkUploads();
  await loadAccount().catch(e => toast(`mivport: ${e.message}`));
  forgetPlaces();
  if (current) { info = {}; drawMain(); }
  if (S.setup === 'scan') await firstScan();
})();
