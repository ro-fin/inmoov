// IRIS tab + header button: the robot's voice (IRIS on the head laptop, through the head agent and
// Studio's head link). Replaces the old Mani voice tab. Never moves a servo except the face actions,
// which go through Studio's validated /api/action like every other command.
const $ = id => document.getElementById(id);
const token = () => sessionStorage.getItem('studio-token') || '';
let shown = '', busy = false;

async function call(method, path, body) {
  const r = await fetch(path, {method, cache: 'no-store', signal: AbortSignal.timeout(5000),
    headers: {'X-Studio-Token': token(), ...(body ? {'Content-Type': 'application/json'} : {})},
    body: body ? JSON.stringify(body) : undefined});
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `Studio answered ${r.status}`);
  return data;
}

function toast(text, kind = '') {
  const t = $('toast'); t.textContent = text; t.dataset.kind = kind; t.hidden = false;
  clearTimeout(toast.timer); toast.timer = setTimeout(() => t.hidden = true, 3800);
}

async function act(body, done) {
  try { await call('POST', '/api/action', body); if (done) toast(done); poll(); }
  catch (e) { toast(e.message, 'danger'); }
}

const STATE = {idle: 'ready', listening: 'listening', thinking: 'thinking', speaking: 'speaking'};

function renderLocal(r) {
  const local = r.live?.iris || {};
  const text = !local.installed ? 'Not installed' : {off: 'Off', starting: 'Starting…', ready: 'Running', error: 'Error'}[local.state] || local.state;
  $('irisLocalState').textContent = text;
  $('irisLocalState').className = 'chip' + (local.state === 'ready' ? ' accent' : local.state === 'error' ? ' danger' : local.state === 'starting' ? ' warn' : '');
  $('irisLocalBtn').textContent = local.running ? 'Stop Thing' : 'Start Thing';
  $('irisLocalBtn').className = local.running ? '' : 'primary';
  $('irisLocalBtn').disabled = !local.installed;
  $('irisLocalLog').textContent = local.state === 'starting'
    ? `Loading hearing and voices… ${local.startingFor || 0} s (the first start downloads about 2 GB of models; later starts take under a minute).`
    : local.state === 'error' ? local.error : local.state === 'ready'
      ? `Brain: ${local.geminiKey ? 'Gemini (cloud), ' + local.localModel + ' when offline' : local.localModel + ' (local; add a Gemini key for better answers)'}`
      : '';
  $('irisKeyState').textContent = local.geminiKey ? 'Gemini key saved on this laptop. Paste a new one to replace it.'
    : 'No Gemini key yet: Thing uses the local model. The key is stored only on this laptop (Head/voice/api_keys.json, never committed).';
}

