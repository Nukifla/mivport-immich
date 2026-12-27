// A place's page on mivport: everything known about it, and what the
// mivport client can change: details, position, reviews, photos, history.
// Which details exist, their types and the kinds they fit come from
// /v1/attrs; the tables here only give labels and order. Rules for saving
// are those of the mivport client (form.js, app.js).

let ui; // {h, run, toast, api, showMap, changed} from app.js
export function initPlace(hooks) { ui = hooks; }

let me = null, kinds = [], attrs = [];
export const account = () => me;

const TRUSTED = ['trusted', 'moderator', 'admin'], MODS = ['moderator', 'admin'];
const role = roles => me != null && roles.includes(me.role);

const LABELS = {
  description: 'Description', depth_min_m: 'Least depth (m)', depth_max_m: 'Greatest depth (m)', max_length_m: 'Max boat length (m)',
  bottom: 'Bottom', holding: 'Holding', protection: 'Shelter from wind', diesel: 'Diesel', petrol: 'Petrol', water: 'Water',
  electricity: 'Shore power', wifi: 'Wi-Fi', diesel_price: 'Diesel price per litre', petrol_price: 'Petrol price per litre',
  currency: 'Currency', fee: 'Fee', payment: 'Pay by', access: 'Open to', vhf: 'VHF channel', phone: 'Phone', website: 'Website',
  opening_hours: 'Opening hours',
};
const ORDER = Object.keys(LABELS);
// A detail that only applies while one of these has the value (true) or any value ('set').
const WHEN = {
  diesel_price: { diesel: true }, petrol_price: { petrol: true }, payment: { fee: true },
  currency: { diesel_price: 'set', petrol_price: 'set' },
};
const words = s => { const t = String(s).replaceAll('_', ' '); return t[0].toUpperCase() + t.slice(1); };
const labelOf = key => LABELS[key] ?? words(key);
const kindLabel = k => kinds.find(x => x.name === k)?.label ?? words(k);
const rank = key => { const i = ORDER.indexOf(key); return i < 0 ? ORDER.length : i; };
const fits = (a, kind) => !a.kinds?.length || a.kinds.includes(kind);
const fieldsFor = kind => attrs.filter(a => a.type !== 'photo' && fits(a, kind)).sort((a, b) => rank(a.key) - rank(b.key));
const bannerKey = () => attrs.find(a => a.type === 'photo')?.key;
const applies = (key, has, value) => {
  const w = Object.entries(WHEN[key] ?? {}).filter(([k]) => has(k));
  return !w.length || w.some(([k, want]) => want === 'set' ? value(k) != null : value(k) === want);
};
const norm = v => Array.isArray(v) ? [...v].sort() : v && typeof v === 'object' ? Object.fromEntries(Object.entries(v).sort()) : v ?? null;
const same = (a, b) => JSON.stringify(norm(a)) === JSON.stringify(norm(b));

// ---------- calls ----------

async function call(method, path, body, ok = []) {
  const { status, data } = await ui.api('/api/mivport', { method, path, body });
  if (status >= 400 && !ok.includes(status)) {
    if (status === 401 && me) { me = null; ui.account(); }
    throw Object.assign(new Error(status === 401 ? 'Log in to mivport first.' : data?.error ?? `mivport answered ${status}`), { status });
  }
  return data;
}
const at = id => `/v1/places/${id}`;

/** One edit. A retry of the same change keeps its id, so it is never applied twice. */
let last = {};
async function edit(change) {
  const key = JSON.stringify(change);
  if (last.key !== key) last = { key, id: crypto.randomUUID(), at: new Date().toISOString() };
  const { results: [res] } = await call('POST', '/v1/edits', { client: 'mivport-immich', edits: [{ edit_id: last.id, made_at: last.at, ...change }] });
  last = {};
  if (res.status === 'rejected') throw new Error(res.error ?? 'mivport rejected the change');
  return res;
}
function report(res, what) {
  const lost = (res.conflicts ?? []).filter(c => !c.won).map(c => c.field);
  ui.toast(lost.length ? `Saved, but someone else's newer value was kept for: ${lost.join(', ')}` : what);
}

