// Full robot calibration through Studio's one verified Mega serial owner.
// No browser code opens COM ports or writes a pulse outside the saved limits.
import {armPulse, armValue} from './arm-controls.js';
const $ = id => document.getElementById(id);
const token = () => sessionStorage.getItem('studio-token') || '';
const labels = {leftArm:'Left arm', rightArm:'Right arm', torso:'Torso', neck:'Neck and chin · Mega direct', head:'Face · PCA9685',
  rightHand:'Right hand', leftHand:'Left hand'};
const order = ['rightHand', 'leftHand', 'rightArm', 'leftArm', 'torso', 'neck', 'head'];
const groupKey = j => j.group === 'head' && j.board === 'body' ? 'neck' : j.group;
const twinFor = {eyeLeftX:'eyeLeft', eyeLeftY:'eyeY', eyeRightX:'eyeRight', jaw:'jaw'};
const bodyNames = {rightRotate:'Right front / rotate',leftRotate:'Left front / rotate',
  rightShoulder:'Right top / shoulder',leftShoulder:'Left top / shoulder',
  lean:'Hip / torso lean',neck:'Neck tilt',rothead:'Chin / head rotate'};
const displayName = j => bodyNames[j.id] || j.name;
let robot, selected = '', dirty = false, sending = false, lastMessage = '', pollTimer;

async function api(method, path, body) {
  const response = await fetch(path, {method, cache:'no-store', signal:AbortSignal.timeout(5000),
    headers:{'X-Studio-Token':token(), ...(body ? {'Content-Type':'application/json'} : {})},
    body:body ? JSON.stringify(body) : undefined});
  const data = await response.json();
  if (!response.ok) throw Error(data.error || `Studio answered ${response.status}`);
  return data;
}
const action = body => api('POST', '/api/action', body);
const joint = () => robot?.joints?.find(j => j.id === selected);
const key = j => `${j.board}:${j.board === 'body' ? j.index : j.channel}`;
const active = j => j.board === 'body' ? !!j.enabled : robot?.calibrationActive?.[key(j)] !== undefined;
const currentPulse = j => j.board === 'body' ? j.commandUs :
  robot?.calibrationActive?.[key(j)] ?? (j.board === 'hands' ? j.home : j.homeUs);
const toValue = (j, value) => j.armControl ? armValue(j.armControl, value) : value;
const current = j => toValue(j, currentPulse(j));
const range = j => j.armControl ? [j.armControl.min, j.armControl.max] :
  j.board === 'body' || j.board === 'head' ? j.pulseRange : j.travel;
const home = j => j.armControl ? j.armControl.home : j.board === 'hands' ? j.home : j.homeUs;
const step = j => j.armControl || j.board === 'hands' ? 1 : 10;
const unit = j => j.armControl ? 'InMoov' : j.board === 'hands' ? 'closure' : 'µs';
let queuedMove = null, moving = false;
function message(text, error=false) {
  lastMessage = text;
  $('mcFeedback').textContent = text;
  $('mcFeedback').classList.toggle('warn-text', error);
}

function populate() {
  const old = selected;
  $('mcJoint').replaceChildren(...order.map(group => {
    const opt = document.createElement('optgroup'); opt.label = labels[group];
    for (const j of robot.joints.filter(x => groupKey(x) === group && ['body','hands','head'].includes(x.board))) {
      const item = document.createElement('option'); item.value = j.id;
      item.textContent = `${displayName(j)} · ${j.board === 'head' ? 'PCA ' + j.physicalChannel : 'D' + j.physicalPin}`;
      opt.append(item);
    }
    return opt;
  }));
  selected = robot.joints.some(j => j.id === old) ? old : (robot.joints.find(j => j.id === 'rightThumb')?.id || robot.joints[0]?.id || '');
  $('mcJoint').value = selected;
  dirty = false;
  fillFields();
}

