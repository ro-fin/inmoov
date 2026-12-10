"""Local InMoov Studio: existing controller, HTTP presentation, no remote hosting."""
import argparse
import json
import queue
import secrets
import threading
import time
import webbrowser
from collections import deque
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tkinter as tk

from arm_desktop import App, NAMES, PINS, SESSION, PIN_INDEX, TORSO, validate, upgrade_session
from calibrator_motion import GestureRun, GESTURE_NAMES, JOINT_SAFETY, safety_rules, PINS as MOTION_PINS, apply_safety
import robot_registry
import mega_calibration
from mega_face_link import MegaFaceLink
from hands_link import HandsLink, MegaHandsLink
from robot_hub import RobotHub

# Camera targets are shown on the twin only (FULL_ROBOT_PLAN.md step 1); older than this they count as stale.
CAMERA_STALE_SECONDS = 0.5
REGISTRY_REFRESH_SECONDS = 2.0

ROOT = Path(__file__).parent
WEB = ROOT / 'digital_twin'


class ControllerJob:
    """A timed-out request cannot run later after the browser has given up."""
    def __init__(self):
        self.result = queue.Queue(maxsize=1)
        self.lock = threading.Lock()
        self.started = False
        self.cancelled = False

    def start(self):
        with self.lock:
            if self.cancelled:
                return False
            self.started = True
            return True

    def cancel(self):
        with self.lock:
            self.cancelled = True

    def put(self, value):
        self.result.put(value)

    def get(self, timeout):
        return self.result.get(timeout=timeout)


