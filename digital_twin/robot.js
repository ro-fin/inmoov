// Robot tab: the whole robot in one place (FULL_ROBOT_PLAN.md). One Mega, head agent + IRIS,
// camera, motions and autonomy, beside the twin. Every command goes through Studio's /api/action, which
// validates it against the calibration; nothing here talks to a board directly.
const $ = id => document.getElementById(id);
const token = () => sessionStorage.getItem('studio-token') || '';
let robot = null, busy = false, timer = null, motionsDrawn = '', bodyDrawn = '', autonomyPreview = true;

async function call(method, path, body) {
  const r = await fetch(path, {method, cache: 'no-store', signal: AbortSignal.timeout(5000),
    headers: {'X-Studio-Token': token(), ...(body ? {'Content-Type': 'application/json'} : {})},
    body: body ? JSON.stringify(body) : undefined});
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `Studio answered ${r.status}`);
  return data;
}

function toast(text, kind = '') {
  const t = $('toast');
  t.textContent = text; t.dataset.kind = kind; t.hidden = false;
  clearTimeout(toast.timer); toast.timer = setTimeout(() => t.hidden = true, 3800);
}

// One action, with a short confirmation on success and the reason on failure (never silent).
async function act(body, done) {
  try {
    await call('POST', '/api/action', body);
    if (done) toast(done);
    poll();
  } catch (e) { toast(e.message, 'danger'); }
}

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') e.className = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (v !== false && v !== undefined) e.setAttribute(k, v === true ? '' : v);
  }
  for (const c of children) if (c !== null && c !== undefined) e.append(c);
  return e;
}

// Status rows: a dot plus words, so the state never depends on colour alone.
function setStatus(id, level, text, detail = '') {
  const row = $(id);
  row.querySelector('.dot').className = 'dot' + (level === 'ok' ? ' ok' : level === 'warn' ? ' busy' : level === 'bad' ? ' bad' : '');
  row.querySelector('b').textContent = text;
  row.querySelector('small').textContent = detail;
}

const fmt = (v, d = 0) => (v === null || v === undefined || Number.isNaN(v)) ? '–' : Number(v).toFixed(d);
const HAND_CH = ['thumb', 'index', 'middle', 'ring', 'pinky', 'wrist'];
const HAND_MAX = {thumb: 60, index: 160, middle: 160, ring: 160, pinky: 160, wrist: 160};

function renderStatus(r) {
  const body = r.boards.body, live = r.live || {}, hands = live.hands || {}, head = live.head || {};
  const people = live.perception || {};
  setStatus('rbBody', body.ready ? 'ok' : body.busy ? 'warn' : 'off',
    body.ready ? 'Body · Mega 2560' : body.busy ? 'Mega controller connecting' : 'Mega controller offline',
    body.ready ? String(body.port || '').split(' ')[0] : 'Connect it with Connect (top right)');
  const link = hands.link || {};
  const fromCamera = !hands.stale && hands.source === 'camera', fromWindow = !hands.stale && !fromCamera;
  setStatus('rbHands', link.state === 'ready' || fromWindow ? 'ok' : 'off',
    link.state === 'ready' ? 'Fingers · Mega' : fromWindow ? 'Fingers · controller window' : 'Fingers offline',
    link.state === 'ready' ? link.port : fromWindow ? (hands.board?.port || 'live hand values')
      : fromCamera ? 'The twin copies your hands from the camera. Connect the board below to move the robot hands.'
      : 'Connect it below (Hands → Connect to Studio)');
  setStatus('rbHead', head.ready ? 'ok' : head.connected ? 'warn' : 'off',
    head.ready ? 'Head PCA9685 ready' : body.ready ? 'Head PCA9685 not detected' : 'Head offline',
    head.ready ? `Thing ${head.iris?.state || 'idle'}` : body.ready ? 'Check Mega SDA/SCL and PCA logic power' : 'Connect the Mega above');
  const camLive = (r.camera && !r.camera.stale) || r.live?.cameraService?.state === 'live';
  setStatus('rbCamera', camLive || !people.stale ? 'ok' : 'off',
    camLive || !people.stale ? `Camera · ${people.people?.count ? people.people.count + ' person' : 'nobody in view'}` : 'Camera off',
    people.people?.nearest?.distance_m ? `nearest ${fmt(people.people.nearest.distance_m, 1)} m` : 'Start it in the Camera section below');
}