function fillFields() {
  const j = joint(); if (!j) return;
  const values = j.board === 'body' ? [j.pulseRange[0], j.homeUs, j.pulseRange[1]] :
    j.board === 'hands' ? [j.travel[0], j.home, j.travel[1]] : [j.pulseA, j.homeUs, j.pulseB];
  [$('mcMin'),$('mcHome'),$('mcMax')].forEach((input, i) => input.value = values[i]);
  dirty = false;
}

function render() {
  if (!robot) return;
  const j = joint(); if (!j) return;
  const ready = !!robot.boards.body.ready && robot.firmware === 'MEGA';
  const supported = j.board === 'body' || !!robot.channelSupported;
  const peripheral = j.board !== 'head' || !!robot.boards.head.ready;
  const on = active(j), [low, high] = range(j), value = current(j);
  const desired = queuedMove?.id === j.id ? queuedMove.value :
    toValue(j, robot.calibrationTarget?.[key(j)] ?? currentPulse(j));
  $('mcStatus').textContent = !ready ? 'Connect the Mega V4 in the top bar. Calibration records are available offline.' :
    !robot.profileReady ? robot.profileSyncError || 'Mega connected · synchronizing saved servo limits and homes…' :
    !robot.channelSupported ? 'Mega connected. Upload V4 firmware for individual hand and head calibration.' :
    !robot.boards.head.ready ? 'Mega connected · body and hands ready · head PCA9685 not detected.' :
    'Mega connected · body, hands and head PCA9685 ready.';
  $('mcGroup').textContent = labels[groupKey(j)] || j.group;
  $('mcName').textContent = displayName(j);
  $('mcPin').textContent = j.board === 'head' ? `Mega SDA20/SCL21 · PCA ${j.physicalChannel}` : `Mega D${j.physicalPin}`;
  const acknowledged = (j.board === 'body' ? j.confirmedEnabled && j.ackUs === currentPulse(j) :
    robot.calibrationAck?.[key(j)] === value) && Math.abs(desired-value) < 0.01;
  $('mcDot').className = 'dot' + (on && acknowledged ? ' ok' : on ? ' busy' : '');
  $('mcAck').textContent = on ? acknowledged ? `Mega acknowledged ${currentPulse(j)} ${j.board === 'hands' ? 'closure' : 'µs'} · expected pose` : 'Command queued · awaiting Mega acknowledgement' : 'No active calibration request';
  $('mcSource').textContent = j.source;
  const notes = j.board === 'body' ? [
    `Mega D${j.physicalPin} · ${displayName(j)}`,
    `Saved pulse ${j.pulseRange.join('–')} µs · home ${j.homeUs} µs`,
    j.armControl ? `InMoov ${low}–${high} · home ${home(j)} · increasing command ${j.armControl.direction < 0 ? 'decreases' : 'increases'} pulse` :
      'Servo command angle is a scale, not measured position.'
  ] : j.board === 'hands' ? [
    `Mega D${j.physicalPin} · closure ${low}–${high} · home ${j.home}`,
    `Firmware closure ${j.firmwareRange.join('–')} · servo angle ${j.servoAngles.join('–')}°`,
    'Hand pulse mapping is fixed in Mega firmware. Saved travel may only narrow it.'
  ] : [
    `Logical channel ${j.channel} → PCA output ${j.physicalChannel} · ${j.status.replaceAll('_',' ')}`,
    `${j.labels[0]} ${j.pulseA} µs · rest ${j.homeUs} µs · ${j.labels[1]} ${j.pulseB} µs`,
    `Firmware pulse bounds ${j.firmwarePulseRange.join('–')} µs${j.status !== 'confirmed' ? ' · recheck before motion' : ''}`
  ];
  $('mcData').replaceChildren(...notes.map(text => {const p=document.createElement('p'); p.textContent=text; return p;}));
  $('mcBounds').textContent = j.board === 'head' ? 'A and B keep their recorded direction. Both and rest must remain inside firmware bounds.' :
    j.board === 'hands' ? 'Minimum ≤ home ≤ maximum; limits remain inside the firmware closure range.' :
    'Minimum ≤ home ≤ maximum. Tested safety and torso/neck limits are checked when saved.';
  $('mcHeadVerifyWrap').hidden = j.board !== 'head';
  const saveBlocked = on || !!robot.playing || !!robot.recording || !!robot.motion?.active || !!robot.autonomy?.on ||
    Object.keys(robot.calibrationActive || {}).length > 0 || robot.joints.some(x => x.board === 'body' && x.enabled);
  $('mcRestoreSaved').disabled = saveBlocked || sending;
  $('mcRobotHome').disabled = !ready || !robot.profileReady || sending ||
    !!robot.playing || !!robot.recording || !!robot.motion?.active || !!robot.autonomy?.on;
  $('mcSave').disabled = saveBlocked;
  for (const id of ['mcMin','mcHome','mcMax']) $(id).disabled = saveBlocked;
  $('mcEnable').disabled = !ready || !robot.profileReady || !supported || !peripheral || on ||
    (j.board === 'body' && (robot.joints.some(x => x.board === 'body' && x.enabled) || Object.keys(robot.calibrationActive || {}).length > 0)) ||
    !!robot.playing || !!robot.motion?.active ||
    !!robot.autonomy?.on || j.board === 'head' && !$('mcHeadVerify').checked;
  $('mcOff').disabled = !ready || !supported || !on;
  $('mcSlider').min = low; $('mcSlider').max = high;
  $('mcSlider').disabled = !ready || !robot.profileReady || !supported || !peripheral || !on;
  if (document.activeElement !== $('mcSlider')) $('mcSlider').value = desired;
  $('mcValue').textContent = `${Number(desired.toFixed(1))} ${unit(j)}`;
  for (const id of ['mcMinus','mcPlus','mcHomeBtn']) $(id).disabled = $('mcSlider').disabled;
  if (!dirty && document.activeElement !== $('mcMin') && document.activeElement !== $('mcHome') && document.activeElement !== $('mcMax')) fillFields();
}

