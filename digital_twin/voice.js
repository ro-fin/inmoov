// Voice tab: drives the Mani voice service through /api/voice. Never sends servo commands.
const $ = id => document.getElementById(id);
const token = () => sessionStorage.getItem('studio-token') || '';
const STATE_TEXT = {off: 'Off', starting: 'Starting…', listening: 'Listening', 'mic-off': 'Mic off',
  thinking: 'Thinking…', speaking: 'Speaking', stopped: 'Off'};
let lastId = 0, timer = null, snapshot = {running: false, state: 'off'};

async function api(method, body) {
  const r = await fetch('/api/voice' + (method === 'GET' ? `?after=${lastId}` : ''), {
    method, cache: 'no-store', signal: AbortSignal.timeout(4000),
    headers: {'X-Studio-Token': token(), ...(body ? {'Content-Type': 'application/json'} : {})},
    body: body ? JSON.stringify(body) : undefined});
  const data = await r.json().catch(() => ({}));
  if (!r.ok && data.error) throw new Error(data.error);
  return data;
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

function addEvent(ev) {
  const log = $('voiceLog');
  if (log.firstElementChild?.classList.contains('muted')) log.textContent = '';
  let node = null;
  if (ev.kind === 'heard') {
    node = el('div', 'msg you', ev.text);
    const how = ev.engine === 'typed' ? 'typed' : `${ev.engine} · ${ev.asr_s}s`;
    node.append(el('span', 'meta', how));
  } else if (ev.kind === 'reply') {
    node = el('div', 'msg mani', ev.text);
    const meta = [ev.lang === 'ta' ? 'தமிழ்' : 'English'];
    if (ev.gesture) meta.push(`gesture: ${ev.gesture} (motion off)`);
    if (ev.reaction_s != null) meta.push(`voice after ${ev.reaction_s}s`);
    node.append(el('span', 'meta', meta.join(' · ')));
  } else if (ev.kind === 'match' && ev.decision !== 'accept') {
    node = el('p', 'note', ev.decision === 'confirm' ? `Not sure: asking about ${ev.intent}` : 'Did not understand');
  } else if (ev.kind === 'ignored') {
    node = el('p', 'note', ev.text);
  } else if (ev.kind === 'status' || ev.kind === 'ready') {
    node = el('p', 'note', ev.text);
  } else if (ev.kind === 'error') {
    node = el('p', 'err', ev.text);
  }
  if (!node) return;
  log.append(node);
  while (log.children.length > 120) log.firstElementChild.remove();
  log.scrollTop = log.scrollHeight;
}

function render(s) {
  snapshot = s;
  const state = s.running ? (s.ready ? s.state : 'starting') : 'off';
  $('voiceState').textContent = STATE_TEXT[state] || state;
  $('voiceState').className = 'chip' + (state === 'speaking' || state === 'listening' ? ' accent' : state === 'off' ? '' : ' warn');
  $('voiceAwake').hidden = !(s.running && s.awake);
  $('voiceLevel').style.width = Math.min(100, Math.round((s.level || 0) * 600)) + '%';
  $('voiceStart').disabled = s.running;
  $('voiceStop').disabled = !s.running;
  $('voiceMic').disabled = $('voiceHush').disabled = !s.ready;
  $('voiceMic').checked = !!s.mic;
  $('voiceStatus').textContent = s.error ? s.error
    : !s.installed ? 'Voice stack not installed. Run SETUP_VOICE.ps1.'
    : !s.running ? 'Mani is off.'
    : !s.ready ? 'Loading speech models (about 15 s)…'
    : s.mic ? 'Say “Hey Mani” or “ஹே மணி”.' : 'Microphone off. You can still type.';
  // Header key: visible from every tab.
  const key = $('maniKey');
  key.classList.toggle('on', s.running && s.ready);
  key.classList.toggle('starting', s.running && !s.ready);
  key.classList.toggle('live', ['listening', 'speaking', 'thinking'].includes(s.state));
  key.setAttribute('aria-pressed', String(!!s.running));
  key.title = s.error || (!s.installed ? 'Voice stack not installed. Run SETUP_VOICE.ps1.' : "Turn Mani's voice on or off (Alt+M)");
  $('maniKeyText').textContent = !s.running ? 'Mani off' : !s.ready ? 'Mani starting…'
    : s.state === 'speaking' ? 'Mani speaking' : s.mic ? 'Mani listening' : 'Mani on · mic off';
  for (const ev of s.events || []) { addEvent(ev); lastId = Math.max(lastId, ev.id); }
}

async function poll() {
  clearTimeout(timer);
  const visible = !$('voiceLog').closest('[data-panel]').hidden;
  try { render(await api('GET')); }
  catch { /* studio offline: app.js already reports it */ }
  timer = setTimeout(poll, visible ? 250 : snapshot.running ? 600 : 1500);
}

async function act(body) {
  try { render(await api('POST', body)); } catch (e) { $('voiceStatus').textContent = e.message; }
  poll();
}

$('voiceStart').onclick = () => act({action: 'start'});
$('voiceStop').onclick = () => act({action: 'stop'});
$('voiceHush').onclick = () => act({action: 'hush'});
$('voiceMic').onchange = e => act({action: 'mic', on: e.target.checked});
$('voiceForm').onsubmit = e => {
  e.preventDefault();
  const text = $('voiceText').value.trim();
  if (!text || !snapshot.ready) return;
  $('voiceText').value = '';
  act({action: 'text', text});
};
$('voiceTry').onclick = e => {
  if (e.target.tagName !== 'BUTTON' || !snapshot.ready) return;
  act({action: 'text', text: e.target.textContent});
};
let busy = false;
function toggleMani() { if (!busy) { busy = true; act({action: snapshot.running ? 'stop' : 'start'}).finally(() => busy = false); } }
$('maniKey').onclick = toggleMani;
addEventListener('keydown', e => {
  if (e.altKey && !e.ctrlKey && !e.metaKey && !e.repeat && e.key.toLowerCase() === 'm'
      && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) { e.preventDefault(); toggleMani(); }
});
document.querySelector('[data-tab="voice"]').addEventListener('click', () => setTimeout(poll, 0));
poll();
