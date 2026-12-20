// Bluetooth-MIDI (btmidi.py): suchen, verbinden, trennen, vergessen. Zustand kommt per SSE "bluetooth".
// Klassisches Skript (kein Modul): alle Dateien teilen sich einen globalen Bereich,
// Reihenfolge siehe index.html.
function setBt(b) {
  const con = b.devices.filter(d => d.connected);
  $('#btsum').textContent = !b.available ? tr('kein Bluetooth')
    : !b.powered ? tr('Bluetooth ist aus')
    : con.length ? tr('verbunden: {names}', {names: con.map(d => d.name).join(', ')}) : tr('kein Gerät verbunden');
  $('#btstate').innerHTML = b.busy ? esc(tr(b.busy))
    : !b.available ? tr('Bluetooth einrichten, einmal am Pi ausführen: {cmd}', {cmd: `<code>${esc(b.setup_cmd)}</code>`})
    : !b.setup ? tr('Für kurze Latenz einmal am Pi ausführen: {cmd}', {cmd: `<code>${esc(b.setup_cmd)}</code>`})
    : '';
  $('#btscan').disabled = !!b.busy;              // ohne Adapter trotzdem klickbar: der Pi meldet den Grund
  if (b.last && !b.busy) { const m = $('#btmsg'); m.textContent = tr(b.last.msg); m.className = b.last.ok ? 'ok' : 'err'; }
  const list = $('#btlist'); list.innerHTML = '';
  for (const d of b.devices) {
    const row = document.createElement('div'); row.className = 'btdev';
    const st = d.connected ? tr('verbunden') : d.paired || d.trusted ? tr('gemerkt') : tr('gefunden');
    row.innerHTML = `<span>${esc(d.name)} <small>${d.midi ? 'MIDI · ' : ''}${esc(st)}${d.rssi != null && !d.connected ? ' · ' + d.rssi + ' dBm' : ''}</small></span>`;
    const btn = (text, url, ask) => { const x = document.createElement('button'); x.textContent = tr(text); x.disabled = !!b.busy;
      x.onclick = () => { if (!ask || confirm(tr(ask, {name: d.name}))) post(url, {address: d.address}); }; row.appendChild(x); };
    if (d.connected) btn('Trennen', '/api/bluetooth/disconnect');
    else btn('Verbinden', '/api/bluetooth/connect');
    if (d.paired || d.trusted) btn('Vergessen', '/api/bluetooth/forget',
      '„{name}“ vergessen? Es verbindet sich dann nicht mehr von selbst, zum Verbinden neu koppeln.');
    list.appendChild(row);
  }
  if (!b.devices.length && b.available) list.textContent = tr('noch keine Geräte: am Gerät Pairing starten, dann suchen');
}
const loadBt = () => fetch('/api/bluetooth').then(r => r.ok ? r.json() : null).then(b => b && setBt(b)).catch(() => {});
$('#bt').addEventListener('toggle', () => { if ($('#bt').open) loadBt(); });
$('#btscan').onclick = async () => {
  const r = await post('/api/bluetooth/scan');
  if (!r.ok) { const m = $('#btmsg'); m.textContent = tr(r.error); m.className = 'err'; }
};
loadBt();
