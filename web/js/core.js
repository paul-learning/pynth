// Gemeinsamer Zustand, Umrechnung, Anfragen an den Pi, Regler-Karten
// Klassisches Skript (kein Modul): alle Dateien teilen sich einen globalen Bereich,
// Reihenfolge siehe index.html.
const $ = s => document.querySelector(s);
let schema = {}, values = {}, midi = {map:{}, learn:null, ports:[]}, ctrl = null;
const ui = {};   // id -> {slider, val, seg, learn}
const esc = t => String(t).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);   // fuer innerHTML

// --- Anmeldung der Bereiche (#106): core.js kennt Looper, Live-Ansicht und Controller nicht.
// Sie melden sich hier an; main.js (SSE) und core.js loesen nur das Ereignis aus.
//   'build'  Regler-Karten sind neu gebaut (Schema bekannt)
//   'param'  ein Wert hat sich geaendert: fn(id)
//   'ctrl'   Controller-Baenke/Learn neu (ctrl ist gesetzt)
const hooks = {build: [], param: [], ctrl: []};
function hook(name, fn) { hooks[name].push(fn); }
function emit(name, ...args) { for (const fn of hooks[name]) fn(...args); }

// --- Sprache (#40): Texte sind deutsch, TEXTS (/js/texts.js aus pynth/i18n.py) hat das Englische ---
let LANG = DEFAULT_LANG;
try { const l = localStorage.getItem('pynthLang'); if (LANGS.includes(l)) LANG = l; } catch (e) {}
document.documentElement.lang = LANG;
const T = TEXTS[LANG] || {};
// Meldungen vom Server mit eingesetzten Werten ("Verbinde mit X ...") am Muster erkennen
const NESTED = new Set(['label', 'role', 'name', 'what', 'msg', 'note']);   // diese Teile auch übersetzen
const PATTERNS = Object.keys(T).filter(k => /\{\w+\}/.test(k)).map(k => {
  const names = [], src = k.split(/(\{\w+\})/).map(part => {
    const m = part.match(/^\{(\w+)\}$/);
    if (m) { names.push(m[1]); return '([\\s\\S]+?)'; }
    return part.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }).join('');
  return {re: new RegExp('^' + src + '$'), names, key: k};
});
const fill = (s, vars) => s.replace(/\{(\w+)\}/g, (m, k) => k in vars ? vars[k] : m);
const trCache = new Map();
// tr("Text") oder tr("{n} Takte", {n}): auf Englisch aus TEXTS, sonst (oder wenn er fehlt) der deutsche Text
function tr(s, vars) {
  if (s == null) return s;
  s = String(s);
  if (vars) return fill(T[s] ?? s, vars);
  if (LANG === 'de' || !s) return s;
  if (s in T) return T[s];
  if (trCache.has(s)) return trCache.get(s);
  let out = s;
  for (const p of PATTERNS) {
    const m = s.match(p.re); if (!m) continue;
    const v = {}; p.names.forEach((n, i) => v[n] = NESTED.has(n) ? tr(m[i + 1]) : m[i + 1]);
    out = fill(T[p.key], v); break;
  }
  if (trCache.size < 500) trCache.set(s, out);
  return out;
}
// Feste Texte aus index.html (Text, title, placeholder) einmal beim Laden übersetzen
function trPage() {
  if (LANG === 'de') return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n; (n = w.nextNode());) {
    if (n.parentElement.closest('script, style, code, pre')) continue;
    const t = n.nodeValue.replace(/\s+/g, ' ').trim();
    if (t && t in T) n.nodeValue = (/^\s/.test(n.nodeValue) ? ' ' : '') + T[t] + (/\s$/.test(n.nodeValue) ? ' ' : '');
  }
  for (const el of document.querySelectorAll('[title], [placeholder], [data-empty]'))
    for (const a of ['title', 'placeholder', 'data-empty']) { const v = el.getAttribute(a); if (v && v in T) el.setAttribute(a, T[v]); }
}
trPage();
$('#lang').value = LANG;
$('#lang').onchange = e => { try { localStorage.setItem('pynthLang', e.target.value); } catch (err) {} location.reload(); };