function renderAutonomy(r) {
  const a = r.autonomy || {};
  autonomyPreview = a.previewOnly !== false;
  $('rbAutonomyTwin').setAttribute('aria-pressed', autonomyPreview);
  $('rbAutonomyRobot').setAttribute('aria-pressed', !autonomyPreview);
  $('rbAutonomyTwin').disabled = $('rbAutonomyRobot').disabled = !!a.on;
  const box = $('rbAutonomy');
  box.checked = !!a.on; box.disabled = !a.installed;
  $('rbAutonomyState').textContent = !a.installed ? 'Behaviour engine not installed.'
    : a.on ? `On · ${autonomyPreview ? 'Twin only' : 'Robot'} · ${a.state?.state || ''}${a.state?.person_present ? ' · person present' : ''}`
    : 'Off. Turns off on every start and on any STOP.';
}

function renderMotions(r) {
  const m = r.motion || {}, names = m.available || [];
  if (names.join() !== motionsDrawn) {
    motionsDrawn = names.join();
    $('rbMotions').replaceChildren(...names.map(n => el('button', {type: 'button', onclick: () =>
      act({action: 'motion_play', name: n, speed: +$('rbSpeed').value,
        previewOnly: $('modePreview').getAttribute('aria-pressed') === 'true'}, `Motion ${n.replace(/_/g, ' ')} started`)},
      n.replace(/_/g, ' '))));
    if (!names.length) $('rbMotions').append(el('p', {class: 'muted'}, 'No motions installed.'));
  }
  $('rbMotionState').textContent = m.active ? `Playing ${m.name.replace(/_/g, ' ')}` : 'Idle';
  $('rbMotionState').className = 'chip' + (m.active ? ' accent' : '');
  $('rbMotions').querySelectorAll('button').forEach(b => b.disabled = !r.profileReady || !!m.active);
}

function bodyRow(j) {
  const follow = el('input', {type: 'checkbox', 'aria-label': `Follow camera: ${j.name}`, onchange: e =>
    act({action: 'follow', index: j.index, on: e.target.checked}, `Camera follow ${e.target.checked ? 'on' : 'off'}: ${j.name}`)});
  return el('div', {class: 'rb-joint', 'data-id': j.id},
    el('div', {class: 'rb-joint-top'},
      el('b', {}, j.name),
      el('span', {class: 'chip rb-tag'}),
      el('span', {class: 'rb-val mono'})),
    el('div', {class: 'rb-bar', 'aria-hidden': 'true'}, el('i', {class: 'rb-cmd'}), el('i', {class: 'rb-cam'})),
    el('div', {class: 'rb-joint-actions'},
      el('button', {type: 'button', class: 'rb-enable', onclick: () => act({action: 'enable', index: j.index}, `${j.name} enabled at home`)}, 'Enable'),
      el('button', {type: 'button', class: 'rb-release', onclick: () => act({action: 'off', index: j.index}, `${j.name} released`)}, 'Release'),
      el('span', {class: 'rb-state muted'}),
      el('label', {class: 'switch rb-follow'}, el('span', {class: 'rb-follow-text'}, 'Follow camera'), follow)));
}

