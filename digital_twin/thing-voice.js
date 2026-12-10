// Talk with Thing: Studio's own microphone and speaker for the robot's voice (IRIS on this laptop,
// ws://127.0.0.1:8766, the same protocol as Head/control_ui/orb.js), drawn as a particle orb:
//   listening -> live vocal beats; the person stops -> the beats dissolve into particles that gather
//   into a circle (thinking); Thing starts to speak -> the circle explodes and sparks follow the voice.
// While Thing's reply plays here, its loudness is sent as `jaw_level`, so the head moves the jaw in step.
// Never moves any other servo.
const $ = id => document.getElementById(id);
const WS_URL = 'ws://127.0.0.1:8766';

// Reduced motion is tiered, not a kill switch: the beats (live feedback) stay, the particle flight and
// the explosion become a soft ring whose brightness follows the state. Follows the OS setting live.
const reduceQuery = matchMedia('(prefers-reduced-motion: reduce)');
let reduced = reduceQuery.matches || new URLSearchParams(location.search).get('reduce') === '1';
reduceQuery.addEventListener('change', e => { reduced = e.matches; });

/* ---------------------------------------------------------------- orb */
const canvas = $('thingOrb'), ctx = canvas.getContext('2d');
const CYAN = [217, 180, 90], VIOLET = [142, 160, 190], PINK = [201, 130, 106];   // sage theme: gold, slate, terracotta
const BARS = 40, COUNT = 340;
const beats = new Float32Array(BARS);
let W = 0, H = 0, dpr = 1;
let phase = 'idle', phaseAt = performance.now();
let particles = [], sparks = [];
let micLevel = 0, outLevel = 0, spin = 0;

function resize() {
  const r = canvas.getBoundingClientRect();
  dpr = Math.min(2, devicePixelRatio || 1); W = r.width; H = r.height;
  canvas.width = Math.max(1, Math.round(W * dpr)); canvas.height = Math.max(1, Math.round(H * dpr));
}
new ResizeObserver(resize).observe(canvas);

const radius = () => Math.min(W, H) * 0.3;
const mix = (a, b, t) => a.map((v, i) => Math.round(v + (b[i] - v) * t));
const rgba = (c, a) => `rgba(${c[0]},${c[1]},${c[2]},${a.toFixed(3)})`;
const easeOut = t => 1 - Math.pow(1 - Math.min(1, Math.max(0, t)), 3);
function setPhase(p) { phase = p; phaseAt = performance.now(); }

function barGeometry(i) {
  const span = Math.min(W * 0.86, 420), step = span / BARS;
  return {x: W / 2 - span / 2 + step * (i + 0.5), w: Math.max(2, step * 0.55), h: 6 + beats[i] * H * 0.36};
}

// The person finished speaking: every beat breaks into particles, each with a seat on the circle.
function dissolve() {
  if (phase === 'gather' || phase === 'think') return;
  const cy = H / 2;
  particles = Array.from({length: COUNT}, (_, n) => {
    const b = n % BARS, g = barGeometry(b);
    const angle = (n / COUNT) * Math.PI * 2;
    return {x: g.x + (Math.random() - 0.5) * g.w, y: cy + (Math.random() * 2 - 1) * g.h / 2,
            angle, r: 0.9 + Math.random() * 0.2, delay: (b / BARS) * 0.35 + Math.random() * 0.12,
            size: 1 + Math.random() * 1.6, vx: 0, vy: 0, life: 1};
  });
  setPhase('gather');
}

// A typed question (no beats to dissolve): the particles rise from a faint ring instead.
function gatherFromRing() {
  if (phase !== 'idle' && phase !== 'listen') return;
  beats.fill(0.05);
  dissolve();
}

