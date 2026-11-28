// System: Ausschalten, Neustart, Update, Diagnose
// Klassisches Skript (kein Modul): alle Dateien teilen sich einen globalen Bereich,
// Reihenfolge siehe index.html.
// --- System: Ausschalten / Neustart ---
function showSystem(d) {
  const o = $('#sysoverlay'); o.hidden = false; o.textContent = d.msg;
}
const SETUP_CMD = '<code>sudo bash /home/pynth/pynth/deploy/install-system.sh</code>';
function setSys(st) {
  $('#sysstate').innerHTML = st.setup ? '' : 'Noch nicht eingerichtet, einmal am Pi ausführen: ' + SETUP_CMD;
  $('#sysoff').disabled = $('#sysreboot').disabled = !st.setup || !!st.busy;
  const u = st.update_setup || {}, miss = [];
  if (!u.git) miss.push('kein Git-Checkout');
  if (!u.restart) miss.push('Neustart-Regel fehlt');
  if (!u.pin) miss.push('keine PIN gesetzt');
  $('#updstate').innerHTML = miss.length ? `Noch nicht bereit (${miss.join(', ')}). Einmal am Pi ausführen: ${SETUP_CMD}` : '';
  $('#updgo').disabled = !!miss.length || !!st.busy;
  if (st.update_log && st.update_log.length && !$('#updlog').textContent) $('#updlog').textContent = st.update_log.join('\n');
}
function showUpdate(d) {
  const l = $('#updlog');
  l.textContent = d.log.join('\n'); l.className = d.state === 'error' ? 'err' : ''; l.scrollTop = l.scrollHeight;
  $('#updgo').disabled = d.state === 'running' || d.state === 'restarting';
  if (d.state === 'restarting') $('#status').textContent = 'Pynth startet neu ...';
}
$('#updform').onsubmit = async e => {
  e.preventDefault();
  const pin = $('#updpin').value, m = $('#updlog');
  if (!pin) { $('#updpin').focus(); return; }
  $('#updgo').disabled = true; m.className = ''; m.textContent = 'prüfe PIN ...';
  const r = await post('/api/system/update', {pin}).catch(() => ({ok: false, error: 'keine Verbindung'}));
  $('#updpin').value = '';
  if (!r.ok) { m.className = 'err'; m.textContent = r.error; $('#updgo').disabled = false; }
};
const loadSys = () => fetch('/api/system').then(r => r.json()).then(setSys).catch(() => {});
let diagTimer = null;
async function loadDiag() {
  const t0 = performance.now();
  let d; try { d = await (await fetch('/api/diag')).json(); } catch (e) { $('#diag').textContent = 'Pi antwortet nicht'; return; }
  const ping = performance.now() - t0, L = [];
  if (d.cpu_pynth === undefined) L.push('Pi: noch keine Messung (2 s warten)');
  else {
    L.push(`Pi:      CPU pynth ${d.cpu_pynth}% (max ${d.cpu_cores * 100}%)` + (d.cpu_total !== undefined ? `, Pi gesamt ${d.cpu_total}%` : ''));
    L.push(`Audio:   Last ${d.audio_load}%, Spitze ${d.audio_peak}%, Underruns ${d.underruns}`);
    L.push(`Python:  Verzögerung ${d.lag_ms} ms, max ${d.lag_max_ms} ms` + (d.lag_max_ms > 50 ? '  ← Pi zu langsam für die UI' : ''));
    const hw = [d.temp_c !== undefined ? `${d.temp_c} °C` : '', d.mhz ? `${d.mhz} MHz` : '',
                d.throttled ? 'GEDROSSELT' : '', d.undervolt ? 'UNTERSPANNUNG (Netzteil)' : ''].filter(x => x);
    if (hw.length) L.push('Hardware: ' + hw.join(', '));
    L.push(`Offene Browser-Verbindungen: ${d.clients}` + (d.clients > 2 ? '  ← alte Tabs schließen' : ''));
  }
  const avg = bdiag.n ? bdiag.rtt / bdiag.n : 0;
  L.push(`Browser: Ping ${ping.toFixed(0)} ms, Regler-Anfragen ${avg.toFixed(0)} ms (max ${bdiag.rttMax.toFixed(0)} ms), `
    + `Hänger ${Math.max(0, bdiag.stall).toFixed(0)} ms` + (bdiag.stall > 100 ? '  ← Browser/Gerät überlastet' : ''));
  Object.assign(bdiag, {rtt: 0, rttMax: 0, n: 0, stall: 0});
  $('#diag').textContent = L.join('\n');
}
$('#sys').addEventListener('toggle', () => {
  clearInterval(diagTimer); diagTimer = null;
  if ($('#sys').open) { loadSys(); loadDiag(); diagTimer = setInterval(loadDiag, 2000); } });
async function sysPower(cmd, question) {
  if (!confirm(question)) return;
  const m = $('#sysmsg'); m.className = ''; m.textContent = '...';
  const r = await post('/api/system/' + cmd).catch(() => ({ok: false, error: 'keine Verbindung'}));
  if (r.ok) { m.textContent = ''; showSystem(r); } else { m.className = 'err'; m.textContent = r.error; }
}
$('#sysoff').onclick = () => sysPower('poweroff', 'Pi jetzt ausschalten? Der aktuelle Sound wird vorher gesichert.');
$('#sysreboot').onclick = () => sysPower('reboot', 'Pi jetzt neu starten? Der aktuelle Sound wird vorher gesichert.');
