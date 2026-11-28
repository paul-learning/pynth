// Looper-Anzeige und -Tasten
// Klassisches Skript (kein Modul): alle Dateien teilen sich einen globalen Bereich,
// Reihenfolge siehe index.html.
// --- Looper ---
// Position in Schlägen. Der Browser rechnet sie aus Anker + BPM weiter (kein Netzverkehr),
// der Pi schickt bei jedem Zustandswechsel und Schleifenanfang einen neuen Anker.
let loop = null, loopA = {t: 0, pos: 0, bpm: 120};
const BEATS = 4;
const loopBpm = () => +(values['looper.bpm'] || 120);
const loopBars = () => Math.max(1, Math.round(+(values['looper.bars'] || 4)));
const loopRunning = () => loop && ['countin', 'recording', 'playing', 'overdub'].includes(loop.state);
function loopPos() {
  const now = performance.now() / 1000, b = loopBpm();
  if (b !== loopA.bpm) loopA = {t: now, pos: loopA.pos + (now - loopA.t) * loopA.bpm / 60, bpm: b};
  if (!loopRunning()) return loop.pos;
  const p = loopA.pos + (now - loopA.t) * loopA.bpm / 60;
  if (loop.state === 'countin') return Math.min(p, -1e-6);
  return p % (loopBars() * BEATS);
}
const LOOP_TXT = {empty: 'Leer. Record: ein Takt Vorzähler, dann Aufnahme über alle Takte. Play: nur Click, Rec = dazuspielen.',
  countin: 'Vorzähler: die Aufnahme startet auf der Eins ...',
  recording: 'Aufnahme läuft bis zum Ende der Takte, dann spielt die Schleife. Rec = weiter aufnehmen, Play = fertig, Stop = aus.',
  stopped: 'Schleife bereit. Play spielt sie ab, Record nimmt neu auf.',
  playing: 'Schleife läuft. Regler wirken live mit. Rec = dazuspielen (Overdub), Stop = aus.',
  overdub: 'Overdub: was du spielst, kommt zur Schleife dazu. Rec oder Play = fertig.'};
const LOOP_SHORT = {empty: 'leer', countin: 'Vorzähler', recording: '● Aufnahme', stopped: 'bereit',
  playing: '▶ läuft', overdub: '● Overdub'};
