// System: Ausschalten, Neustart, Update, Diagnose
// Klassisches Skript (kein Modul): alle Dateien teilen sich einen globalen Bereich,
// Reihenfolge siehe index.html.
// --- System: Ausschalten / Neustart ---
function showSystem(d) {
  const o = $('#sysoverlay'); o.hidden = false; o.textContent = tr(d.msg);
}
// Akku (battery.py): Ladestand in der Kopfzeile (auch Live-Ansicht) und in der System-Karte
function setBattery(b) {
  const el = $('#batt'); el.hidden = !b;
  if (!b) { $('#sysbatt').textContent = ''; return; }
  const state = b.charging ? tr('lädt') : b.plugged ? tr('am Netzteil') : '';
  const text = [tr('Akku: {percent} %', {percent: b.percent}), `${b.volts.toFixed(2)} V`, state].filter(x => x).join(', ');
  el.textContent = `${b.plugged ? '⚡' : '🔋'} ${b.percent} %`;
  el.className = (b.low ? 'low' : '') + (b.empty ? ' empty' : '');
  el.title = b.empty ? tr('Akku fast leer: Netzteil anstecken, sonst fährt der Pi gleich herunter.') : text;
  $('#sysbatt').textContent = text;
}
function setSys(st) {
  const v = st.version || {};
  $('#sysver').textContent = !v.rev ? '' : tr('Läuft: Stand {rev} vom {date}', {rev: v.rev,
      date: new Date(v.date).toLocaleString(LANG === 'de' ? 'de-DE' : 'en-GB', {dateStyle: 'medium', timeStyle: 'short'})})
    + (v.pr ? tr(' (PR #{n})', {n: v.pr}) : '') + (v.rolled_back ? tr(', nach fehlgeschlagenem Update zurückgesetzt') : '');
  const n = st.network || {}, KIND = {lan: 'LAN', wlan: 'WLAN', hotspot: 'Hotspot'};
  $('#sysnet').textContent = !(n.ips && n.ips.length) ? (n.host ? tr('Adresse: kein Netz') : '')
    : tr('Adresse: {list}', {list: n.ips.map(a => `${a.ip} (${KIND[a.kind] ? tr(KIND[a.kind]) : a.iface})`).join(', ')})
      + (n.host ? `, http://${n.host}.local` : '');
  const SETUP_CMD = `<code>${esc(st.setup_cmd || '')}</code>`;   // echter Pfad vom Pi (#108)
  $('#sysstate').innerHTML = st.setup ? '' : tr('Noch nicht eingerichtet, einmal am Pi ausführen: {cmd}', {cmd: SETUP_CMD});
  $('#sysoff').disabled = $('#sysreboot').disabled = !st.setup || !!st.busy;
  const u = st.update_setup || {}, miss = [];
  if (!u.git) miss.push(tr('kein Git-Checkout'));
  if (!u.restart) miss.push(tr('Neustart-Regel fehlt'));
  if (!u.pin) miss.push(tr('keine PIN gesetzt'));
  $('#updstate').innerHTML = miss.length ? tr('Noch nicht bereit ({list}). Einmal am Pi ausführen: {cmd}', {list: miss.join(', '), cmd: SETUP_CMD}) : '';
  $('#updgo').disabled = !!miss.length || !!st.busy;
  if (st.update_log && st.update_log.length && !$('#updlog').textContent) {
    $('#updlog').textContent = trLog(st.update_log); $('#updlog').className = st.update_state === 'error' ? 'err' : '';
  }
}
function showUpdate(d) {
  const l = $('#updlog');
  l.textContent = trLog(d.log); l.className = d.state === 'error' ? 'err' : ''; l.scrollTop = l.scrollHeight;
  $('#updgo').disabled = d.state === 'running' || d.state === 'restarting';
  if (d.state === 'restarting') $('#status').textContent = tr('Pynth startet neu ...');
}
$('#updform').onsubmit = async e => {
  e.preventDefault();
  const pin = $('#updpin').value, m = $('#updlog');
  if (!pin) { $('#updpin').focus(); return; }
  $('#updgo').disabled = true; m.className = ''; m.textContent = tr('prüfe PIN ...');
  const r = await post('/api/system/update', {pin}).catch(() => ({ok: false, error: 'keine Verbindung'}));
  $('#updpin').value = '';
  if (!r.ok) { m.className = 'err'; m.textContent = tr(r.error); $('#updgo').disabled = false; }
};
const trLog = log => log.map(l => typeof l === 'object' ? tr(l) : l.split('\n').map(tr).join('\n')).join('\n');   // Update-Meldungen vom Pi (Msg oder Git-Ausgabe)
const loadSys = () => fetch('/api/system').then(r => r.json()).then(setSys).catch(() => {});
let diagTimer = null;
async function loadDiag() {
  const t0 = performance.now();
  let d; try { d = await (await fetch('/api/diag')).json(); } catch (e) { $('#diag').textContent = tr('Pi antwortet nicht'); return; }
  const ping = performance.now() - t0, L = [];
  if (d.cpu_pynth === undefined) L.push(tr('Pi: noch keine Messung (2 s warten)'));
  else {
    L.push(tr('Pi:      CPU pynth {cpu}% (max {max}%)', {cpu: d.cpu_pynth, max: d.cpu_cores * 100})
      + (d.cpu_total !== undefined ? tr(', Pi gesamt {total}%', {total: d.cpu_total}) : ''));
    L.push(tr('Audio:   Last {load}%, Spitze {peak}%, Underruns {u}', {load: d.audio_load, peak: d.audio_peak, u: d.underruns}));
    L.push(tr('Python:  Verzögerung {lag} ms, max {max} ms', {lag: d.lag_ms, max: d.lag_max_ms})
      + (d.lag_max_ms > 50 ? tr('  ← Pi zu langsam für die UI') : ''));
    const hw = [d.temp_c !== undefined ? `${d.temp_c} °C` : '',
                d.mhz ? (d.mhz_max ? `${d.mhz} / ${d.mhz_max} MHz` : `${d.mhz} MHz`) : ''].filter(x => x);
    if (hw.length) L.push(tr('Hardware: {hw}', {hw: hw.join(', ')}));
    // Strom: Unterspannung (Netzteil/Powerbank zu schwach) und Drosselung, jetzt und seit dem Booten
    if (d.undervolt === undefined) L.push(tr('Strom:   nicht messbar'));
    else {
      const p = [];
      if (d.undervolt) p.push(tr('UNTERSPANNUNG jetzt'));
      else if (d.undervolt_ever) p.push(tr('Unterspannung seit dem Start'));
      if (d.throttled) p.push(tr('GEDROSSELT jetzt'));
      else if (d.throttled_ever) p.push(tr('war gedrosselt'));
      L.push(tr('Strom:   {p}', {p: p.length ? p.join(', ') : tr('ok')})
        + (d.undervolt || d.undervolt_ever ? tr('  ← Netzteil/Powerbank zu schwach (5 V, min. 2,5 A)') : ''));
    }
    L.push(tr('Offene Browser-Verbindungen: {n}', {n: d.clients}) + (d.clients > 2 ? tr('  ← alte Tabs schließen') : ''));
  }
  const avg = bdiag.n ? bdiag.rtt / bdiag.n : 0;
  L.push(tr('Browser: Ping {ping} ms, Regler-Anfragen {avg} ms (max {max} ms), Hänger {stall} ms',
         {ping: ping.toFixed(0), avg: avg.toFixed(0), max: bdiag.rttMax.toFixed(0), stall: Math.max(0, bdiag.stall).toFixed(0)})
    + (bdiag.stall > 100 ? tr('  ← Browser/Gerät überlastet') : ''));
  Object.assign(bdiag, {rtt: 0, rttMax: 0, n: 0, stall: 0});
  $('#diag').textContent = L.join('\n');
}
// --- Audio-Ausgang (audiodev.py): Liste und Wahl kommen vom Pi ---
function setAudio(a) {
  const sel = $('#audiodev'), devs = a.devices || [], m = $('#audiomsg');
  sel.innerHTML = '';
  const add = (v, t) => { const o = document.createElement('option'); o.value = v; o.textContent = t; sel.appendChild(o); };
  add('auto', a.auto ? tr('Automatisch ({name})', {name: a.auto}) : tr('Automatisch (Kopfhörer-Buchse)'));
  for (const d of devs) add(d.name, d.name);
  if (a.choice && a.choice !== 'auto' && !devs.some(d => d.name === a.choice)) add(a.choice, a.choice);
  sel.value = a.choice || 'auto';
  sel.disabled = $('#audioscan').disabled = !a.choice;            // ohne Audio (--no-audio)
  const mon = $('#audiomon'), on = new Set(a.monitor || []);        // Mithören, ein Häkchen je Eingang
  mon.innerHTML = ''; mon.hidden = !a.inputs;
  for (let i = 0; i < (a.inputs || 0); i++) {
    const l = document.createElement('label'), c = document.createElement('input');
    c.type = 'checkbox'; c.checked = on.has(i); c.dataset.input = i;
    c.onchange = () => audioDo('/api/audio/monitor',
      {inputs: [...mon.querySelectorAll('input:checked')].map(x => +x.dataset.input)});
    l.append(c, ' ' + tr('Eingang {n} mithören', {n: i + 1})); mon.appendChild(l);
  }
  m.className = a.error ? 'legend err' : 'legend';
  m.textContent = a.error ? tr(a.error) : a.current ? tr('Spielt über: {name}, {n} Kanäle', {name: a.current, n: a.channels}) : tr('Audio aus');
}
const loadAudio = () => fetch('/api/audio').then(r => r.json()).then(setAudio).catch(() => {});
async function audioDo(path, body) {
  $('#audiodev').disabled = $('#audioscan').disabled = true; $('#audiomsg').textContent = tr('schalte um ...');
  $('#audiomon').querySelectorAll('input').forEach(c => c.disabled = true);
  const r = await post(path, body).catch(() => null);
  if (r && r.devices) setAudio(r); else loadAudio();
}
$('#audiodev').onchange = () => audioDo('/api/audio/select', {device: $('#audiodev').value});
$('#audioscan').onclick = () => audioDo('/api/audio/rescan');
$('#sys').addEventListener('toggle', () => {
  clearInterval(diagTimer); diagTimer = null;
  if ($('#sys').open) { loadSys(); loadAudio(); loadDiag(); diagTimer = setInterval(loadDiag, 2000); } });
async function sysPower(cmd, question) {
  if (!confirm(tr(question))) return;
  const m = $('#sysmsg'); m.className = ''; m.textContent = '...';
  const r = await post('/api/system/' + cmd).catch(() => ({ok: false, error: 'keine Verbindung'}));
  if (r.ok) { m.textContent = ''; showSystem(r); } else { m.className = 'err'; m.textContent = tr(r.error); }
}
$('#sysoff').onclick = () => sysPower('poweroff', 'Pi jetzt ausschalten? Der aktuelle Sound wird vorher gesichert.');
$('#sysreboot').onclick = () => sysPower('reboot', 'Pi jetzt neu starten? Der aktuelle Sound wird vorher gesichert.');
