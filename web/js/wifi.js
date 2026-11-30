// WLAN
// Klassisches Skript (kein Modul): alle Dateien teilen sich einen globalen Bereich,
// Reihenfolge siehe index.html.
// --- WLAN ---
const esc = t => String(t).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
function setWifi(w) {
  const sum = !w.available ? tr('kein WLAN-Gerät') : w.mode === 'hotspot' ? tr('Hotspot aktiv ({ip})', {ip: w.ip || '10.42.0.1'})
    : w.mode === 'client' ? tr('verbunden mit {name}', {name: w.connection}) + (w.ip ? ' · ' + w.ip : '')
    : w.mode === 'connecting' ? tr('verbinde ...') : tr('nicht verbunden');
  $('#wifisum').textContent = sum;
  $('#wifistate').innerHTML = w.busy ? esc(tr(w.busy))
    : !w.setup ? tr('WLAN-Setup ist noch nicht installiert: {cmd}', {cmd: '<code>sudo bash /home/pynth/pynth/deploy/install-wifi.sh</code>'})
    : '';
  for (const b of ['#wifiscan', '#wifihs', '#wifigo', '#wifiknown', '#wifirescan']) $(b).disabled = !!w.busy || !w.setup;
  const hs = w.mode === 'hotspot';
  $('#wifiknown').hidden = $('#wifirescan').hidden = !hs; $('#wifihs').hidden = hs;
  $('#wifiscan').textContent = tr(hs ? 'Liste zeigen' : 'WLANs suchen');
  if (hs && $('#wifi').open && !wifiListed && !w.busy) showWifiList();   // im Hotspot gleich die Liste zeigen
  if (w.last && !w.busy) { const m = $('#wifimsg'); m.textContent = tr(w.last.msg); m.className = w.last.ok ? 'ok' : 'err'; }
  $('#hspwgo').disabled = !!w.busy || !w.setup;
  wifiMode = w.mode;
  if ($('#wifi').open && !w.busy && w.setup) loadHotspot();
}
// --- Hotspot-Passwort (#67): Name, Passwort und Grenzen kommen vom Server ---
let wifiMode = null, hsLimits = {min: 8, max: 63};
const loadHotspot = () => fetch('/api/wifi/hotspot').then(r => r.json()).then(h => {
  hsLimits = h; $('#hspw').maxLength = h.max;
  $('#hsinfo').innerHTML = h.ok ? tr('Hotspot „{ssid}“, Passwort: {pw}', {ssid: esc(h.ssid), pw: `<code>${esc(h.password)}</code>`})
    : esc(tr(h.error));
}).catch(() => {});
$('#hspwgo').onclick = async () => {
  const password = $('#hspw').value, m = $('#hspwmsg');
  if (password.length < hsLimits.min || password.length > hsLimits.max) {
    m.textContent = tr('Passwort muss {min} bis {max} Zeichen haben', {min: hsLimits.min, max: hsLimits.max}); m.className = 'err'; return; }
  if (wifiMode === 'hotspot' && !confirm(tr('Du bist wahrscheinlich über den Hotspot hier. Der Hotspot startet mit dem neuen '
    + 'Passwort neu, die Verbindung reißt kurz ab: danach am Tablet das WLAN „{ssid}“ mit dem neuen Passwort verbinden. Weiter?', {ssid: hsLimits.ssid || 'pynth'}))) return;
  const r = await post('/api/wifi/hotspot/password', {password});
  m.className = r.ok ? '' : 'err';
  const done = wifiMode === 'hotspot' ? tr('Hotspot startet mit dem neuen Passwort neu. Tablet neu verbinden, dann Seite neu laden.')
    : tr('Gespeichert. Gilt ab dem nächsten Hotspot-Start.');
  m.textContent = r.ok ? done : tr(r.error);
  if (r.ok) $('#hspw').value = '';
};
let wifiListed = false;
const loadWifi = () => fetch('/api/wifi').then(r => r.json()).then(setWifi).catch(() => {});
$('#wifi').addEventListener('toggle', () => {
  if ($('#wifi').open) loadWifi(); });
$('#wifiscan').onclick = () => showWifiList();
async function showWifiList() {
  wifiListed = true;
  const list = $('#wifilist'), m = $('#wifimsg');
  list.textContent = tr('suche ...'); m.textContent = ''; m.className = '';
  const r = await post('/api/wifi/scan');
  list.innerHTML = '';
  if (!r.ok) { m.textContent = tr(r.error); m.className = 'err'; return; }
  if (r.cached) m.textContent = tr('Im Hotspot kann der Pi nicht gleichzeitig suchen: das ist die Liste von vor dem Hotspot. '
    + '„Neu suchen“ schaltet den Hotspot dafür ca. 20 s aus, danach Seite neu laden. Fehlt dein Netz, Namen unten eintippen.');
  if (!r.networks.length) list.textContent = tr('keine WLANs gefunden');
  for (const n of r.networks) {
    const b = document.createElement('button');
    b.innerHTML = `<span>${esc(n.ssid)}${n.known ? ` <small>${tr('gespeichert')}</small>` : ''}</span>`
      + `<small>${n.signal == null ? tr('nicht in der Liste') : (n.secure ? '🔒 ' : '') + n.signal + '%'}</small>`;
    b.onclick = () => { for (const x of list.children) x.classList.remove('sel'); b.classList.add('sel');
      $('#wifissid').value = n.ssid; $('#wifipw').value = '';
      $('#wifipw').placeholder = tr(n.known ? 'Passwort (leer = gespeichertes)' : n.secure ? 'Passwort' : 'offen, kein Passwort');
      $('#wifipw').focus(); };
    list.appendChild(b);
  }
}
$('#wifigo').onclick = async () => {
  const ssid = $('#wifissid').value.trim(), password = $('#wifipw').value, m = $('#wifimsg');
  if (!ssid) { m.textContent = tr('Bitte ein WLAN wählen oder den Namen eintippen'); m.className = 'err'; return; }
  if (password && password.length < 8) { m.textContent = tr('WLAN-Passwörter haben mindestens 8 Zeichen'); m.className = 'err'; return; }
  const r = await post('/api/wifi/connect', {ssid, password});
  m.className = r.ok ? '' : 'err';
  m.textContent = r.ok ? tr('Verbinde mit {ssid} ... Falls du über den Hotspot hier bist, reißt die Verbindung jetzt ab: '
    + 'Tablet ins WLAN „{ssid}“ und http://pynth.local öffnen.', {ssid}) : tr(r.error);
  $('#wifipw').value = '';
};
$('#wifihs').onclick = () => { if (confirm(tr('Hotspot starten? Die aktuelle WLAN-Verbindung des Pi wird getrennt.'))) post('/api/wifi/hotspot'); };
$('#wifiknown').onclick = async () => {
  if (!confirm(tr('Hotspot ausschalten und ein bekanntes WLAN suchen? Findet der Pi keins, ist der Hotspot nach ca. 1 Minute wieder da.'))) return;
  await post('/api/wifi/known');
  const m = $('#wifimsg'); m.className = '';
  m.textContent = tr('Hotspot geht aus. Findet der Pi ein bekanntes WLAN, Tablet ins gleiche WLAN und http://pynth.local öffnen. '
    + 'Sonst ist der Hotspot in ca. 1 Minute wieder da.');
};
$('#wifirescan').onclick = async () => {
  await post('/api/wifi/rescan');
  const m = $('#wifimsg'); m.className = '';
  m.textContent = tr('Hotspot ist ca. 20 s aus. Danach verbindet sich das Tablet meist von selbst wieder, dann Seite neu laden.');
};
loadWifi();
