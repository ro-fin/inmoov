"""Hands board link owned by the hub (FULL_ROBOT_PLAN.md step 6).

Same protocol the hand controller has always used, so the hands firmware is unchanged:
    POSE2 <robot right: thumb index middle ring pinky wrist> <robot left: ...>   closure 0..max
    HOME   -> open hands, wrists centred
Boards are recognised by identity (`BOARD HANDS`, or the legacy GESTURE_CONTROL_VIA_CAMERA banner),
never by COM number. Bluetooth serial ports are never probed.
"""
import threading
import time

try:
    import serial
    import serial.tools.list_ports
except ImportError:            # tests inject a fake
    serial = None

BAUD = 115200
CHANNELS = ('thumb', 'index', 'middle', 'ring', 'pinky', 'wrist')
HANDSHAKE_SECONDS = 5.0


def is_bluetooth(port):
    text = ' '.join(filter(None, [port.description, port.hwid])).lower()
    return 'bluetooth' in text or 'bthenum' in text


def hands_identity(line):
    """True for a line only the hands firmware prints."""
    upper = line.upper()
    return 'BOARD HANDS' in upper or 'BOARD=HANDS' in upper or 'GESTURE_CONTROL_VIA_CAMERA' in upper


def candidate_ports():
    if serial is None:
        return []
    ports = [p for p in serial.tools.list_ports.comports() if not is_bluetooth(p)]
    # USB-serial chips first (FTDI, CH340, CP210x, Arduino).
    score = lambda p: -sum(k in ' '.join(filter(None, [p.description, p.manufacturer, p.hwid])).lower()
                           for k in ('ftdi', 'ch340', 'wch', 'cp210', 'arduino', 'usb'))
    return [p.device for p in sorted(ports, key=lambda p: (score(p), p.device))]


class MegaHandsLink:
    """Hands on the body Mega's already-owned serial port."""
    def __init__(self, body_link, port):
        self.body_link = body_link
        self.port = port
        self.state = 'ready'
        self.detail = 'Shared Mega 2560'
        self.settled = True

    @property
    def ready(self):
        return self.state == 'ready' and self.body_link.firmware == 'MEGA' and self.body_link.connection_state == 'connected'

    def connect(self, port='auto', exclude=()):
        self.state = 'ready'

    def send(self, line):
        if not self.ready:
            return False
        if line == 'HOME':
            action = {'type': 'HANDS_HOME'}
        elif line == 'OFF':
            action = {'type': 'HANDS_OFF'}
            self.settled = True
        elif line.startswith('POSE2 '):
            try:
                values = [int(v) for v in line.split()[1:]]
            except ValueError:
                return False
            if len(values) != 12:
                return False
            action = {'type': 'HANDS', 'values': values}
        else:
            return False
        self.body_link.send(action)
        if action['type'] in ('HANDS', 'HANDS_HOME'):
            self.settled = False
        return True

    def pose2(self, right, left):
        values = [int(round(side[c])) for side in (right, left) for c in CHANNELS]
        return self.send('POSE2 ' + ' '.join(map(str, values)))

    def home(self):
        return self.send('HOME')

    def probe_motion(self):
        if self.ready and self.body_link.commands.qsize() < 2:
            self.body_link.send({'type':'HAND_MOTION'})
            return True
        return False

    def disconnect(self, quiet=False):
        self.send('OFF')
        self.state = 'disconnected'


class HandsLink:
    """Threaded link; `on_event(kind, text)` reports lines and state changes to the hub."""

    def __init__(self, on_event, opener=None, ports=candidate_ports):
        self.on_event = on_event
        self.opener = opener or (lambda name: serial.Serial(name, BAUD, timeout=0.1, write_timeout=0.2))
        self.ports = ports
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.dev = None
        self.port = ''
        self.state = 'disconnected'      # disconnected | connecting | ready | error
        self.detail = ''
        self.sent = 0

    @property
    def ready(self):
        return self.state == 'ready'

    def _state(self, state, detail=''):
        self.state, self.detail = state, detail
        self.on_event('state', f'{state} {detail}'.strip())

    def connect(self, port='auto', exclude=()):
        if self.state == 'connecting':
            return
        self.disconnect(quiet=True)
        self._state('connecting', port)
        threading.Thread(target=self._connect, args=(port, set(exclude)), daemon=True).start()

    def _connect(self, port, exclude):
        names = [port] if port != 'auto' else [p for p in self.ports() if p not in exclude]
        if not names:
            return self._state('error', 'No hands board port found')
        for name in names:
            try:
                dev = self.opener(name)
            except Exception as exc:
                self.on_event('line', f'{name}: {exc}')
                continue
            if self._handshake(dev):
                with self.lock:
                    self.dev, self.port = dev, name
                self.stop_event.clear()
                threading.Thread(target=self._reader, args=(dev,), daemon=True).start()
                return self._state('ready', name)
            self.on_event('line', f'{name}: not a hands board')
            try:
                dev.close()
            except Exception:
                pass
        self._state('error', 'No hands board answered')

    def _handshake(self, dev):
        # Opening resets the Nano; the FTDI driver may replay the previous session's tail many
        # times while it boots, so identical repeats are counted, not logged.
        opened, asked, previous, repeats = time.monotonic(), False, None, 0
        while time.monotonic() - opened < HANDSHAKE_SECONDS:
            if not asked and time.monotonic() - opened > 2.5:
                try:
                    dev.write(b'BOARD\n')
                except Exception:
                    return False
                asked = True
            try:
                line = dev.readline().decode('ascii', errors='ignore').strip()
            except Exception:
                return False
            if not line:
                continue
            if line == previous:
                repeats += 1
                continue
            if repeats:
                self.on_event('line', f'(ignored {repeats} repeated lines from the USB driver)')
                repeats = 0
            previous = line
            self.on_event('line', line)
            if hands_identity(line):
                return True
        return False

    def _reader(self, dev):
        while not self.stop_event.is_set():
            try:
                line = dev.readline().decode('ascii', errors='ignore').strip()
            except Exception:
                if not self.stop_event.is_set():
                    self._drop('Connection lost')
                return
            if line:
                self.on_event('line', line)

    def _drop(self, reason):
        with self.lock:
            dev, self.dev = self.dev, None
        if dev is not None:
            try:
                dev.close()
            except Exception:
                pass
        self._state('error', reason)

    def send(self, line):
        with self.lock:
            dev = self.dev
            if dev is None or self.state != 'ready':
                return False
            try:
                dev.write(f'{line}\n'.encode('ascii'))
                self.sent += 1
                return True
            except Exception as exc:
                self.on_event('line', f'write failed: {exc}')
        self._drop('Write failed')
        return False

    def pose2(self, right, left):
        """right/left: dict channel -> closure value (already validated by the hub)."""
        values = [int(round(side[c])) for side in (right, left) for c in CHANNELS]
        return self.send('POSE2 ' + ' '.join(map(str, values)))

    def home(self):
        return self.send('HOME')

    def disconnect(self, quiet=False):
        self.stop_event.set()
        with self.lock:
            dev, self.dev = self.dev, None
        if dev is not None:
            try:
                dev.close()
            except Exception:
                pass
        if not quiet or self.state == 'ready':
            self._state('disconnected')
