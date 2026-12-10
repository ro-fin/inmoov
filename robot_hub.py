"""Whole-robot hub behaviour for Studio (FULL_ROBOT_PLAN.md steps 3, 5, 6, 8, 9, 10b).

Mixed into twin_server.Studio, which stays the single owner of the body serial link and its
calibration. Everything that could move a servo is gated:
  * body camera Follow: joint enabled at home in Studio + its Follow switch + joint calibrated
    (limits narrowed from factory defaults, or the locked left arm) + step limit per 50 ms;
  * motions / autonomy: explicit operator request; body joints only where enabled; hands only
    through the hub's hands link; head only through the head agent;
  * every stop path (Studio emergency, controller STOP, stop word, link loss) ends motions,
    switches Follow and autonomy off, sends HOME to the hands and "off" to the head.
"""
import collections
import time

import robot_registry
from arm_desktop import PINS, PIN_INDEX, TORSO, NAMES
from calibrator_motion import JOINT_SAFETY
from hands_link import CHANNELS as HAND_CHANNELS, HandsLink, MegaHandsLink
from head_link import HeadLink, load_config as remote_head_config
from perception_bridge import PerceptionBridge
from head_local import LocalHead
from mega_face_link import MegaFaceLink
import body_calibration
from iris_local import IrisLocal
import threading

try:
    from arm_desktop import NECK            # firmware V10 adds the neck on D12/D13
except ImportError:
    NECK = {}
try:
    import motion_player
except ImportError:                          # optional until the motion library is installed
    motion_player = None
try:
    from behavior.engine import BehaviorEngine
except ImportError:
    BehaviorEngine = None

TICK_SECONDS = 0.05
HANDS_SEND_SECONDS = 0.05          # 20 Hz, like the hand controller
HANDS_STALE_SECONDS = 1.0
PERCEPTION_STALE_SECONDS = 1.0
FOLLOW_STEP_DEG = 2.0              # command degrees per 50 ms ≈ the gesture planner's 10 units / 250 ms
HAND_SIDES = ('right', 'left')
IDLE_MOTIONS = {'idle_breath', 'look_left', 'look_right', 'waist_sway', 'torso_lean', 'torso_sway'}
HAND_ID = dict(thumb='Thumb', index='Index', middle='Majeure', ring='RingFinger', pinky='Pinky', wrist='Wrist')


def deg_to_us(deg, scale):
    (u0, u1), (d0, d1) = scale['us'], scale['deg']
    return round(u0 + (deg - d0) * (u1 - u0) / (d1 - d0))


