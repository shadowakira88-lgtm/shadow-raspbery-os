'use strict';
const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const icon = n => `<span class="i" style="--m:url(icons/${n}.svg)"></span>`;
const VIDEO = 'mkv mp4 avi mov m4v webm ts m2ts wmv flv mpg mpeg 3gp vob'.split(' ');
const AUDIO = 'mp3 m4a flac ogg opus wav aac wma'.split(' '), IMAGE = 'jpg jpeg png gif bmp webp'.split(' ');
const ext = n => n.includes('.') ? n.split('.').pop().toLowerCase() : '';
const kind = e => e.d ? 'dir' : VIDEO.includes(ext(e.n)) ? 'video' : AUDIO.includes(ext(e.n)) ? 'audio' : IMAGE.includes(ext(e.n)) ? 'image' : 'file';
const ICON = { dir: 'folder', video: 'file_video', audio: 'file_audio', image: 'file_image', file: 'file' };
const join = (a, b) => a.replace(/\/+$/, '') + '/' + b;
const up = p => p.slice(0, p.lastIndexOf('/'));
function size(b) {
  if (!b) return '0 B';
  const i = Math.min(4, Math.floor(Math.log(b) / Math.log(1024)));
  const v = b / 1024 ** i;
  return (v < 10 && i > 1 ? v.toFixed(1) : Math.round(v)) + ' ' + ['B', 'KB', 'MB', 'GB', 'TB'][i];
}
const date = m => m ? new Date(m).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' }) : '';

let S = null;                       // what the server says
let stack = [{ v: 'home' }];        // where we are
let clip = null, picked = new Set(), dir = null, code = null, last = '', shown = 0, gridView = false;
const view = () => stack[stack.length - 1];