// --- Umrechnung (identisch zu params.py, Test: tests/test_web_js.py) ---
// Wie Pythons round(): bei genau ,5 zur geraden Zahl (sonst zeigt die UI 17, der Pi speichert 16)
function roundEven(q) { const r = Math.round(q); return Math.abs(q % 1) === 0.5 && r % 2 ? r - 1 : r; }
function fromNorm(p, x) {
  if (p.choices.length) return p.choices[Math.min(Math.floor(x * p.choices.length), p.choices.length - 1)];
  let v = p.curve === 'exp' ? p.min * Math.pow(p.max / p.min, x) : p.min + x * (p.max - p.min);
  if (p.step) v = roundEven(v / p.step) * p.step;
  return v;
}
function toNorm(p, v) {
  return p.curve === 'exp' ? Math.log(v / p.min) / Math.log(p.max / p.min) : (v - p.min) / (p.max - p.min);
}
// Anzeige einer Auswahl: Text vom Server (Param.labels), gespeichert wird sprachneutral (#75)
function label(p, c) { const i = p.choices.indexOf(c); return tr((p.labels && p.labels[i]) || c); }
function fmt(p, v) {
  if (p.choices.length) return label(p, v);
  let s = Math.abs(v) >= 100 ? v.toFixed(0) : Math.abs(v) >= 10 ? v.toFixed(1) : v.toFixed(p.step ? 0 : 2);
  if (p.unit === 'Hz' && v >= 1000) return (v / 1000).toFixed(v >= 10000 ? 1 : 2) + ' kHz';
  return s + (p.unit ? ' ' + tr(p.unit) : '');
}

// Browser-Seite der Diagnose: Antwortzeit der Anfragen an den Pi und Haenger im Browser selbst
const bdiag = {rtt: 0, rttMax: 0, n: 0, stall: 0};
const post = (url, body) => { const t0 = performance.now();
  return fetch(url, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body || {})})
    .then(r => { const dt = performance.now() - t0; bdiag.rtt += dt; bdiag.n++; bdiag.rttMax = Math.max(bdiag.rttMax, dt);
                 return r.json(); }); };
{ let tick = performance.now();       // Timer kommt zu spaet = Browser war mit etwas anderem beschaeftigt
  setInterval(() => { const now = performance.now(); bdiag.stall = Math.max(bdiag.stall, now - tick - 500); tick = now; }, 500); }

// Slider-Updates drosseln (max ~30/s pro Regler), letzter Wert gewinnt immer
const pending = {}, timers = {};
function sendParam(id, value) {
  pending[id] = value;
  if (timers[id]) return;
  timers[id] = setTimeout(() => { timers[id] = null; post('/api/param', {id, value: pending[id]}); }, 33);
}

function build(state) {
  const main = $('#groups'); main.innerHTML = '';
  const cards = {};
  for (const p of state.schema) {
    schema[p.id] = p;
    if (!cards[p.group]) {
      const c = document.createElement('section'); c.className = 'card';
      c.innerHTML = `<h2>${tr(state.groups[p.group] || p.group)}</h2>`;
      main.appendChild(c); cards[p.group] = c;
    }
    const row = document.createElement('div'); row.className = p.choices.length ? 'row choice' : 'row';
    row.innerHTML = `<label>${tr(p.label)}</label><div class="ctl"></div><span class="val"></span>`;
    const learn = document.createElement('button'); learn.className = 'learn'; learn.textContent = 'L';
    learn.title = tr('MIDI-Learn: klicken, dann Knopf am Controller bewegen. Rechtsklick = Zuordnung löschen');
    learn.onclick = () => post('/api/midi/learn', {id: midi.learn === p.id ? null : p.id});
    learn.oncontextmenu = e => { e.preventDefault();      // am Tablet = langes Druecken: erst nachfragen
      if (learn.classList.contains('mapped') && !confirm(tr('Zuordnung von "{name}" löschen?', {name: tr(p.label)}))) return;
      post('/api/midi/unmap', {id: p.id}); };
    row.appendChild(learn);
    const ctl = row.querySelector('.ctl'), entry = {val: row.querySelector('.val'), learn};
    if (p.choices.length) {
      const seg = document.createElement('div'); seg.className = 'seg';
      for (const c of p.choices) {
        const b = document.createElement('button'); b.textContent = label(p, c); b.dataset.v = c;
        b.onclick = () => { values[p.id] = c; refresh(p.id); sendParam(p.id, c); };
        seg.appendChild(b);
      }
      ctl.appendChild(seg); entry.seg = seg;
    } else {
      const s = document.createElement('input'); s.type = 'range'; s.min = 0; s.max = 1000;
      s.oninput = () => { const v = fromNorm(schema[p.id], s.value / 1000); values[p.id] = v;
                          entry.val.textContent = fmt(schema[p.id], v); sendParam(p.id, v); };
      s.ondblclick = () => { values[p.id] = p.default; refresh(p.id); sendParam(p.id, p.default); };
      ctl.appendChild(s); entry.slider = s;
    }
    ui[p.id] = entry;
    cards[p.group].appendChild(row);
  }
  for (const id in values) refresh(id);
  emit('build');
}

