// Looper-Anzeige und -Tasten
// Klassisches Skript (kein Modul): alle Dateien teilen sich einen globalen Bereich,
// Reihenfolge siehe index.html.
// --- Looper ---
// Position in Schlägen. Der Browser rechnet sie aus Anker + BPM weiter (kein Netzverkehr),
// der Pi schickt bei jedem Zustandswechsel und Schleifenanfang einen neuen Anker.
// Zustaende, Texte, Schlaege pro Takt und max. Takte kommen vom Pi (looper.info, Schema).
let loop = null, loopA = {t: 0, pos: 0, bpm: 120};
const loopBeats = () => loop.beats;
const loopBpm = () => +(values['looper.bpm'] || 120);
const loopBars = () => Math.max(1, Math.round(+(values['looper.bars'] || 4)));
const loopRunning = () => !!(loop && loop.running);
const maxBars = () => schema['looper.bars'].max;
function loopPos() {
  const now = performance.now() / 1000, b = loopBpm();
  if (b !== loopA.bpm) loopA = {t: now, pos: loopA.pos + (now - loopA.t) * loopA.bpm / 60, bpm: b};
  if (!loopRunning()) return loop.pos;
  const p = loopA.pos + (now - loopA.t) * loopA.bpm / 60;
  if (loop.state === 'countin') return Math.min(p, -1e-6);
  return p % (loopBars() * loopBeats());
}
function setLooper(d) {
  loop = d; loopA = {t: performance.now() / 1000, pos: d.pos, bpm: loopBpm()};
  const s = d.state, rec = s === 'recording' || s === 'overdub', run = s === 'playing' || s === 'overdub';
  const armed = s === 'countin' || s === 'armed';   // wartet auf die Eins bzw. auf den ersten Ton
  $('#lrec').className = armed ? 'armed' : rec ? 'on' : '';
  $('#lplay').className = run ? 'on' : '';
  const cls = {armed: 'rec', countin: 'rec', recording: 'rec', playing: 'play', overdub: 'dub'}[s] || '';
  $('#loopmini').className = cls; $('#liveloop').className = cls;
  for (const [r, p, st] of [['#lmrec', '#lmplay', '#lmstop'], ['#llrec', '#llplay', '#llstop']].map(x => x.map($))) {
    r.className = (r.classList.contains('lm') ? 'lm' : '') + (armed ? ' armed' : rec ? ' on' : '');
    p.className = (p.id === 'lmplay' ? 'lm' : '') + (run ? ' on' : '');
    st.className = (st.id === 'lmstop' ? 'lm' : '') + (s === 'stopped' ? ' on' : '');
  }
  drawLoopSettings();
  drawLooper();
  if (loopRunning()) animLooper();
}
// Takte, BPM, Click, Quantisierung (ändern sich als Parameter, nicht als Looper-Zustand)
function drawLoopSettings() {
  const n = loopBars(), txt = n === 1 ? tr('1 Takt') : tr('{n} Takte', {n});
  $('#lbarsval').textContent = txt; $('#llbarsv').textContent = txt;
  for (const el of [$('#lbar'), $('#llbar')]) el.style.setProperty('--nb', n);
  const sync = values['looper.sync'] === 'midi', send = values['looper.sync'] === 'send';   // Tempo von der Drum-Machine / an sie
  $('#llbpm').textContent = `${Math.round(loopBpm())} BPM` + (sync ? ' · ' + tr('MIDI-Clock') : send ? ' · ' + tr('Master') : ''); $('#llbpm').classList.toggle('on', sync || send);
  drawClockHint();
  const click = values['looper.click'] === 'on', q = values['looper.quantize'] || 'off';
  $('#llclick').textContent = tr(click ? 'Click an' : 'Click aus'); $('#llclick').classList.toggle('on', click);
  const arp = values['arp.on'] || 'off';
  $('#llarp').textContent = tr({on: 'Arp an', hold: 'Arp Hold'}[arp] || 'Arp aus'); $('#llarp').classList.toggle('on', arp !== 'off');
  $('#llq').textContent = 'Q ' + fmt(schema['looper.quantize'], q); $('#llq').classList.toggle('on', q !== 'off');
  $('#lbm').disabled = $('#llbm').disabled = n <= 1;
  $('#lbp').disabled = $('#llbp').disabled = n >= maxBars();
}
function drawLooper() {
  if (!loop) return;
  const s = loop.state, p = loopPos(), BEATS = loopBeats(), L = loopBars() * BEATS;
  let frac = 0, pos = '', beat = -1, mini = '';
  if (s === 'countin') {
    beat = Math.max(0, Math.floor(p + BEATS)); pos = `– ${BEATS - beat}`; mini = tr('● Vorzähler {n}', {n: BEATS - beat});
  } else if (loopRunning()) {
    const bar = Math.floor(p / BEATS), bt = Math.floor(p % BEATS);
    frac = p / L; beat = bt; pos = `${bar + 1}.${bt + 1}`;
    mini = (s === 'playing' ? '▶ ' : '● ') + `${pos} / ${loopBars()}`;
  } else {
    pos = '1.1';
    mini = s === 'armed' ? tr('● wartet auf den ersten Ton') : s === 'stopped' ? tr('■ {n} Takte bereit', {n: loopBars()}) : tr('Looper leer');
  }
  const col = s === 'recording' || s === 'overdub' || s === 'countin' || s === 'armed' ? 'var(--learn)' : s === 'playing' ? '#46a758' : 'var(--acc)';
  // Laeuft 60x pro Sekunde: nur schreiben, was sich geaendert hat (sonst rechnet der Browser
  // jedes Bild die ganze Seite neu aus und die UI kommt nicht mehr hinterher)
  const sc = `scaleX(${frac.toFixed(4)})`;
  for (const el of loopEls.bars) setStyle(el, 'transform', sc);
  setStyle(loopEls.bars[0], 'background', col);
  setText(loopEls.mini, mini);
  setText(loopEls.pos, pos);
  const notes = loop.notes ? tr(loop.notes === 1 ? '{n} Note' : '{n} Noten', {n: loop.notes}) : '';
  setText(loopEls.state, tr(loop.label) + (notes ? ' · ' + notes : ''));
  if (beat !== loopEls.beat) { loopEls.beat = beat; loopEls.dots.forEach((d, i) => d.classList.toggle('on', i === beat)); }
  setText(loopEls.text, tr(loop.text) + (notes ? '  ·  ' + notes : '')
    + (loopRunning() && s !== 'countin' ? '  ·  ' + tr('Takt {bar}, Schlag {beat}', {bar: pos.split('.')[0], beat: pos.split('.')[1]}) : ''));
}
const loopEls = {bars: [$('#lbar div'), $('#lmbar div'), $('#llbar div')], mini: $('#lmtxt'), pos: $('#llpos'),
  state: $('#llstate'), dots: [...$('#lldots').children], text: $('#ltext'), beat: null};