// Thing starts to speak: the circle bursts outward.
function explode() {
  if (phase === 'burst' || phase === 'speak') return;
  if (!particles.length) dissolve();
  const cx = W / 2, cy = H / 2;
  for (const p of particles) {
    const dx = p.x - cx, dy = p.y - cy, d = Math.hypot(dx, dy) || 1;
    const speed = 3 + Math.random() * 7;
    p.vx = dx / d * speed + (Math.random() - 0.5) * 2; p.vy = dy / d * speed + (Math.random() - 0.5) * 2;
    p.life = 1;
  }
  setPhase('burst');
}

function settle() { if (phase !== 'idle') setPhase('idle'); }

function drawBeats(alpha) {
  const cy = H / 2;
  for (let i = 0; i < BARS; i++) {
    const g = barGeometry(i), c = mix(CYAN, VIOLET, i / BARS);
    ctx.fillStyle = rgba(c, alpha * (0.45 + beats[i] * 0.55));
    ctx.beginPath(); ctx.roundRect(g.x - g.w / 2, cy - g.h / 2, g.w, g.h, g.w / 2); ctx.fill();
  }
}

function drawRing(color, alpha, r, dots = 72) {
  const cx = W / 2, cy = H / 2;
  ctx.fillStyle = rgba(color, alpha);
  for (let i = 0; i < dots; i++) {
    const a = (i / dots) * Math.PI * 2 + spin;
    ctx.beginPath(); ctx.arc(cx + Math.cos(a) * r, cy + Math.sin(a) * r, 1.4, 0, Math.PI * 2); ctx.fill();
  }
}

function frame(now, dt) {
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, W, H);
  ctx.globalCompositeOperation = 'lighter';
  const t = (now - phaseAt) / 1000, R = radius(), cx = W / 2, cy = H / 2;
  spin += dt * 0.004;

  if (phase === 'idle') {
    for (let i = 0; i < BARS; i++) beats[i] *= 0.9;
    const breath = reduced ? 0 : Math.sin(now / 1400) * 0.04;
    drawRing(CYAN, 0.28, R * (0.96 + breath));
    if (micOn) drawBeats(0.5);                                // the microphone is live, waiting for speech
    if (particles.length) {                                   // leftovers of the last answer fade out
      for (const p of particles) { p.life -= dt * 0.02; }
      particles = particles.filter(p => p.life > 0);
      drawParticles(VIOLET);
    }
  } else if (phase === 'listen') {
    drawBeats(1);
    drawRing(CYAN, 0.12 + micLevel * 0.3, R * 1.08);
  } else if (phase === 'gather' || phase === 'think') {
    if (phase === 'gather' && t > 1.4) setPhase('think');
    const gathering = phase === 'gather';
    if (gathering) drawBeats(Math.max(0, 1 - t * 1.6));     // the beats dissolve as the particles leave
    const breath = reduced ? 0 : Math.sin(now / 520) * 0.03;
    const color = gathering ? mix(CYAN, VIOLET, Math.min(1, t / 1.4) * 0.5)
      : mix(CYAN, VIOLET, 0.5 + (reduced ? 0 : 0.5 * Math.sin(now / 900)));   // thinking: a slow cyan-violet shimmer
    for (const p of particles) {
      const a = p.angle + (reduced ? 0 : spin * 2.4);
      const tx = cx + Math.cos(a) * R * p.r * (1 + breath), ty = cy + Math.sin(a) * R * p.r * (1 + breath);
      if (reduced) { p.x = tx; p.y = ty; continue; }        // Tier 2: no flight, the ring simply appears
      const k = gathering ? easeOut((t - p.delay) / 0.9) * 0.16 : 0.16;
      p.x += (tx - p.x) * k * dt; p.y += (ty - p.y) * k * dt;
    }
    drawParticles(color, reduced && gathering ? Math.min(1, t * 4) : 1);
  } else if (phase === 'burst' || phase === 'speak') {
    if (phase === 'burst' && t > 0.9) setPhase('speak');
    if (reduced) {
      drawRing(PINK, 0.35 + outLevel * 0.6, R * (0.9 + outLevel * 0.12));
    } else {
      const drag = Math.pow(0.93, dt);
      for (const p of particles) {
        p.x += p.vx * dt; p.y += p.vy * dt; p.vx *= drag; p.vy *= drag;
        p.life -= dt * (phase === 'burst' ? 0.008 : 0.016);
      }
      particles = particles.filter(p => p.life > 0);
      drawParticles(mix(VIOLET, PINK, Math.min(1, t)));
      // Sparks follow Thing's voice: louder words throw more of them from a pulsing core.
      const core = R * (0.32 + outLevel * 0.42);
      const glow = ctx.createRadialGradient(cx, cy, 0, cx, cy, core * 1.6);
      glow.addColorStop(0, rgba(PINK, 0.35 + outLevel * 0.4)); glow.addColorStop(1, rgba(VIOLET, 0));
      ctx.fillStyle = glow; ctx.beginPath(); ctx.arc(cx, cy, core * 1.6, 0, Math.PI * 2); ctx.fill();
      const emit = Math.round(outLevel * 9 * dt);
      for (let i = 0; i < emit && sparks.length < 260; i++) {
        const a = Math.random() * Math.PI * 2, s = 1.5 + Math.random() * 4 * (0.4 + outLevel);
        sparks.push({x: cx + Math.cos(a) * core, y: cy + Math.sin(a) * core, vx: Math.cos(a) * s, vy: Math.sin(a) * s,
                     life: 1, size: 0.8 + Math.random() * 1.6});
      }
    }
  }
  if (sparks.length) {
    const drag = Math.pow(0.95, dt);
    for (const s of sparks) { s.x += s.vx * dt; s.y += s.vy * dt; s.vx *= drag; s.vy *= drag; s.life -= dt * 0.025; }
    sparks = sparks.filter(s => s.life > 0);
    for (const s of sparks) {
      ctx.fillStyle = rgba(mix(PINK, VIOLET, 1 - s.life), s.life * 0.9);
      ctx.beginPath(); ctx.arc(s.x, s.y, s.size, 0, Math.PI * 2); ctx.fill();
    }
  }
  ctx.globalCompositeOperation = 'source-over';
}

