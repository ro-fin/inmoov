"""Shared Mega face protocol checks; never opens a serial port."""
import unittest
from arm_desktop import command, acknowledgement
from mega_face_link import MegaFaceLink

class FakeBody:
    firmware = 'MEGA'
    connection_state = 'connected'
    class Queue:
        def qsize(self): return 0
    commands = Queue()
    def __init__(self): self.actions=[]
    def send(self, action): self.actions.append(action)

class FaceTests(unittest.TestCase):
    def test_calibrated_eye_and_jaw_share_body_link(self):
        body=FakeBody(); face=MegaFaceLink(body); face.pca_ready=True
        self.assertTrue(face.ready)
        with self.assertRaises(ValueError): face.pose({'jaw':1.0})
        face.verify_channel(1); face.verify_channel(11)
        face.pose({'eyeLeftY':0.0,'jaw':1.0})
        self.assertFalse(face.settled)
        self.assertTrue(face.probe_motion())
        self.assertEqual(body.actions[-1], {'type':'FACE_MOTION'})
        action=body.actions[-2]
        self.assertEqual(action['type'],'FACE_POSE')
        self.assertEqual(len(action['values']),16)
        self.assertEqual(action['values'][1],1715)  # reversed eye endpoint A
        self.assertEqual(action['values'][11],1700)
        self.assertEqual(action['values'][0],-1)
        self.assertEqual(acknowledgement(action),'FACE_OK')
        self.assertTrue(command(action).startswith('FACE_POSE,-1,1715,'))
        face.off()
        self.assertEqual(body.actions[-1],{'type':'FACE_OFF'})
        self.assertIsNone(face.last_pose)

    def test_unready_face_refuses_motion(self):
        face=MegaFaceLink(FakeBody())
        with self.assertRaises(ValueError): face.pose({'jaw':1.0})
        face.pca_ready=True
        with self.assertRaises(ValueError): face.pose({'jaw':1.1})

if __name__=='__main__': unittest.main()