function refresh(id) {
  const p = schema[id], e = ui[id], v = values[id];
  if (!p || !e) return;
  e.val.textContent = fmt(p, v);
  if (e.slider && document.activeElement !== e.slider) e.slider.value = Math.round(toNorm(p, v) * 1000);
  if (e.seg) for (const b of e.seg.children) b.classList.toggle('on', b.dataset.v === v);
  emit('param', id);
}

function refreshMidi() {
  const byParam = {};
  for (const [k, pid] of Object.entries(midi.map || {})) byParam[pid] = k;
  const bankParams = ctrl ? ctrl.banks[ctrl.bank].params : [];
  for (const [id, e] of Object.entries(ui)) {
    const k = byParam[id], kn = bankParams.indexOf(id);
    e.learn.classList.toggle('mapped', !!k || kn >= 0); e.learn.classList.toggle('armed', midi.learn === id);
    e.learn.textContent = kn >= 0 ? 'K' + (kn + 1) : k ? k.split(':')[1] : 'L';
    e.learn.title = kn >= 0 ? tr('Knob {k} in Bank {b} - Rechtsklick entfernt', {k: kn + 1, b: ctrl.bank + 1})
      : k ? tr('CC {cc} (Kanal {ch}), alle Bänke - Rechtsklick löscht', {cc: k.split(':')[1], ch: k.split(':')[0]})
      : tr('MIDI-Learn: klicken, dann Knob drehen (Bank-Knob = aktive Bank, anderer Regler = alle Bänke)');
  }
  if (midi.log) $('#midilog').textContent = midi.log.join('\n');
  $('#midiinfo').textContent = 'MIDI: ' + (midi.ports && midi.ports.length ? midi.ports.join(', ') : tr('kein Gerät'))
    + (midi.learn ? '  |  ' + tr('Learn aktiv fuer "{name}" - Knopf bewegen ...', {name: tr(schema[midi.learn].label)}) : '')
    + (midi.last ? '  |  ' + tr('zuletzt: {msg}', {msg: tr(midi.last)}) : '');
}

let curPreset = '';
function setPresets(list, current) {
  curPreset = current;
  const sel = $('#presets'); sel.innerHTML = '';
  const cur = document.createElement('option'); cur.value = ''; cur.textContent = tr('Aktuell: {name}', {name: current});
  sel.appendChild(cur);
  for (const n of list) { const o = document.createElement('option'); o.value = o.textContent = n; sel.appendChild(o); }
  $('#pname').value = current;
}

function setStatus(s) {
  $('#status').innerHTML = `CPU ${(s.load * 100).toFixed(0)}% &middot; ${tr('Stimmen')} ${s.voices} &middot; Peak ${s.peak.toFixed(2)}`
    + ` &middot; Underruns ${s.underruns}<br>${tr(s.audio)} &middot; ${s.blocksize} Samples (${s.latency_ms} ms)`;
}