function drawParticles(color, alpha = 1) {
  for (const p of particles) {
    ctx.fillStyle = rgba(color, Math.max(0, Math.min(1, p.life)) * 0.85 * alpha);
    ctx.beginPath(); ctx.arc(p.x, p.y, p.size, 0, Math.PI * 2); ctx.fill();
  }
}

let last = performance.now();
function loop(now) {
  const dt = Math.min(3, (now - last) / 16.67); last = now;
  if (!document.hidden && canvas.offsetParent) {           // only while the tab is on screen
    if (playing) sampleOutLevel();
    else if (phase === 'speak' || phase === 'burst') outLevel = 0.25 + 0.25 * Math.abs(Math.sin(now / 170));  // voice played elsewhere
    else outLevel = 0;
    frame(now, dt);
  }
  requestAnimationFrame(loop);
}
requestAnimationFrame(loop);

/* ---------------------------------------------------------------- conversation link */
let ws = null, wsReady = false, wanted = false;
let state = 'idle', peerUntil = 0, remoteBusy = false, turnEndedAt = 0;

function setStatus(text) { $('thingStatus').textContent = text; }
function chip(text) { $('irisState').textContent = text; }   // the Thing tab's state chip, without waiting for the poll
function caption(who, text) {
  const el = $('thingCaption');
  el.replaceChildren(Object.assign(document.createElement('b'), {textContent: who + ' '}), document.createTextNode(text));
}

