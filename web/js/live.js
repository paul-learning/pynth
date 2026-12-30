// Live-Ansicht (grosse Kacheln der aktiven Bank), Touch-Modus
// Klassisches Skript (kein Modul): alle Dateien teilen sich einen globalen Bereich,
// Reihenfolge siehe index.html.
// --- Live-Ansicht ---
let liveBankShown = null;
const liveTiles = {};   // pid -> [{v, bar, tile}]
// Encoder-Ansicht: je Encoder-Einheit eine Reihe mit 8 Kacheln, so wie die Knöpfe liegen. Was auf
// welcher Seite (Schalter grün/rot) liegt, sagt der Pi (enc); ohne Einheit zeigt sie die aktive Bank.
let enc = null;    // {units: [{online, page, encoder, held, knobs: [{id, alt, press, on}], preset, preset_new, naming}]} oder null
const encView = () => document.body.classList.contains('enc');
const encUnits = () => encView() && enc && enc.units ? enc.units.filter(u => u.online && u.knobs) : [];
const encShape = () => JSON.stringify(encUnits().map(u => [u.page, u.encoder, u.held, u.knobs.map(k => k.id + k.alt)]));
function setEnc(v) {
  const was = encShape();
  enc = v;
  if (was !== encShape()) buildLive();
  else refreshPress();
}
function refreshPress() {
  const units = encUnits();
  document.querySelectorAll('#liveknobs .press').forEach(el => {
    const u = units[+el.dataset.u], k = u && u.knobs[+el.dataset.k]; if (!k) return;
    el.textContent = '⏎ ' + tr(k.press); el.classList.toggle('on', !!k.on);
  });
  document.querySelectorAll('#liveknobs .preset .v').forEach(el => {
    const u = units[+el.dataset.u]; if (!u) return;
    if (u.naming) el.innerHTML = nameHtml(u.naming);
    else el.textContent = u.preset_new ? tr(u.preset) : u.preset || '–';
  });
}
function nameHtml({text, cursor}) {   // Preset-Name wird am Encoder eingegeben: Schreibstelle unterstrichen
  const mark = s => `<u>${esc(s).replace(/ /g, '&nbsp;')}</u>`;
  return cursor === null ? mark(text) : esc(text.slice(0, cursor)) + mark(text.slice(cursor));
}
function buildEnc(grid, lb) {   // Reihen der Encoder-Einheiten
  const units = encUnits(), pages = [...new Set(units.map(u => u.page))];
  lb.textContent = pages.map(pg => pg === 'red' ? tr('Global') : tr('Live')).join(' · ');   // Seite rot / grün
  lb.style.color = pages.length === 1 && pages[0] === 'red' ? '#e8e8e8' : '';
  grid.innerHTML = '';
  units.forEach((u, ui) => {
    u.knobs.forEach((k, i) => {
      const alt = u.held === i && k.alt, id = alt ? k.alt : k.id;
      let t;
      if (id === '@preset') {   // Presets blättern: Name groß, Drücken lädt
        t = document.createElement('div'); t.className = 'lk preset'; grid.appendChild(t);
        t.innerHTML = `<div class="no"><span>E${u.encoder} K${i + 1}</span></div><div class="grp">${tr('Presets')}</div>`
          + `<div class="nm">${tr('Preset wählen')}</div><div class="dz"><div class="v" data-u="${ui}"></div></div>`;
      } else t = addTile(grid, id, i);
      t.querySelector('.no span').textContent = `E${u.encoder} K${i + 1}`;
      if (alt) t.querySelector('.no').insertAdjacentHTML('beforeend', `<span class="pk">${tr('gedrückt')}</span>`);
      else if (k.alt && schema[k.alt]) t.insertAdjacentHTML('beforeend', `<div class="alt">⤵ ${esc(tr(schema[k.alt].label))}</div>`);
      if (k.press && !alt) t.insertAdjacentHTML('beforeend', `<div class="press" data-u="${ui}" data-k="${i}"></div>`);
      t.classList.toggle('red', u.page === 'red');
      t.classList.toggle('gap', i === 4);
      if (u.page !== 'red') t.style.setProperty('--bank', `var(--b${(u.encoder - 1) * 2 + (i >= 4 ? 1 : 0)})`);   // wie encoders.QUAD_COLORS
      if (alt) t.classList.add('hot');
    });
  });
  refreshPress();
}
function addTile(grid, pid, i, pk) {
  const p = pid && schema[pid], t = document.createElement('div');
  t.className = 'lk' + (p ? '' : ' empty');
  grid.appendChild(t);
  if (!p) { t.innerHTML = `<div class="no"><span>K${i + 1}</span></div><div class="nm">${tr('frei')}</div>`; return t; }
  t.innerHTML = `<div class="no"><span>K${i + 1}</span>${pk || ''}</div>`
    + `<div class="grp">${esc(tr((window.groupLabels || {})[p.group] || p.group))}</div>`
    + `<div class="nm">${esc(tr(p.label))}</div>`
    + (p.choices.length   // Auswahl-Regler (z.B. Wellenform): alle Optionen zeigen, gewählte markiert
      ? `<div class="opts">${p.choices.map(c => `<span data-v="${esc(c)}">${esc(label(p, c))}</span>`).join('')}</div>`
      : `<div class="dz"><div class="v"></div><div class="bar"><div></div></div></div>`);
  (liveTiles[pid] = liveTiles[pid] || []).push({v: t.querySelector('.v'), bar: t.querySelector('.bar div'),
                                                opts: t.querySelector('.opts'), tile: t});
  liveTouch(t, p);
  refreshLive(pid, true);
  return t;
}
function buildLive() {
  const grid = $('#liveknobs'), lb = $('#livebank');
  for (const k in liveTiles) delete liveTiles[k];
  const encOn = encUnits().length > 0;
  if (!encOn) lb.style.color = '';
  $('#live').classList.toggle('encmode', encOn);
  $('#livemsg').hidden = encOn || !!ctrl;
  if (encOn) { buildEnc(grid, lb); liveBankShown = null; return; }
  if (!ctrl) { grid.innerHTML = ''; return; }
  const bank = ctrl.banks[ctrl.bank];
  lb.textContent = `Bank ${ctrl.bank + 1}` + (bank.name ? ` · ${bank.name}` : '');
  if (liveBankShown !== null && liveBankShown !== ctrl.bank) { lb.classList.remove('flash'); void lb.offsetWidth; lb.classList.add('flash'); }
  liveBankShown = ctrl.bank;
  const bb = $('#livebanks'); bb.innerHTML = '';
  ctrl.banks.forEach((b, i) => {
    const x = document.createElement('button'); x.textContent = i + 1;
    x.title = `Bank ${i + 1}` + (b.name ? ` · ${b.name}` : '') + ` (${b.params.filter(Boolean).length}/8)`;
    x.style.setProperty('--bank', `var(--b${i})`);
    x.classList.toggle('on', i === ctrl.bank); x.onclick = () => post('/api/ctrl/bank', {bank: i});
    bb.appendChild(x);
  });
  grid.innerHTML = '';
  bank.params.forEach((pid, i) => {
    const pk = pid && ctrl.takeover === 'pickup'
      ? `<span class="pk ${ctrl.picked[i] ? 'ok' : 'no2'}">${tr(ctrl.picked[i] ? '● greift' : '○ abholen')}</span>` : '';
    addTile(grid, pid, i, pk);
  });
}
hook('ctrl', buildLive);
hook('param', id => refreshLive(id));   // nur Regler mit Kachel
const hotTimers = new WeakMap();
function refreshLive(id, quiet) {
  const tiles = liveTiles[id], p = schema[id]; if (!tiles || !p || values[id] === undefined) return;
  const v = values[id];
  for (const t of tiles) {
    if (t.opts) for (const o of t.opts.children) o.classList.toggle('on', o.dataset.v === v);
    else { t.v.textContent = fmt(p, v); t.bar.style.width = (Math.max(0, Math.min(1, toNorm(p, v))) * 100) + '%'; }
    if (!quiet && document.body.classList.contains('live')) {   // kurz aufleuchten, wenn sich der Wert ändert
      t.tile.classList.add('hot'); clearTimeout(hotTimers.get(t.tile));
      hotTimers.set(t.tile, setTimeout(() => t.tile.classList.remove('hot'), 250));
    }
  }
}
// Touch auf den Live-Kacheln (nur wenn "Touch" an ist, damit beim Spielen nichts aus Versehen verstellt wird)
const touchOn = () => document.body.classList.contains('touch');
function setLiveValue(p, v) { values[p.id] = v; refreshLive(p.id, true); refresh(p.id); sendParam(p.id, v); }
function liveTouch(t, p) {
  let lastTap = 0;
  if (p.choices.length) {
    for (const o of t.querySelectorAll('.opts span'))
      o.onclick = () => { if (touchOn()) setLiveValue(p, o.dataset.v); };
    return;
  }
  let drag = null;
  t.onpointerdown = e => {
    if (!touchOn()) return;
    if (e.pointerType !== 'mouse' && !e.target.closest('.dz')) return;   // oben auf der Kachel: Seite scrollen
    const now = performance.now();
    if (now - lastTap < 300) { setLiveValue(p, p.default); lastTap = 0; return; }   // Doppeltipp = Standard
    lastTap = now;
    t.setPointerCapture(e.pointerId); t.classList.add('drag');
    drag = {y: e.clientY, n: Math.max(0, Math.min(1, toNorm(schema[p.id], values[p.id])))};
  };
  t.onpointermove = e => {
    if (!drag) return;
    const range = Math.max(200, t.clientHeight * 1.5);   // ganze Kachelhöhe ~ 2/3 des Bereichs
    const n = Math.max(0, Math.min(1, drag.n + (drag.y - e.clientY) / range));
    setLiveValue(p, fromNorm(schema[p.id], n));
  };
  t.onpointerup = t.onpointercancel = () => { drag = null; t.classList.remove('drag'); };
}
function setTouch(on) {
  document.body.classList.toggle('touch', on);
  $('#touchbtn').classList.toggle('on', on);
  $('#touchbtn').textContent = tr(on ? '✋ Touch an' : '✋ Touch aus');
  try { localStorage.setItem('pynthTouch', on ? '1' : ''); } catch (e) {}
}
$('#touchbtn').onclick = () => setTouch(!touchOn());
try { setTouch(!!localStorage.getItem('pynthTouch')); } catch (e) { setTouch(false); }
function setView(live) {
  document.body.classList.toggle('live', live);
  $('#viewbtn').textContent = tr(live ? 'Detail-Ansicht' : 'Live-Ansicht');
  try { localStorage.setItem('pynthView', live ? 'live' : 'detail'); } catch (e) {}
  stayAwake();
}
$('#bankname').onchange = e => post('/api/ctrl/bankname', {bank: +e.target.dataset.bank, name: e.target.value});
$('#bankname').onkeydown = e => { if (e.key === 'Enter') e.target.blur(); };
$('#viewbtn').onclick = () => setView(!document.body.classList.contains('live'));
// Schalter in der Live-Ansicht, im Browser gemerkt: Encoder-Ansicht (eine Reihe) und Tastatur
function liveToggle(btn, cls, key, text, rebuild) {
  const set = on => {
    document.body.classList.toggle(cls, on); $(btn).classList.toggle('on', on);
    $(btn).textContent = tr(text);
    try { localStorage.setItem(key, on ? '1' : ''); } catch (e) {}
    if (rebuild) buildLive();
  };
  $(btn).onclick = () => set(!document.body.classList.contains(cls));
  let on = false; try { on = !!localStorage.getItem(key); } catch (e) {}
  set(on);
}
liveToggle('#encbtn', 'enc', 'pynthEnc', '🎛 Encoder', true);
liveToggle('#kbbtn', 'kb', 'pynthKb', '⌨ Tastatur');
// Vollbild: blendet Adress- und Navigationsleiste aus (Android, iPad, Desktop). Das iPhone kann das
// nicht, dort die Seite über "Teilen > Zum Home-Bildschirm" ablegen, dann startet sie ohne Leisten.
{
  const de = document.documentElement, fsb = $('#fsbtn');
  const fsEl = () => document.fullscreenElement || document.webkitFullscreenElement;
  const enter = de.requestFullscreen ? () => de.requestFullscreen({navigationUI: 'hide'})
    : de.webkitRequestFullscreen ? () => de.webkitRequestFullscreen() : null;
  const exit = () => (document.exitFullscreen || document.webkitExitFullscreen).call(document);
  const standalone = matchMedia('(display-mode: fullscreen), (display-mode: standalone)').matches || navigator.standalone;
  if (enter && !standalone) {
    fsb.hidden = false;
    fsb.onclick = () => { try { const r = fsEl() ? exit() : enter(); if (r && r.catch) r.catch(() => {}); } catch (e) {} };
    const upd = () => { fsb.textContent = fsEl() ? '✕' : '⛶'; fsb.title = tr(fsEl() ? 'Vollbild beenden' : 'Vollbild (blendet die Browser-Leisten aus)'); stayAwake(); };
    document.addEventListener('fullscreenchange', upd); document.addEventListener('webkitfullscreenchange', upd);
  }
}
// Display anlassen, solange die Live-Ansicht maximiert ist (Vollbild oder vom Home-Bildschirm).
// Die Wake-Lock-API gibt es nur über HTTPS; im LAN (http) läuft stattdessen ein stilles,
// fast unsichtbares Video in Schleife, dabei lässt der Browser das Display ebenfalls an.
let wakeLock = null, wakeVideo = null, wakeApi = !!(navigator.wakeLock && window.isSecureContext);
function wantAwake() {
  const maxed = document.fullscreenElement || document.webkitFullscreenElement
    || matchMedia('(display-mode: fullscreen), (display-mode: standalone)').matches || navigator.standalone;
  return !!maxed && document.body.classList.contains('live') && document.visibilityState === 'visible';
}
function stayAwake() {
  const on = wantAwake();
  if (wakeApi) {
    if (on && !wakeLock) {
      wakeLock = 'pending';
      navigator.wakeLock.request('screen').then(l => {
        wakeLock = l; l.onrelease = () => { wakeLock = null; };
        if (!wantAwake()) l.release();
      }).catch(() => { wakeLock = null; wakeApi = false; stayAwake(); });   // abgelehnt: Video nehmen
    } else if (!on && wakeLock && wakeLock !== 'pending') wakeLock.release();
    return;
  }
  if (on && !wakeVideo) {
    wakeVideo = document.createElement('video');
    wakeVideo.id = 'wachvideo'; wakeVideo.src = '/wach.mp4';
    wakeVideo.muted = true; wakeVideo.loop = true; wakeVideo.playsInline = true;
    wakeVideo.setAttribute('playsinline', ''); wakeVideo.setAttribute('aria-hidden', 'true');
    document.body.appendChild(wakeVideo);
  }
  if (!wakeVideo) return;
  if (on) { const r = wakeVideo.play(); if (r && r.catch) r.catch(() => {}); }
  else wakeVideo.pause();
}
document.addEventListener('visibilitychange', stayAwake);
try { setView(localStorage.getItem('pynthView') === 'live'); } catch (e) { setView(false); }
