// Start: Zustand laden, Live-Updates (SSE), Presets, Test-Klaviatur
// Klassisches Skript (kein Modul): alle Dateien teilen sich einen globalen Bereich,
// Reihenfolge siehe index.html.
async function init() {
  const st = await (await fetch('/api/state')).json();
  values = st.values; if (st.midi) midi = st.midi; ctrl = st.controller; window.groupLabels = st.groups;
  if (!ctrl) $('#livemsg').hidden = false;
  build(st); setPresets(st.presets, st.preset); setStatus(st.status); refreshMidi(); showRange();
  if (st.looper) setLooper(st.looper);   // nach build: braucht das Schema (max. Takte)
  setMidiOut(st.midiout);                // MIDI-Clock senden (Sync = Master)
  setEnc(st.encoders);                   // Encoder-Einheiten (Seite, Belegung) für die Encoder-Ansicht
  setBattery(st.battery);                // Akku (PiSugar), null = keiner da
  const es = new EventSource('/api/events');
  es.addEventListener('param', e => { const d = JSON.parse(e.data);
    if (d.source === 'web' && timers[d.id]) return; values[d.id] = d.value; refresh(d.id); });
  es.addEventListener('values', e => { const d = JSON.parse(e.data); values = d.values;
    for (const id in values) refresh(id); setPresets([...$('#presets').options].slice(1).map(o => o.value), d.preset); });
  es.addEventListener('schema', e => applySchema(JSON.parse(e.data)));
  es.addEventListener('presets', e => { const d = JSON.parse(e.data); setPresets(d.presets, d.preset); });
  es.addEventListener('midi', e => { midi = JSON.parse(e.data); refreshMidi(); });
  es.addEventListener('midilast', e => { midi.last = JSON.parse(e.data); refreshMidi(); });
  es.addEventListener('controller', e => { ctrl = JSON.parse(e.data); buildCtrl(); refreshMidi(); });
  es.addEventListener('midiraw', e => { (midi.log = midi.log || []).push(JSON.parse(e.data));
    if (midi.log.length > 40) midi.log.shift();
    const el = $('#midilog'); el.textContent = midi.log.join('\n'); el.scrollTop = el.scrollHeight; });
  es.addEventListener('looper', e => setLooper(JSON.parse(e.data)));
  es.addEventListener('status', e => setStatus(JSON.parse(e.data)));
  es.addEventListener('wifi', e => setWifi(JSON.parse(e.data)));
  es.addEventListener('bluetooth', e => setBt(JSON.parse(e.data)));
  es.addEventListener('system', e => showSystem(JSON.parse(e.data)));
  es.addEventListener('update', e => showUpdate(JSON.parse(e.data)));
  es.addEventListener('recorder', e => setRec(JSON.parse(e.data)));
  es.addEventListener('encoders', e => setEnc(JSON.parse(e.data)));
  es.addEventListener('midiout', e => setMidiOut(JSON.parse(e.data)));
  es.addEventListener('battery', e => setBattery(JSON.parse(e.data)));
  let lost = false;
  es.onerror = () => { lost = true; $('#status').textContent = tr('Verbindung weg - versuche neu ...'); };
  es.onopen = () => { if (lost) location.reload(); };   // z.B. nach Neustart/Update: alles frisch laden
}

$('#presets').onchange = e => { if (e.target.value) post('/api/preset/load', {name: e.target.value}); };
// Speichern/Umbenennen: gibt es den Namen schon, meldet der Pi {exists} und wir fragen nach (#31)
async function presetPost(url, body) {
  const r = await post(url, body);
  if (r.exists && confirm(tr('Preset "{name}" gibt es schon. Überschreiben?', {name: r.exists})))
    await post(url, {...body, overwrite: true});
}
$('#save').onclick = () => presetPost('/api/preset/save', {name: $('#pname').value || tr('Unbenannt')});
$('#rename').onclick = () => {
  const from = curPreset; let to = $('#pname').value.trim();
  if (!to || to === from) to = (prompt(tr('Neuer Name für "{name}":', {name: from}), from) || '').trim();
  if (to && to !== from) presetPost('/api/preset/rename', {from, to});
};
$('#del').onclick = () => { const n = $('#presets').value || $('#pname').value;
  if (n && confirm(tr('Preset "{name}" löschen?', {name: n}))) post('/api/preset/delete', {name: n}); };
$('#panic').onclick = () => post('/api/panic');

// --- Test-Klaviatur (Maus/Touch + Computertastatur) ---
let octave = 4; const held = new Set();
const noteOn = n => { if (held.has(n)) return; held.add(n); post('/api/note', {note:n, velocity:100, on:true});
                      const k = document.querySelector(`.key[data-n="${n}"]`); if (k) k.classList.add('down'); };
// keepalive: das Note-Off kommt auch an, wenn die Seite gerade geschlossen wird (pagehide)
const noteOff = n => { if (!held.delete(n)) return;
                       fetch('/api/note', {method:'POST', headers:{'Content-Type':'application/json'}, keepalive:true,
                                           body: JSON.stringify({note:n, on:false})}).catch(() => {});
                       const k = document.querySelector(`.key[data-n="${n}"]`); if (k) k.classList.remove('down'); };
// Fenster verliert den Fokus (z.B. Windows-Benachrichtigung): das keyup kommt nie an, sonst haengt die Note
const releaseAll = () => { keyNotes.clear(); [...held].forEach(noteOff); };
window.addEventListener('blur', releaseAll);
window.addEventListener('pagehide', releaseAll);
document.addEventListener('visibilitychange', () => { if (document.hidden) releaseAll(); });
function buildKb() {
  const kb = $('#kb'); kb.innerHTML = ''; $('#octlbl').textContent = 'C' + octave;
  const start = 12 * (octave + 1), whites = [0,2,4,5,7,9,11], W = 100 / 15;
  let wi = 0;
  for (let i = 0; i < 25; i++) {
    const n = start + i, pc = i % 12, white = whites.includes(pc);
    const k = document.createElement('div'); k.className = 'key ' + (white ? 'w' : 'b'); k.dataset.n = n;
    if (white) { k.style.left = (wi * W) + '%'; k.style.width = W + '%'; wi++; }
    else { k.style.left = (wi * W - W * 0.3) + '%'; k.style.width = (W * 0.6) + '%'; }
    k.onpointerdown = e => { k.setPointerCapture(e.pointerId); noteOn(n); };
    k.onpointerup = k.onpointercancel = () => noteOff(n);
    kb.appendChild(k);
  }
}
const keymap = 'awsedftgzhujkol';   // deutsches Layout (Z statt Y)
const keyNotes = new Map();         // Taste -> gespielte Note (Oktave waehrend des Haltens gewechselt: trotzdem aus)
document.addEventListener('keydown', e => {
  if (e.repeat || e.target.tagName === 'INPUT' && e.target.type !== 'range') return;
  const k = e.key.toLowerCase(), i = keymap.indexOf(k);
  if (i >= 0 && !keyNotes.has(k)) { const n = 12 * (octave + 1) + i; keyNotes.set(k, n); noteOn(n); }
});
document.addEventListener('keyup', e => {
  const k = e.key.toLowerCase(), n = keyNotes.get(k);
  if (n !== undefined) { keyNotes.delete(k); noteOff(n); }
});
$('#octdn').onclick = () => { if (octave > 1) { octave--; buildKb(); } };
$('#octup').onclick = () => { if (octave < 7) { octave++; buildKb(); } };
buildKb(); init();