function renderBody(r) {
  const joints = r.joints.filter(j => j.board === 'body');
  const key = joints.map(j => j.id).join();
  const host = $('rbBodyJoints');
  if (key !== bodyDrawn) {
    bodyDrawn = key;
    const groups = [['leftArm', 'Left arm'], ['rightArm', 'Right arm'], ['torso', 'Torso'], ['head', 'Neck']];
    host.replaceChildren(...groups.flatMap(([g, title]) => {
      const members = joints.filter(j => j.group === g);
      return members.length ? [el('div', {class: 'eyebrow rb-group'}, title), ...members.map(bodyRow)] : [];
    }));
  }
  const ready = r.boards.body.ready && r.profileReady, neckBlocked = r.firmware === 'V9';
  for (const j of joints) {
    const row = host.querySelector(`[data-id="${j.id}"]`); if (!row) continue;
    const [lo, hi] = [...j.angleRange].sort((a, b) => a - b), span = hi - lo || 1;
    row.querySelector('.rb-cmd').style.left = `${((j.commandDeg - lo) / span) * 100}%`;
    const cam = row.querySelector('.rb-cam');
    cam.hidden = j.camera === null || j.camera === undefined;
    if (!cam.hidden) cam.style.left = `${((j.camera - lo) / span) * 100}%`;
    row.querySelector('.rb-val').textContent = `${fmt(j.commandDeg)}°` + (cam.hidden ? '' : ` · cam ${fmt(j.camera)}°`);
    const tag = row.querySelector('.rb-tag');
    const needsV10 = neckBlocked && j.group === 'head';
    tag.textContent = needsV10 ? 'needs firmware V10' : j.locked ? 'locked' : j.calibrated ? 'calibrated' : 'not calibrated';
    tag.className = 'chip rb-tag ' + (needsV10 || !j.calibrated ? 'warn' : 'accent');
    row.querySelector('.rb-state').textContent = j.enabled ? 'on' : 'off';
    row.querySelector('.rb-enable').disabled = !ready || j.enabled || needsV10;
    row.querySelector('.rb-release').disabled = !ready || !j.enabled;
    const follow = row.querySelector('.rb-follow input');
    follow.checked = !!j.follow;
    follow.disabled = !j.calibrated;
    row.querySelector('.rb-follow-text').textContent = j.calibrated ? 'Follow camera' : 'Follow (calibrate first)';
  }
}

function renderHands(r) {
  const hands = r.live?.hands || {}, link = hands.link || {};
  for (const side of ['right', 'left']) {
    const pose = hands[side], host = $(side === 'right' ? 'rbHandR' : 'rbHandL');
    if (!host.childElementCount) host.append(...HAND_CH.map(c => el('div', {class: 'rb-finger'},
      el('span', {}, c), el('div', {class: 'rb-fbar'}, el('i')), el('span', {class: 'mono'}))));
    host.querySelectorAll('.rb-finger').forEach((row, k) => {
      const v = pose && !hands.stale ? pose[HAND_CH[k]] : null;
      row.querySelector('i').style.width = v === null ? '0%' : `${(v / HAND_MAX[HAND_CH[k]]) * 100}%`;
      row.querySelector('.mono').textContent = v === null ? '–' : v;
    });
  }
  const hub = link.state === 'ready';
  $('rbHandsOwner').textContent = hub ? `Studio drives the fingers through the Mega on ${link.port}. Motions and autonomy can move the fingers.`
    : link.state === 'connecting' ? 'Studio is connecting the Mega…'
    : 'Connect the Mega above so motions and autonomy can move the fingers.';
  $('rbHandsConnect').disabled = hub || link.state === 'connecting';
  $('rbHandsRelease').disabled = !hub;
  $('rbHandsHome').disabled = !hub || !r.profileReady;
}