function render(r) {
  renderLocal(r);
  const head = r.live?.head || {}, iris = head.iris || {};
  const local = r.live?.iris || {};
  const state = local.state === 'starting' ? 'starting'
    : !head.connected ? (head.configured || local.running ? 'offline' : 'not set up')
    : !iris.connected ? 'starting' : (STATE[iris.state] || 'ready');
  const level = !head.connected ? 'off' : iris.state === 'speaking' || iris.state === 'listening' ? 'live' : 'ok';
  // Header button: words + dot, so the state never depends on colour alone.
  $('irisKeyText').textContent = `Thing ${state}`;
  $('irisKeyDot').className = 'dot' + (level === 'live' ? ' ok pulse' : level === 'ok' ? ' ok' : '');
  $('irisKey').setAttribute('aria-label', `Thing's voice: ${state}. Talk with Thing (Alt+I)`);

  $('irisState').textContent = state;
  $('irisState').className = 'chip' + (level === 'off' ? ' warn' : ' accent');
  $('irisFace').textContent = head.ready ? 'Face servos ready' : head.connected ? 'No face board connected (voice only)' : 'Face offline';
  $('irisNote').textContent = head.connected && iris.connected ? '' : head.connected ? 'Waiting for Thing to finish loading…' : local.installed ? (local.running ? 'Thing is starting on this laptop…' : 'Press Start Thing below to run Thing on this laptop.') : !head.configured
    ? 'Set up once: on the head laptop run Head\\START_IRIS.bat and Head\\START_HEAD_AGENT.bat, then copy robot_config.example.json to robot_config.json here with that laptop\'s address and the agent token.'
    : !head.connected ? `Head laptop not reachable${head.error ? ` (${head.error})` : ''}. Start Head\\START_HEAD_AGENT.bat there.` : '';
  const voiceReady = !!(head.connected && iris.connected);
  for (const id of ['irisAskText', 'irisAskBtn', 'irisSayText', 'irisSayBtn']) $(id).disabled = !voiceReady;
  $('irisAskText').placeholder = voiceReady ? 'A question, in Tamil or English' : 'Available when Thing is running';
  document.querySelectorAll('#irisTry button').forEach(b => b.disabled = !voiceReady);
  document.querySelectorAll('[data-iris-face]').forEach(b => b.disabled = !head.ready);

  dispatchEvent(new CustomEvent('studio-robot', {detail: r}));   // thing-voice.js: the microphone and orb
  const lines = (head.voice || []).filter(e => ['user_said', 'reply', 'speaking'].includes(e.kind) && e.text);
  const key = lines.map(e => e.id).join();
  if (key !== shown) {
    shown = key;
    const log = $('irisLog');
    log.replaceChildren(...(lines.length ? lines.slice(-20).map(e => {
      const d = document.createElement('div');
      d.className = 'msg ' + (e.kind === 'user_said' ? 'you' : 'mani');
      d.textContent = e.text;
      return d;
    }) : [Object.assign(document.createElement('p'), {className: 'muted', textContent: 'The conversation with Thing appears here.'})]));
    log.scrollTop = log.scrollHeight;
  }
}

async function poll() {
  if (busy || !token()) return;          // wait for the session token claimed by app.js
  busy = true;
  try { render(await call('GET', '/api/robot')); }
  catch { $('irisKeyText').textContent = 'Thing ?'; }
  finally { busy = false; }
}

function openTab() { document.querySelector('[data-tab="iris"]')?.click(); }

$('irisKey').onclick = openTab;
$('irisLocalBtn').onclick = () => {
  const running = $('irisLocalBtn').textContent === 'Stop Thing';
  act({action: running ? 'iris_stop' : 'iris_start'}, running ? 'Thing stopped' : 'Thing is starting on this laptop…');
};
$('irisKeyForm').onsubmit = e => {
  e.preventDefault();
  const key = $('irisGeminiKey').value.trim(); if (!key) return;
  act({action: 'iris_key', key}, 'Gemini key saved on this laptop');
  $('irisGeminiKey').value = '';              // never kept in the page
};
addEventListener('keydown', e => { if (e.altKey && (e.key === 'i' || e.key === 'I')) { e.preventDefault(); openTab(); } });
$('irisAskForm').onsubmit = e => {
  e.preventDefault();
  const text = $('irisAskText').value.trim(); if (!text) return;
  act({action: 'head_ask', text}, 'Asked Thing'); $('irisAskText').value = '';
};
$('irisSayForm').onsubmit = e => {
  e.preventDefault();
  const text = $('irisSayText').value.trim(); if (!text) return;
  act({action: 'head_speak', text}, 'Thing will say it'); $('irisSayText').value = '';
};
document.querySelectorAll('[data-iris-face]').forEach(b =>
  b.onclick = () => act({action: 'head_action', name: b.dataset.irisFace}, `Face: ${b.textContent}`));
document.querySelectorAll('#irisTry button').forEach(b => b.onclick = () => { $('irisAskText').value = b.textContent; $('irisAskText').focus(); });
setInterval(poll, 1000);
poll();