function connect() {
  if (ws || !wanted) return;
  ws = new WebSocket(WS_URL); ws.binaryType = 'arraybuffer';
  ws.onopen = () => { wsReady = true; renderButton(); };
  ws.onclose = () => {
    ws = null; wsReady = false; stopMic(); renderButton();
    if (wanted) setTimeout(connect, 2000);
  };
  ws.onerror = () => ws?.close();
  let expectAudio = false;
  ws.onmessage = e => {
    if (typeof e.data !== 'string') { if (expectAudio) { expectAudio = false; playReply(e.data); } return; }
    const m = JSON.parse(e.data);
    if (m.type === 'status') onStatus(m.state, m.detail);
    else if (m.type === 'user') caption('You:', m.text);
    else if (m.type === 'delta') appendReply(m.text);
    else if (m.type === 'reply') caption('Thing:', m.text);
    else if (m.type === 'audio') expectAudio = true;
    else if (m.type === 'speech_done') { speechDone = true; if (!playing && !decoding) finishTurn(); }
    else if (m.type === 'peer_speaking') peerUntil = Date.now() + m.seconds * 1000 + 600;
    else if (m.type === 'error') { setStatus(m.text || 'Something went wrong.'); finishTurn(); }
  };
}

let replyText = '';
function appendReply(piece) { replyText += piece; caption('Thing:', replyText); }

function onStatus(s, detail) {
  if (s === 'thinking') {
    state = 'thinking'; replyText = ''; speechDone = false;
    if (phase === 'listen' || phase === 'idle') dissolve();
    setStatus(detail === 'searching the web' ? 'Thing is looking it up…' : 'Thing is thinking…');
  } else if (s === 'idle' && detail && detail !== 'ready' && !playing) {
    state = 'idle'; settle();
    setStatus(detail === 'heard nothing' ? "Didn't catch that. Try again." : detail);
  }
}

function finishTurn() {
  state = 'idle'; settle(); sendJaw(0); turnEndedAt = Date.now(); chip('ready');
  setStatus(micOn ? 'Listening. Speak to Thing.' : 'Press the microphone to talk to Thing.');
}

/* ---------------------------------------------------------------- microphone */
let micOn = false, micStream = null, micCtx = null, micNode = null, micAnalyser = null, freq = null;
let capturing = false, loud = 0, quiet = 0, noiseFloor = 0.02, capturedFrames = 0;
const preroll = [];
const START_FRAMES = 2, END_FRAMES = 7, MAX_FRAMES = 160;   // ~250 ms to start, ~900 ms silence ends, 20 s max

async function startMic() {
  if (!wsReady || micOn) return;
  try {
    micStream = await navigator.mediaDevices.getUserMedia({audio: {echoCancellation: true, noiseSuppression: true,
                                                                   autoGainControl: true, channelCount: 1}});
  } catch {
    setStatus('Microphone blocked. Allow it in the address bar, then press the microphone again.');
    return;
  }
  const AC = window.AudioContext || window.webkitAudioContext;
  try { micCtx = new AC({sampleRate: 16000}); } catch { micCtx = new AC(); }   // the browser resamples properly
  await micCtx.resume();
  const src = micCtx.createMediaStreamSource(micStream);
  micAnalyser = micCtx.createAnalyser(); micAnalyser.fftSize = 256; micAnalyser.smoothingTimeConstant = 0.55;
  freq = new Uint8Array(micAnalyser.frequencyBinCount);
  micNode = micCtx.createScriptProcessor(2048, 1, 1);
  const ratio = micCtx.sampleRate / 16000;
  micNode.onaudioprocess = ev => {
    const f = ev.inputBuffer.getChannelData(0);
    let sum = 0; for (let i = 0; i < f.length; i += 4) sum += f[i] * f[i];
    micLevel = Math.min(1, Math.sqrt(sum / (f.length / 4)) * 7);
    const pcm = toPcm16(f, ratio);
    updateBeats();
    vad(micLevel, pcm);
  };
  src.connect(micAnalyser); src.connect(micNode); micNode.connect(micCtx.destination);
  outCtx ??= new AC(); outCtx.resume();     // made on this click, so the browser lets Thing's reply play
  micOn = true; noiseFloor = 0.02; loud = quiet = 0;
  renderButton(); setStatus('Listening. Speak to Thing.');
}