function renderHead(r) {
  const head = r.live?.head || {};
  const voiceReady = !!r.live?.headAgentConnected;
  for (const id of ['rbSay', 'rbSayText']) $(id).disabled = !voiceReady;
  document.querySelectorAll('[data-head-action]').forEach(b => b.disabled = !head.ready || !r.profileReady);
  $('rbHeadNote').textContent = voiceReady ? '' : head.configured ? 'Head laptop not reachable: start Head\\START_HEAD_AGENT.bat there.'
    : 'Not configured: copy robot_config.example.json to robot_config.json with the head laptop address + token.';
  const log = $('rbVoiceLog');
  const lines = (head.voice || []).filter(e => e.kind === 'user_said' || e.kind === 'reply').slice(-6);
  log.replaceChildren(...(lines.length ? lines.map(e => el('div', {class: 'msg ' + (e.kind === 'user_said' ? 'you' : 'mani')}, e.text || '')) :
    [el('p', {class: 'muted'}, 'The conversation with Thing appears here.')]));
}

let camListed = false, camOptions = '';
function renderCamera(r) {
  const cam = r.live?.cameraService || {};
  const names = cam.webcams?.names || [];
  // List webcams at start, and again every 10 s while none is found (plugged in later, or a failed list).
  if (!cam.running && !cam.listing && cam.installed !== false && (!camListed || (!names.length && Date.now() - camListed > 10000))) {
    camListed = Date.now(); act({action: 'camera_list'});
  }
  const options = names.join('|');
  if (options !== camOptions) {
    camOptions = options;
    const sel = $('rbCamSelect');
    sel.replaceChildren(...(names.length ? names.map((n, i) => el('option', {value: String(i)}, n))
      : [el('option', {value: ''}, cam.listing ? 'Finding webcams…' : 'No webcam found')]));
    if (names.length) sel.value = String(cam.camera ?? cam.webcams.selected ?? 0);
  }
  const text = {off: 'Off', starting: 'Starting…', live: `Live · ${fmt(cam.fps)} fps`, waiting: 'Waiting for webcam', error: 'Error', stopping: 'Stopping…'}[cam.state] || cam.state;
  $('rbCamState').textContent = text;
  $('rbCamState').className = 'chip' + (cam.state === 'live' ? ' accent' : cam.state === 'error' ? ' danger' : cam.state === 'off' ? '' : ' warn');
  $('rbCamStart').disabled = cam.running || !names.length;
  $('rbCamStop').disabled = !cam.running;
  $('rbCamSelect').disabled = cam.running;
  $('rbCamMimic').disabled = cam.running;
  $('rbCamNote').textContent = cam.error ? cam.error
    : cam.running ? `${cam.name || 'Webcam'} · tracking hands, body and people for the twin, follow and autonomy.`
    : 'Studio runs the camera itself; the controller window is not needed.';
  // Ask for the video only once the camera is live (its video server is up), and recover by itself:
  // a failed or dropped stream is retried every second instead of leaving a broken image.
  const live = cam.running && cam.previewPort && cam.state === 'live';
  preview.port = cam.previewPort;
  if (live && !preview.on) { preview.on = true; preview.connect(); }
  if (!live && preview.on) { preview.on = false; preview.stop(); }
  $('rbCamEmpty').textContent = cam.state === 'starting' ? 'Starting the webcam…'
    : cam.state === 'stopping' ? 'Stopping…' : live ? 'Connecting video…' : 'Camera is off.';
}

// Live camera video (MJPEG from the camera service on 127.0.0.1). One connection at a time.
const preview = {
  on: false, port: null, retry: null, check: null,
  show(visible) { $('rbCamView').hidden = !visible; $('rbCamEmpty').hidden = visible; },
  connect() {
    clearTimeout(this.retry); clearTimeout(this.check);
    if (!this.on || !this.port) return;
    const view = $('rbCamView');
    view.onload = () => this.show(true);            // fires on the first frame of the stream
    view.onerror = () => this.again();
    view.src = `http://127.0.0.1:${this.port}/stream.mjpg?t=${Date.now()}`;
    // Some browsers never fire load for a stream that stalls: check that frames really arrive.
    this.check = setTimeout(() => { if (this.on && !view.naturalWidth) this.again(); }, 4000);
  },
  again() {
    this.show(false);
    $('rbCamView').removeAttribute('src');
    clearTimeout(this.retry);
    if (this.on) this.retry = setTimeout(() => this.connect(), 1000);
  },
  stop() {
    clearTimeout(this.retry); clearTimeout(this.check);
    const view = $('rbCamView');
    view.onload = view.onerror = null;
    view.removeAttribute('src');
    this.show(false);
  },
};

