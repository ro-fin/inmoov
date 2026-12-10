"""Children started by Studio (head agent, IRIS) must never outlive Studio, however it ends."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENV = dict(os.environ, PYTHONPATH=str(ROOT / '.runtime-packages'))
FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0


def alive(pid):
    out = subprocess.run(['tasklist', '/FI', f'PID eq {pid}', '/NH'], capture_output=True, text=True).stdout
    return str(pid) in out


class ParentWatchTests(unittest.TestCase):
    def spawn_under_short_parent(self, child_args, parent_seconds=3):
        """A stand-in 'Studio' starts the child with its own PID, then exits after parent_seconds."""
        code = ("import os,subprocess,sys,time;"
                f"args=[a.replace('PARENT', str(os.getpid())) for a in {child_args!r}];"
                # Like Studio: the child's output goes to a pipe that dies with the parent.
                f"p=subprocess.Popen(args, cwd={str(ROOT)!r}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags={FLAGS});"
                "print(p.pid, flush=True);"
                f"time.sleep({parent_seconds});"
                "os._exit(0)")
        parent = subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE, text=True, env=ENV,
                                  creationflags=FLAGS)
        child_pid = int(parent.stdout.readline())
        return parent, child_pid

    def wait_gone(self, pid, seconds):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if not alive(pid):
                return True
            time.sleep(0.3)
        return False

    def test_guarded_script_exits_with_its_parent(self):
        script = Path(tempfile.mkdtemp()) / 'forever.py'
        script.write_text('import time\nwhile True: time.sleep(1)\n')
        parent, child = self.spawn_under_short_parent([sys.executable, str(ROOT / 'child_guard.py'), 'PARENT', str(script)])
        self.assertTrue(alive(child))
        parent.wait(10)
        self.assertTrue(self.wait_gone(child, 8), 'guarded child must exit when its parent exits')

    def test_head_agent_turns_outputs_off_and_exits_with_its_parent(self):
        config = Path(tempfile.mkdtemp()) / 'agent.json'
        config.write_text('{"token": "t", "http_host": "127.0.0.1", "http_port": 8797}')
        parent, child = self.spawn_under_short_parent([
            sys.executable, '-u', str(ROOT / 'Head' / 'bridge' / 'head_agent.py'), '--config', str(config),
            '--port', 'none', '--no-iris', '--parent-pid', 'PARENT'], parent_seconds=4)
        self.assertTrue(alive(child))
        parent.wait(10)
        self.assertTrue(self.wait_gone(child, 8), 'the head agent must stop when Studio is gone')

    def test_two_head_agents_cannot_share_a_port(self):
        config = Path(tempfile.mkdtemp()) / 'agent.json'
        config.write_text('{"token": "t", "http_host": "127.0.0.1", "http_port": 8798}')
        cmd = [sys.executable, '-u', str(ROOT / 'Head' / 'bridge' / 'head_agent.py'), '--config', str(config),
               '--port', 'none', '--no-iris']
        first = subprocess.Popen(cmd, env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=FLAGS)
        try:
            time.sleep(3)
            second = subprocess.Popen(cmd, env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=FLAGS)
            self.assertIsNotNone(self.wait_exit(second, 10), 'a second agent must fail to bind the same port')
            self.assertIsNone(first.poll(), 'the first agent keeps running')
        finally:
            subprocess.run(['taskkill', '/PID', str(first.pid), '/T', '/F'], capture_output=True)

    @staticmethod
    def wait_exit(proc, seconds):
        try:
            return proc.wait(seconds)
        except subprocess.TimeoutExpired:
            subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], capture_output=True)
            return None


if __name__ == '__main__':
    unittest.main()