async function poll() {
  try {
    if (token()) {
      const next = await api('GET', '/api/robot');
      const changed = !robot || next.joints.map(j=>j.id).join() !== robot.joints.map(j=>j.id).join();
      robot = next;
      if (changed) populate();
      render();
    }
  } catch (error) { $('mcStatus').textContent = `Studio unavailable: ${error.message}`; }
  pollTimer = setTimeout(poll, 1000);
}

async function send(body, success) {
  if (sending) return false;
  sending = true;
  try { await action(body); message(success); await pollOnce(); return true; }
  catch (error) { message(error.message, true); return false; }
  finally { sending = false; }
}
async function pollOnce() { robot = await api('GET','/api/robot'); render(); }

async function enable() {
  const j = joint(); if (!j) return;
  $('modeRobot').click();
  if (j.board === 'body') await send({action:'cal_body_enable', index:j.index}, 'Enable at home queued; the twin shows the expected pose.');
  else await send({action:'cal_channel', board:j.board, channel:j.channel, operation:'enable',
    confirmedChannel:j.board === 'head' && $('mcHeadVerify').checked}, 'Single channel home queued; wait for the Mega acknowledgement.');
}
async function release() {
  const j = joint(); if (!j) return;
  queuedMove = null;
  while (moving) await new Promise(resolve => setTimeout(resolve, 20));
  if (j.board === 'body') await send({action:'off', index:j.index}, 'Body output release queued.');
  else await send({action:'cal_channel', board:j.board, channel:j.channel, operation:'off'}, 'Channel release queued.');
}
function move(target) {
  const j = joint(); if (!j || !active(j) || !Number.isFinite(target)) return;
  target = Math.round(target);
  const [lo,hi] = range(j);
  if (target < lo || target > hi) {
    $('mcSlider').value = current(j);
    return message(`Move within ${lo}–${hi} ${unit(j)}.`, true);
  }
  queuedMove = {id:j.id, value:target};
  $('mcValue').textContent = `${target} ${unit(j)}`;
  if (moving) return;
  moving = true;
  (async () => {
    try {
      while (queuedMove) {
        const next = queuedMove; queuedMove = null;
        const selectedJoint = robot?.joints?.find(x => x.id === next.id);
        if (!selectedJoint || !active(selectedJoint)) continue;
        const payload = selectedJoint.board === 'body' ? {action:'cal_body_move', index:selectedJoint.index,
          us:selectedJoint.armControl ? armPulse(selectedJoint.armControl, next.value) : next.value} :
          {action:'cal_channel', board:selectedJoint.board, channel:selectedJoint.channel, operation:'move', value:next.value};
        await send(payload, `${next.value} ${unit(selectedJoint)} target queued.`);
      }
    } finally { moving = false; }
  })();
}
async function save() {
  const j = joint(); if (!j || active(j)) return message('Release this output before saving.', true);
  const values = [$('mcMin'),$('mcHome'),$('mcMax')].map(input => Number(input.value));
  if (!values.every(Number.isInteger)) return message('Enter whole numbers for all three limits.', true);
  const [a,homeValue,b] = values;
  if (j.board === 'body') {
    if (await send({action:'calibrate', index:j.index, minUs:a, restUs:homeValue, maxUs:b}, 'Body limits validated. Saving session…')) {
      if (await send({action:'save'}, 'Body calibration saved.')) dirty=false;
    }
  } else {
    const payload = j.board === 'hands' ? {minValue:a, homeValue, maxValue:b} : {aUs:a, homeUs:homeValue, bUs:b};
    if (await send({action:'cal_channel', board:j.board, channel:j.channel, operation:'save', values:payload}, 'Calibration saved inside firmware safety bounds.')) dirty=false;
  }
}

