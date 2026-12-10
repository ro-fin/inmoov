"""Face PCA9685 on the body Mega's shared serial port. No independent COM owner."""
import csv
import threading
from pathlib import Path
import mega_calibration

CSV = Path(__file__).parent/'Head'/'hardware'/'HEAD_CALIBRATION_LOG.csv'

class MegaFaceLink:
    def __init__(self, body_link):
        self.body_link = body_link
        self.pca_ready = False
        self.verified_channels = set()  # physical leads confirmed in this Studio connection
        self.last_pose = None
        self.settled = True
        self.generation = 0
        with CSV.open(newline='', encoding='utf-8') as handle:
            rows = list(csv.DictReader(handle))
        rows.sort(key=lambda row: int(row['channel']))
        if [int(row['channel']) for row in rows] != list(range(16)):
            raise ValueError('Head calibration must contain channels 0..15')
        self.rows = rows
        self.calibration = mega_calibration.load()
        self.ids = {ident: i for i, ident in enumerate((
            'eyeLeftX','eyeLeftY','eyeRightX','eyeRightY','lidLeftUpper','lidLeftLower',
            'lidRightUpper','lidRightLower','browLeft','browRight','nose','jaw',
            'foreheadLeft','foreheadRight','cheekLeft','cheekRight'))}

    @property
    def ready(self):
        return self.pca_ready and self.body_link.firmware == 'MEGA' and self.body_link.connection_state == 'connected'

    @property
    def connected(self):
        return self.ready

    def off(self):
        self.generation += 1
        if self.body_link.connection_state == 'connected':
            self.body_link.send({'type':'FACE_OFF'})
        self.last_pose = None
        self.settled = True

    def off_channel(self, channel):
        if not self.body_link.channel_supported or not self.ready:
            raise ValueError('Mega V3 and the head PCA9685 are required for individual face control.')
        self.body_link.send({'type': 'FACE_CHANNEL_OFF', 'index': channel})
        ident = next((key for key, value in self.ids.items() if value == channel), None)
        if self.last_pose and ident:
            self.last_pose.pop(ident, None)

    def reload_calibration(self):
        self.calibration = mega_calibration.load()

    def verify_channel(self, channel):
        if type(channel) is not int or not 0 <= channel < 16:
            raise ValueError('Unknown PCA output.')
        self.verified_channels.add(channel)

    def pose(self, joints):
        if not self.ready:
            raise ValueError('Face PCA9685 is not ready on the Mega.')
        values = [-1]*16
        for ident, value in joints.items():
            if ident not in self.ids or not 0 <= float(value) <= 1:
                raise ValueError(f'Invalid face pose: {ident}')
            i = self.ids[ident]
            if i not in self.verified_channels:
                raise ValueError(f'{ident}: confirm its physical PCA signal lead in the calibrator first.')
            profile = mega_calibration.face_profile(i, self.calibration, self.rows)
            a, b = profile['aUs'], profile['bUs']
            values[i] = round(a + (b-a)*float(value))
        if self.body_link.commands.qsize() >= 4:
            return False
        self.body_link.send({'type':'FACE_POSE','values':values})
        self.last_pose = dict(self.last_pose or {}, **joints)
        self.settled = False
        return True

    def probe_motion(self):
        if self.ready and self.body_link.commands.qsize() < 2:
            self.body_link.send({'type':'FACE_MOTION'})
            return True
        return False

    def action(self, name):
        if name == 'off':
            self.off(); return
        if not self.ready:
            raise ValueError('Face PCA9685 is not ready on the Mega.')
        if name == 'neutral':
            self.pose({ident: (mega_calibration.face_profile(i, self.calibration, self.rows)['homeUs'] -
                               mega_calibration.face_profile(i, self.calibration, self.rows)['aUs']) /
                              (mega_calibration.face_profile(i, self.calibration, self.rows)['bUs'] -
                               mega_calibration.face_profile(i, self.calibration, self.rows)['aUs'])
                       for ident,i in self.ids.items() if self.last_pose and ident in self.last_pose})
        elif name == 'smile':
            self.pose({'cheekLeft':1.0,'cheekRight':1.0})
        elif name == 'blink':
            lids = ('lidLeftUpper','lidLeftLower','lidRightUpper','lidRightLower')
            if self.pose({ident:1.0 for ident in lids}) is False:
                return
            generation = self.generation
            def reopen():
                if generation == self.generation and self.ready:
                    self.pose({ident:0.0 for ident in lids})
            threading.Timer(0.25, reopen).start()
        else:
            raise ValueError(f'Face action {name!r} is not supported on the Mega yet.')