/** All places in a map box, of the kinds in these groups. */
export async function placesIn(box, groups) {
  const group = Object.fromEntries(kinds.map(k => [k.name, k.group]));
  const wanted = kinds.filter(k => groups.includes(k.group)).map(k => k.name);
  if (!wanted.length) throw new Error('the types of places are not loaded yet');
  const d = await call('GET', `/v1/places?bbox=${box.map(x => x.toFixed(5)).join(',')}&kind=${wanted.join(',')}&limit=3000`);
  for (const f of d.features) f.properties.group = group[f.properties.kind];
  return d;
}

// ---------- account ----------

export async function loadAccount() {
  const [k, a] = await Promise.all([call('GET', '/v1/kinds'), call('GET', '/v1/attrs')]);
  kinds = k.kinds; attrs = a.attrs;
  me = await call('GET', '/v1/me', undefined, [401]).then(x => x?.username ? x : null);
  ui.account();
}

let poll;
export async function login() {
  const { h } = ui, dlg = document.getElementById('mv');
  const start = await ui.api('/api/login/start', {});
  dlg.replaceChildren(head('Log in to mivport', dlg),
    h('p', {}, 'Open the login page, check that it shows this code, and log in there:'),
    h('p.code', {}, start.code),
    h('p', {}, h('a', { href: start.page, target: '_blank', rel: 'noreferrer' }, 'Open the mivport login page')),
    h('p.dim', {}, 'This page continues by itself when you are done.'));
  dlg.showModal();
  clearTimeout(poll);
  const check = async () => {
    if (!dlg.open) return;
    try {
      if ((await ui.api('/api/login/poll', {})).done) {
        await loadAccount();
        dlg.close();
        ui.toast(`Logged in as ${me?.username}`);
        ui.changed(null);
        return;
      }
    } catch (e) { ui.toast(e.message); dlg.close(); return; }
    poll = setTimeout(check, start.interval * 1000);
  };
  poll = setTimeout(check, start.interval * 1000);
}
export async function logout() {
  await ui.api('/api/logout', {});
  me = null;
  ui.account();
  ui.changed(null);
}

const head = (title, dlg) => ui.h('div.bar', {}, ui.h('h2', {}, title), ui.h('button', { type: 'button', onclick: () => dlg.close() }, 'Close'));

// ---------- the info panel ----------

/** An element that fills with what mivport knows about the place. */
export function placeInfo(id, mivportUrl) {
  const box = ui.h('div.info', { 'aria-label': 'On mivport', tabIndex: 0 }, ui.h('p.dim', {}, 'Loading from mivport…'));
  const draw = async () => {
    try {
      const { feature: f } = await call('GET', at(id), undefined, [410]);
      const p = f.properties;
      const [reviews, photos, first] = await Promise.all([
        call('GET', at(p.id) + '/reviews').then(d => d.reviews),
        call('GET', at(p.id) + '/photos').then(d => d.photos),
        // Contributors may delete only the places they made: whoever made rev 1.
        me && !role(TRUSTED) && p.source === 'core' ? call('GET', at(p.id) + '/history').then(d => d.revisions.find(r => r.rev === 1)) : null,
      ]);
      box.replaceChildren(...contents(f, reviews, photos, first?.changeset?.user, mivportUrl, again));
    } catch (e) {
      box.replaceChildren(ui.h('p', {}, `Could not load this place: ${e.message}`), ui.h('button', { onclick: draw }, 'Try again'));
    }
  };
  /** After a change here: draw again, and let the photo list take over a new name, type or position. */
  const again = async (placeChanged = false) => { await draw(); if (placeChanged) await ui.changed(id); };
  draw();
  return box;
}