$('mcJoint').onchange = event => {
  queuedMove = null;
  selected = event.target.value; $('mcHeadVerify').checked=false; fillFields(); render();
  const target = twinFor[selected] || selected;
  dispatchEvent(new CustomEvent('mega-calibrator-select', {detail:{id:target}}));
  const j = joint();
  const view = j?.board === 'head' ? 'head' : j?.board === 'hands' ? 'hands' : 'front';
  document.querySelector(`[data-view="${view}"]`)?.click();
};
addEventListener('twin-joint-selected', event => {
  if (!robot) return;
  const match = robot.joints.find(j => j.id === event.detail?.id || j.twin === event.detail?.id);
  if (!match || match.id === selected) return;
  queuedMove = null;
  selected = match.id; $('mcJoint').value = selected;
  $('mcHeadVerify').checked = false;
  fillFields(); render();
  document.querySelector('[data-tab="control"]')?.click();
});
$('mcHeadVerify').onchange = render;
for (const id of ['mcMin','mcHome','mcMax']) $(id).addEventListener('input', () => {dirty=true;});
$('mcSave').onclick = save;
$('mcEnable').onclick = enable;
$('mcOff').onclick = release;
$('mcSlider').oninput = event => move(Number(event.target.value));
$('mcMinus').onclick = () => move(current(joint()) - step(joint()));
$('mcPlus').onclick = () => move(current(joint()) + step(joint()));
$('mcHomeBtn').onclick = () => move(home(joint()));
$('mcRobotHome').onclick = async () => {
  queuedMove = null;
  while (moving) await new Promise(resolve => setTimeout(resolve, 20));
  await send({action:'home_position'}, 'Saved home requested for enabled joints; camera follow paused.');
};
$('mcRestoreSaved').onclick = async () => {
  queuedMove = null;
  while (moving) await new Promise(resolve => setTimeout(resolve, 20));
  if (await send({action:'restore_saved_calibration'}, 'Saved body, hand and head calibration restored. Outputs off.')) {
    dirty = false; fillFields(); render();
  }
};
poll();
