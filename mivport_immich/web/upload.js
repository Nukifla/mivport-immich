// The upload dialog: what goes out, the running queue, and undoing it.

let ui; // {h, run, toast, api, account, state(), update(photos), reload(path, body, message)} from app.js
let status, timer;
export function initUpload(hooks) { ui = hooks; }
const $ = id => document.getElementById(id);
const photosN = n => `${n} photo${n === 1 ? '' : 's'}`;

/** Get the queue's status; keep doing so while it runs. */
export async function checkUploads() {
  clearTimeout(timer);
  const was = status;
  status = await ui.api('/api/upload');
  $('upload').textContent = status.running ? `Uploading, ${status.queued} left` : status.ready + status.queued ? `Upload (${status.ready + status.queued})` : 'Upload';
  if (JSON.stringify(was?.photos) !== JSON.stringify(status.photos)) ui.update(status.photos);
  if ($('up').open && JSON.stringify(was) !== JSON.stringify(status)) draw();
  if (status.running) timer = setTimeout(() => checkUploads().catch(e => ui.toast(e.message)), 1000);
}

const act = (path, body = {}) => ui.run(async () => { try { await ui.api(path, body); } finally { await checkUploads(); draw(); } });

export async function openUploads() {
  await checkUploads();
  draw();
  $('up').showModal();
}

function draw() {
  const { h, run } = ui, s = status, host = new URL(ui.state().mivport_url).host, me = ui.account();
  const button = (text, onclick, cls = '') => h('button' + cls, { type: 'button', onclick }, text);
  const parts = [h('div.bar', {}, h('h2', {}, `Upload to ${host}`), button('Close', () => $('up').close()))];

  if (s.running || s.queued) {
    parts.push(h('p', { role: 'status' }, s.running ? `Uploading: ${s.queued} left.` : `${photosN(s.queued)} waiting.`, s.message && ` ${s.message}`),
      h('div.bar', {}, h('span'), s.running ? button('Pause', act('/api/upload/pause')) : button('Continue', act('/api/upload/resume'), '.main-action'),
        button('Cancel the rest', act('/api/upload/cancel'))));
  } else if (s.message) parts.push(h('p', {}, s.message));

  if (!s.running && !s.queued) {
    if (!me) parts.push(h('p', {}, 'Log in to mivport first, with the button at the top.'));
    else if (!s.ready) parts.push(h('p', {}, 'No picked photos are waiting to be uploaded.'));
    else parts.push(...startForm(s, me, host));
  }
  if (s.failed.length) parts.push(h('h3', {}, `Not uploaded (${s.failed.length})`), h('p.dim', {}, 'These are tried again with the next upload.'),
    h('ul', {}, s.failed.map(f => h('li', {}, `${f.file}: ${f.error}`))));
  if (s.batches.length) parts.push(h('h3', {}, 'Uploaded from here'), h('ul', {}, s.batches.map(b => h('li', {},
    `${new Date(b.batch * 1000).toLocaleString()}: ${photosN(b.photos)}`,
    !s.running && button('Remove from mivport', run(async () => {
      if (!confirm(`Remove ${photosN(b.photos)} from ${host} for good? They go back to your photos to review.`)) return;
      try { await ui.reload('/api/upload/remove', { batch: b.batch }, 'Removed from mivport'); } finally { await checkUploads(); draw(); }
    }))))));
  $('up').replaceChildren(...parts);
}

function startForm(s, me, host) {
  const { h, run } = ui;
  // A few first, to see how they look; everything after that.
  const count = h('input', { type: 'number', min: 1, max: s.ready, value: s.done ? s.ready : Math.min(10, s.ready), oninput: () => people() });
  const position = h('input', { type: 'checkbox', checked: true }), taken = h('input', { type: 'checkbox', checked: true });
  const warn = h('p');
  const people = () => {
    const n = s.with_people.slice(0, Number(count.value)).filter(Boolean).length;
    warn.textContent = n ? `Immich found people in ${n} of these. Check that they are fine with being public.` : '';
  };
  people();
  return [h('form', { noValidate: true, onsubmit: run(async e => {
    e.preventDefault();
    const n = Number(count.value);
    if (!(n >= 1 && n <= s.ready)) throw new Error(`Choose from 1 to ${s.ready} photos.`);
    await ui.api('/api/upload/start', { count: n, position: position.checked, taken: taken.checked });
    await checkUploads();
    draw();
  }) },
    h('label', {}, 'Photos to upload ', count, ` of ${s.ready} picked, oldest first`),
    h('label', {}, position, ' Publish where each photo was taken'),
    h('label', {}, taken, ' Publish when each photo was taken'),
    warn,
    h('p', {}, 'The photos must be your own. They become public under ', h('a', { href: 'https://creativecommons.org/licenses/by-sa/4.0/', target: '_blank', rel: 'noreferrer' }, 'CC BY-SA 4.0'),
      `, credited to ${me.username}. You can remove them again, but not copies others have made.`),
    h('div.bar', {}, h('span'), h('button.main-action', { type: 'submit' }, `Publish on ${host}`)))];
}