class RobotHub:
    def hub_init(self):
        self.body_confirmations = body_calibration.load()
        self.hands = dict(right=None, left=None, at=0.0, source='', board={})
        self.hands_target = None                 # hub-owned hands link: latest pose to send
        self.hands_sent = None                   # last pose actually sent to the hands board (None = home)
        self.mimic_armed = False                 # camera hand mimic allowed (cleared by every stop)
        self.hands_last_send = 0.0
        self.hands_last_probe = 0.0
        self.hands_link = HandsLink(lambda kind, text: self.hub_events.append(('hands', kind, text)))
        self.hub_events = collections.deque()    # filled by link threads, drained on the Tk thread
        self.head_state = dict(connected=False, head={}, error='')
        self.head_event = lambda kind, payload: self.hub_events.append(('head', kind, payload))
        self.head_link = HeadLink(self.head_event)          # voice agent; face uses Mega when connected
        self.head_link.start()
        self.face_link = self.head_link
        self.face_last_probe = 0.0
        self.face_motion_last_probe = 0.0
        self.head_local = LocalHead()                       # or the head Uno plugged into this laptop
        self.iris = IrisLocal()                             # IRIS (voice) run on this laptop by Studio
        self.perception = dict(people=None, events=[], at=0.0)
        self.motions = {}
        self.motion_error = '' if motion_player else 'motion_player.py not installed'
        self.motions_loaded = False
        self.player = None
        self.player_name = ''
        self.player_hw = set()          # joints a running motion may physically move (fixed at its start)
        self.player_preview_only = False
        self.player_used = set()
        self.motion_pose = {}           # latest full motion pose, for the twin preview
        self.motion_face_pending = None
        self.motion_face_last_probe = 0.0
        self.engine = BehaviorEngine() if BehaviorEngine else None
        self.autonomy = False
        self.autonomy_preview = True
        self.hub_last_tick = 0.0
        self.voice_log = []
        self.camera_service = PerceptionBridge()     # Studio owns the camera (no controller window needed)
        self.camera_listing = False

    # ----- helpers ---------------------------------------------------------
    def joint_index(self):
        return {j['id']: j for j in self.refresh_registry()['joints']}

    def load_motions(self):
        """Validate the motion library against the live registry (once, after the session is loaded)."""
        self.motions_loaded = True
        if not motion_player:
            return
        try:
            self.motions = motion_player.load_motions(joints=list(self.joint_index().values()))
            self.motion_error = ''
        except (OSError, ValueError) as exc:
            self.motions, self.motion_error = {}, str(exc)
            self.log(f'Motion library: {exc}', 'Error')

    def calibrated(self, i):
        """A body joint may follow the camera or run motions only once it has been calibrated."""
        pin, p = PINS[i], self.profiles[i]
        if pin in JOINT_SAFETY:
            return True
        if body_calibration.confirmed(p, self.body_confirmations):
            return True
        bounds = TORSO.get(pin) or NECK.get(pin)
        if bounds:
            return (p['minUs'], p['maxUs']) != (bounds['min_us'], bounds['max_us'])
        return (p['minUs'], p['maxUs']) != (500, 2500)

    def body_available(self):
        joints = self.joint_index()
        return {j['id'] for j in joints.values() if j['board'] == 'body'
                and self.ready and self.enabled[PIN_INDEX[j['channel']]] and self.calibrated(PIN_INDEX[j['channel']])}

    def hands_available(self):
        return {j['id'] for j in self.joint_index().values() if j['board'] == 'hands'} if self.hands_link.ready else set()

    def head_available(self):
        return {j['id'] for j in self.joint_index().values()
                if j['board'] == 'head' and j['channel'] in self.face_link.verified_channels} if isinstance(self.face_link, MegaFaceLink) and self.face_link.ready else set()

    def body_target(self, joint, deg, step_from=None):
        """Command-degree target -> µs inside the joint's calibrated limits, optionally step-limited."""
        i = PIN_INDEX[joint['channel']]
        p = self.profiles[i]
        us = max(p['minUs'], min(p['maxUs'], deg_to_us(deg, joint['scale'])))
        if step_from is not None:
            step = abs(deg_to_us(FOLLOW_STEP_DEG, joint['scale']) - deg_to_us(0, joint['scale']))
            us = max(step_from - step, min(step_from + step, us))
        return i, int(us)

    # ----- actions ---------------------------------------------------------
    def hub_action(self, name, body):
        """Returns a result for hub actions, or None when the action belongs to Studio."""
        self.hub_cache = None                  # every action is reflected in the next state at once
        if (getattr(self, 'calibration_active', None) and name in
                ('motion_play', 'hands_pose', 'hands_home', 'head_pose', 'head_action', 'autonomy')):
            raise ValueError('Release the calibration channel before starting other robot motion.')
        handler = getattr(self, 'act_' + str(name), None) if isinstance(name, str) else None
        return handler(body) if handler else None

    def act_hands_state(self, body):
        """The hand controller reports what it drives when it owns the hands board (step 3)."""
        sides = {}
        for side in HAND_SIDES:
            pose = body.get(side)
            if pose is None:
                sides[side] = None
                continue
            if not isinstance(pose, dict) or set(pose) != set(HAND_CHANNELS):
                raise ValueError(f'{side}: expected the six hand channels.')
            sides[side] = self.clamp_hand(side, pose)
        board = body.get('board') if isinstance(body.get('board'), dict) else {}
        self.hands.update(sides, at=time.monotonic(), source=str(body.get('source', 'controller'))[:32],
                          board={k: str(v)[:40] for k, v in board.items()})
        return dict(accepted=True)

    def clamp_hand(self, side, pose):
        joints, result = self.joint_index(), {}
        for channel in HAND_CHANNELS:
            value = pose[channel]
            if type(value) not in (int, float) or value != value:
                raise ValueError(f'{side} {channel}: value must be a number.')
            lo, hi = joints[side + HAND_ID[channel]]['travel']
            result[channel] = max(lo, min(hi, int(round(value))))
        return result

    # ----- three boards on this laptop: one port each ---------------------------
    def ports_in_use(self, but=None):
        """COM ports held by the other boards (by device name)."""
        used = {}
        if self.busy and self.port.get():
            used['body'] = self.port.get().split(' ')[0]
        if not isinstance(self.hands_link, MegaHandsLink) and self.hands_link.state in ('ready', 'connecting') and self.hands_link.port:
            used['fingers'] = self.hands_link.port
        if self.head_local.running and self.head_local.port not in ('', 'none'):
            used['head'] = self.head_local.port
        used.pop(but, None)
        return used

    def check_port_free(self, port, board):
        for other, used in self.ports_in_use(but=board).items():
            if used == port:
                raise ValueError(f'{port} is already connected as the {other} board. Choose another port.')

    @staticmethod
    def port_device(value):
        """'COM7 — Standard Serial…' (as listed) -> 'COM7'."""
        if not isinstance(value, str) or not value.strip():
            raise ValueError('Choose a port.')
        return value.split(' ')[0].strip()

    def act_hands_connect(self, body):
        if isinstance(self.hands_link, MegaHandsLink):
            if not self.ready:
                raise ValueError('Connect the Mega body board first.')
            self.hands_link.connect()
            return dict(state='ready')
        raise ValueError('Connect the Mega USB port in Studio; the fingers share that controller.')

    def act_head_connect(self, body):
        """The head servo board is an I²C peripheral of the one Mega."""
        raise ValueError('The head PCA9685 uses the Mega I²C bus; no second USB port is supported.')

    def act_head_disconnect(self, body):
        if isinstance(self.face_link, MegaFaceLink):
            self.face_link.off()
            return dict(state='off')
        raise ValueError('Connect the Mega USB port; the head PCA9685 shares it.')

    # ----- IRIS on this laptop ------------------------------------------------------
    def use_local_agent(self, port):
        config = self.head_local.start(port)
        self.head_link.stop()
        self.head_link = HeadLink(self.head_event, config=config)
        self.head_link.start()
        if not isinstance(self.face_link, MegaFaceLink): self.face_link = self.head_link
        self.head_state.update(connected=False, head={}, error='')

    def act_iris_start(self, body):
        try:
            started = self.iris.start(with_microphone=body.get('microphone', True) is not False)
        except RuntimeError as exc:
            raise ValueError(str(exc))
        # Voice only until the head board is connected - unless a head laptop is configured, or a head board
        # agent already runs here. Decided from the real situation, not from the current link's address.
        if started and remote_head_config() is None and not self.head_local.running:
            self.use_local_agent('none')
        self.log('IRIS starting on this laptop' + ('' if self.iris.has_gemini_key() else ' (no Gemini key: local brain)'), 'IRIS')
        return dict(state='starting')

    def act_iris_stop(self, body):
        self.iris.stop()
        if self.head_local.port in ('none', '') or not self.head_local.running:
            # The voice-only agent (running or crashed) goes, and the link returns to the head laptop, if any.
            self.head_link.stop()
            self.head_local.stop()
            self.head_link = HeadLink(self.head_event)
            self.head_link.start()
            if not isinstance(self.face_link, MegaFaceLink):
                self.face_link = self.head_link
            self.head_state.update(connected=False, head={}, error='')
        self.log('IRIS stopped', 'IRIS')
        return dict(state='off')

    def act_iris_key(self, body):
        key = body.get('key')
        if not isinstance(key, str) or not 20 <= len(key.strip()) <= 200 or any(c.isspace() for c in key.strip()):
            raise ValueError('Paste the whole Gemini API key (one word, no spaces).')
        self.iris.save_settings(gemini_key=key)
        restart = self.iris.running
        if restart:
            self.iris.stop()
            self.iris.start()
        self.log('Gemini key saved for IRIS' + (' · IRIS restarting' if restart else ''), 'IRIS')
        return dict(saved=True, restarted=restart)

    def act_hands_disconnect(self, body):
        self.stop_motion('Motion stopped: hands board released')
        self.hands_link.disconnect()
        self.hands_target = self.hands_sent = None
        return dict(state='disconnected')

    def act_hands_pose(self, body):
        """Manual or controller-driven hands pose through the hub-owned link."""
        if not self.hands_link.ready:
            raise ValueError('Connect the hands board to the hub first.')
        if self.player or self.autonomy:
            raise ValueError('Stop the motion / autonomy before driving the hands by hand.')
        if body.get('source') == 'perception' and not self.mimic_armed:
            raise ValueError('Camera hand mimic is off (stopped). Start the camera with mimic again to re-arm it.')
        target = dict(self.hands_target or {})
        for side in HAND_SIDES:
            if body.get(side) is not None:
                if not isinstance(body[side], dict) or set(body[side]) != set(HAND_CHANNELS):
                    raise ValueError(f'{side}: expected the six hand channels.')
                target[side] = self.clamp_hand(side, body[side])
        if set(target) != set(HAND_SIDES):
            raise ValueError('Send both hands the first time.')
        self.hands_target = target
        self.hands.update(target, at=time.monotonic(), source=str(body.get('source', 'hub'))[:32])
        return dict(accepted=True)

    def act_hands_home(self, body):
        if not self.hands_link.ready:
            raise ValueError('Mega hand link is not ready.')
        self.stop_motion('Motion stopped: hands sent home')
        joints = self.joint_index()
        target = {side: {channel: joints[side + HAND_ID[channel]]['home'] for channel in HAND_CHANNELS}
                  for side in HAND_SIDES}
        if not self.hands_link.pose2(target['right'], target['left']):
            raise ValueError('Mega hand home command was not accepted.')
        self.hands_target = self.hands_sent = target
        self.hands.update(target, at=time.monotonic(), source='home')
        return dict(state='home_queued')

    def act_perception(self, body):
        kind = body.get('kind')
        if kind == 'people':
            nearest = body.get('nearest')
            if nearest is not None and not (isinstance(nearest, dict) and all(
                    type(nearest.get(k)) in (int, float) for k in ('x', 'y'))):
                raise ValueError('nearest needs numeric x and y.')
            count = body.get('count', 0)
            if type(count) is not int or not 0 <= count <= 20:
                raise ValueError('Invalid people count.')
            self.perception.update(people=dict(count=count, nearest=nearest), at=time.monotonic())
        elif kind in ('appeared', 'left', 'wave', 'hand_raised'):
            self.perception['events'] = (self.perception['events'] + [dict(kind=kind, t=time.time())])[-20:]
        else:
            raise ValueError('Unknown perception event.')
        if self.engine:
            self.engine.on_perception(dict(body), time.monotonic())
        return dict(accepted=True)

    def act_motions(self, body):
        if not self.motions_loaded:
            self.load_motions()
        return dict(motions=[dict(name=n, description=m.get('description', ''), duration_ms=m.get('duration_ms'))
                             for n, m in sorted(self.motions.items())], error=self.motion_error)

    def act_motion_play(self, body):
        if not motion_player:
            raise ValueError('The motion library is not installed.')
        if not self.motions_loaded:
            self.load_motions()
        motion = self.motions.get(body.get('name'))
        if motion is None:
            raise ValueError('Unknown motion.')
        speed = body.get('speed', 0.5)
        if type(speed) not in (int, float) or not 0.2 <= speed <= 1.0:
            raise ValueError('Speed must be 0.2–1.0.')
        if self.gesture or self.recording or self.playing:
            raise ValueError('Finish the hand sign / recording / playback first.')
        if isinstance(self.hands_link, MegaHandsLink) and not self.hands_link.settled:
            raise ValueError('Wait for the fingers to finish moving before starting another motion.')
        if isinstance(self.face_link, MegaFaceLink) and not self.face_link.settled:
            raise ValueError('Wait for the face to finish moving before starting another motion.')
        if self.player or self.pending or self.link.in_flight or not self.link.commands.empty() or (
                self.hands_target is not None and self.hands_target != self.hands_sent):
            raise ValueError('Wait for the current motion to finish returning home before starting another.')
        preview_only = body.get('previewOnly', False)
        if type(preview_only) is not bool:
            raise ValueError('Preview only must be true or false.')
        self.start_motion(motion, speed, preview_only=preview_only)
        return dict(playing=motion['name'])

    def start_motion(self, motion, speed, preview_only=False):
        joints = self.joint_index()
        start = {}
        for ident, j in joints.items():
            if j['board'] == 'body':
                i = PIN_INDEX[j['channel']]
                start[ident] = robot_registry.us_to_deg(self.pending.get(i, self.positions[i]), j['scale'])
            elif j['board'] == 'hands':
                side, channel = ('right' if ident.startswith('right') else 'left'), next(
                    c for c, n in HAND_ID.items() if ident.endswith(n))
                sent = (self.hands_sent or {}).get(side)
                start[ident] = sent[channel] if sent else j['home']
            else:
                start[ident] = (self.face_link.last_pose or {}).get(ident, j['home'])
        if self.player:
            # Say so instead of silently dropping the running motion; the new one starts from the current pose.
            self.log(f"Motion {self.player_name} replaced by {motion['name']}", 'Motion')
        # Hardware set is fixed now: a joint enabled later must not jump to the motion's mid-way pose.
        self.player_preview_only = preview_only
        self.player_hw = set() if preview_only else self.body_available() | self.hands_available() | self.head_available()
        self.player_used = set(motion_player.motion_joints(motion))
        self.player = motion_player.MotionPlayer(list(joints.values()))
        self.player.play(motion, speed=speed, now=time.monotonic(), start_pose=start)
        self.player_name = motion['name']
        self.motion_pose = {}
        self.motion_face_pending = None
        self.motion_face_last_probe = 0.0
        moving = len(self.player_hw)
        self.log(f"Motion {motion['name']} · speed {speed:.1f} · "
                 + (f'{moving} joints live' if moving else 'twin preview only (no joint enabled)'), 'Motion')

    def act_motion_stop(self, body):
        self.stop_motion('Motion stopped')
        return dict(playing=None)

    def stop_motion(self, reason):
        if self.player:
            self.player.stop()
            self.player = None
            self.player_name = ''
            self.pending.clear()
            self.motion_face_pending = None
            self.player_used.clear()
            self.log(reason, 'Motion')

    def act_autonomy(self, body):
        on = body.get('on')
        if type(on) is not bool:
            raise ValueError('Autonomy must be true or false.')
        if on and not self.engine:
            raise ValueError('The behaviour engine is not installed.')
        if on and (self.gesture or self.recording or self.playing):
            raise ValueError('Finish the hand sign / recording / playback first.')
        preview_only = body.get('previewOnly', self.autonomy_preview)
        if type(preview_only) is not bool:
            raise ValueError('Preview only must be true or false.')
        if self.autonomy and preview_only != self.autonomy_preview:
            raise ValueError('Turn autonomy off before changing its output mode.')
        self.autonomy_preview = preview_only
        self.autonomy = on
        if self.engine:
            if on:
                self.engine.arm(time.monotonic())
            self.engine.set_autonomy(on, time.monotonic())
        if not on:
            self.stop_motion('Autonomy off')
        elif not self.player:
            if not self.motions_loaded:
                self.load_motions()
            if 'torso_sway' in self.motions:
                self.start_motion(self.motions['torso_sway'], 0.6, preview_only=preview_only)
        self.log('Autonomy ' + ('on' if on else 'off'), 'Autonomy')
        return dict(autonomy=on, previewOnly=preview_only)

    def act_head_pose(self, body):
        if not self.face_link.ready:
            raise ValueError('Head agent not connected.')
        joints, pose = self.joint_index(), body.get('joints')
        if not isinstance(pose, dict) or not pose:
            raise ValueError('Expected {"joints": {id: 0..1}}.')
        for ident, value in pose.items():
            if joints.get(ident, {}).get('board') != 'head' or type(value) not in (int, float):
                raise ValueError(f'Invalid head joint {ident!r}.')
        if self.face_link.pose({k: max(0.0, min(1.0, float(v))) for k, v in pose.items()}) is False:
            raise ValueError('Face controller is busy; try again.')
        return dict(accepted=len(pose))

    def act_head_action(self, body):
        name = body.get('name')
        if not isinstance(name, str) or not name.isidentifier():
            raise ValueError('Invalid head action.')
        if not self.face_link.connected:
            raise ValueError('Face PCA9685 not connected.')
        self.face_link.action(name)
        return dict(sent=name)

    def act_head_speak(self, body):
        text = body.get('text')
        if not isinstance(text, str) or not 0 < len(text.strip()) <= 500:
            raise ValueError('Text to speak is required (≤500 characters).')
        if not self.head_link.connected:
            raise ValueError('Head agent not connected.')
        self.head_link.speak(text.strip(), body.get('lang', 'auto'))
        return dict(sent=True)

    def act_head_ask(self, body):
        text = body.get('text')
        if not isinstance(text, str) or not 0 < len(text.strip()) <= 500:
            raise ValueError('Type a question (≤500 characters).')
        if not self.head_link.connected:
            raise ValueError('Head agent not connected: IRIS runs on the head laptop.')
        self.head_link.ask(text.strip())
        return dict(sent=True)

    # ----- camera (perception service owned by Studio) --------------------------
    def act_camera_list(self, body):
        """Refresh the webcam list in the background (it takes a few seconds); the result arrives in the state."""
        if not self.camera_listing and not self.camera_service.running:
            self.camera_listing = True

            def work():
                try:
                    self.camera_service.list_webcams()
                except Exception as exc:
                    self.hub_events.append(('camera', 'error', str(exc)))
                finally:
                    self.camera_listing = False
            threading.Thread(target=work, daemon=True).start()
        return dict(listing=True)

    def act_camera_start(self, body):
        camera = body.get('camera')
        if camera is not None and (type(camera) is not int or not 0 <= camera <= 9):
            raise ValueError('Choose a webcam.')
        mimic = body.get('mimic', False)
        if type(mimic) is not bool:
            raise ValueError('Mimic must be true or false.')
        if mimic and not self.hands_link.ready:
            raise ValueError('Hand mimic needs the hands board connected to Studio first.')
        if self.camera_service.running:
            raise ValueError('The camera is still stopping, try again in a moment.'
                             if self.camera_service.state == 'stopping' else 'The camera is already running. Stop it first.')
        try:
            self.camera_service.start(camera, mimic)
            self.mimic_armed = mimic
        except (RuntimeError, OSError) as exc:
            raise ValueError(str(exc))
        self.log(f"Camera service started · webcam {camera if camera is not None else 'default'}", 'Camera')
        return dict(started=True)

    def act_camera_stop(self, body):
        threading.Thread(target=self.camera_service.stop, daemon=True).start()
        self.log('Camera service stopping', 'Camera')
        return dict(stopping=True)

    def act_stop_all(self, body):
        """Controller STOP / stop word: everything to a safe state."""
        self.emergency()
        return dict(stopped=True)

    # ----- stop path -------------------------------------------------------
    def hub_emergency(self):
        self.hub_link_lost('Emergency: motion stopped')
        self.mimic_armed = False
        self.hands_target = self.hands_sent = None
        if isinstance(self.hands_link, MegaHandsLink):
            self.hands_link.send('OFF')  # Keep the shared Mega link ready after STOP.
        elif self.hands_link.ready:
            self.hands_link.home()
        if self.face_link.connected:
            self.face_link.action('off')
        self.face_link.last_pose = None

    def hub_link_lost(self, reason):
        """Motions and autonomy end (used by every stop path and by body-link loss)."""
        self.stop_motion(reason)
        if self.autonomy:
            self.log('Autonomy off: ' + reason, 'Autonomy')
        self.autonomy = False
        if self.engine:
            self.engine.set_autonomy(False, time.monotonic())

    # ----- tick (Tk thread, from pump) --------------------------------------
    def hub_tick(self):
        if not self.motions_loaded:
            self.load_motions()
        self.drain_hub_events()
        now = time.monotonic()
        if now - self.hub_last_tick < TICK_SECONDS:
            return
        self.hub_last_tick = now
        if (isinstance(self.face_link, MegaFaceLink) and self.link.face_supported
                and self.link.connection_state == 'connected' and now - self.face_last_probe >= 5
                and self.link.commands.qsize() < 4):
            self.link.send({'type': 'FACE_STATUS'})
            self.face_last_probe = now
        self.follow_tick(now)
        self.motion_tick(now)
        self.behavior_tick(now)
        self.hands_tick(now)
        if (isinstance(self.hands_link, MegaHandsLink) and self.hands_link.ready and not self.hands_link.settled
                and now - self.hands_last_probe >= 0.2 and self.hands_link.probe_motion()):
            self.hands_last_probe = now
        if (isinstance(self.face_link, MegaFaceLink) and self.face_link.ready and not self.face_link.settled
                and now - self.face_motion_last_probe >= 0.2 and self.face_link.probe_motion()):
            self.face_motion_last_probe = now

    def drain_hub_events(self):
        while self.hub_events:
            source, kind, payload = self.hub_events.popleft()
            if source == 'hands':
                if kind == 'state':
                    self.log('Hands board ' + payload, 'Hands')
                    if not payload.startswith('ready'):
                        self.hands_target = None
                        if self.player:
                            self.stop_motion('Motion stopped: hands board link changed')
            elif source == 'camera':
                self.log(f'Camera: {payload}', 'Error')
            elif source == 'iris' and kind == 'voice_agent':
                if self.iris.running and not self.head_local.running:
                    try:
                        self.use_local_agent('none')
                    except RuntimeError as exc:
                        self.log(f'IRIS voice link: {exc}', 'Error')
            elif source == 'head':
                if kind == 'state':
                    if 'head' in payload:
                        self.head_state['head'] = payload['head']
                    if payload.get('connected') is not None and payload['connected'] != self.head_state['connected']:
                        self.log('Head agent ' + ('connected' if payload['connected'] else 'offline'), 'Head')
                        if not payload['connected'] and self.player:
                            self.stop_motion('Motion stopped: head agent offline')
                    self.head_state.update(connected=bool(payload.get('connected', self.head_state['connected'])),
                                           error=payload.get('error', ''))
                elif kind == 'voice':
                    self.voice_log = (self.voice_log + [payload])[-30:]
                    if (payload.get('kind') == 'jaw' and isinstance(self.face_link, MegaFaceLink)
                            and self.face_link.ready and self.face_link.last_pose
                            and 'jaw' in self.face_link.last_pose):
                        level = payload.get('level')
                        if type(level) in (int, float) and level == level:
                            self.face_link.pose({'jaw': max(0.0, min(1.0, float(level)))})
                    elif (payload.get('kind') == 'speech_done' and isinstance(self.face_link, MegaFaceLink)
                            and self.face_link.ready and self.face_link.last_pose
                            and 'jaw' in self.face_link.last_pose):
                        self.face_link.pose({'jaw': self.joint_index()['jaw']['home']})
                    text = str(payload.get('text', '')).lower()
                    if payload.get('kind') == 'user_said' and any(w in text for w in ('stop', 'நிறுத்து')):
                        self.log('Stop word heard', 'Voice')
                        self.emergency()
                    if self.engine:
                        self.engine.on_voice(dict(payload), time.monotonic())

    def follow_tick(self, now):
        if (not self.ready or not any(self.follow) or self.player or self.gesture or self.recording or self.playing
                or not self.camera_at or now - self.camera_at > 0.5):
            return
        joints = self.joint_index()
        for ident, deg in self.camera_targets.items():
            joint = joints.get(ident)
            if not joint or joint['board'] != 'body':
                continue
            i = PIN_INDEX[joint['channel']]
            if not (self.follow[i] and self.enabled[i] and self.calibrated(i)):
                continue
            current = self.pending.get(i, self.positions[i])
            _, us = self.body_target(joint, deg, step_from=current)
            if us != current:
                self.pending[i] = us

    def motion_tick(self, now):
        if not self.player:
            return
        if self.gesture or self.recording or self.playing:
            self.stop_motion('Motion stopped: hand sign / recording / playback running')
            return
        joints = self.joint_index()
        # The player computes the whole robot so the twin can show the motion even with no board connected;
        # only joints that were available at the start and still are now receive commands.
        frame = self.player.tick(now, set(joints))
        for part in ('body', 'hands', 'head'):
            self.motion_pose.update(frame.get(part, {}))
        live = self.player_hw & (self.body_available() | self.hands_available() | self.head_available())
        frame = dict(frame, body={k: v for k, v in frame.get('body', {}).items() if k in live},
                     hands={k: v for k, v in frame.get('hands', {}).items() if k in live},
                     head={k: v for k, v in frame.get('head', {}).items() if k in live})
        for ident, deg in frame['body'].items():
            i, us = self.body_target(joints[ident], deg)
            self.pending[i] = us
        hands = frame.get('hands', {})
        if hands and self.hands_link.ready:
            target = dict(self.hands_target or {side: {c: joints[side + HAND_ID[c]]['home'] for c in HAND_CHANNELS}
                                                for side in HAND_SIDES})
            for ident, value in hands.items():
                side = 'right' if ident.startswith('right') else 'left'
                channel = next(c for c, n in HAND_ID.items() if ident == side + n)
                lo, hi = joints[ident]['travel']
                target[side] = dict(target[side], **{channel: max(lo, min(hi, int(round(value))))})
            self.hands_target = target
            self.hands.update(target, at=now, source='motion')
        if frame.get('head'):
            self.motion_face_pending = frame['head']
        if self.motion_face_pending:
            if not self.face_link.ready:
                self.stop_motion('Motion stopped: head PCA9685 unavailable')
                return
            if self.face_link.pose(self.motion_face_pending):
                self.motion_face_pending = None
        for text, lang in frame.get('speak', []):
            if self.head_link.connected:
                self.head_link.speak(text, lang)
        if frame.get('done'):
            if not self.player_preview_only and (self.motion_face_pending or self.pending or self.link.in_flight or
                    not self.link.commands.empty() or
                    self.hands_target is not None and self.hands_target != self.hands_sent):
                return
            used_live = self.player_used & self.player_hw
            if isinstance(self.hands_link, MegaHandsLink) and any(joints[j]['board'] == 'hands' for j in used_live):
                if not self.hands_link.ready:
                    self.stop_motion('Motion stopped: Mega hand link unavailable')
                    return
                if not self.hands_link.settled:
                    return
            if isinstance(self.face_link, MegaFaceLink) and any(joints[j]['board'] == 'head' for j in used_live):
                if not self.face_link.ready:
                    self.stop_motion('Motion stopped: head PCA9685 unavailable')
                    return
                if not self.face_link.settled:
                    if now - self.motion_face_last_probe >= 0.2 and self.face_link.probe_motion():
                        self.motion_face_last_probe = now
                    return
            self.player = None
            self.player_used.clear()
            self.log(f'Motion {self.player_name} finished', 'Motion')
            self.player_name = ''

    def behavior_tick(self, now):
        if not self.engine or not self.autonomy:
            return
        if not self.motions_loaded:
            self.load_motions()
        for intent in self.engine.tick(now):
            kind = intent.get('kind')
            if kind == 'play' and (self.gesture or self.recording or self.playing):
                continue
            if kind == 'play' and intent.get('name') in self.motions:
                # Greeting / conversation motions take over from idle filler; idle filler never interrupts.
                name = intent['name']
                if not self.player or (self.player_name in IDLE_MOTIONS and name not in IDLE_MOTIONS):
                    try:
                        self.start_motion(self.motions[name], max(0.2, min(1.0, intent.get('speed', 0.6))),
                                          preview_only=self.autonomy_preview)
                    except ValueError as exc:     # e.g. a motion outside newly narrowed limits
                        self.log(f'Autonomy skipped motion {name}: {exc}', 'Autonomy')
            elif kind == 'set_listening':
                pass   # IRIS listens hands-free on the head laptop; there is no remote mic switch to set
            elif kind == 'stop_motion':
                self.stop_motion('Autonomy: motion stopped for safety')
            elif kind == 'speak' and not self.autonomy_preview and self.head_link.connected:
                self.head_link.speak(intent.get('text', ''), intent.get('lang', 'auto'))
            elif kind == 'head_action' and not self.autonomy_preview and self.face_link.connected:
                # Engine intents: {action: 'autoblink'|'mimic', on: bool} or a named face action.
                action = intent.get('action') or intent.get('name') or 'neutral'
                if action in ('autoblink', 'mimic'):
                    action += '_on' if intent.get('on', True) else '_off'
                try: self.face_link.action(action)
                except ValueError: pass
            elif kind == 'gaze' and not self.autonomy_preview:
                self.gaze(intent.get('x', 0.5), intent.get('y', 0.5))

    def gaze(self, x, y):
        """Aim eyes (head agent) and, with firmware V10, the neck at a face (x, y in 0..1 of the image)."""
        x, y = max(0.0, min(1.0, float(x))), max(0.0, min(1.0, float(y)))
        if (self.face_link.ready and not self.player and
                (not isinstance(self.face_link, MegaFaceLink) or {0,1,2,3} <= self.face_link.verified_channels)):
            # Image right = the person's left = robot looks to its own right: mirror x for the eyes.
            self.face_link.pose(dict(eyeLeftX=1 - x, eyeRightX=1 - x, eyeLeftY=y, eyeRightY=y))
        joints = self.joint_index()
        for ident, value in (('rothead', 1 - x), ('neck', 1 - y)):
            joint = joints.get(ident)
            if not joint or ident not in self.body_available() or self.player:
                continue
            lo, hi = sorted(joint['angleRange'])
            i = PIN_INDEX[joint['channel']]
            # Gaze moves the neck only a little around home, step-limited like Follow.
            span = min(hi - lo, 40.0) / 2
            target = max(lo, min(hi, joint['home'] + (value - 0.5) * 2 * span))
            _, us = self.body_target(joint, target, step_from=self.pending.get(i, self.positions[i]))
            self.pending[i] = us

    def hands_tick(self, now):
        if (not self.hands_target or not self.hands_link.ready or self.hands_target == self.hands_sent
                or now - self.hands_last_send < HANDS_SEND_SECONDS):
            return
        if self.hands_link.pose2(self.hands_target['right'], self.hands_target['left']):
            self.hands_last_send = now
            self.hands_sent = {side: dict(pose) for side, pose in self.hands_target.items()}

    # ----- state -----------------------------------------------------------
    HUB_SNAPSHOT_SECONDS = 0.2     # the page polls every 0.5 s; pump() runs every 10 ms

    def hub_snapshot(self):
        now = time.monotonic()
        cached = getattr(self, 'hub_cache', None)
        if cached is not None and now - self.hub_cache_at < self.HUB_SNAPSHOT_SECONDS:
            return cached
        self.hub_cache = self.hub_snapshot_now()
        self.hub_cache_at = now
        return self.hub_cache

    def hub_snapshot_now(self):
        now = time.monotonic()
        hands_age = now - self.hands['at'] if self.hands['at'] else None
        people_age = now - self.perception['at'] if self.perception['at'] else None
        if not hasattr(self, 'profiles'):
            return {}
        camera_us = {}
        joints = self.joint_index() if self.registry else {}
        for ident, deg in self.camera_targets.items():
            joint = joints.get(ident)
            if joint and joint['board'] == 'body':
                camera_us[ident] = self.body_target(joint, deg)[1]
        return dict(
            hands=dict(right=self.hands['right'], left=self.hands['left'], source=self.hands['source'],
                       stale=hands_age is None or hands_age > HANDS_STALE_SECONDS, board=self.hands['board'],
                       link=dict(state=self.hands_link.state, detail=self.hands_link.detail, port=self.hands_link.port)),
            cameraUs=camera_us,
            calibrated=[self.calibrated(i) for i in range(len(PINS))],
            headLocal=self.head_local.snapshot(),
            iris=self.iris.snapshot(),
            boardPorts=self.ports_in_use(),
            head=dict(configured=self.head_link.configured or isinstance(self.face_link, MegaFaceLink), connected=self.head_state['connected'] or self.face_link.connected,
                      ready=self.face_link.ready, error=self.head_state['error'],
                      serial=('ready' if self.face_link.ready else 'missing') if isinstance(self.face_link, MegaFaceLink) else (self.head_state['head'].get('serial') or {}).get('state'),
                      iris=(self.head_state['head'].get('iris') or {}), pose=self.face_link.last_pose,
                      voice=self.voice_log[-8:]),
            headAgentConnected=bool(self.head_link.connected),
            perception=dict(people=self.perception['people'], events=self.perception['events'][-5:],
                            stale=people_age is None or people_age > PERCEPTION_STALE_SECONDS),
            cameraService=dict(self.camera_service.snapshot(), listing=self.camera_listing),
            motion=dict(active=bool(self.player), name=self.player_name,
                        previewOnly=self.player_preview_only or not self.player_hw,
                        state=self.player.state() if self.player else None,
                        pose=dict(self.motion_pose) if self.player else {},
                        poseUs={k: self.body_target(joints[k], v)[1] for k, v in self.motion_pose.items()
                                if self.player and k in joints and joints[k]['board'] == 'body'},
                        liveJoints=len(self.player_hw) if self.player else 0,
                        available=sorted(self.motions), error=self.motion_error),
            autonomy=dict(on=self.autonomy, installed=self.engine is not None, previewOnly=self.autonomy_preview,
                          state=self.engine.state() if self.engine else None))
