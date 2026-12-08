// Controller-Baenke, Pads, Mod-Rad, Looper-Tasten anlernen
// Klassisches Skript (kein Modul): alle Dateien teilen sich einen globalen Bereich,
// Reihenfolge siehe index.html.
// --- Controller-Baenke ---
const specLabel = s => { if (!s) return '–'; const [k, ch, n] = s.split(':');
  return ({cc: 'CC ', note: 'Note ', pc: 'PC '}[k] || k + ' ') + n + (ch === '*' ? '' : ` / K${ch}`); };
function paramOptions(sel, current) {
  sel.innerHTML = `<option value="">${tr('(frei)')}</option>`;
  let grp = null, og = null;
  for (const p of Object.values(schema)) {
    if (p.group !== grp) { grp = p.group; og = document.createElement('optgroup');
      og.label = (window.groupLabels || {})[grp] || grp; sel.appendChild(og); }
    const o = document.createElement('option'); o.value = p.id; o.textContent = tr(p.label); og.appendChild(o);
  }
  sel.value = current || '';
}
function buildCtrl() {
  if (!ctrl) return;
  $('#ctrl').hidden = false; $('#bankpill').hidden = false;
  const bank = ctrl.banks[ctrl.bank];
  const bankLabel = (b, i) => `Bank ${i + 1}` + (b.name ? ` · ${b.name}` : '')
    + ` (${b.params.filter(Boolean).length}/8)`;
  const pill = $('#bankpill'), txt = bankLabel(bank, ctrl.bank);
  document.documentElement.style.setProperty('--bank', `var(--b${ctrl.bank})`);
  document.documentElement.style.setProperty('--bp', `var(--b${ctrl.bank}p)`);
  if (pill.textContent && pill.textContent !== txt) { pill.classList.remove('flash'); void pill.offsetWidth; pill.classList.add('flash'); }
  pill.textContent = txt;
  const bb = $('#banks'); bb.innerHTML = '';
  ctrl.banks.forEach((b, i) => {
    const x = document.createElement('button'); x.textContent = bankLabel(b, i);
    x.classList.toggle('on', i === ctrl.bank); x.onclick = () => post('/api/ctrl/bank', {bank: i});
    bb.appendChild(x);
  });
  const bn = $('#bankname');
  if (document.activeElement !== bn || bn.dataset.bank !== String(ctrl.bank)) { bn.value = bank.name || ''; bn.dataset.bank = ctrl.bank; }
  const kb = $('#knobs'); kb.innerHTML = '';
  bank.params.forEach((pid, i) => {
    const d = document.createElement('div'); d.className = 'knob';
    const picked = ctrl.picked[i];
    d.innerHTML = `<div class="top"><span>Knob ${i + 1} <small>${specLabel(ctrl.knobs[i])}</small></span>`
      + (pid && ctrl.takeover === 'pickup' ? `<span class="pick ${picked ? 'ok' : 'no'}" title="${tr(picked ? 'Knob hat den Wert abgeholt'
          : 'Soft-Takeover: Knob über den aktuellen Wert drehen, dann greift er')}">${tr(picked ? '● greift' : '○ abholen')}</span>` : '')
      + `</div><select></select><div class="kv"></div>`;
    const sel = d.querySelector('select'); paramOptions(sel, pid);
    sel.onchange = () => post('/api/ctrl/assign', {bank: ctrl.bank, knob: i, id: sel.value || null});
    d.querySelector('.kv').dataset.pid = pid || '';
    kb.appendChild(d);
  });
  refreshKnobVals();
  buildTransport();
  emit('ctrl');
  const slots = (el, kind, list) => { el.innerHTML = `<span>${kind === 'knob' ? 'Knobs' : 'Pads'}:</span>`;
    list.forEach((s, i) => { const b = document.createElement('button');
      const armed = ctrl.learn && ctrl.learn[0] === kind && ctrl.learn[1] === i;
      b.className = 'slot' + (armed ? ' armed' : '') + (s ? '' : ' unset');
      b.textContent = `${kind === 'knob' ? 'K' : 'P'}${i + 1}: ${specLabel(s)}`;
      b.onclick = () => post('/api/ctrl/learn', armed ? {slot: null} : {slot: kind, index: i});
      b.oncontextmenu = e => { e.preventDefault(); post('/api/ctrl/clear', {slot: kind, index: i}); };
      el.appendChild(b); }); };
  slots($('#knobslots'), 'knob', ctrl.knobs); slots($('#padslots'), 'pad', ctrl.pads);
  { const el = $('#nextslot'), armed = ctrl.learn && ctrl.learn[0] === 'next', nb = ctrl.next_bank || [];
    el.innerHTML = `<span title="${tr('Jeder Druck schaltet zur nächsten Bank (1→2→3→4→1). Für Pads, die alle dasselbe senden.')}">${tr('Weiter-Taste:')}</span>`;
    const b = document.createElement('button');
    b.className = 'slot' + (armed ? ' armed' : '') + (nb.length ? '' : ' unset');
    b.textContent = nb.length ? nb.map(specLabel).join(' / ') : '–';
    b.title = tr('Klicken und Taste/Pad drücken zum Anlernen, Rechtsklick = aus');
    b.onclick = () => post('/api/ctrl/learn', armed ? {slot: null} : {slot: 'next'});
    b.oncontextmenu = e => { e.preventDefault(); post('/api/ctrl/clear', {slot: 'next', index: 0}); };
    el.appendChild(b); }
  const l = ctrl.learn;
  $('#learnhint').textContent = l && l[0] === 'transport' ? '' : l ? (l[0] === 'knob' ? tr('Jetzt Knob {n} drehen ...', {n: l[1] + 1}) : l[0] === 'next' ? tr('Jetzt die Weiter-Taste drücken ...') : tr('Jetzt Pad {n} drücken ...', {n: l[1] + 1})) : '';
  $('#wizard').textContent = tr(l ? 'Abbrechen' : 'Einrichten');
  $('#wizard').onclick = () => post('/api/ctrl/learn', l ? {slot: null} : {slot: 'knob', index: 0, wizard: true});
  if (l && l[0] !== 'transport') $('#setup').open = true;
  paramOptions($('#modwheel'), ctrl.modwheel.param);
  $('#modwheel').onchange = e => post('/api/ctrl/modwheel', {id: e.target.value || null});
  $('#takeover').value = ctrl.takeover || 'jump';
  $('#takeover').onchange = e => post('/api/ctrl/takeover', {mode: e.target.value});
  // aktive Bank in den Bereichen markieren
  for (const [id, e] of Object.entries(ui)) {
    const k = bank.params.indexOf(id), row = e.learn.parentElement;
    row.classList.toggle('inbank', k >= 0);
    const lab = row.querySelector('label'); const old = lab.querySelector('.badge'); if (old) old.remove();
    if (k >= 0) { const b = document.createElement('span'); b.className = 'badge'; b.textContent = 'K' + (k + 1); lab.appendChild(b); }
  }
}
function refreshKnobVals() {
  for (const el of document.querySelectorAll('#knobs .kv')) {
    const pid = el.dataset.pid; el.textContent = pid && schema[pid] ? fmt(schema[pid], values[pid]) : '';
  }
}
// Looper-Tasten am Controller anlernen (Record/Stop/Play/Takt +/-)
function buildTransport() {
  const el = $('#tpslots'); if (!ctrl || !ctrl.transport) return;
  el.innerHTML = '';
  ctrl.transport_labels.forEach((name, i) => {
    const s = ctrl.transport[i], armed = ctrl.learn && ctrl.learn[0] === 'transport' && ctrl.learn[1] === i;
    const b = document.createElement('button');
    b.className = 'slot' + (armed ? ' armed' : '') + (s ? '' : ' unset');
    b.textContent = armed ? tr('{name}: Taste drücken ...', {name: tr(name)}) : `${tr(name)}: ${specLabel(s)}`;
    b.onclick = () => post('/api/ctrl/learn', armed ? {slot: null} : {slot: 'transport', index: i});
    b.oncontextmenu = e => { e.preventDefault(); post('/api/ctrl/clear', {slot: 'transport', index: i}); };
    el.appendChild(b);
  });
}
hook('build', buildCtrl);
hook('param', id => { if (ctrl && ctrl.banks[ctrl.bank].params.includes(id)) refreshKnobVals(); });