function contents(f, reviews, photos, creator, mivportUrl, again) {
  const { h, run } = ui, p = f.properties, deleted = p.status === 'deleted', core = p.source === 'core';
  const mine = reviews.find(r => r.user === me?.username);
  const button = (text, fn, cls = '') => h('button' + cls, { type: 'button', onclick: run(fn) }, text);
  const mayDelete = core ? role(TRUSTED) || (me && creator === me.username) : role(MODS);
  return [
    h('div.bar', {}, h('h3', {}, 'On mivport'),
      me && !deleted && button('Edit', () => editPlace(f, again), '.main-action'),
      me && !deleted && button(mine ? 'Change my review' : 'Review', () => writeReview(p, mine, again)),
      core && button('History', () => showHistory(p, again)),
      me && deleted && button('Restore', async () => { report(await edit({ op: 'restore', place_id: p.id, base_rev: p.rev }), 'Place restored'); await again(true); })),
    deleted && h('p', {}, 'This place has been deleted.'),
    !me && h('p.dim', {}, 'Log in to mivport (at the top) to edit.'),
    ...details(p),
    h('h4', {}, `Reviews (${reviews.length})`),
    ...reviews.map(r => h('div.item', {},
      h('div.bar', {}, h('span', {}, `${'★'.repeat(r.stars)}${'☆'.repeat(5 - r.stars)} ${r.user}`, h('span.dim', {}, r.visited_on ? `, visited ${r.visited_on}` : '')),
        removeButton('review', r, MODS, again)),
      r.body && h('p.desc', {}, r.body))),
    h('h4', {}, `Photos on mivport (${photos.length})`),
    h('div.strip', {}, photos.map(ph => h('figure', {},
      h('a', { href: media(ph.urls.view), target: '_blank' }, h('img', { src: media(ph.urls.thumb), alt: ph.caption ?? '', loading: 'lazy' })),
      ph.caption && h('div', {}, ph.caption),
      h('a.dim', { href: ph.license_url, target: '_blank', rel: 'noreferrer' }, ph.attribution),
      h('div', {}, p.attrs?.[bannerKey()] === ph.id ? 'Main photo '
        : me && core && !deleted && photos.length > 1 && button('Make main photo', async () => {
          report(await edit({ op: 'modify', place_id: p.id, base_rev: p.rev, set: { attrs: { [bannerKey()]: ph.id } } }), 'Main photo changed');
          await again();
        }, '.small'), removeButton('photo', ph, ['admin'], again))))),
    h('h4', {}, 'More'),
    p.osm && Object.keys(p.osm.tags ?? {}).length > 0 && h('details', {}, h('summary', {}, 'All OpenStreetMap tags'),
      h('dl', {}, Object.entries(p.osm.tags).sort().flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, v)]))),
    h('p', {}, h('a', { href: `${mivportUrl}/#place=${p.id}`, target: '_blank', rel: 'noreferrer' }, 'Open in the mivport client'), ' ',
      me && !deleted && (mayDelete ? button('Delete this place', () => removePlace(p, core, again), '.small')
        : button('Ask to have it removed', () => ask('place', p.id), '.small'))),
    h('p.dim', {}, '© OpenStreetMap contributors (ODbL); © mivport contributors (ODbL)'),
  ].filter(Boolean);
}
const media = url => new URL(url, 'http://x').pathname; // served by our own program

function show(a, v) {
  if (typeof v === 'boolean') return a.key === 'fee' ? (v ? 'Paid' : 'Free') : v ? 'Yes' : 'No';
  if (Array.isArray(v)) return v.map(words).join(', ');
  if (v && typeof v === 'object') return Object.entries(v).map(([k, x]) => `${k} ${x}`).join(', ');
  return a.type === 'enum' ? words(v) : String(v);
}

/** Everything filled in; our own values win, OSM fills the gaps. */
function details(p) {
  const { h } = ui, own = p.attrs ?? {}, osm = p.osm?.attrs ?? {};
  const value = k => own[k] ?? osm[k];
  const rows = fieldsFor(p.kind).filter(a => a.key !== 'description' && value(a.key) != null && applies(a.key, k => value(k) != null, value));
  const text = value('description');
  const from = k => own[k] == null ? h('span.dim', {}, ' (OpenStreetMap)') : null;
  const extra = a => {
    const v = value(a.key), set = p.attrs_set_at?.[a.key];
    if (a.key === 'website') {
      const href = /^https?:\/\//i.test(v) ? v : `https://${v}`;
      return h('a', { href, target: '_blank', rel: 'noreferrer' }, v);
    }
    return show(a, v) + (set ? `, set ${new Date(set).toLocaleDateString()}` : '');
  };
  return [
    h('p', {}, `${kindLabel(p.kind)}${p.name ? `, ${p.name}` : ', no name'}`, h('span.dim', {}, p.source === 'core' ? ` (mivport place, revision ${p.rev})` : ' (from OpenStreetMap, not edited yet)')),
    text ? h('p.desc', {}, text, from('description')) : h('p.dim', {}, 'No description yet.'),
    rows.length > 0 && h('dl', {}, rows.flatMap(a => [h('dt', {}, labelOf(a.key)), h('dd', {}, extra(a), from(a.key))])),
  ].filter(Boolean);
}