function setText(el, t) { if (el._t !== t) { el._t = t; el.textContent = t; } }
function setStyle(el, k, v) { const c = el._s || (el._s = {}); if (c[k] !== v) { c[k] = v; el.style[k] = v; } }
let loopAnim = false;
function animLooper() {
  if (loopAnim) return; loopAnim = true;
  const step = () => { if (!loopRunning() || document.hidden) { loopAnim = false; if (loop) drawLooper(); return; }
    drawLooper(); requestAnimationFrame(step); };
  requestAnimationFrame(step);
}
document.addEventListener('visibilitychange', () => { if (!document.hidden && loop) animLooper(); });
for (const [id, cmd] of [['#lrec', 'record'], ['#lstop', 'stop'], ['#lplay', 'play'], ['#lclear', 'clear'],
                         ['#lmrec', 'record'], ['#lmstop', 'stop'], ['#lmplay', 'play'],
                         ['#llrec', 'record'], ['#llstop', 'stop'], ['#llplay', 'play']])
  $(id).onclick = () => post('/api/looper', {cmd});
function setLoopParam(id, v) { values[id] = v; refresh(id); sendParam(id, v); }
const addBars = d => setLoopParam('looper.bars', Math.max(1, Math.min(maxBars(), loopBars() + d)));
$('#lbm').onclick = $('#llbm').onclick = () => addBars(-1);
$('#lbp').onclick = $('#llbp').onclick = () => addBars(1);
$('#llclick').onclick = () => setLoopParam('looper.click', values['looper.click'] === 'on' ? 'off' : 'on');
$('#llarp').onclick = () => { const c = schema['arp.on'].choices, i = c.indexOf(values['arp.on']);   // aus → an → Hold
  setLoopParam('arp.on', c[(i + 1) % c.length]); };
$('#llq').onclick = () => { const c = schema['looper.quantize'].choices, i = c.indexOf(values['looper.quantize']);
  setLoopParam('looper.quantize', c[(i + 1) % c.length]); };
// Einstellbarer Bereich des BPM-Reglers
function showRange() {
  const p = schema['looper.bpm']; if (!p) return;
  for (const [id, v] of [['#lsmin', p.min], ['#lsmax', p.max]]) {
    const el = $(id); if (document.activeElement !== el) el.value = +v.toFixed(3); el.classList.remove('bad'); }
}
function sendRange() {
  const lo = parseFloat($('#lsmin').value.replace(',', '.')), hi = parseFloat($('#lsmax').value.replace(',', '.'));
  const [a, b] = schema['looper.bpm'].limits;   // Grenzen vom Pi
  const bad = !(lo >= a && hi <= b && hi > lo * 1.01);
  $('#lsmin').classList.toggle('bad', bad); $('#lsmax').classList.toggle('bad', bad);
  if (!bad) post('/api/range', {id: 'looper.bpm', min: lo, max: hi});
}
$('#lsmin').onchange = $('#lsmax').onchange = sendRange;
// MIDI-Clock senden (Sync = Master): Ausgang wählen
let midiOut = null;
function setMidiOut(d) {
  midiOut = d; $('#lclock').hidden = !d; if (!d) return;
  const sel = $('#lcport'), add = (v, t) => { const o = document.createElement('option'); o.value = v; o.textContent = t; sel.appendChild(o); };
  sel.innerHTML = ''; add('all', tr('alle MIDI-Ausgänge'));
  for (const n of d.ports) add(n, tr((d.labels || {})[n] ?? n));
  if (d.port !== 'all' && !d.ports.includes(d.port)) add(d.port, tr('{name} (nicht verbunden)', {name: d.port}));
  sel.value = d.port; drawClockHint();
}
function drawClockHint() {
  if (!midiOut) return;
  const send = values['looper.sync'] === 'send';
  $('#lchint').textContent = !send ? tr('aktiv, wenn Sync auf „Master“ steht')
    : midiOut.ports.length ? tr('sendet Clock, Start und Stop') : tr('kein MIDI-Ausgang gefunden');
}
$('#lcport').onchange = () => post('/api/midiout', {port: $('#lcport').value}).then(setMidiOut);
function applySchema(p) { schema[p.id] = p; showRange(); refresh(p.id); }
hook('param', id => { if (loop && (id.startsWith('looper.') || id === 'arp.on')) { drawLoopSettings(); drawLooper(); } });