class Studio(RobotHub, App):
    def __init__(self, root):
        self.activity = deque(maxlen=40)
        self.ack = [None] * len(PINS)
        self.confirmed_enabled = [False] * len(PINS)
        self.jobs = queue.Queue()
        self.snapshot = {}
        self.last_client = 0
        self.browser_lost = False
        self.angle_ranges = [None] * len(PINS)
        self.gesture = None
        self.gesture_status = 'Choose a hand sign. Left arm · Mega D40/D36/D38/D34.'
        # Whole-robot view (robot_registry): per-joint Follow switches (runtime only, off at start)
        # and the latest camera targets. Step 1 stores and reports them; no servo follows yet.
        self.follow = [False] * len(PINS)
        self.camera_targets = {}
        self.camera_source = ''
        self.camera_at = 0.0
        self.registry = None
        self.registry_key = None
        self.registry_at = 0.0
        self.calibration_active = {}
        self.calibration_ack = {}
        self.calibration_target = {}
        self.calibration_last_step = 0.0
        self.profile_sync_pending = 0
        self.resync_after_off = False
        self.profile_sync_error = ''
        self.hub_init()          # hands link, head link, motions, behaviour (robot_hub.py)
        super().__init__(root)
        self.link.mode = 'framed'
        self.link.allowed_firmware = {'MEGA'}
        root.withdraw()
        self.status.set('Preview ready. Connect the Mega when you want to control the robot.')
        self._pump_after_id = self.root.after(20, self.pump)

    def log(self, label, stage, pin=None, us=None):
        self.activity.appendleft(dict(time=time.strftime('%H:%M:%S'), label=label,
                                       stage=stage, pin=pin, us=us, id=time.monotonic_ns()))

    def on_link_event(self, kind, text):
        if kind == 'line':
            fields = text.split(',')
            if fields[0] == 'PROFILE_OK':
                self.profile_sync_pending = max(0, self.profile_sync_pending - 1)
            if fields[0] in ('OK', 'STATE') and len(fields) == 3:
                try:
                    pin, us = int(fields[1]), int(fields[2])
                except ValueError:
                    return
                if pin in PIN_INDEX and (us == 0 or 500 <= us <= 2500):
                    i = PIN_INDEX[pin]
                    self.confirmed_enabled[i] = us != 0
                    if us:
                        self.ack[i] = us
                    if fields[0] == 'OK':
                        if self.gesture:
                            self.gesture.acknowledge(pin,us)
                        self.log(f'{NAMES[i]} · {us} µs', 'Acknowledged', pin, us)
            elif fields[0] == 'OFF' and len(fields) == 2 and fields[1].isdigit():
                pin = int(fields[1])
                if pin in PIN_INDEX:
                    self.confirmed_enabled[PIN_INDEX[pin]] = False
                    self.log(NAMES[PIN_INDEX[pin]] + ' released', 'Acknowledged', pin)
            elif text == 'ALL_OFF':
                self.confirmed_enabled = [False] * len(PINS)
                self.log('All outputs off', 'Acknowledged')
                if self.resync_after_off:
                    self.resync_after_off = False
                    try: self.queue_profiles()
                    except ValueError as exc:
                        self.profile_sync_error = str(exc)
                        self.link.off()
            elif text.startswith('FACE_STATUS,'):
                if isinstance(self.face_link, MegaFaceLink):
                    self.face_link.pca_ready = text == 'FACE_STATUS,1'
            elif text.startswith('FACE_MOTION,') and isinstance(self.face_link, MegaFaceLink):
                self.face_link.settled = text == 'FACE_MOTION,1'
            elif text.startswith('HAND_MOTION,') and isinstance(self.hands_link, MegaHandsLink):
                self.hands_link.settled = text == 'HAND_MOTION,1'
            elif fields[0] == 'HAND_OK' and len(fields) == 3:
                try:
                    index, value = int(fields[1]), int(fields[2])
                    key = f'hands:{23 + 2*index}'
                    if self.calibration_active.get(key) == value:
                        self.calibration_ack[key] = value
                except ValueError:
                    pass
            elif text == 'FACE_OK':
                for key, value in self.calibration_active.items():
                    if key.startswith('head:'):
                        self.calibration_ack[key] = value
                        break
        elif kind in ('error', 'reset', 'closed', 'connected', 'recovering'):
            self.calibration_active.clear()
            self.calibration_ack.clear()
            self.calibration_target.clear()
            self.profile_sync_pending = 0
            self.resync_after_off = False
            self.profile_sync_error = ''
            if kind == 'connected' and self.link.firmware == 'MEGA':
                if not isinstance(self.hands_link, MegaHandsLink):
                    self.hands_link.disconnect(quiet=True)
                    self.hands_link = MegaHandsLink(self.link, text)
                if self.link.face_supported:
                    self.face_link = MegaFaceLink(self.link)
                    self.link.send({'type':'FACE_STATUS'})
                else:
                    self.face_link = self.head_link
                self.hands_link.port = text
                self.hands_link.connect()
                try: self.queue_profiles()
                except ValueError as exc:
                    self.profile_sync_error = str(exc)
                    self.link.off()
            elif kind in ('reset', 'recovering'):
                if isinstance(self.hands_link, MegaHandsLink):
                    self.hands_link.state = 'disconnected'
                if isinstance(self.face_link, MegaFaceLink): self.face_link.pca_ready = False
            elif kind in ('closed', 'error'):
                if isinstance(self.hands_link, MegaHandsLink):
                    self.hands_link = HandsLink(lambda event, value: self.hub_events.append(('hands', event, value)))
                self.face_link = self.head_link
            if self.gesture:
                self.gesture = None
                self.gesture_status = 'Gesture stopped: connection changed. Start again explicitly.'
            self.ack = [None] * len(PINS)
            self.confirmed_enabled = [False] * len(PINS)
            if kind != 'connected':
                # A lost or reset body link ends camera Follow, motions and autonomy (re-arm explicitly).
                self.follow = [False] * len(PINS)
                self.hub_link_lost('Body link changed')
            self.log(text, 'Connected' if kind == 'connected' else 'Connection')

    def dispatch(self, action, capture=True):
        if action['type'] == 'SET' and 'angleRange' not in action:
            if action.get('pin') not in PIN_INDEX: raise ValueError('Invalid body channel.')
            i = PIN_INDEX[action['pin']]
            # Right arm and torso (index 4+) use calibrated ANGLE commands when a scale is set.
            if i>=4 and self.angle_ranges[i] is not None:
                action = dict(action, angleRange=list(self.angle_ranges[i]),
                              pulseRange=[self.profiles[i]['minUs'], self.profiles[i]['maxUs']])
        ready = self.ready
        super().dispatch(action, capture)
        if ready:
            pin = action.get('pin')
            self.log((NAMES[PIN_INDEX[pin]] if pin else 'All joints') + ' · ' + action['type'],
                     'Queued', pin, action.get('us'))

    def queue_profile(self, joint):
        if self.link.firmware != 'MEGA' or self.link.connection_state != 'connected':
            return
        board = joint['board']
        if board == 'body':
            action = dict(type='PROFILE_BODY', index=joint['channel'],
                          min=joint['pulseRange'][0], max=joint['pulseRange'][1], home=joint['homeUs'])
        elif board == 'hands':
            action = dict(type='PROFILE_HAND', index=(joint['channel']-23)//2,
                          min=joint['travel'][0], max=joint['travel'][1], home=joint['home'])
        else:
            action = dict(type='PROFILE_FACE', index=joint['channel'],
                          min=joint['pulseRange'][0], max=joint['pulseRange'][1], home=joint['homeUs'])
        self.link.send(action)
        self.profile_sync_pending += 1

    def queue_profiles(self):
        registry = self.refresh_registry(force=True)
        if registry['errors']:
            raise ValueError('Cannot synchronize Mega profiles: ' + str(registry['errors']))
        self.profile_sync_error = ''
        for joint in registry['joints']:
            self.queue_profile(joint)

    def sync(self):
        super().sync()
        snap = dict(
            ready=self.ready, busy=self.busy, status=self.status.get(),
            profileReady=self.profile_sync_pending == 0 and not self.resync_after_off and not self.profile_sync_error,
            profileSyncError=self.profile_sync_error,
            # Report the newest requested pulse, including one still waiting for the serial worker,
            # so the browser never snaps a slider back to the previous command.
            profiles=[dict(p) for p in self.profiles],
            positions=[self.pending.get(i, us) for i, us in enumerate(self.positions)],
            enabled=list(self.enabled), acknowledged=list(self.ack),
            confirmedEnabled=list(self.confirmed_enabled),
            recording=self.recording, playing=self.playing or self.gesture is not None,
            gesture=self.gesture.state() if self.gesture else dict(active=False),
            gestureStatus=self.gesture_status, gestures=list(GESTURE_NAMES), safety=safety_rules(),
            sequenceStatus=self.sequence_status.get(), sequenceValid=self.sequence_valid(),
            loop=self.loop.get(), activity=list(self.activity),
            ports=list(self.ports['values']), port=self.port.get(), session=self.data(),
            firmware=self.firmware)
        age = time.monotonic() - self.camera_at if self.camera_at else None
        snap['follow'] = list(self.follow)
        snap['camera'] = dict(source=self.camera_source, targets=dict(self.camera_targets),
                              age=None if age is None else round(age, 3),
                              stale=age is None or age > CAMERA_STALE_SECONDS)
        snap.update(self.hub_snapshot())
        snap['link'] = dict(retries=self.link.retry_count, reconnects=self.link.reconnect_count,
                            badFrames=self.link.bad_frames, browserPaused=self.browser_lost,
                            ioRecoveries=self.link.io_recoveries, state=self.link.connection_state,
                            lastFault=self.link.last_fault, mode=self.link.mode,inFlight=self.link.in_flight)
        self.snapshot = snap            # one assignment: HTTP threads never see a half-built state

    def flush(self):
        # Keep only the newest slider value until the serial worker has room.
        if self.link.commands.qsize() < 2:
            super().flush()

    def pump(self):
        # Tests and the launcher may call pump directly; keep exactly one Tk timer.
        after_id = self._pump_after_id
        self._pump_after_id = None
        if after_id is not None:
            try: self.root.after_cancel(after_id)
            except tk.TclError: pass
        for _ in range(16):
            try:
                body, result = self.jobs.get_nowait()
            except queue.Empty:
                break
            if isinstance(result, ControllerJob) and not result.start():
                continue
            try:
                result.put((200, self.action(body)))
            except (ValueError, KeyError, TypeError) as exc:
                result.put((400, dict(error=str(exc))))
            except Exception as exc:
                self.log(str(exc), 'Error')
                result.put((500, dict(error=str(exc))))
        if self.busy and time.monotonic() - self.last_client > 6.0 and not self.browser_lost:
            self.browser_lost = True
            self.emergency()
            self.status.set('Browser heartbeat paused. Outputs off; USB connection kept open.')
            self.log('Browser heartbeat paused; outputs off', 'Connection')
        elif self.browser_lost and time.monotonic() - self.last_client <= 6.0:
            self.browser_lost = False
            self.log('Browser heartbeat restored; outputs remain off', 'Connection')
        if self.gesture:
            try:
                if not self.ready:
                    raise RuntimeError('Gesture stopped: Mega connection unavailable.')
                values=self.gesture.next_frame(time.monotonic())
                if values is not None:
                    for pin,us in zip(MOTION_PINS,values):
                        self.dispatch(dict(type='SET',pin=pin,us=us),capture=False)
                self.gesture_status = self.gesture.state()['label']+' · '+self.gesture.state()['phase'].replace('_',' ')+' · cycle '+str(self.gesture.cycles+1)
                if self.gesture.finished:
                    self.gesture_status='Home commands acknowledged · gesture complete · outputs releasing.'
                    self.gesture=None
                    for pin in MOTION_PINS:
                        self.dispatch(dict(type='OFF',pin=pin),capture=False)
            except (RuntimeError,ValueError) as exc:
                self.emergency()
                self.gesture_status=str(exc)
        self.calibration_tick()
        try:
            self.refresh_registry()
            self.hub_tick()
        except Exception as exc:
            self.log(f'Robot hub error: {exc}', 'Error')
            try:
                self.emergency()
            except Exception as stop_exc:
                self.log(f'Emergency after hub error failed: {stop_exc}', 'Error')
        try:
            # The page reads the state twice a second; 20 rebuilds a second is plenty (actions rebuild at once).
            now = time.monotonic()
            if now - getattr(self, 'synced_at', 0.0) >= 0.05:
                self.synced_at = now
                self.sync()
        except Exception as exc:
            self.log(f'State update error: {exc}', 'Error')
        finally:
            try:
                if self.root.winfo_exists():
                    self._pump_after_id = self.root.after(10, self.pump)
            except tk.TclError:
                pass

    def cancel_scheduled(self):
        super().cancel_scheduled()
        after_id = getattr(self, '_pump_after_id', None)
        if after_id is not None:
            try: self.root.after_cancel(after_id)
            except tk.TclError: pass
            self._pump_after_id = None

    def refresh_registry(self, force=False):
        """Rebuild the whole-robot registry when body calibration changes, and every few seconds
        so edits to the hands settings or head calibration log are picked up."""
        key = json.dumps(self.profiles, sort_keys=True)
        now = time.monotonic()
        if force or key != self.registry_key or now - self.registry_at >= REGISTRY_REFRESH_SECONDS:
            self.registry = robot_registry.build([dict(p) for p in self.profiles], JOINT_SAFETY.keys(), TORSO.keys())
            if key != self.registry_key:
                self.motions_loaded = False     # limits changed: revalidate every motion against them
            self.registry_key, self.registry_at = key, now
        return self.registry

    def camera_update(self, body):
        """Store camera joint targets for the twin. Values are clamped to each joint's calibrated range;
        unknown joints are rejected. Nothing is sent to a board."""
        if not isinstance(body, dict) or not isinstance(body.get('joints'), dict) or not body['joints']:
            raise ValueError('Expected {"joints": {id: value}}.')
        if len(body['joints']) > 64:
            raise ValueError('Too many joints in one update.')
        source = body.get('source', 'camera')
        if not isinstance(source, str) or not 0 < len(source) <= 32:
            raise ValueError('Invalid source name.')
        joints = {j['id']: j for j in self.refresh_registry()['joints']}
        targets, clamped = {}, []
        for ident, value in body['joints'].items():
            joint = joints.get(ident)
            if joint is None:
                raise ValueError(f'Unknown joint {ident!r}.')
            if type(value) not in (int, float) or value != value or value in (float('inf'), float('-inf')):
                raise ValueError(f'{ident}: value must be a finite number.')
            if joint['unit'] == 'deg':
                lo, hi = sorted(joint['angleRange'])
            elif joint['unit'] == 'closure':
                lo, hi = joint['travel']
            else:
                lo, hi = 0.0, 1.0
            limited = max(lo, min(hi, value))
            if limited != value:
                clamped.append(ident)
            targets[ident] = round(limited, 3)
        self.camera_targets = targets
        self.camera_source = source
        self.camera_at = time.monotonic()
        return dict(accepted=len(targets), clamped=clamped, servos=any(self.follow))

    def robot_view(self):
        """Registry plus live state, for GET /api/robot (built on the Tk thread)."""
        registry = self.refresh_registry()
        joints = []
        for j in registry['joints']:
            j = dict(j)
            if j['board'] == 'body':
                i = PIN_INDEX[j['channel']]
                us = self.pending.get(i, self.positions[i])
                j.update(enabled=bool(self.enabled[i]), confirmedEnabled=bool(self.confirmed_enabled[i]),
                         follow=bool(self.follow[i]), calibrated=self.calibrated(i), index=i, commandUs=us,
                         commandDeg=robot_registry.us_to_deg(us, j['scale']), ackUs=self.ack[i])
            j['camera'] = self.camera_targets.get(j['id'])
            joints.append(j)
        age = time.monotonic() - self.camera_at if self.camera_at else None
        return dict(format=registry['format'], version=registry['version'], joints=joints, errors=registry['errors'],
                    calibrationActive=dict(self.calibration_active), calibrationAck=dict(self.calibration_ack),
                    calibrationTarget=dict(self.calibration_target),
                    profileReady=self.profile_sync_pending == 0 and not self.resync_after_off and not self.profile_sync_error,
                    profileSyncError=self.profile_sync_error,
                    channelSupported=bool(getattr(self.link, 'channel_supported', False)),
                    boards=dict(body=dict(ready=self.ready, busy=self.busy, port=self.port.get(),
                                          state=self.link.connection_state, browserPaused=self.browser_lost),
                                hands=dict(owner='hub' if self.hands_link.ready else 'hands/controller_app.py',
                                           link=self.hands_link.state, port=self.hands_link.port),
                                head=dict(configured=self.head_link.configured or self.link.firmware == 'MEGA',
                                          connected=self.head_state['connected'] or self.face_link.connected,
                                          ready=self.face_link.ready, error=self.head_state['error'])),
                    motion=dict(active=bool(self.player), name=self.player_name, available=sorted(self.motions)),
                    autonomy=dict(on=self.autonomy, installed=self.engine is not None, previewOnly=self.autonomy_preview,
                                  state=self.engine.state() if self.engine else None),
                    camera=dict(source=self.camera_source, age=None if age is None else round(age, 3),
                                stale=age is None or age > CAMERA_STALE_SECONDS),
                    gesture=bool(self.gesture), recording=self.recording, playing=self.playing,
                    live=self.hub_snapshot(), firmware=getattr(self, 'firmware', None))

    def act_cal_channel(self, body):
        """One hand or PCA channel at a time through the verified Mega V3 link."""
        board, channel, operation = body.get('board'), body.get('channel'), body.get('operation')
        if board not in ('hands', 'head') or type(channel) is not int or operation not in ('enable', 'move', 'off', 'save'):
            raise ValueError('Choose one Mega hand or head channel and operation.')
        joints = {j['channel']: j for j in self.refresh_registry(force=True)['joints'] if j['board'] == board}
        if channel not in joints:
            raise ValueError('Unknown calibration channel.')
        joint = joints[channel]
        key = f'{board}:{channel}'
        if operation == 'save':
            if (self.calibration_active or any(self.enabled) or self.gesture or self.recording or
                    self.playing or self.player or self.autonomy):
                raise ValueError('Release all outputs and stop motion before saving calibration.')
            values = body.get('values')
            mega_calibration.save_joint(board, channel, values)
            if isinstance(self.face_link, MegaFaceLink):
                self.face_link.reload_calibration()
            self.refresh_registry(force=True)
            updated = next(j for j in self.registry['joints'] if j['board'] == board and j['channel'] == channel)
            self.queue_profile(updated)
            return dict(saved=True, channel=channel)
        if not self.ready or self.firmware != 'MEGA' or not self.link.channel_supported:
            raise ValueError('Connect the Mega V3 controller first.')
        if self.gesture or self.recording or self.playing or self.player or self.autonomy or any(self.enabled):
            raise ValueError('Stop motions and release body joints before calibrating a hand or face channel.')
        if board == 'head' and not self.face_link.ready:
            raise ValueError('Head PCA9685 not detected on the Mega.')
        if board == 'hands' and not self.hands_link.ready:
            raise ValueError('Mega hand link is not ready.')
        if operation == 'off':
            self.calibration_target.pop(key, None)
            if board == 'hands': self.link.send({'type': 'HAND_OFF', 'index': (channel-23)//2})
            else: self.face_link.off_channel(channel)
            self.calibration_active.pop(key, None)
            self.calibration_ack.pop(key, None)
            return dict(queued=True, output='off')
        if operation == 'enable':
            if self.calibration_active:
                raise ValueError('Release the active calibration channel first.')
            self.hands_target = self.hands_sent = None
            self.mimic_armed = False
            if board == 'head' and body.get('confirmedChannel') is not True:
                raise ValueError('Confirm the physical PCA signal lead and safe servo travel first.')
            if board == 'head':
                self.face_link.verify_channel(channel)
            value = int(joint['homeUs'] if board == 'head' else joint['home'])
            if board == 'hands':
                self.link.send({'type': 'HANDS_OFF'})
            else:
                self.face_link.off()
        else:
            if key not in self.calibration_active:
                raise ValueError('Enable this channel at home first.')
            value = body.get('value')
            if type(value) is not int:
                raise ValueError('Calibration position must be a whole number.')
        lo, hi = (joint['travel'] if board == 'hands' else joint['pulseRange'])
        if not lo <= value <= hi:
            raise ValueError('Position outside the saved calibration limits.')
        if board == 'hands' and operation == 'move':
            self.calibration_target[key] = value
            return dict(queued=True, value=value)
        if self.link.commands.qsize() >= 3:
            raise ValueError('Mega command queue is busy; wait for acknowledgement.')
        if board == 'hands':
            self.link.send({'type': 'HAND_SET', 'index': (channel-23)//2, 'value': value})
            side = 'right' if channel < 35 else 'left'
            pose = {j['name'].split()[-1].lower(): j['home'] for j in self.registry['joints']
                    if j['board'] == 'hands' and j['name'].lower().startswith(side + ' ')}
            pose.update(self.hands.get(side) or {})
            pose[joint['name'].split()[-1].lower()] = value
            self.hands.update({side: pose, 'at': time.monotonic(), 'source': 'calibrator'})
        else:
            a, b = joint['pulseA'], joint['pulseB']
            if self.face_link.pose({joint['id']: (value-a)/(b-a)}) is False:
                raise ValueError('Face command queue is busy.')
        self.calibration_active[key] = value
        self.calibration_target.pop(key, None)
        self.calibration_ack.pop(key, None)
        return dict(queued=True, value=value)

    def calibration_tick(self):
        """Follow the latest slider target in bounded, acknowledged steps."""
        if not self.calibration_target or not self.ready or self.link.commands.qsize() >= 2:
            return
        now = time.monotonic()
        if now - self.calibration_last_step < 0.05:
            return
        for key, target in list(self.calibration_target.items()):
            if key.startswith('body:'):
                i = int(key.split(':')[1])
                if not self.enabled[i] or not self.confirmed_enabled[i]:
                    self.calibration_target.pop(key, None)
                    continue
                current = self.ack[i]
                if current is None or i in self.pending or self.link.in_flight:
                    continue
                if current == target:
                    self.calibration_target.pop(key, None)
                    continue
                self.pending[i] = current + max(-20, min(20, target-current))
                self.calibration_last_step = now
                break
            if key not in self.calibration_active:
                self.calibration_target.pop(key, None)
                continue
            current = self.calibration_active[key]
            if current == target:
                self.calibration_target.pop(key, None)
                continue
            if self.calibration_ack.get(key) != current:
                continue
            channel = int(key.split(':')[1])
            next_value = current + max(-5, min(5, target-current))
            self.link.send({'type':'HAND_SET', 'index':(channel-23)//2, 'value':next_value})
            if isinstance(self.hands_link, MegaHandsLink): self.hands_link.settled = False
            self.calibration_active[key] = next_value
            self.calibration_ack.pop(key, None)
            side = 'right' if channel < 35 else 'left'
            name = next(j['name'].split()[-1].lower() for j in self.registry['joints']
                        if j['board'] == 'hands' and j['channel'] == channel)
            pose = dict(self.hands.get(side) or {})
            pose[name] = next_value
            self.hands.update({side:pose, 'at':now, 'source':'calibrator'})
            self.calibration_last_step = now
            break

    def home_position(self):
        if not self.ready:
            raise ValueError('Connect the Mega first.')
        if self.gesture or self.recording or self.playing or self.player or self.autonomy:
            raise ValueError('Stop motions, recording and autonomy before returning home.')
        if self.pending or self.link.in_flight or not self.link.commands.empty():
            raise ValueError('Wait for the last command acknowledgement before returning home.')
        indices = [i for i, on in enumerate(self.enabled) if on]
        if any(not self.confirmed_enabled[i] or self.ack[i] is None for i in indices):
            raise ValueError('Wait for enabled body joints to acknowledge their positions.')
        peripheral = list(self.calibration_active)
        face_active = isinstance(self.face_link, MegaFaceLink) and bool(self.face_link.last_pose)
        hands_active = self.hands_sent is not None and self.hands_link.ready
        if not indices and not peripheral and not face_active and not hands_active:
            raise ValueError('Enable a joint at its saved home first. Released outputs stay off.')
        self.follow = [False] * len(PINS)
        self.mimic_armed = False
        self.calibration_target.clear()
        for i in indices:
            self.angle_ranges[i] = None
            self.calibration_target[f'body:{i}'] = self.profiles[i]['restUs']
        joints = self.refresh_registry(force=True)['joints']
        for key in peripheral:
            board, channel = key.split(':')
            joint = next(j for j in joints if j['board'] == board and j['channel'] == int(channel))
            self.act_cal_channel(dict(board=board, channel=int(channel), operation='move',
                                      value=int(joint['homeUs'] if board == 'head' else joint['home'])))
        if not peripheral:
            if face_active:
                self.face_link.action('neutral')
            if hands_active:
                self.act_hands_home({})
        self.status.set('Returning enabled joints to saved home positions; camera follow paused.')
        return dict(queued=True, bodyJoints=len(indices), calibrationChannels=len(peripheral))

    def restore_saved_calibration(self):
        if (any(self.enabled) or any(self.confirmed_enabled) or self.calibration_active or self.gesture or
                self.recording or self.playing or self.player or self.autonomy or
                self.hands_target is not None or self.hands_sent is not None or
                (isinstance(self.face_link, MegaFaceLink) and self.face_link.last_pose)):
            raise ValueError('Release all outputs and stop motion before restoring saved calibration.')
        if self.pending or self.link.in_flight or not self.link.commands.empty():
            raise ValueError('Wait for pending commands before restoring saved calibration.')
        data = upgrade_session(json.loads(SESSION.read_text(encoding='utf-8')))
        mega_calibration.load()  # Validate peripheral overrides before changing live profiles.
        registry = robot_registry.build(data['servos'])
        if registry['errors']:
            raise ValueError('Saved calibration could not be loaded: ' + str(registry['errors']))
        self.load(data, clear_outputs=False)
        self.angle_ranges = [None] * len(PINS)
        if isinstance(self.face_link, MegaFaceLink):
            self.face_link.reload_calibration()
        self.refresh_registry(force=True)
        self.queue_profiles()
        self.status.set('Saved body, hand and head calibration restored. Outputs remain off.')
        return dict(restored=True, joints=len(registry['joints']))

    def action(self, body):
        if not isinstance(body, dict):
            raise ValueError('Expected an action object.')
        name = body.get('action')
        # Read-only and twin-only requests from the hand controller never return the full browser snapshot.
        if name == 'robot':
            return self.robot_view()
        if (self.profile_sync_pending or self.resync_after_off or self.profile_sync_error) and name in ('cal_body_enable', 'cal_body_move', 'cal_channel',
                'enable', 'move', 'home', 'sethome', 'gesture', 'gesture_home', 'record', 'play',
                'motion_play', 'hands_pose', 'hands_home', 'head_pose', 'head_action', 'autonomy',
                'home_position', 'restore_saved_calibration'):
            raise ValueError('Wait for Mega calibration profiles to finish synchronizing.')
        if name == 'home_position':
            return self.home_position()
        if name == 'restore_saved_calibration':
            return self.restore_saved_calibration()
        if name == 'cal_body_enable':
            i = body.get('index')
            if type(i) is not int or not 0 <= i < len(PINS):
                raise ValueError('Choose a body joint.')
            if any(self.enabled) or self.calibration_active:
                raise ValueError('Release the active output before enabling another calibration joint.')
            if self.gesture or self.recording or self.playing or self.player or self.autonomy:
                raise ValueError('Stop robot motion before calibrating a body joint.')
            return self.action(dict(action='enable', index=i))
        if name == 'cal_body_move':
            i, us = body.get('index'), body.get('us')
            if type(i) is not int or not 0 <= i < len(PINS) or type(us) is not int:
                raise ValueError('Choose a body joint and whole-number pulse.')
            if not self.ready or not self.enabled[i] or not self.confirmed_enabled[i]:
                raise ValueError('Enable the body joint at home and wait for acknowledgement first.')
            if any(on for k, on in enumerate(self.enabled) if k != i) or self.calibration_active:
                raise ValueError('Release other outputs before calibrating this body joint.')
            if self.gesture or self.recording or self.playing or self.player or self.autonomy:
                raise ValueError('Stop robot motion before calibrating this body joint.')
            if not self.profiles[i]['minUs'] <= us <= self.profiles[i]['maxUs']:
                raise ValueError('Pulse outside the calibrated limits.')
            self.calibration_target[f'body:{i}'] = us
            return dict(queued=True, value=us)
        self.hub_cache = None                  # camera targets / follow / calibration show at once
        if name == 'camera':
            return self.camera_update(body)
        hub = self.hub_action(name, body)      # hands, head, perception, motions, autonomy, stop_all
        if hub is not None:
            return hub
        if self.calibration_active and name in ('move', 'enable', 'home', 'gesture', 'play', 'record'):
            raise ValueError('Release the calibration channel before starting other robot motion.')
        if name in ('gesture', 'record', 'play') and (self.player or self.autonomy):
            raise ValueError('Stop the motion and switch autonomy off first (Robot tab).')
        if self.gesture and name not in ('emergency','disconnect','gesture_stop','gesture_home','gesture_loop'):
            raise ValueError('Stop the hand sign before manual control, recording or editing settings.')
        if name == 'follow':
            # Runtime switch only: off at start and after any stop. A joint follows the camera only while it is
            # also enabled at home, and only once it is calibrated (robot_hub.follow_tick).
            i = body.get('index')
            if type(i) is not int or not 0 <= i < len(PINS):
                raise ValueError('Unknown joint.')
            if type(body.get('on')) is not bool:
                raise ValueError('Follow must be true or false.')
            if body['on'] and (self.recording or self.playing):
                raise ValueError('Finish recording/playback before following the camera.')
            if body['on'] and not self.calibrated(i):
                raise ValueError(f'{NAMES[i]}: calibrate this joint in Studio first (limits are still the factory defaults).')
            self.follow[i] = body['on']
            self.log(f"{NAMES[i]} · camera follow {'on' if body['on'] else 'off'}", 'Follow', PINS[i])
        elif name == 'refresh':
            self.refresh()
        elif name == 'connect':
            if self.busy:
                raise ValueError('Disconnect the current device first.')
            port = body.get('port')
            if port not in list(self.ports['values']):
                raise ValueError('Select the Mega USB port.')
            self.check_port_free(port.split(' ')[0], 'body')
            mode = body.get('mode', 'framed')
            if mode != 'framed': raise ValueError('The Mega controller uses verified frames.')
            self.link.mode = mode
            self.port.set(port)
            self.last_client = time.monotonic()
            self.browser_lost = False
            self.connect()
        elif name == 'disconnect':
            self.emergency()
            self.link.close()
            self.ready = False
        elif name == 'gesture':
            if not self.ready or self.recording or self.playing:
                raise ValueError('Connect the Mega and finish recording/playback first.')
            if body.get('name') not in GESTURE_NAMES or type(body.get('loop',False)) is not bool:
                raise ValueError('Choose a supported hand sign and loop setting.')
            if self.pending or not self.link.commands.empty() or self.link.in_flight:
                raise ValueError('Wait for the last command acknowledgement before starting a hand sign.')
            if any(self.enabled[4:]) or any(self.confirmed_enabled[4:]):
                raise ValueError('Release the right arm and torso before running left-arm gestures.')
            unknown=any(not self.confirmed_enabled[i] or self.ack[i] is None for i in range(4))
            if unknown and body.get('confirmedHome') is not True:
                raise ValueError('Confirm the left arm is physically at home before starting.')
            start=tuple(self.ack[i] if self.confirmed_enabled[i] and self.ack[i] is not None else self.profiles[i]['restUs'] for i in range(4))
            candidate=GestureRun(body['name'],self.profiles,start,body.get('loop',False),time.monotonic())
            self.pending.clear()
            self.link.clear()
            self.angle_ranges[:4]=[None]*4
            self.gesture=candidate
            self.gesture_status=GESTURE_NAMES[body['name']]+' · starting'
        elif name == 'gesture_stop':
            self.emergency()
            self.gesture_status='Hand sign stopped · outputs off requested.'
        elif name == 'gesture_home':
            if not self.ready or self.recording or self.playing:
                raise ValueError('Connect the Mega and finish recording/playback first.')
            if self.gesture:
                start=self.gesture.last_target
            else:
                if any(not self.confirmed_enabled[i] or self.ack[i] is None for i in range(4)) and body.get('confirmedHome') is not True:
                    raise ValueError('Released joints have unknown positions. Confirm physical home first.')
                start=tuple(self.ack[i] if self.confirmed_enabled[i] and self.ack[i] is not None else self.profiles[i]['restUs'] for i in range(4))
            self.pending.clear()
            self.link.clear()
            self.gesture=GestureRun('hi',self.profiles,start,now=time.monotonic(),home_only=True)
            self.gesture_status='Returning left arm home.'
        elif name == 'gesture_loop':
            if type(body.get('value')) is not bool:
                raise ValueError('Loop must be true or false.')
            if self.gesture and not self.gesture.home_only:
                self.gesture.loop=body['value']
        elif name == 'restore_safety':
            if any(self.enabled) or self.calibration_active or self.recording or self.playing:
                raise ValueError('Release outputs before restoring safety settings.')
            self.profiles=apply_safety(self.profiles)
            self.angle_ranges[:4]=[None]*4
            self.positions=[p['restUs'] for p in self.profiles]
            for i,c in enumerate(self.cards): c['v'].set(self.positions[i])
            self.status.set('Tested left-arm limits and homes restored. Save to keep them.')
            self.queue_profiles()
        elif name == 'emergency':
            self.emergency()
            self.log('Emergency off requested', 'Requested')
        elif name in ('move', 'enable', 'off', 'home', 'sethome'):
            if not self.ready:
                raise ValueError('Connect the Mega first.')
            i = body.get('index')
            if type(i) is not int or not 0 <= i < len(PINS):
                raise ValueError('Unknown joint.')
            if self.playing and name != 'off':
                raise ValueError('Stop playback before manual control.')
            if name == 'off':
                self.calibration_target.pop(f'body:{i}', None)
                self.off(i)
            elif name == 'sethome':
                if i<4:
                    raise ValueError('Left-arm homes are fixed to the tested safety settings.')
                if not self.enabled[i] or self.recording:
                    raise ValueError('Enable the joint and finish recording first.')
                self.set_home(i)
                self.queue_profile(next(j for j in self.refresh_registry(force=True)['joints']
                                        if j['board'] == 'body' and j['channel'] == PINS[i]))
            else:
                self.require_pin(PINS[i])  # V9 firmware has no neck channels (D12/D13).
                if name == 'move' and not self.enabled[i]:
                    raise ValueError('Enable the selected joint first.')
                us = body.get('us') if name == 'move' else self.profiles[i]['restUs']
                if type(us) is not int or not self.profiles[i]['minUs'] <= us <= self.profiles[i]['maxUs']:
                    raise ValueError('Pulse outside the calibrated limits.')
                # Backpressure: coalesce sliders and never enqueue an unbounded stream.
                angle_range = body.get('angleRange')
                if angle_range is not None:
                    if (not isinstance(angle_range, list) or len(angle_range) != 2 or
                        any(type(a) is not int or not -360000 <= a <= 360000 for a in angle_range) or
                        angle_range[0] == angle_range[1]):
                        raise ValueError('Set two distinct calibrated angle endpoints first.')
                    self.angle_ranges[i] = list(angle_range)
                if name == 'move':
                    self.pending[i] = us
                else:
                    self.move(i, us)
        elif name == 'calibrate':
            i = body.get('index')
            if type(i) is not int or not 0 <= i < len(PINS):
                raise ValueError('Unknown joint.')
            if self.enabled[i] or self.recording or self.playing:
                raise ValueError('Release this joint and stop recording/playback before editing limits.')
            candidate = dict(self.profiles[i])
            candidate['reversed'] = body.get('reversed', candidate.get('reversed', False))
            for key in ('minUs', 'maxUs', 'restUs'):
                candidate[key] = body[key]
            data = self.data().copy()
            data['servos'] = [dict(p) for p in self.profiles]
            data['servos'][i] = candidate
            data['sequence'] = None
            validate(data)
            self.profiles[i] = candidate
            self.angle_ranges[i] = None
            self.positions[i] = candidate['restUs']
            self.cards[i]['v'].set(candidate['restUs'])
            self.status.set('Calibration updated. Save session to keep these settings.')
            self.queue_profile(next(j for j in self.refresh_registry(force=True)['joints']
                                    if j['board'] == 'body' and j['channel'] == PINS[i]))
        elif name == 'record':
            if not self.ready or self.playing or self.recording:
                raise ValueError('Connect the Mega and stop playback before recording.')
            self.record()
        elif name == 'finish':
            self.finish()
        elif name == 'play':
            if not self.ready or self.recording or self.playing or not self.sequence_valid():
                raise ValueError('Connect the Mega and choose a valid recording.')
            self.play()
        elif name == 'hold':
            self.hold()
        elif name == 'loop':
            if self.playing or self.recording:
                raise ValueError('Stop recording/playback before changing Loop.')
            if type(body.get('value')) is not bool:
                raise ValueError('Loop must be true or false.')
            self.loop.set(body['value'])
        elif name == 'save':
            if self.playing or self.recording:
                raise ValueError('Finish recording/playback first.')
            data = validate(self.data())
            tmp = SESSION.with_suffix('.tmp')
            tmp.write_text(json.dumps(data, indent=2), encoding='utf-8')
            tmp.replace(SESSION)
            self.status.set('Session saved on this computer.')
        elif name == 'import':
            if self.recording or self.playing:
                raise ValueError('Finish recording/playback first.')
            imported = body['session']
            validate(upgrade_session(imported))
            self.resync_after_off = self.link.connection_state == 'connected' and self.link.firmware == 'MEGA'
            self.emergency()
            self.load(imported, clear_outputs=False)
            self.status.set('Session imported. Outputs off.')
        else:
            raise ValueError('Unknown action.')
        self.sync()
        return self.snapshot

    def emergency(self):
        if self.profile_sync_pending and self.link.firmware == 'MEGA' and self.link.connection_state == 'connected':
            self.resync_after_off = True
        self.profile_sync_pending = 0
        self.calibration_active.clear()
        self.calibration_ack.clear()
        self.calibration_target.clear()
        self.gesture=None
        self.gesture_status='Hand signs stopped · outputs off requested.'
        self.follow = [False] * len(PINS)
        self.hub_emergency()     # motions, autonomy, hands HOME, head off
        super().emergency()


class StudioServer(ThreadingHTTPServer):
    # Browser module/model requests arrive in bursts, sometimes from several tabs.
    request_queue_size = 128
    def __init__(self, *args, **kwargs):
        # The robot's voice is IRIS on the head laptop (Head/, through head_link); Mani is no longer run here.
        super().__init__(*args, **kwargs)


class Handler(SimpleHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def __init__(self, *args, studio, token, **kwargs):
        self.studio, self.token = studio, token
        super().__init__(*args, directory=str(WEB), **kwargs)

    def log_message(self, *_):
        pass

    def end_headers(self):
        path=self.path.split('?',1)[0]
        if not path.startswith('/api/') and (path=='/' or path.endswith(('.html','.js','.css','.json'))):
            # Keep display modules consistent after a local update. Large meshes keep normal caching.
            self.send_header('Cache-Control','no-store')
        super().end_headers()

    def json(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass        # the page closed or reloaded mid-request; nothing to answer, not an error

    def authorized(self):
        port = self.server.server_address[1]
        host = self.headers.get('Host')
        origin = self.headers.get('Origin')
        return (host == f'127.0.0.1:{port}'
                and (origin is None or origin == f'http://127.0.0.1:{port}')
                and secrets.compare_digest(self.headers.get('X-Studio-Token', ''), self.token))

    def do_GET(self):
        if self.path == '/api/heartbeat':
            if not self.authorized(): return self.json(403, dict(error='Session token required.'))
            self.studio.last_client = time.monotonic()
            return self.json(200, dict(alive=True))
        if self.path == '/api/state':
            if not self.authorized():
                return self.json(403, dict(error='Open Studio from its launcher.'))
            self.studio.last_client = time.monotonic()
            return self.json(200, self.studio.snapshot)
        if self.path == '/api/robot':
            # Whole-robot registry + live state for the hand controller and tools. Does not count as
            # browser contact, so the browser-loss watchdog keeps protecting the outputs.
            if not self.authorized(): return self.json(403, dict(error='Session token required.'))
            return self.job(dict(action='robot'))
        if self.path.startswith('/api/'):
            return self.json(404, dict(error='Unknown route.'))
        return super().do_GET()

    def job(self, body):
        """Run one request on the Tk thread that owns the controller state."""
        result = ControllerJob()
        self.studio.jobs.put((body, result))
        try:
            status, response = result.get(timeout=5)
        except queue.Empty:
            result.cancel()
            return self.json(503, dict(error='Controller unavailable.'))
        return self.json(status, response)

    def do_POST(self):
        if self.path == '/api/session':
            # The studio's own page receives the session token automatically. Browsers always
            # send Origin on POST, so pages from any other site (or a rebound DNS name) are refused.
            origin = f'http://127.0.0.1:{self.server.server_address[1]}'
            if self.headers.get('Host') != origin[7:] or self.headers.get('Origin') != origin:
                return self.json(403, dict(error='Open the studio at its local address.'))
            return self.json(200, dict(token=self.token))
        if not self.authorized():
            return self.json(403, dict(error='Session token required.'))
        if self.path == '/api/follow':
            # Camera joint targets (≤20 Hz). Always shown on the twin; a body joint follows only when its Follow
            # switch is on, it is enabled at home and calibrated (robot_hub.follow_tick), step-limited.
            try:
                length = int(self.headers.get('Content-Length', 0))
                if not 0 < length <= 16384: raise ValueError()
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict): raise ValueError()
            except (ValueError, json.JSONDecodeError):
                return self.json(400, dict(error='Invalid JSON request.'))
            return self.job(dict(body, action='camera'))
        if self.path in ('/api/hands', '/api/perception'):
            # Hand controller: hands it drives (twin display); perception: people/events for behaviour.
            try:
                length = int(self.headers.get('Content-Length', 0))
                if not 0 < length <= 16384: raise ValueError()
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict): raise ValueError()
            except (ValueError, json.JSONDecodeError):
                return self.json(400, dict(error='Invalid JSON request.'))
            return self.job(dict(body, action='hands_state' if self.path == '/api/hands' else 'perception'))
        if self.path != '/api/action':
            return self.json(404, dict(error='Unknown route.'))
        try:
            length = int(self.headers.get('Content-Length', 0))
            if not 0 < length <= 4_000_000:
                raise ValueError('Invalid request size.')
            body = json.loads(self.rfile.read(length))
        except (ValueError, json.JSONDecodeError):
            return self.json(400, dict(error='Invalid JSON request.'))
        return self.job(body)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--no-browser', action='store_true')
    args = parser.parse_args()
    # Reuse a running Studio rather than starting two serial owners.
    import urllib.request
    launcher = ROOT / 'studio_runtime.json'
    if launcher.exists():
        try:
            old = json.loads(launcher.read_text())
            req = urllib.request.Request(old['url'].split('#')[0] + 'api/state',
                                         headers={'X-Studio-Token': old['token']})
            with urllib.request.urlopen(req, timeout=1) as response:
                json.load(response)
            if not args.no_browser:
                webbrowser.open(old['url'])
            return
        except Exception:
            pass
    root = tk.Tk()
    root.withdraw()
    studio = Studio(root)
    token = secrets.token_urlsafe(32)
    try:
        server = StudioServer(('127.0.0.1', args.port),
                                    partial(Handler, studio=studio, token=token))
    except OSError:
        root.destroy()
        raise RuntimeError(f'Port {args.port} is occupied. Close the old Studio or select another port.')
    server.daemon_threads = True
    url = f'http://127.0.0.1:{args.port}/#token={token}'
    launcher.write_text(json.dumps(dict(url=url, token=token)), encoding='utf-8')
    threading.Thread(target=server.serve_forever, daemon=True).start()
    if not args.no_browser:
        webbrowser.open(url)
    try:
        root.mainloop()
    finally:
        studio.link.close()
        studio.hands_link.disconnect(quiet=True)
        studio.head_link.stop()
        studio.head_local.stop()
        studio.iris.stop()
        studio.camera_service.stop()
        server.shutdown()


if __name__ == '__main__':
    main()