// ---------- removing ----------

function removeButton(type, item, roles, again) {
  const { h, run } = ui;
  if (!me) return null;
  if (item.user !== me.username && !role(roles)) return h('button.small', { type: 'button', onclick: run(() => ask(type, item.id)) }, 'Report');
  return h('button.small', { type: 'button', onclick: run(async () => {
    if (!confirm(`Remove this ${type} from mivport${type === 'photo' ? ' for good' : ''}?`)) return;
    await call('DELETE', `/v1/${type}s/${item.id}`);
    ui.toast(`${words(type)} removed`);
    await again();
  }) }, 'Remove');
}

async function ask(type, id) {
  const reason = prompt(`Why should this ${type} be removed? A moderator will decide.`);
  if (!reason?.trim()) return;
  try {
    await call('POST', '/v1/removal-requests', { target_type: type, target_id: id, reason });
    ui.toast('Thanks, a moderator will look at it');
  } catch (e) {
    if (e.status !== 409) throw e;
    ui.toast('You already asked; a moderator will look at it');
  }
}

async function removePlace(p, core, again) {
  if (!confirm(`Delete ${p.name ?? 'this place'} from mivport for everyone? It can be restored later.`)) return;
  if (core) report(await edit({ op: 'delete', place_id: p.id, base_rev: p.rev }), 'Place deleted');
  else { // an OSM place: a moderator hides it through a removal request
    const req = await call('POST', '/v1/removal-requests', { target_type: 'place', target_id: p.id });
    await call('POST', `/v1/removal-requests/${req.id}/decision`, { accept: true });
    ui.toast('Place removed');
  }
  await again(true);
}

// ---------- review ----------

function writeReview(p, mine, again) {
  const { h, run } = ui, dlg = document.getElementById('mv');
  const stars = h('select', {}, h('option', { value: '' }, 'Choose'), [5, 4, 3, 2, 1].map(n => h('option', { value: n, selected: mine?.stars === n }, '★'.repeat(n))));
  const body = h('textarea', { maxLength: 5000, value: mine?.body ?? '' });
  const visited = h('input', { type: 'date', value: mine?.visited_on ?? '' });
  dlg.replaceChildren(head(`Review ${p.name ?? 'this place'}`, dlg), form('Publish review', async () => {
    if (!stars.value) throw new Error('Choose 1 to 5 stars.');
    await call('PUT', at(p.id) + '/review', { stars: Number(stars.value), body: body.value.trim() || null, visited_on: visited.value || null });
    dlg.close();
    ui.toast('Review published');
    await again();
  }, field('Stars', stars), field('Review', body), field('Visited on', visited)));
  dlg.showModal();
}

const field = (label, control) => ui.h('label.f', {}, ui.h('span', {}, label), control);
function form(submit, save, ...kids) {
  const { h, run } = ui, button = h('button.main-action', { type: 'submit' }, submit), note = h('span.dim', {}, `Public on mivport right away, as ${me.username}.`);
  return h('form', { noValidate: true, onsubmit: run(async e => {
    e.preventDefault();
    button.disabled = true;
    try { await save(); } catch (err) { note.textContent = err.message; throw err; } finally { button.disabled = false; }
  }) }, ...kids, h('div.bar.foot', {}, note, button));
}

// ---------- history ----------

async function showHistory(p, again) {
  const { h, run } = ui, dlg = document.getElementById('mv');
  const { revisions } = await call('GET', at(p.id) + '/history');
  dlg.replaceChildren(head('History', dlg), ...revisions.map((r, i) => h('div.item', {},
    h('div.bar', {}, h('span', {}, `Revision ${r.rev}: ${(r.changed ?? []).join(', ') || 'no fields'}${r.status === 'deleted' ? ' (deleted)' : ''}`),
      i > 0 && role(TRUSTED) && h('button.small', { type: 'button', onclick: run(async () => {
        if (!confirm(`Make the place look like revision ${r.rev} again?`)) return;
        const res = await call('POST', at(p.id) + '/revert', { to_rev: r.rev });
        if (res.status === 'rejected') throw new Error(res.error);
        dlg.close();
        ui.toast(`Back to revision ${r.rev}`);
        await again(true);
      }) }, 'Go back to this')),
    h('p.dim', {}, `${r.changeset?.user ?? ''}, ${new Date(r.made_at).toLocaleString()}${r.changeset?.client ? `, ${r.changeset.client}` : ''}`),
    h('details', {}, h('summary', {}, 'The place after this change'),
      h('pre', {}, JSON.stringify({ kind: r.kind, name: r.name, geom: r.geom, attrs: r.attrs, osm: r.osm }, null, 2))))));
  dlg.showModal();
}

