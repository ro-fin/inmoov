"""Single Mega ownership checks; no serial device or servo motion."""
import time
import tkinter as tk
import unittest

from hands_link import MegaHandsLink
from mega_face_link import MegaFaceLink
from twin_server import Studio


class SingleMegaTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = Studio(self.root)
        self.app.last_client = time.monotonic()

    def tearDown(self):
        self.app.link.close()
        self.root.destroy()

    def test_fingers_and_face_reject_separate_usb_ports(self):
        for action in (dict(action='hands_connect', port='COM6'),
                       dict(action='head_connect', port='COM7')):
            with self.assertRaisesRegex(ValueError, 'Mega'):
                self.app.action(action)

    def test_hands_share_the_megas_serial_owner(self):
        self.app.link.firmware = 'MEGA'
        self.app.link.connection_state = 'connected'
        self.app.ready = True
        self.app.hands_link = MegaHandsLink(self.app.link, 'COM3')
        self.assertEqual(self.app.action(dict(action='hands_connect'))['state'], 'ready')
        self.assertTrue(self.app.hands_link.ready)
        self.assertEqual(self.app.hands_link.body_link, self.app.link)

    def test_face_shares_the_megas_serial_owner(self):
        self.app.link.firmware = 'MEGA'
        self.app.link.connection_state = 'connected'
        self.app.face_link = MegaFaceLink(self.app.link)
        self.app.face_link.pca_ready = True
        self.assertTrue(self.app.face_link.ready)
        self.assertEqual(self.app.face_link.body_link, self.app.link)

    def test_iris_key_never_appears_in_studio_state(self):
        saved = []
        self.app.iris.save_settings = lambda gemini_key=None: saved.append(gemini_key)
        self.app.action(dict(action='iris_key', key='AIzaTESTKEY0123456789abcdef'))
        self.app.sync()
        self.assertEqual(len(saved), 1)
        self.assertNotIn('AIza', str(self.app.snapshot))


if __name__ == '__main__':
    unittest.main()
