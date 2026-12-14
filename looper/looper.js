/*
 * Kinder-Looper fuer das alte iPad (iOS 12 Safari).
 *
 * Bewusst einfach gehalten, damit iOS 12 es kann:
 *  - webkitAudioContext als Rueckfall, kein AudioWorklet, sondern ein ScriptProcessorNode
 *  - kein ?. / ??, keine Module, nur var/function (Safari 12 kann ES2017, wir bleiben darunter)
 *  - Audio startet erst nach einem Tipp (touchend), sonst bleibt iOS stumm
 *
 * Ein einziger ScriptProcessor liest das Mikrofon UND spielt die Schleife.
 * So laufen Aufnahme und Wiedergabe auf demselben Sample-Zaehler, die Ebenen
 * bleiben genau uebereinander. Der Callback laeuft im Haupt-Thread (so ist
 * ScriptProcessor gebaut), deshalb braucht es keine Locks.
 */
(function () {
  'use strict';

  var BUF = 4096;            // Blockgroesse; kleiner knackt auf dem iPad Air 1 eher
  var MAX_LOOP_SEC = 45;     // laengste Schleife
  var MAX_LAYERS = 8;        // danach werden die zwei aeltesten zusammengelegt
  var PREROLL_SEC = 0.15;    // so viel vor dem ersten Ton bleibt erhalten
  var FADE_SEC = 0.004;      // kurzes Ein-/Ausblenden an der Nahtstelle

  // ---- Einstellungen (localStorage kann im privaten Modus fehlen) ----
  var settings = { thr: 8, latMs: -1, monitor: false };
  try {
    var saved = JSON.parse(window.localStorage.getItem('looper') || '{}');
    for (var k in saved) { if (saved.hasOwnProperty(k)) { settings[k] = saved[k]; } }
  } catch (e) { /* egal */ }
  function saveSettings() {
    try { window.localStorage.setItem('looper', JSON.stringify(settings)); } catch (e) { /* egal */ }
  }

  // ---- Zustand ----
  // empty -> armed (wartet auf ersten Ton) -> recording -> playing <-> dub ; playing/dub -> stopped
  var ctx = null, proc = null, source = null, stream = null;
  var sr = 44100;
  var state = 'empty';
  var layers = [];           // Float32Array je Ebene
  var mix = null;            // Summe aller Ebenen, wird abgespielt
  var len = 0;               // Schleifenlaenge in Samples
  var pos = 0;               // Abspielposition
  var dubLayer = null;       // Ebene, in die gerade dazu gespielt wird
  var chunks = [], recLen = 0, closeAt = -1, stopAfterClose = false;
  var preroll = null, preW = 0, preFull = false;
  var peak = 0, peakHold = 0;

  function latSamples() {
    var ms = settings.latMs >= 0 ? settings.latMs : defaultLatMs();
    return Math.round(ms * sr / 1000);
  }
  function defaultLatMs() {
    // Eingang und Ausgang je ein Block Verzoegerung, dazu etwas Hardware
    return Math.round(2 * BUF / sr * 1000 + 30);
  }

  // ---- Audio-Callback ----
  function onAudio(e) {
    var inp = e.inputBuffer.getChannelData(0);
    var outL = e.outputBuffer.getChannelData(0);
    var outR = e.outputBuffer.numberOfChannels > 1 ? e.outputBuffer.getChannelData(1) : null;
    var n = inp.length, i, p = 0, v;

    for (i = 0; i < n; i++) { v = inp[i] < 0 ? -inp[i] : inp[i]; if (v > p) { p = v; } }
    peak = p;

    if (state === 'armed') {
      if (p >= settings.thr / 100) {
        startRecording(inp);
      } else {
        pushPreroll(inp);
      }
    } else if (state === 'recording') {
      chunks.push(new Float32Array(inp));
      recLen += n;
      if ((closeAt >= 0 && recLen >= closeAt) || recLen >= MAX_LOOP_SEC * sr) {
        closeLoop();
      }
    }

    var playing = (state === 'playing' || state === 'dub') && len > 0;
    var mon = settings.monitor ? 1 : 0;
    var lat = latSamples() % (len || 1);
    for (i = 0; i < n; i++) {
      v = mon * inp[i];
      if (playing) {
        if (state === 'dub') {
          // Was jetzt ankommt, hat das Kind zu einer frueheren Stelle gespielt
          var w = pos - lat; if (w < 0) { w += len; }
          dubLayer[w] += inp[i];
          mix[w] += inp[i];
        }
        v += mix[pos];
        pos++; if (pos >= len) { pos = 0; }
      }
      if (v > 1) { v = 1; } else if (v < -1) { v = -1; }
      outL[i] = v;
      if (outR) { outR[i] = v; }
    }
  }

  function pushPreroll(inp) {
    for (var i = 0; i < inp.length; i++) {
      preroll[preW] = inp[i];
      preW++; if (preW >= preroll.length) { preW = 0; preFull = true; }
    }
  }

  function startRecording(inp) {
    chunks = []; recLen = 0; closeAt = -1; stopAfterClose = false;
    // Vorlauf in richtiger Reihenfolge davor haengen, damit der Anschlag nicht fehlt
    var pre = preFull ? new Float32Array(preroll.length) : new Float32Array(preW);
    if (preFull) {
      pre.set(preroll.subarray(preW), 0);
      pre.set(preroll.subarray(0, preW), preroll.length - preW);
    } else {
      pre.set(preroll.subarray(0, preW), 0);
    }
    if (pre.length) { chunks.push(pre); recLen += pre.length; }
    chunks.push(new Float32Array(inp)); recLen += inp.length;
    state = 'recording';
  }

  function requestClose(stopAfter) {
    // Der Tipp kommt spaeter an als der Ton im Eingang: etwa eine halbe
    // Umlaufverzoegerung noch weiter aufnehmen, dann schliessen.
    if (closeAt < 0) {
      closeAt = recLen + Math.round(latSamples() / 2);
      stopAfterClose = !!stopAfter;
    }
  }

  function closeLoop() {
    var total = closeAt >= 0 ? Math.min(closeAt, recLen) : recLen;
    var buf = new Float32Array(total), off = 0, c, take;
    for (var j = 0; j < chunks.length && off < total; j++) {
      c = chunks[j]; take = Math.min(c.length, total - off);
      buf.set(take === c.length ? c : c.subarray(0, take), off); off += take;
    }
    var f = Math.min(Math.round(FADE_SEC * sr), total >> 2);
    for (var i = 0; i < f; i++) { buf[i] *= i / f; buf[total - 1 - i] *= i / f; }
    chunks = []; recLen = 0; closeAt = -1;
    len = total; layers = [buf]; mix = new Float32Array(buf); pos = 0;
    state = stopAfterClose ? 'stopped' : 'playing';
  }

  function startDub() {
    if (layers.length >= MAX_LAYERS) {
      // die zwei aeltesten zusammenlegen; die erste Ebene ist ohnehin nicht rueckgaengig zu machen
      var a = layers[0], b = layers[1];
      for (var i = 0; i < len; i++) { a[i] += b[i]; }
      layers.splice(1, 1);
    }
    dubLayer = new Float32Array(len);
    state = 'dub';
  }

  function endDub() {
    var p = 0;
    for (var i = 0; i < len; i++) { var v = dubLayer[i] < 0 ? -dubLayer[i] : dubLayer[i]; if (v > p) { p = v; } }
    if (p > 0.005) { layers.push(dubLayer); } else { removeFromMix(dubLayer); }
    dubLayer = null;
    state = 'playing';
  }

  function removeFromMix(layer) {
    for (var i = 0; i < len; i++) { mix[i] -= layer[i]; }
  }

  function reset() {
    state = 'empty'; layers = []; mix = null; len = 0; pos = 0; dubLayer = null;
    chunks = []; recLen = 0; closeAt = -1;
  }

  // ---- Knoepfe ----
  function onMain() {
    if (state === 'empty') { preW = 0; preFull = false; state = 'armed'; }
    else if (state === 'armed') { state = 'empty'; }
    else if (state === 'recording') { requestClose(false); }
    else if (state === 'playing') { startDub(); }
    else if (state === 'dub') { endDub(); }
    else if (state === 'stopped') { pos = 0; state = 'playing'; }
  }

  function onStop() {
    if (state === 'recording') { requestClose(true); }
    else if (state === 'armed') { state = 'empty'; }
    else if (state === 'dub') { endDub(); state = 'stopped'; pos = 0; }
    else if (state === 'playing') { state = 'stopped'; pos = 0; }
    else if (state === 'stopped') { pos = 0; state = 'playing'; }
  }

  function onUndo() {
    if (state === 'dub') {
      removeFromMix(dubLayer); dubLayer = null; state = 'playing';
    } else if (layers.length > 1) {
      removeFromMix(layers.pop());
    }
  }

  // ---- Bedienung: touchstart reagiert sofort, Maus fuer den Laptop ----
  function onPress(el, fn) {
    el.addEventListener('touchstart', function (e) { e.preventDefault(); resumeIfNeeded(); fn(); }, false);
    el.addEventListener('mousedown', function (e) { e.preventDefault(); resumeIfNeeded(); fn(); }, false);
  }
  function onHold(el, ms, fn) {
    var t = null;
    function down(e) {
      e.preventDefault(); resumeIfNeeded();
      el.className += ' holding';
      t = window.setTimeout(function () { t = null; up(); fn(); }, ms);
    }
    function up() {
      if (t) { window.clearTimeout(t); t = null; }
      el.className = el.className.replace(/ holding/g, '');
    }
    el.addEventListener('touchstart', down, false);
    el.addEventListener('touchend', up, false);
    el.addEventListener('touchcancel', up, false);
    el.addEventListener('mousedown', down, false);
    el.addEventListener('mouseup', up, false);
    el.addEventListener('mouseleave', up, false);
  }
  function resumeIfNeeded() {
    if (ctx && ctx.state === 'suspended' && ctx.resume) { ctx.resume(); }
  }

  // ---- Start: AudioContext im Tipp anlegen, dann Mikrofon ----
  var $ = function (id) { return document.getElementById(id); };
  var starting = false;

  function startAudio(e) {
    if (e) { e.preventDefault(); }
    if (starting) { return; }
    starting = true;
    var AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) { return fail('Dieser Browser kann kein Web Audio.'); }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      return fail(window.isSecureContext === false || location.protocol !== 'https:'
        ? 'Das Mikrofon geht nur über https:// (siehe README: Tunnel oder mkcert).'
        : 'Dieser Browser gibt das Mikrofon nicht frei.');
    }
    ctx = new AC();
    // bekannter iOS-Fehler: Kontext meldet 48 kHz, Hardware laeuft mit 44,1 kHz -> verzerrt
    if (!window.AudioContext && ctx.sampleRate !== 44100 && ctx.close) {
      unlock(ctx, 44100); ctx.close(); ctx = new AC();
    }
    unlock(ctx, ctx.sampleRate);
    sr = ctx.sampleRate;
    preroll = new Float32Array(Math.round(PREROLL_SEC * sr));

    navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false }
    }).then(function (s) {
      stream = s;
      source = ctx.createMediaStreamSource(s);
      proc = ctx.createScriptProcessor(BUF, 1, 2);
      proc.onaudioprocess = onAudio;
      source.connect(proc);
      proc.connect(ctx.destination);
      // iOS raeumt Knoten ohne Referenz sonst weg, dann bleibt der Callback stehen
      window.__looperKeep = [ctx, source, proc, stream];
      resumeIfNeeded();
      $('start').className += ' hidden';
      $('app').className = '';
      showInfo();
      window.requestAnimationFrame(draw);
    }).catch(function (err) {
      fail('Kein Mikrofon: ' + (err && (err.name || err.message) || err) +
        '. In den iPad-Einstellungen > Safari > Mikrofon erlauben, dann neu laden.');
    });
  }

  function unlock(c, rate) {
    var b = c.createBuffer(1, 1, rate), s = c.createBufferSource();
    s.buffer = b; s.connect(c.destination);
    if (s.start) { s.start(0); } else { s.noteOn(0); }
    if (c.resume) { c.resume(); }
  }

  function fail(msg) {
    starting = false;
    $('startMsg').textContent = msg;
  }

  // ---- Anzeige ----
  var LABELS = {
    empty:     { cls: 'rec',       icon: '●', label: 'Aufnehmen', status: 'Leer' },
    armed:     { cls: 'armed',     icon: '●', label: 'Warte …', status: 'Spiel los!' },
    recording: { cls: 'recording', icon: '↻', label: 'Schleife', status: 'Aufnahme' },
    playing:   { cls: 'play',      icon: '+',      label: 'Dazu spielen', status: 'Schleife läuft' },
    dub:       { cls: 'dub',       icon: '✓', label: 'Fertig', status: 'Spiel dazu!' },
    stopped:   { cls: 'play',      icon: '▶', label: 'Abspielen', status: 'Pause' }
  };
  var lastKey = '';
  var RING = 276.46;

  function draw() {
    peakHold = Math.max(peak, peakHold * 0.92);
    $('meterBar').style.width = Math.min(100, Math.sqrt(peakHold) * 100) + '%';
    $('meterBar').style.background = peakHold > 0.95 ? '#e74c3c' : '#2ecc71';
    $('meterThr').style.left = Math.sqrt(settings.thr / 100) * 100 + '%';

    var L = LABELS[state];
    var status = L.status;
    if (state === 'recording') { status += ' ' + (recLen / sr).toFixed(1) + ' s'; }
    var key = state + '|' + status + '|' + layers.length;
    if (key !== lastKey) {
      lastKey = key;
      $('mainBtn').className = 'main ' + L.cls;
      $('mainIcon').textContent = L.icon;
      $('mainLabel').textContent = L.label;
      $('status').textContent = status;
      var hasLoop = len > 0 && state !== 'recording';
      $('stopIcon').textContent = state === 'stopped' ? '▶' : '■';
      $('stopLabel').textContent = state === 'stopped' ? 'Abspielen' : 'Stopp';
      $('stopBtn').disabled = !(hasLoop || state === 'recording' || state === 'armed');
      $('undoBtn').disabled = !(state === 'dub' || layers.length > 1);
      $('clearBtn').disabled = state === 'empty';
      var dots = '';
      for (var i = 0; i < layers.length; i++) { dots += '●'; }
      $('layers').textContent = dots;
    }
    var frac = 0;
    if ((state === 'playing' || state === 'dub' || state === 'stopped') && len) { frac = pos / len; }
    else if (state === 'recording') { frac = (recLen % sr) / sr; }
    $('ringFg').style.strokeDashoffset = (RING * (1 - frac)).toFixed(1);
    window.requestAnimationFrame(draw);
  }

  function showInfo() {
    $('info').textContent = ctx
      ? 'Abtastrate ' + ctx.sampleRate + ' Hz, Block ' + BUF + ', Vorschlag Verzögerung ' + defaultLatMs() + ' ms'
      : '';
  }

  function initSettingsUi() {
    var thr = $('thr'), lat = $('lat'), mon = $('monitor');
    function show() {
      $('thrVal').textContent = settings.thr + ' %';
      $('latVal').textContent = (settings.latMs >= 0 ? settings.latMs : defaultLatMs()) + ' ms';
    }
    thr.value = settings.thr;
    lat.value = settings.latMs >= 0 ? settings.latMs : defaultLatMs();
    mon.checked = !!settings.monitor;
    thr.addEventListener('input', function () { settings.thr = +thr.value; show(); saveSettings(); }, false);
    lat.addEventListener('input', function () { settings.latMs = +lat.value; show(); saveSettings(); }, false);
    mon.addEventListener('change', function () { settings.monitor = mon.checked; saveSettings(); }, false);
    $('settingsBtn').addEventListener('click', function () {
      show(); showInfo(); $('settings').className = 'overlay';
    }, false);
    $('closeSettings').addEventListener('click', function () { $('settings').className = 'overlay hidden'; }, false);
    show();
  }

  // touchend zaehlt auf iOS als Freigabe fuer Audio, touchstart nicht
  $('startBtn').addEventListener('touchend', startAudio, false);
  $('startBtn').addEventListener('click', startAudio, false);
  onPress($('mainBtn'), onMain);
  onPress($('stopBtn'), onStop);
  onPress($('undoBtn'), onUndo);
  onHold($('clearBtn'), 1000, reset);
  initSettingsUi();

  // fuer Tests im Browser
  window.__looper = {
    state: function () { return state; },
    layers: function () { return layers.length; },
    len: function () { return len; },
    sr: function () { return sr; }
  };
})();