async function api(path, body) {
  const r = await fetch('/ui/' + path, body === undefined ? {} : { method: 'POST', headers: { 'X-Shadow': '1' }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || 'It did not work');
  return j;
}
let tt;
function toast(m) { const t = $('#toast'); t.textContent = m; t.classList.add('on'); clearTimeout(tt); tt = setTimeout(() => t.classList.remove('on'), 4500); }
const run = async (f, ok) => { try { const r = await f(); if (ok) toast(ok); await poll(); return r ?? true; } catch (e) { toast(e.message); return null; } };

// ---- drawing: the page is rebuilt only when something changed, and the focus stays where it was ----
const acts = {};
const on = (k, f) => { acts[k] = f; return `data-k="${esc(k)}"`; };

function draw(force) {
  if (!S) return;
  const v = view();
  const active = S.downloads.filter(j => ['queued', 'running', 'waiting'].includes(j.st)).length + S.transfers.filter(j => ['queued', 'running'].includes(j.st)).length;
  const tab = (k, ic, t, n) => `<button ${on('nav:' + k, () => go({ v: k }, true))} class="${(v.v === k || (k === 'home' && v.v === 'files')) ? 'on' : ''}">${icon(ic)}${t}${n ? `<span class="count num">${n}</span>` : ''}</button>`;
  const rail = `<div class="brand"><img src="logo.png" alt="">Shadow Explorer</div>` + tab('home', 'house', 'Home') +
    tab('downloads', 'download_simple', 'Downloads', active) + tab('settings', 'gear', 'Settings') +
    `<div class="foot num">${S.health.temp != null ? S.health.temp + '°C<br>' : ''}Memory ${S.health.mem}%<br>Version 1.0.${S.version}</div>`;
  const html = ({ home, files: filesView, downloads, settings }[v.v])(v);
  if (!force && rail + html === last) return;
  const f = document.activeElement?.dataset?.k, top = $('#main').scrollTop;
  $('#rail').innerHTML = rail; $('#main').innerHTML = html; last = rail + html;
  $('#main').scrollTop = force === 'new' ? 0 : top;
  if (!$('#layer').innerHTML) {
    const back = f && force !== 'new' && find(f);
    if (back) back.focus({ preventScroll: true });
    else if (force === 'new') (v.focus && find(v.focus) || $('#main [data-first]') || $('#main [data-k]') || $('#rail .on'))?.focus();
  }
}
const find = k => $(`[data-k="${CSS.escape(k)}"]`);

function go(v, root) {
  if (root) stack = [{ v: 'home' }];
  if (!root || v.v !== 'home') { view().focus = document.activeElement?.dataset?.k; stack.push(v); }
  picked.clear(); enter();
}
function back() {
  if (picked.size) { picked.clear(); return draw(true); }
  if (stack.length > 1) { stack.pop(); enter(); }
}
async function enter() {
  const v = view();
  shown = 200; dir = null;
  if (v.v === 'files') { draw('new'); await loadDir(v); }
  if (view() === v) draw('new');
}
async function loadDir(v) {
  try {
    const q = `src=${encodeURIComponent(v.src)}`;
    const l = v.path ? (await api(`list?${q}&path=${encodeURIComponent(v.path)}`)).entries : null;
    if (view() !== v) return;
    if (l) {
      l.sort((a, b) => b.d - a.d || a.n.localeCompare(b.n, 'en', { numeric: true, sensitivity: 'base' }));
      dir = { list: l };
      gridView = v.grid ?? l.filter(e => kind(e) === 'image').length > l.length / 2;
    } else dir = { roots: (await api(`roots?${q}`)).roots };
  } catch (e) { if (view() === v) dir = { err: e.message }; }
}
const refresh = async () => { const v = view(); if (v.v === 'files') { await loadDir(v); draw(true); } };

// ---- home ----
function driveCard(r, src, k) {
  const used = r.t ? 1 - r.f / r.t : 0;
  return `<button class="drive" ${on(k, () => go({ v: 'files', src, path: r.p, root: r.p, rootName: r.l }))}>
    <div class="top">${icon('hard_drive')}<span class="cut">${esc(r.l)}</span></div>
    ${r.t ? `<div class="free num">${size(r.f)} free</div><div class="bar ${used > .95 ? 'full' : ''}"><i style="transform:scaleX(${used.toFixed(3)})"></i></div>
    <div class="dim num" style="margin-top:.5rem">${size(r.t - r.f)} of ${size(r.t)} used</div>` : ''}</button>`;
}
const devIcon = p => p.platform === 'windows' ? 'desktop' : /nas|server|\bpi\b/i.test(p.name) ? 'hard_drives' : /\btv\b|box/i.test(p.name) ? 'television' : 'device_mobile';
function jobRow(j, name) {
  const pc = j.total ? Math.min(1, j.done / j.total) : 0;
  return `<div class="cut">${esc(name)}</div><small class="num">${j.total ? Math.round(pc * 100) + '% of ' + size(j.total) : 'Starting'}${j.speed ? ', ' + size(j.speed) + '/s' : ''}</small><div class="bar"><i style="transform:scaleX(${pc.toFixed(3)})"></i></div>`;
}
function home() {
  const bad = S.drives.filter(d => d.err);
  const busy = [...S.downloads.filter(j => j.st === 'running').map(j => [j, j.title || j.name || j.url]), ...S.transfers.filter(j => j.st === 'running').map(j => [j, j.name])].slice(0, 4);
  const lan = S.lan[0];
  const side = !S.peers.length ? pairCard() : busy.length ? `<section><h2>In progress</h2><div class="list">${busy.map(([j, n]) => `<div class="row"><div class="grow">${jobRow(j, n)}</div></div>`).join('')}</div></section>` : '';
  return `<div class="head"><div><h1 class="cut">${esc(S.name)}</h1><div class="dim num"><span class="dot ${lan ? 'on' : ''}"></span>${lan ? `On the network at ${lan}, port ${S.set.port}` : 'No network. Plug in a LAN cable or set up Wi-Fi in Settings'}</div></div></div>
  ${S.health.lowPower ? '<div class="warn">The power supply is too weak. Use the official 5V 3A adapter, and a hard drive with its own power</div>' : ''}
  ${bad.map(d => `<div class="warn">${esc(d.label)}: ${esc(d.err)}</div>`).join('')}
  <div class="home"><div>
    <section><h2>Storage</h2><div class="drives">${S.roots.map((r, i) => driveCard(r, 'local', 'root:' + i).replace('data-k', i ? 'data-k' : 'data-first data-k')).join('')}</div></section>
    ${S.favs.length ? `<section><h2>Favourites</h2><div class="list">${S.favs.map((f, i) => `<button class="row" ${on('fav:' + i, () => go({ v: 'files', src: f.src, path: f.path, root: f.path, rootName: f.name, fav: 1 }))}>${icon('star')}<span class="grow cut">${esc(f.name)}</span><span class="dim cut">${esc(f.src === 'local' ? 'This Pi' : S.peers.find(p => p.id === f.src)?.name)}</span></button>`).join('')}</div></section>` : ''}
    <section><div class="title"><h2>Paired devices</h2>${S.peers.length ? `<button class="btn" ${on('pair', pairBox)}>${icon('plus_circle')}Pair a device</button>` : ''}</div>
    ${S.peers.length ? `<div class="list">${S.peers.map(p => `<button class="row" ${on('peer:' + p.id, () => go({ v: 'files', src: p.id, path: '', root: '', rootName: p.name }))} data-menu="peer:${p.id}">${icon(devIcon(p))}<span class="grow"><span class="cut">${esc(p.name)}</span><small class="cut">${p.online ? 'Online' : p.online === null ? 'Looking for it' : esc(p.msg || 'Offline')}</small></span><span class="dot ${p.online ? 'on' : ''}"></span></button>`).join('')}</div>` : '<p class="dim">Phones and PCs you pair will show up here</p>'}</section>
  </div>${side ? `<div>${side}</div>` : ''}</div>`;
}
function pairCard() {
  if (!code) { code = { svg: '' }; api('code').then(c => { code = c; draw(); }).catch(e => { code = null; toast(e.message); }); }
  return `<div class="pair"><h2>Pair your phone</h2><div class="qr">${code?.svg || ''}</div><div>Open Shadow Explorer on the phone, choose Add device, then Scan QR</div><p>This code opens the files on this Pi, so only show it to your own devices</p></div>`;
}
async function pairBox() {
  const c = await run(() => api('code')); if (!c) return;
  box(`<h2>Pair a device</h2><div class="qr" style="width:22rem;margin:1rem auto">${c.svg}</div><div>On the phone: Add device, then Scan QR. This Pi then appears there, and the phone appears here</div>
    <div class="end"><button class="btn" ${on('b:code', async () => { const t = await ask('Paste the code of the other device', ''); if (t) { const r = await run(() => api('pair', { code: t })); if (r) toast('Paired with ' + r.name); } })}>Enter a code</button><button class="btn main" ${on('b:ok', close)}>Done</button></div>`);
}
function peerMenu(id) {
  const p = S.peers.find(x => x.id === id);
  menu(p.name, [['folder_open', 'Open files', () => go({ v: 'files', src: id, path: '', root: '', rootName: p.name })],
    ['share_network', p.share ? 'Stop sharing my files with it' : 'Share my files with it', () => run(() => api('share', { id, on: !p.share }), p.share ? 'Sharing is off for ' + p.name : 'Sharing is on for ' + p.name)],
    ...(S.peers.length > 1 ? [['plus_circle', 'Pair with another device', () => menu('Pair ' + p.name + ' with', S.peers.filter(x => x.id !== id).map(x => ['hard_drives', x.name, () => run(() => api('link', { a: id, b: x.id }), p.name + ' and ' + x.name + ' now list each other')]))]] : []),
    ['trash', 'Remove device', () => confirmBox(`Remove ${p.name}?`, 'It can still open this Pi with the code it has. To stop that, turn sharing off instead', 'Remove', () => run(() => api('unpair', { id })))]]);
}

// ---- files ----
const thumb = (v, e) => `/ui/thumb?src=${encodeURIComponent(v.src)}&path=${encodeURIComponent(join(v.path, e.n))}&m=${e.m}`;
function filesView(v) {
  const rel = v.path.slice(v.root.length).split('/').filter(Boolean);
  const crumb = (k, t, to) => `<button class="cut" ${on('c:' + k, () => { v.path = to; enter(); })}>${esc(t)}</button>`;
  const crumbs = crumb('', v.rootName, v.root) + (rel.length > 3 ? icon('caret_right') + '<span class="dim">…</span>' : '') +
    rel.map((n, i) => icon('caret_right') + crumb(i, n, join(v.root, rel.slice(0, i + 1).join('/')))).slice(-3).join('');
  const inside = v.path && dir?.list;
  let h = `<div class="head"><button class="btn icon" ${on('back', filesBack)} aria-label="Back">${icon('arrow_left')}</button><div class="crumbs grow">${crumbs}</div>
    ${inside ? `<div class="acts">${picked.size ? `<button class="btn main" ${on('pickmenu', () => fileMenu())}>${picked.size} selected</button>` : ''}
    <button class="btn icon" ${on('grid', () => { v.grid = gridView = !gridView; draw(true); })} aria-label="Change view">${icon(gridView ? 'file' : 'squares_four')}</button>
    <button class="btn" ${on('new', () => newFolder(v))}>${icon('plus_circle')}New folder</button></div>` : ''}</div>`;
  if (!dir) return h + '<div class="empty">Loading</div>';
  if (dir.err) return h + `<div class="empty">${icon('x_circle')}<div>${esc(dir.err)}</div><br><button class="btn" data-first ${on('retry', enter)}>Try again</button></div>`;
  if (dir.roots) return h + `<div class="drives">${dir.roots.map((r, i) => driveCard({ ...r }, v.src, 'r:' + i)).join('')}</div>`;
  const l = dir.list.slice(0, shown);
  if (!l.length) h += `<div class="empty">${icon('folder_open')}<div>This folder is empty</div></div>`;
  else if (gridView) h += `<div class="grid">${l.map((e, i) => `<button class="tile ${picked.has(e.n) ? 'pick' : ''}" ${i ? '' : 'data-first'} ${on('f:' + e.n, () => open(v, e))} data-file="${esc(e.n)}"><div class="pic">${icon(ICON[kind(e)])}${/image|video/.test(kind(e)) ? `<img loading="lazy" src="${thumb(v, e)}" onerror="this.remove()">` : ''}</div><div class="cut">${esc(e.n)}</div></button>`).join('')}</div>`;
  else h += `<div class="list">${l.map((e, i) => `<button class="row ${picked.has(e.n) ? 'pick' : ''}" ${i ? '' : 'data-first'} ${on('f:' + e.n, () => open(v, e))} data-file="${esc(e.n)}">${icon(ICON[kind(e)])}<span class="grow cut">${esc(e.n)}</span><span class="size num">${e.d ? '' : size(e.s)}</span><span class="date num">${date(e.m)}</span></button>`).join('')}</div>`;
  if (clip) h += `<div class="paste"><span class="grow cut">${clip.move ? 'Move' : 'Copy'} ${clip.paths.length === 1 ? esc(clip.paths[0].split('/').pop()) : clip.paths.length + ' items'}</span><button class="btn" ${on('noclip', () => { clip = null; draw(true); })}>Cancel</button><button class="btn main" ${on('paste', () => paste(v))}>Paste here</button></div>`;
  return h;
}
function filesBack() {
  const v = view();
  if (picked.size) return back();
  if (v.path === v.root) return back();
  const n = v.path.split('/').pop();
  v.path = up(v.path); enter().then(() => find('f:' + n)?.focus());
}
function open(v, e) {
  if (picked.size) { picked.has(e.n) ? picked.delete(e.n) : picked.add(e.n); return draw(true); }
  const p = join(v.path, e.n), k = kind(e);
  if (k === 'dir') { v.path = p; if (!v.root) { v.root = p; } return enter(); }
  if (k === 'video' || k === 'audio') return run(() => api('play', { src: v.src, path: p }));
  if (k === 'image') return photo(v, e);
  if (/^(srt|txt|log|nfo|md|json|ini|csv)$/.test(ext(e.n)) && e.s < 1e6) return fetch(`/stream/${encodeURIComponent(v.src)}?path=${encodeURIComponent(p)}`).then(r => r.text()).then(t => box(`<h2 class="cut">${esc(e.n)}</h2><p style="white-space:pre-wrap;user-select:text">${esc(t.slice(0, 40000))}</p><div class="end"><button class="btn main" ${on('b:ok', close)}>Close</button></div>`));
  fileMenu(e.n);
}
function fileMenu(name) {
  const v = view(), names = picked.size ? [...picked] : [name], one = names.length === 1 ? dir.list.find(e => e.n === names[0]) : null;
  const paths = names.map(n => join(v.path, n));
  const take = move => () => { clip = { src: v.src, paths, move }; picked.clear(); draw(true); toast('Open the target folder and choose Paste here'); };
  const p = one && join(v.path, one.n), faved = one?.d && S.favs.some(f => f.src === v.src && f.path === p);
  menu(one ? one.n : names.length + ' items', [
    one && !picked.size && ['folder_open', 'Open', () => kind(one) === 'file' ? toast('This Pi has no app for that kind of file') : open(v, one)],
    ['file', 'Copy', take(false)], ['arrow_right', 'Move', take(true)],
    one && ['keyboard', 'Rename', async () => { const n = await ask('New name', one.n); if (n && n !== one.n) { if (n.includes('/')) return toast('A name cannot contain /'); await run(() => api('op', { op: 'rename', src: v.src, path: p, to: join(v.path, n) })); refresh(); } }],
    one?.d && ['star', faved ? 'Remove from favourites' : 'Add to favourites', () => run(() => api('fav', { src: v.src, path: p, name: one.n, on: !faved }), faved ? 'Removed. The folder itself stays' : 'Added to Home')],
    !picked.size && ['plus_circle', 'Select several', () => { picked.add(name); draw(true); }],
    ['trash', 'Delete', () => confirmBox(one ? `Delete ${one.n}?` : `Delete ${names.length} items?`, 'This cannot be undone', 'Delete', async () => { await run(() => api('op', { op: 'delete', src: v.src, paths }), 'Deleted'); picked.clear(); refresh(); })],
  ].filter(Boolean));
}
async function newFolder(v) {
  const n = await ask('Folder name', ''); if (!n) return;
  if (n.includes('/')) return toast('A name cannot contain /');
  await run(() => api('op', { op: 'mkdir', src: v.src, path: join(v.path, n) })); refresh();
}
async function paste(v) {
  const c = clip;
  if (await run(() => api('transfer', { src: c.src, paths: c.paths, dst: v.src, dir: v.path, move: c.move }), c.move ? 'Moving. Progress is in Downloads' : 'Copying. Progress is in Downloads')) { clip = null; draw(true); }
}
function photo(v, e) {
  const l = dir.list.filter(x => kind(x) === 'image'); let i = l.indexOf(e);
  const show = () => {
    const n = l[i]; layer(`<img src="/stream/${encodeURIComponent(v.src)}?path=${encodeURIComponent(join(v.path, n.n))}" alt=""><div class="cap num">${esc(n.n)}<span class="dim">, ${i + 1} of ${l.length}</span></div>`, 'photo');
    layerKeys = k => { if (k === 'ArrowRight' || k === 'ArrowLeft') { i = (i + (k === 'ArrowRight' ? 1 : -1) + l.length) % l.length; show(); } else if (k === 'Enter') close(); };
  };
  show(); closed = () => find('f:' + l[i].n)?.focus();
}

// ---- downloads ----
const ST = { queued: 'Waiting for its turn', running: 'Downloading', waiting: 'Trying again soon', paused: 'Paused', done: 'Done', failed: 'Stopped', cancelled: 'Cancelled' };
function downloads() {
  const dl = (j, i) => {
    const live = ['queued', 'running', 'waiting'].includes(j.st), pc = j.total ? Math.min(1, j.done / j.total) : 0;
    const b = (k, ic, t, f) => `<button class="btn icon" ${on(`${k}:${j.id}`, f)} aria-label="${t}" title="${t}">${icon(ic)}</button>`;
    const info = j.st === 'done' ? size(j.total) : [j.st === 'waiting' && j.note ? '' : ST[j.st], j.total ? `${Math.round(pc * 100)}% of ${size(j.total)}` : '', j.speed ? size(j.speed) + '/s' : '', j.note].filter(Boolean).join(', ');
    return `<div class="row">${icon(j.kind === 'http' ? 'download_simple' : 'file_video')}<div class="grow"><div class="cut">${esc(j.title || j.name || j.url)}</div>
      <small class="num cut">${esc(info)}${j.from ? ', asked by ' + esc(j.from) : ''}</small>${j.err ? `<small class="bad">${esc(j.err)}</small>` : ''}
      ${j.st === 'done' ? '' : `<div class="bar ${live ? '' : 'quiet'}"><i style="transform:scaleX(${pc.toFixed(3)})"></i></div>`}</div>
      <div class="acts">${j.st === 'done' ? b('open', 'folder_open', 'Open folder', () => go({ v: 'files', src: 'local', path: up(j.path), root: S.roots.map(r => r.p).filter(r => (j.path + '/').startsWith(r + '/')).pop() || up(j.path), rootName: S.roots.filter(r => j.path.startsWith(r.p + '/')).pop()?.l || 'Folder', focus: 'f:' + j.name })) : live ? `<button class="btn" ${on('pause:' + j.id, () => run(() => api('dl-pause', { id: j.id })))}>Pause</button>` : `<button class="btn" ${on('res:' + j.id, () => run(() => api('dl-resume', { id: j.id })))}>Resume</button>`}
      ${b('del', 'trash', 'Remove', () => j.st === 'done' ? run(() => api('dl-cancel', { id: j.id }), 'Removed from the list. The file stays') : confirmBox('Cancel this download?', j.title || j.name || j.url, 'Cancel download', () => run(() => api('dl-cancel', { id: j.id }))))}</div></div>`;
  };
  return `<div class="head"><div><h1>Downloads</h1></div><div class="acts">${S.downloads.some(j => j.st === 'done') ? `<button class="btn" ${on('clr', () => run(() => api('dl-clear', {})))}>Clear finished</button>` : ''}<button class="btn main" data-first ${on('add', addLink)}>Add a link</button></div></div>
    ${S.downloads.length ? `<section><div class="list">${S.downloads.map(dl).join('')}</div></section>` : `<div class="empty">${icon('download_simple')}<div>Nothing to download yet<br>Send a link from Shadow Browser or Shadow Kodi and choose this Pi, or add one here</div></div>`}
    ${S.transfers.length ? `<section><div class="title"><h2>Copies and moves</h2><button class="btn" ${on('tclr', () => run(() => api('transfer-clear', {})))}>Clear finished</button></div><div class="list">${S.transfers.map(j => `<div class="row">${icon('arrow_right')}<div class="grow">${j.st === 'running' ? jobRow(j, j.name) : `<div class="cut">${esc(j.name)}${j.count > 1 ? ` and ${j.count - 1} more` : ''}</div><small>${j.st === 'running' ? '' : ST[j.st]}</small>`}${j.err ? `<small class="bad">${esc(j.err)}</small>` : ''}</div>${['queued', 'running'].includes(j.st) ? `<button class="btn" ${on('tc:' + j.id, () => run(() => api('transfer-cancel', { id: j.id })))}>Cancel</button>` : ''}</div>`).join('')}</div></section>` : ''}`;
}
async function addLink() {
  const url = await ask('Link, video page or magnet', ''); if (!url) return;
  const places = S.roots.map(r => ['hard_drive', r.l, () => send(r.p + '/Downloads')]);
  const send = async d => {
    if (!S.roots.some(r => r.p + '/Downloads' === d && d === S.downloadsDir)) await api('op', { op: 'mkdir', src: 'local', path: d }).catch(() => { });
    const video = /youtube\.com|youtu\.be|tiktok\.com|instagram\.com|facebook\.com|fb\.watch|x\.com|twitter\.com|vimeo\.com|dailymotion\.com/.test(url);
    run(() => api('dl-add', { url, dir: d, kind: url.startsWith('magnet:') ? 'torrent' : video ? 'yt' : 'http' }), 'Added');
  };
  places.length > 1 ? menu('Save to Downloads on', places) : send(S.downloadsDir);
}

// ---- settings ----
function settings() {
  const s = S.set, u = S.update, n = S.net;
  const row = (k, t, d, right, f) => `<${f ? 'button' : 'div'} class="row" ${f ? on('s:' + k, f) : ''}><span class="grow">${t}${d ? `<small>${d}</small>` : ''}</span>${right || ''}</${f ? 'button' : 'div'}>`;
  const sw = (k, t, d, f) => row(k, t, d, `<span class="sw ${s[k] ? 'on' : ''}"></span>`, f || (() => run(() => api('set', { k, v: !s[k] }))));
  const val = (k, t, d, v) => row(k, t, d, `<span class="val num">${esc(v || 'Not set')}</span>`, async () => { const x = await ask(t, String(v || '')); if (x !== null) run(() => api('set', { k, v: x }), 'Saved'); });
  const pass = (k, t, d, who) => sw(k, t, d, async () => { const r = await run(() => api(k, { on: !s[k] })); if (r?.password) box(`<h2>${t} is on</h2><p>User name</p><div class="secret">shadow</div><p>Password, shown only now</p><div class="secret">${esc(r.password)}</div><p>${who}</p><div class="end"><button class="btn main" ${on('b:ok', close)}>Done</button></div>`); });
  const lan = S.lan[0] || 'the Pi';
  const newer = u.latest > S.version;
  const drives = S.drives.filter(d => d.at);
  return `<div class="head"><div><h1>Settings</h1></div></div><div class="set">
  <section><h2>This device</h2><div class="list">${val('name', 'Device name', 'How this Pi appears on your phones', S.name).replace('data-k', 'data-first data-k')}
    ${row('upd', newer ? 'Update available' : 'Software', u.busy ? 'Installing. The screen restarts by itself' : u.err ? esc(u.err) : newer ? `Version 1.0.${u.latest} is ready` : `Version 1.0.${S.version}${u.checked ? ' is the newest' : ''}`, `<span class="val">${u.busy ? '' : newer ? 'Install' : 'Check now'}</span>`, () => u.busy ? 0 : newer ? run(() => api('update', {})) : run(() => api('check-update', {})))}
    ${row('keys', 'Keypad and gamepad', 'Choose what each button does', '', keysBox)}</div></section>
  <section><h2>Network</h2><div class="list">${row('wifi', 'Wi-Fi', S.lan.length ? 'Connected at ' + S.lan.join(', ') : 'Not connected', '', wifiBox)}
    ${pass('smb', 'Network folder for PC and TV', `Opens as \\\\${esc(lan)} in Windows`, `In Windows Explorer, open \\\\${esc(lan)}`)}</div></section>
  <section><h2>Sharing</h2><div class="list">${sw('readOnly', 'Read only', 'Paired devices can open files but not change them')}
    ${sw('remoteControl', 'Remote control', 'Paired phones can see and use this screen, even with no TV connected')}
    ${sw('allowIntro', 'Let paired devices add other devices here', 'A paired device can tell this Pi about another paired device, so they list each other')}
    ${val('port', 'Port', 'Used on your own network', s.port)}</div></section>
  <section><h2>Hidden from paired devices</h2><div class="list">${(S.hiddenShare || []).length ? S.hiddenShare.map((h, i) => row('hs' + i, esc(h), '', '<span class="val">Show</span>', () => run(() => api('unhide-share', { path: h }), 'Visible again'))).join('') : row('hs-none', 'None', 'Paired phones can hide a storage or folder of this Pi', '')}</div></section>
  <section><h2>From outside your home</h2><div class="list">${sw('wanPublish', 'Let paired devices find this Pi', s.wanPublish ? esc(n.wan) : 'Publishes its internet address, never the pairing code')}
    ${val('wanPort', 'Outside port', `Forward this TCP port on the router to ${esc(lan)}, port ${s.port}`, s.wanPort || s.port)}
    ${sw('upnp', 'Open the port by itself', s.upnp ? esc(n.upnp) : 'Asks the router with UPnP')}
    ${val('ddns', 'DynDNS address', 'If you have one', s.ddns)}</div></section>
  ${drives.length ? `<section><h2>USB drives</h2><div class="list">${drives.map(d => row('ej' + d.dev, esc(d.at.split('/').pop()), `${size(d.size)}, ${esc(d.fs)}`, '<span class="val">Eject</span>', () => run(() => api('eject', { dev: d.dev }), 'You can unplug it now'))).join('')}</div></section>` : ''}
  <section><h2>System</h2><div class="list">${pass('ssh', 'SSH access', 'For advanced use. A new password is made each time', `Connect with: ssh shadow@${esc(lan)}`)}
    ${row('re', 'Restart', '', '', () => confirmBox('Restart the Pi?', 'Downloads continue afterwards', 'Restart', () => run(() => api('power', { what: 'restart' }), 'Restarting')))}
    ${row('off', 'Shut down', 'Do this before you unplug it', '', () => confirmBox('Shut down the Pi?', 'Wait until the green light stops blinking, then unplug it', 'Shut down', () => run(() => api('power', { what: 'off' }), 'Shutting down')))}</div></section></div>`;
}
async function wifiBox() {
  box('<h2>Wi-Fi</h2><p>Looking for networks</p>');
  let l; try { l = (await api('wifi')).networks; } catch (e) { close(); return toast(e.message); }
  menu('Wi-Fi', [...l.slice(0, 14).map(w => ['share_network', w.ssid + (w.on ? ', connected' : `, ${w.signal}%`), async () => {
    if (w.on) return;
    const pw = w.lock ? await ask('Password for ' + w.ssid, '') : ''; if (pw === null) return;
    toast('Connecting'); run(() => api('wifi', { ssid: w.ssid, password: pw }), 'Connected to ' + w.ssid);
  }]), ['arrows_clockwise', 'Restart Wi-Fi', async () => { await run(() => api('wifi', { radio: false })); await run(() => api('wifi', { radio: true }), 'Wi-Fi restarted'); }]]);
}
async function keysBox() {
  const k = await run(() => api('keys')); if (!k) return;
  menu('Keypad and gamepad', [...k.keys.map(a => ['game_controller', a.name + (a.key ? ': ' + a.key : ''), () => learn(a)]),
    ['arrows_clockwise', 'Use the standard buttons again', () => run(() => api('keymap', { reset: 1 }), 'Reset')]], 'Gamepads work by themselves. Choose an action to give it another button');
}
async function learn(a) {
  if (!await run(() => api('learn', { on: true }))) return;
  box(`<h2>${esc(a.name)}</h2><p>Press the button you want for this. It waits 10 seconds</p>`);
  const end = Date.now() + 10000; let got = null; layerKeys = () => { };
  while (Date.now() < end && !got) { await new Promise(r => setTimeout(r, 250)); const k = await api('keys').catch(() => ({})); if (k.got) got = k; }
  if (got) await run(() => api('keymap', { id: a.id, key: got.got }), `${a.name} is now ${got.gotName}`);
  else { api('learn', { on: false }).catch(() => { }); toast('No button was pressed'); }
  await new Promise(r => setTimeout(r, 300)); close(); keysBox();
}

// ---- layers: menus, questions, the on-screen keyboard ----
let layerKeys = null, closed = null, before = null;
function layer(h, cls = '') {
  if (!$('#layer').innerHTML) before = document.activeElement?.dataset?.k;
  layerKeys = null; $('#layer').className = cls; $('#layer').innerHTML = h;
}
function box(h, cls = '') { layer(`<div class="box ${cls}">${h}</div>`); ($('#layer .main') || $('#layer [data-k]'))?.focus(); }
function close() {
  $('#layer').innerHTML = ''; $('#layer').className = ''; layerKeys = null;
  const c = closed; closed = null;
  (before && find(before) || $('#main [data-first]') || $('#rail .on'))?.focus();
  c && c();
}
function menu(title, items, note) {
  box(`<h2 class="cut">${esc(title)}</h2>${note ? `<p>${esc(note)}</p>` : ''}<div class="stack">${items.map(([ic, t, f], i) => `<button class="btn ${ic === 'trash' ? 'danger' : ''}" ${on('m:' + i, () => { close(); f(); })}>${icon(ic)}<span class="cut">${esc(t)}</span></button>`).join('')}</div>`);
}
function confirmBox(t, p, yes, f) {
  box(`<h2>${esc(t)}</h2><p>${esc(p)}</p><div class="end"><button class="btn" ${on('b:no', close)}>Keep it</button><button class="btn danger" ${on('b:yes', () => { close(); f(); })}>${esc(yes)}</button></div>`);
  find('b:no').textContent = /Restart|Shut/.test(yes) ? 'Not now' : 'Keep it'; find('b:no').focus();
}
function ask(title, value) {
  return new Promise(done => {
    let shift = false, sym = false, out = null;
    const rows = () => sym ? ['1234567890', '!@#$%^&*()', '-_=+[]{}\\|', ';:\'",.<>/?~`'] : ['1234567890', 'qwertyuiop', 'asdfghjkl', 'zxcvbnm.-_'];
    const html = v => `<div class="box keys"><h2>${esc(title)}</h2><input class="field" value="${esc(v)}" spellcheck="false" autocomplete="off"><div class="osk">${rows().map(r => `<div>${[...r].map(c => { const x = shift ? c.toUpperCase() : c; return `<button class="btn" ${on('o:' + c, () => put(x))}>${esc(x)}</button>`; }).join('')}</div>`).join('')}
      <div><button class="btn" ${on('o:shift', () => { shift = !shift; redraw('o:shift'); })}>${shift ? 'ABC' : 'abc'}</button><button class="btn" ${on('o:sym', () => { sym = !sym; redraw('o:sym'); })}>${sym ? 'abc' : '#+='}</button><button class="btn" style="flex:3" ${on('o:space', () => put(' '))}>Space</button><button class="btn" ${on('o:del', () => { const f = $('.field'), a = f.selectionStart; if (f.selectionEnd > a) f.setRangeText('', a, f.selectionEnd, 'end'); else if (a) f.setRangeText('', a - 1, a, 'end'); })}>Delete</button></div></div>
      <div class="end"><button class="btn" ${on('o:no', close)}>Cancel</button><button class="btn main" ${on('o:ok', ok)}>OK</button></div></div>`;
    const put = c => { const f = $('.field'); f.setRangeText(c, f.selectionStart, f.selectionEnd, 'end'); };
    const ok = () => { out = $('.field').value.trim(); close(); };
    const redraw = k => { const f = $('.field'), v = f.value, a = f.selectionStart; const c = closed; layer(html(v)); closed = c; const n = $('.field'); n.setSelectionRange(a, a); find(k)?.focus(); };
    layer(html(value)); closed = () => done(out);
    const f = $('.field'), dot = value.lastIndexOf('.'); f.focus(); f.setSelectionRange(0, dot > 0 && value.length - dot < 6 && !/^[\d.]+$/.test(value) ? dot : value.length);
  });
}

// ---- keys: arrows move to the nearest thing in that direction ----
function moveFocus(k) {
  const scope = $('#layer').innerHTML ? $('#layer') : document;
  const all = $$('[data-k], .field', scope).filter(e => e.offsetParent !== null || e.getClientRects().length);
  const cur = document.activeElement;
  if (!all.includes(cur)) return (scope === document ? $('#main [data-first]') || all[0] : all[0])?.focus();
  const a = cur.getBoundingClientRect(), v = k === 'ArrowUp' || k === 'ArrowDown', s = k === 'ArrowRight' || k === 'ArrowDown' ? 1 : -1;
  const inRail = !!cur.closest('#rail');
  let best = null, cost = Infinity;
  for (const e of all) {
    if (e === cur) continue;
    const other = !!e.closest('#rail') !== inRail;
    if (v && other) continue;
    const b = e.getBoundingClientRect();
    const gap = v ? (s > 0 ? b.top - a.bottom : a.top - b.bottom) : (s > 0 ? b.left - a.right : a.left - b.right);
    if (gap < -4) continue;
    const off = v ? Math.max(0, b.left - a.right, a.left - b.right) : Math.max(0, b.top - a.bottom, a.top - b.bottom);
    const mid = v ? Math.abs(b.left - a.left) : Math.abs((b.top + b.bottom - a.top - a.bottom) / 2);
    const c = gap + off * (v ? 3 : 8) + mid * .1 + (!v && off > 0 && !other ? 1e5 : 0);
    if (c < cost) { cost = c; best = e; }
  }
  if (best && !(cost >= 1e5)) {
    if (!inRail && best.closest('#rail')) best = $('#rail .on') || best;
    best.focus({ preventScroll: true }); best.scrollIntoView({ block: 'nearest' });
  } else if (!best && v) $('#main').scrollTop += s * 120;
}
function context() {
  const e = document.activeElement;
  if ($('#layer').innerHTML || !e?.dataset) return;
  if (e.dataset.file !== undefined) return picked.size ? fileMenu() : fileMenu(e.dataset.file);
  if (e.dataset.menu?.startsWith('peer:')) return peerMenu(e.dataset.menu.slice(5));
  const v = view();
  if (v.v === 'files' && v.path) menu('This folder', [['plus_circle', 'New folder', () => newFolder(v)], ['arrows_clockwise', 'Refresh', refresh], ...(clip ? [['file', 'Paste here', () => paste(v)]] : [])]);
}
addEventListener('keydown', e => {
  const open = !!$('#layer').innerHTML, k = e.key, field = document.activeElement?.classList.contains('field');
  if (k === 'Escape' || k === 'BrowserBack') { e.preventDefault(); return open ? (layerKeys && !$('#layer.photo') ? 0 : close()) : view().v === 'files' ? filesBack() : back(); }
  if (open && layerKeys) { e.preventDefault(); return layerKeys(k); }
  if (k === 'F9') { e.preventDefault(); if (open) close(); return go({ v: 'home' }, true); }
  if (k === 'ContextMenu' || k === 'F2') { e.preventDefault(); return context(); }
  if (k.startsWith('Arrow')) { if (field && (k === 'ArrowLeft' || k === 'ArrowRight')) return; e.preventDefault(); return moveFocus(k); }
  if (field) { if (k === 'Enter') { e.preventDefault(); find('o:ok').click(); } return; }
  const f = open && $('.field');
  if (f && k.length === 1 && k !== ' ' && !e.ctrlKey) { e.preventDefault(); return f.setRangeText(k, f.selectionStart, f.selectionEnd, 'end'); }
  if (k === 'Backspace') { e.preventDefault(); return f ? find('o:del').click() : open ? close() : view().v === 'files' ? filesBack() : back(); }
  if (k === 'Delete' && !open && document.activeElement?.dataset?.file !== undefined) return fileMenu(document.activeElement.dataset.file);
});
let pressT = 0, long = false;
addEventListener('click', e => { const b = e.target.closest('[data-k]'); if (b && !long) { const f = acts[b.dataset.k]; f && f(); } else if (e.target.id === 'layer' && !layerKeys) close(); long = false; });
addEventListener('contextmenu', e => { e.preventDefault(); if (e.button !== 2) return; const b = e.target.closest('[data-k]'); if ($('#layer').innerHTML) return; b ? b.focus() : document.activeElement?.blur(); context(); });
$('#main').addEventListener('scroll', more);
addEventListener('focusin', more);
function more() {
  const m = $('#main');
  if (dir?.list && shown < dir.list.length && m.scrollTop + m.clientHeight > m.scrollHeight - 1200) { shown += 200; draw(true); }
}

let peerSet = '';
async function poll() {
  try {
    const v = S?.version;
    S = await api('state');
    if (v !== undefined && v !== S.version) return location.reload();
    const p = S.peers.map(x => x.id).join() + S.addrs.join() + S.name;
    if (p !== peerSet) { peerSet = p; code = null; }
    document.body.style.opacity = 1; draw();
  } catch (e) { if (S) document.body.style.opacity = .5; }
}
(async () => { while (!S) { await poll(); if (!S) await new Promise(r => setTimeout(r, 800)); } draw('new'); setInterval(poll, 2000); })();