function stopMic() {
  if (capturing) endTurn();
  micOn = false; micLevel = 0;
  micNode?.disconnect(); micNode = null;
  micStream?.getTracks().forEach(t => t.stop()); micStream = null;
  micCtx?.close().catch(() => {}); micCtx = null;
  if (phase === 'listen') settle();
  renderButton();
  if (wsReady) setStatus('Press the microphone to talk to Thing.');
}

function toPcm16(f, ratio) {
  if (ratio === 1) {
    const out = new Int16Array(f.length);
    for (let i = 0; i < f.length; i++) out[i] = Math.max(-32768, Math.min(32767, f[i] * 32767));
    return out;
  }
  const n = Math.floor(f.length / ratio), out = new Int16Array(n);     // box filter, not point sampling
  for (let i = 0; i < n; i++) {
    const a = Math.floor(i * ratio), b = Math.min(f.length, Math.floor((i + 1) * ratio));
    let acc = 0; for (let j = a; j < b; j++) acc += f[j];
    out[i] = Math.max(-32768, Math.min(32767, acc / Math.max(1, b - a) * 32767));
  }
  return out;
}

// Speech band (~100 Hz to ~4 kHz at 16 kHz sampling) spread over the bars, shaped so the middle beats most.
function updateBeats() {
  if (!micAnalyser) return;
  micAnalyser.getByteFrequencyData(freq);
  const usable = Math.floor(freq.length * 0.55);
  for (let i = 0; i < BARS; i++) {
    const centre = 1 - Math.abs(i - (BARS - 1) / 2) / (BARS / 2);
    const bin = 2 + Math.floor(Math.abs(i - (BARS - 1) / 2) / (BARS / 2) * (usable - 2));
    const v = capturing ? (freq[bin] / 255) * (0.55 + centre * 0.6) : micLevel * 0.25 * centre;
    beats[i] = Math.max(v, beats[i] * 0.82);
  }
}

// Energy gate, as in orb.js: speech above the room's noise starts a turn, ~900 ms of quiet ends it.
// Deaf while Thing thinks or speaks (here or through another client), so it never hears itself.
function vad(level, pcm) {
  // ...and for a moment after an answer, while the room still rings with Thing's voice.
  if (state !== 'idle' || playing || remoteBusy || Date.now() < peerUntil || Date.now() - turnEndedAt < 900) { loud = quiet = 0; preroll.length = 0; return; }
  if (capturing) {
    ws?.send(pcm.buffer); capturedFrames++;
    quiet = level > gate() ? 0 : quiet + 1;
    if (quiet >= END_FRAMES || capturedFrames >= MAX_FRAMES) endTurn();
    return;
  }
  noiseFloor = level < noiseFloor ? noiseFloor * 0.97 + level * 0.03 : noiseFloor * 0.999 + level * 0.001;
  preroll.push(pcm); if (preroll.length > 3) preroll.shift();            // keep the first syllable
  loud = level > gate() ? loud + 1 : 0;
  if (loud >= START_FRAMES && wsReady) {
    capturing = true; capturedFrames = 0; quiet = 0;
    ws.send(JSON.stringify({type: 'start'}));
    for (const chunk of preroll) ws.send(chunk.buffer);
    preroll.length = 0;
    setPhase('listen'); stopPlayback(); chip('listening');
    setStatus('Listening…');
  }
}
const gate = () => Math.max(0.055, noiseFloor * 3.2);

function endTurn() {
  capturing = false; loud = quiet = 0;
  if (wsReady) ws.send(JSON.stringify({type: 'stop', handsfree: false}));  // the person pressed the mic: always answer
  state = 'thinking'; dissolve(); chip('thinking');
  setStatus('Thing is thinking…');
}

/* ---------------------------------------------------------------- Thing's voice */
let outCtx = null, analyser = null, analyserData = null, queue = [], playing = false, speechDone = false;
let current = null, jawSentAt = 0, decoding = 0;   // replies still being decoded