// ---------- edit ----------

/** A control for one detail: {el, get() -> value or null, check() -> error text}. osm: the value shown when ours is empty. */
function control(a, value, osm, onchange) {
  const { h } = ui, hint = osm == null ? '' : `OpenStreetMap: ${show(a, osm)}`;
  const label = labelOf(a.key), none = hint ? `Not set (${hint})` : 'Not set';
  const pick = options => h('select', { onchange }, h('option', { value: '' }, none), options.map(([v, t]) => h('option', { value: v, selected: String(value ?? '') === v }, t)));
  if (a.type === 'bool') {
    const el = pick(a.key === 'fee' ? [['false', 'Free'], ['true', 'Paid']] : [['true', 'Yes'], ['false', 'No']]);
    return { el: field(label, el), get: () => el.value === '' ? null : el.value === 'true' };
  }
  if (a.type === 'enum') {
    const el = pick(a.values.map(v => [v, words(v)]));
    return { el: field(label, el), get: () => el.value || null };
  }
  if (a.type === 'enum_list') {
    const boxes = a.values.map(v => h('input', { type: 'checkbox', value: v, checked: (value ?? []).includes(v), onchange }));
    return { wide: true, el: h('fieldset', {}, h('legend', {}, label + (hint ? ` (${hint})` : '')), boxes.map(b => h('label', {}, b, words(b.value)))),
      get: () => { const on = boxes.filter(b => b.checked).map(b => b.value); return on.length ? on : null; } };
  }
  if (a.type === 'wind_grade') {
    const sel = a.sectors.map(s => [s, h('select', { onchange, 'aria-label': `${label} ${s}` }, h('option', { value: '' }, '–'),
      a.values.map(v => h('option', { value: v, selected: value?.[s] === v }, words(v))))]);
    return { wide: true, el: h('fieldset', {}, h('legend', {}, `${label} (the direction the wind comes from)`), h('div.cols', {}, sel.map(([s, el]) => field(s, el)))),
      get: () => { const on = sel.filter(([, el]) => el.value).map(([s, el]) => [s, el.value]); return on.length ? Object.fromEntries(on) : null; } };
  }
  if (a.type === 'number' || a.type === 'int') {
    const el = h('input', { type: 'number', step: a.type === 'int' ? 1 : 'any', min: a.min, max: a.max, value: value ?? '', placeholder: hint, oninput: onchange });
    return { el: field(label, el), get: () => el.value.trim() === '' ? null : Number(el.value),
      check: () => el.validity.badInput ? 'enter a number' : !el.validity.valid ? `must be from ${a.min} to ${a.max}` : '' };
  }
  if (a.type === 'string' || a.type === 'currency') {
    const long = a.max_len >= 1000;
    const el = h(long ? 'textarea' : 'input', { value: value ?? '', placeholder: hint || (a.type === 'currency' ? 'e.g. DKK' : ''), oninput: onchange });
    if (a.type === 'currency') return { el: field(label, el), get: () => el.value.trim().toUpperCase() || null, check: () => /^([a-z]{3})?$/i.test(el.value.trim()) ? '' : 'three letters, like DKK' };
    return { wide: long, el: field(label, el), get: () => el.value.trim() || null, check: () => a.max_len && el.value.trim().length > a.max_len ? `at most ${a.max_len} characters` : '' };
  }
  return null; // a type this page does not know: left alone
}

