// Mehrspur-Aufnahme (recorder.py): Knopf in der Kopfzeile, Liste mit Download und Löschen
// Klassisches Skript (kein Modul): alle Dateien teilen sich einen globalen Bereich,
// Reihenfolge siehe index.html.
let recSt = {on: false, sessions: []};
const recClock = s => { s = Math.floor(s || 0); const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, x = s % 60;
  return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + String(x).padStart(2, '0'); };
const gb = b => (b / 1024 ** 3).toFixed(1) + ' GB';
const mb = b => b >= 1024 ** 3 ? gb(b) : Math.max(1, Math.round(b / 1024 ** 2)) + ' MB';
function setRec(d) {
  if (d.live) Object.assign(recSt, d); else recSt = d;       // live: jede Sekunde nur Laufzeit, ohne Liste
  const on = !!recSt.on, b = $('#recbtn'), g = $('#recgo');
  b.className = g.className = on ? 'on' : '';
  b.textContent = on ? '■ ' + recClock(recSt.seconds) : '⏺ ' + tr('Aufnahme');
  g.textContent = on ? '■ ' + tr('Aufnahme stoppen') : '⏺ ' + tr('Aufnahme starten');
  b.disabled = g.disabled = false;
  $('#recstate').textContent = on ? tr('{t}, {n} Spuren', {t: recClock(recSt.seconds), n: recSt.tracks}) : '';
  if (recSt.free !== undefined) $('#recsum').textContent = tr('{free} frei (ca. {h} h Aufnahme)',
    {free: gb(recSt.free), h: (recSt.free_minutes / 60).toFixed(1)});
  const m = $('#recmsg');
  m.className = recSt.error ? 'legend err' : 'legend';
  m.textContent = recSt.error ? tr(recSt.error) : on && recSt.lost ? tr('{s} s fehlen in der Aufnahme (Karte zu langsam)', {s: recSt.lost}) : '';
  if (d.live) return;
  const list = $('#reclist'); list.innerHTML = '';
  if (!recSt.sessions.length) { list.innerHTML = `<p class="legend">${esc(tr('Noch keine Aufnahmen'))}</p>`; return; }
  for (const s of recSt.sessions) {
    const el = document.createElement('div'); el.className = 'rs';
    const n = encodeURIComponent(s.name);
    el.innerHTML = `<div class="top"><b>${esc(s.name.replace('_', ' '))}</b>`
      + `<span class="legend" style="margin:0">${esc(s.running ? tr('läuft ...') : recClock(s.seconds) + ' · ' + mb(s.size))}</span>`
      + (s.running ? '' : `<a class="zip" href="/rec/${n}.zip" download>${esc(tr('ZIP laden'))}</a><button class="del">${esc(tr('Löschen'))}</button>`)
      + `</div><div class="files">` + (s.running ? '' : s.files.map(f =>
        `<a href="/rec/${n}/${encodeURIComponent(f.name)}" download>${esc(f.name.slice(s.name.length + 1))}</a>`).join('')) + '</div>';
    const del = el.querySelector('.del');
    if (del) del.onclick = async () => {
      if (!confirm(tr('Aufnahme "{name}" löschen ({size})? Das geht nicht rückgängig.', {name: s.name, size: mb(s.size)}))) return;
      del.disabled = true;
      const r = await post('/api/rec/delete', {name: s.name}).catch(() => null);
      if (r && r.sessions) setRec(r); else loadRec();
    };
    list.appendChild(el);
  }
}
const loadRec = () => fetch('/api/rec').then(r => r.json()).then(setRec).catch(() => {});
async function recToggle() {
  $('#recbtn').disabled = $('#recgo').disabled = true;
  const r = await post(recSt.on ? '/api/rec/stop' : '/api/rec/start').catch(() => null);
  if (r && r.sessions) setRec(r); else loadRec();
}
$('#recbtn').onclick = $('#recgo').onclick = recToggle;
$('#rec').addEventListener('toggle', () => { if ($('#rec').open) loadRec(); });
loadRec();