function render(r) {
  renderCamera(r);
  renderStatus(r); renderAutonomy(r); renderMotions(r); renderBody(r); renderHands(r); renderHead(r);
  $('rbError').hidden = !Object.keys(r.errors || {}).length;
  $('rbError').textContent = Object.entries(r.errors || {}).map(([k, v]) => `${k}: ${v}`).join(' · ');
}

async function poll() {
  // Wait for the session token (app.js claims it at start) instead of failing with 403.
  if (busy || !token() || document.body.dataset.workspace !== 'robot') return;
  busy = true;
  try { robot = await call('GET', '/api/robot'); render(robot); $('rbOffline').hidden = true; }
  catch (e) { $('rbOffline').hidden = false; $('rbOffline').textContent = `Studio not answering: ${e.message}`; }
  finally { busy = false; }
}

function wire() {
  $('rbCamStart').onclick = () => act({action: 'camera_start', camera: Number($('rbCamSelect').value), mimic: $('rbCamMimic').checked}, 'Camera starting');
  $('rbCamStop').onclick = () => act({action: 'camera_stop'}, 'Camera stopping');
  $('rbStop').onclick = () => act({action: 'stop_all'}, 'Stop sent: all servo outputs released; motions and autonomy off');
  $('rbAutonomy').onchange = e => {
    if (e.target.checked && !autonomyPreview && !confirm('Start autonomy?\n\nThe robot will greet, look at and gesture to people on its own. '
      + 'Only enabled, calibrated body joints move, slowly and inside their limits. Keep the servo power switch in reach; '
      + 'E-STOP or Esc ends it at once.')) { e.target.checked = false; return; }
    if(e.target.checked && autonomyPreview) $('modePreview').click();
    act({action: 'autonomy', on: e.target.checked, previewOnly:autonomyPreview}, `Autonomy ${e.target.checked ? 'on' : 'off'}`);
  };
  $('rbAutonomyTwin').onclick = () => act({action:'autonomy', on:false, previewOnly:true}, 'Autonomy output: twin only');
  $('rbAutonomyRobot').onclick = () => act({action:'autonomy', on:false, previewOnly:false}, 'Autonomy output: robot');
  $('rbSpeed').oninput = e => $('rbSpeedVal').textContent = Number(e.target.value).toFixed(1);
  $('rbMotionStop').onclick = () => act({action: 'motion_stop'}, 'Motion stopped');
  $('rbHandsConnect').onclick = () => act({action: 'hands_connect', port: 'auto'}, 'Mega hand controls ready');
  $('rbHandsRelease').onclick = () => act({action: 'hands_disconnect'}, 'Mega hand outputs released');
  $('rbHandsHome').onclick = () => act({action: 'hands_home'}, 'Hands open, wrists centred');
  $('rbReleaseAll').onclick = () => act({action: 'emergency'}, 'All body outputs off');
  $('rbSayForm').onsubmit = e => {
    e.preventDefault();
    const text = $('rbSayText').value.trim(); if (!text) return;
    act({action: 'head_speak', text}, 'Sent to Thing'); $('rbSayText').value = '';
  };
  document.querySelectorAll('[data-head-action]').forEach(b =>
    b.onclick = () => act({action: 'head_action', name: b.dataset.headAction}, `Head: ${b.textContent}`));
  document.querySelectorAll('[data-tab="robot"]').forEach(b => b.addEventListener('click', () => setTimeout(poll, 0)));
  timer = setInterval(poll, 500);
  poll();
}

wire();