async function playReply(buffer) {
  outCtx ??= new (window.AudioContext || window.webkitAudioContext)();
  await outCtx.resume();
  if (!analyser) {
    analyser = outCtx.createAnalyser(); analyser.fftSize = 512; analyser.connect(outCtx.destination);
    analyserData = new Uint8Array(analyser.frequencyBinCount);
  }
  decoding++;
  try { queue.push(await outCtx.decodeAudioData(buffer.slice(0))); } catch { /* skip a broken sentence */ }
  finally { decoding--; }
  if (!playing) playNext();
}

function playNext() {
  const buf = queue.shift();
  if (!buf) { playing = false; current = null; outLevel = 0; sendJaw(0); if (speechDone && !decoding) finishTurn(); return; }
  if (!playing) { explode(); setStatus('Thing is speaking'); chip('speaking'); }
  playing = true; state = 'speaking';
  const src = outCtx.createBufferSource(); src.buffer = buf; src.connect(analyser);
  current = src;
  src.onended = () => { if (current === src) setTimeout(playNext, 90); };    // a breath between sentences
  src.start();
}

function stopPlayback() {
  queue = []; playing = false; speechDone = false;
  try { current?.stop(); } catch {}
  current = null; outLevel = 0; sendJaw(0);
}

function sampleOutLevel() {
  if (!analyser) return;
  analyser.getByteTimeDomainData(analyserData);
  let sum = 0; for (const v of analyserData) { const d = (v - 128) / 128; sum += d * d; }
  outLevel = Math.min(1, Math.sqrt(sum / analyserData.length) * 3.2);
  if (performance.now() - jawSentAt > 40) sendJaw(outLevel);                 // ~25 Hz to the jaw
}

function sendJaw(level) {
  jawSentAt = performance.now();
  if (wsReady) ws.send(JSON.stringify({type: 'jaw_level', level: Math.round(level * 1000) / 1000}));
}

/* ---------------------------------------------------------------- Studio state */
function renderButton() {
  const btn = $('thingMic');
  btn.disabled = !wsReady;
  btn.setAttribute('aria-pressed', String(micOn));
  btn.classList.toggle('on', micOn);
  $('thingMicLabel').textContent = micOn ? 'Stop listening' : 'Talk to Thing';
}

// iris.js polls Studio once a second and shares the result.
addEventListener('studio-robot', e => {
  const r = e.detail, local = r.live?.iris || {}, head = r.live?.head || {};
  const ready = local.running && local.state === 'ready';
  if (ready !== wanted) {
    wanted = ready;
    if (ready) connect(); else { stopMic(); ws?.close(); }
  }
  if (!wanted) setStatus(local.state === 'starting' ? 'Thing is waking up…' : 'Start Thing below to talk with it.');
  else if (!wsReady) setStatus('Connecting to Thing…');
  else if (!micOn && state === 'idle' && phase === 'idle' && $('thingStatus').textContent.startsWith('Connecting')) setStatus('Press the microphone to talk to Thing.');
  // Questions typed in Studio are answered through the head agent, not this page: animate them too.
  // This page's own turn is ahead of the polled state: the chip follows the turn while it runs.
  const mine = capturing ? 'listening' : playing ? 'speaking' : state === 'thinking' ? 'thinking' : '';
  if (mine) $('irisState').textContent = mine;
  const s = head.iris?.state;
  remoteBusy = s === 'thinking' || s === 'speaking';           // a typed question is being answered aloud
  if (!capturing && !playing && state === 'idle' && Date.now() - turnEndedAt > 3000) {
    if (s === 'thinking') gatherFromRing();
    else if (s === 'speaking') explode();
    else if (s === 'idle' && (phase === 'speak' || phase === 'think')) settle();
  }
});

window.thingVoice = {get phase() { return phase; }, get particles() { return particles.length; }};   // for dev/ checks
$('thingMic').onclick = () => (micOn ? stopMic() : startMic());
renderButton();