function setLooper(d) {
  loop = d; loopA = {t: performance.now() / 1000, pos: d.pos, bpm: loopBpm()};
  const s = d.state, rec = s === 'recording' || s === 'overdub', run = s === 'playing' || s === 'overdub';
  $('#lrec').className = s === 'countin' ? 'armed' : rec ? 'on' : '';
  $('#lplay').className = run ? 'on' : '';
  const cls = {countin: 'rec', recording: 'rec', playing: 'play', overdub: 'dub'}[s] || '';
  $('#loopmini').className = cls; $('#liveloop').className = cls;
  for (const [r, p, st] of [['#lmrec', '#lmplay', '#lmstop'], ['#llrec', '#llplay', '#llstop']].map(x => x.map($))) {
    r.className = (r.classList.contains('lm') ? 'lm' : '') + (s === 'countin' ? ' armed' : rec ? ' on' : '');
    p.className = (p.id === 'lmplay' ? 'lm' : '') + (run ? ' on' : '');
    st.className = (st.id === 'lmstop' ? 'lm' : '') + (s === 'stopped' ? ' on' : '');
  }
  drawLoopSettings();
  drawLooper();
  if (loopRunning()) animLooper();
}
// Takte, BPM, Click, Quantisierung (ändern sich als Parameter, nicht als Looper-Zustand)
function drawLoopSettings() {
  const n = loopBars(), txt = n === 1 ? '1 Takt' : `${n} Takte`;
  $('#lbarsval').textContent = txt; $('#llbarsv').textContent = txt;
  for (const el of [$('#lbar'), $('#llbar')]) el.style.setProperty('--nb', n);
  $('#llbpm').textContent = `${Math.round(loopBpm())} BPM`;
  const click = values['looper.click'] === 'an', q = values['looper.quantize'] || 'aus';
  $('#llclick').textContent = click ? 'Click an' : 'Click aus'; $('#llclick').classList.toggle('on', click);
  $('#llq').textContent = 'Q ' + q; $('#llq').classList.toggle('on', q !== 'aus');
  $('#lbm').disabled = $('#llbm').disabled = n <= 1;
  $('#lbp').disabled = $('#llbp').disabled = n >= 32;
}
function drawLooper() {
  if (!loop) return;
  const s = loop.state, p = loopPos(), L = loopBars() * BEATS;
  let frac = 0, pos = '', beat = -1, mini = '';
  if (s === 'countin') {
    beat = Math.max(0, Math.floor(p + BEATS)); pos = `– ${BEATS - beat}`; mini = `● Vorzähler ${BEATS - beat}`;
  } else if (loopRunning()) {
    const bar = Math.floor(p / BEATS), bt = Math.floor(p % BEATS);
    frac = p / L; beat = bt; pos = `${bar + 1}.${bt + 1}`;
    mini = (s === 'playing' ? '▶ ' : '● ') + `${pos} / ${loopBars()}`;
  } else {
    pos = '1.1'; mini = s === 'stopped' ? `■ ${loopBars()} Takte bereit` : 'Looper leer';
  }
  const col = s === 'recording' || s === 'overdub' || s === 'countin' ? 'var(--learn)' : s === 'playing' ? '#46a758' : 'var(--acc)';
  // Laeuft 60x pro Sekunde: nur schreiben, was sich geaendert hat (sonst rechnet der Browser
  // jedes Bild die ganze Seite neu aus und die UI kommt nicht mehr hinterher)
  const sc = `scaleX(${frac.toFixed(4)})`;
  for (const el of loopEls.bars) setStyle(el, 'transform', sc);
  setStyle(loopEls.bars[0], 'background', col);
  setText(loopEls.mini, mini);
  setText(loopEls.pos, pos);
  setText(loopEls.state, LOOP_SHORT[s] + (loop.notes ? ` · ${loop.notes} ${loop.notes === 1 ? 'Note' : 'Noten'}` : ''));
  if (beat !== loopEls.beat) { loopEls.beat = beat; loopEls.dots.forEach((d, i) => d.classList.toggle('on', i === beat)); }
  setText(loopEls.text, LOOP_TXT[s] + (loop.notes ? `  ·  ${loop.notes} ${loop.notes === 1 ? 'Note' : 'Noten'}` : '')
    + (loopRunning() && s !== 'countin' ? `  ·  Takt ${pos.replace('.', ', Schlag ')}` : ''));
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
const addBars = d => setLoopParam('looper.bars', Math.max(1, Math.min(32, loopBars() + d)));
$('#lbm').onclick = $('#llbm').onclick = () => addBars(-1);
$('#lbp').onclick = $('#llbp').onclick = () => addBars(1);
$('#llclick').onclick = () => setLoopParam('looper.click', values['looper.click'] === 'an' ? 'aus' : 'an');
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
  const bad = !(lo >= 30 && hi <= 300 && hi > lo * 1.01);
  $('#lsmin').classList.toggle('bad', bad); $('#lsmax').classList.toggle('bad', bad);
  if (!bad) post('/api/range', {id: 'looper.bpm', min: lo, max: hi});
}
$('#lsmin').onchange = $('#lsmax').onchange = sendRange;
function applySchema(p) { schema[p.id] = p; showRange(); refresh(p.id); }
function buildTransport() {
  const el = $('#tpslots'); if (!ctrl || !ctrl.transport) return;
  el.innerHTML = '';
  ['Record', 'Stop', 'Play', 'Takt +', 'Takt −'].forEach((name, i) => {
    const s = ctrl.transport[i], armed = ctrl.learn && ctrl.learn[0] === 'transport' && ctrl.learn[1] === i;
    const b = document.createElement('button');
    b.className = 'slot' + (armed ? ' armed' : '') + (s ? '' : ' unset');
    b.textContent = armed ? `${name}: Taste drücken ...` : `${name}: ${specLabel(s)}`;
    b.onclick = () => post('/api/ctrl/learn', armed ? {slot: null} : {slot: 'transport', index: i});
    b.oncontextmenu = e => { e.preventDefault(); post('/api/ctrl/clear', {slot: 'transport', index: i}); };
    el.appendChild(b);
  });
}