function editPlace(f, again) {
  const { h } = ui, dlg = document.getElementById('mv'), p = f.properties, core = p.source === 'core';
  const orig = p.attrs ?? {}, osm = p.osm?.attrs ?? {};
  const [lon0, lat0] = f.geometry.coordinates.map(x => Number(x.toFixed(6)));
  // Only our own name can be edited; one from OSM shows as a hint.
  const ownName = p.sources?.name === 'core' ? p.name ?? '' : '';
  const name = h('input', { value: ownName, maxLength: 200, placeholder: p.name && !ownName ? `OpenStreetMap: ${p.name}` : '' });
  const kind = h('select', { onchange: () => drawFields() }, kinds.map(k => h('option', { value: k.name, selected: k.name === p.kind }, k.label)));
  const lat = h('input', { type: 'number', step: 'any', value: lat0, onchange: () => movePin() });
  const lon = h('input', { type: 'number', step: 'any', value: lon0, onchange: () => movePin() });
  const position = () => ({ lat: Number(lat.value), lon: Number(lon.value) });
  const goodPosition = () => { const g = position(); return lat.value !== '' && lon.value !== '' && Math.abs(g.lat) <= 90 && Math.abs(g.lon) <= 180; };
  const mapView = () => ui.showMap({ key: `edit ${p.id}`, places: [], photos: [],
    pin: { ...position(), onMove: (y, x) => { lat.value = y.toFixed(6); lon.value = x.toFixed(6); } } });
  const movePin = () => { if (goodPosition()) mapView(); };

  const typed = { ...orig }; // kept while the type is switched back and forth
  let controls = new Map();
  const box = h('div.cols');
  const value = k => controls.get(k)?.get() ?? null;
  const visible = k => applies(k, x => controls.has(x), value);
  function drawFields() {
    for (const [k, c] of controls) typed[k] = c.get();
    controls = new Map(fieldsFor(kind.value).map(a => [a.key, control(a, typed[a.key], osm[a.key], toggle)]).filter(([, c]) => c));
    for (const [k, c] of controls) if (c.wide) c.el.style.gridColumn = '1 / -1';
    box.replaceChildren(...[...controls.values()].map(c => c.el));
    toggle();
  }
  const toggle = () => { for (const [k, c] of controls) c.el.hidden = !visible(k) && orig[k] == null; };

  function build() {
    const set = {}, changes = {};
    for (const [k, c] of controls) {
      const v = visible(k) ? c.get() : null;
      const wrong = visible(k) && c.check?.();
      if (wrong) throw new Error(`${labelOf(k)}: ${wrong}.`);
      if (!same(v, orig[k])) changes[k] = v;
    }
    // On a new type the server checks every detail again, so those that do not fit must go.
    if (kind.value !== p.kind) for (const k of Object.keys(orig)) if (!attrs.some(a => a.key === k && fits(a, kind.value))) changes[k] = null;
    const kept = core ? changes : Object.fromEntries(Object.entries(changes).filter(([, v]) => v !== null));
    if (Object.keys(kept).length) set.attrs = kept;
    const n = name.value.trim();
    if (n !== ownName) set.name = n || null;
    if (!goodPosition()) throw new Error('Position: latitude and longitude are not valid.');
    const g = position();
    if (g.lat !== lat0 || g.lon !== lon0) set.geom = g;
    if (kind.value !== p.kind) set.kind = kind.value;
    return set;
  }

  drawFields();
  dlg.replaceChildren(head(`Edit ${p.name ?? kindLabel(p.kind)}`, dlg),
    !core && h('p.dim', {}, 'Saving creates a mivport place linked to this OpenStreetMap one. What you leave empty keeps coming from OpenStreetMap.'),
    form('Save', async () => {
      const set = build();
      if (!Object.keys(set).length) { dlg.close(); ui.toast('Nothing changed'); return; }
      const res = await edit(core ? { op: 'modify', place_id: p.id, base_rev: p.rev, set }
        : { op: 'create', set: { kind: p.kind, ...set, osm: { type: p.osm.type, id: p.osm.id } } });
      dlg.close();
      report(res, 'Saved on mivport');
      await again('name' in set || 'geom' in set || 'kind' in set);
    },
    h('div.cols', {}, field('Name', name), field('Type', kind)), box,
    h('fieldset', {}, h('legend', {}, 'Position: drag the pin, or click the map'), mapView(), h('div.cols', {}, field('Latitude', lat), field('Longitude', lon)))));
  dlg.onclose = () => { dlg.onclose = null; ui.redraw(); }; // the map goes back to the page
  dlg.showModal();
}
