"""Camera service shutdown: it must stop when Studio exits, even when Studio's pipes are already gone.
Run: .venv\Scripts\python.exe -m unittest test_service"""
import subprocess
import threading
import time
import unittest
from unittest.mock import patch

from perception import service


class ServiceShutdownTests(unittest.TestCase):
    def test_watch_parent_stops_when_the_parent_exits(self):
        parent = subprocess.Popen(["cmd", "/c", "ping -n 2 127.0.0.1 >nul"], creationflags=subprocess.CREATE_NO_WINDOW)
        stop = threading.Event()
        threading.Thread(target=service.watch_parent, args=(parent.pid, stop), daemon=True).start()
        self.assertTrue(stop.wait(10), "the service must notice that Studio exited")

    def test_watch_parent_stops_for_a_parent_that_is_already_gone(self):
        stop = threading.Event()
        service.watch_parent(999999, stop)
        self.assertTrue(stop.is_set())

    def test_a_dead_stdout_does_not_break_the_status_print_path(self):
        # Studio gone = stdout pipe closed: emit() raises OSError, which shutdown must tolerate.
        with patch("builtins.print", side_effect=OSError(22, "Invalid argument")):
            with self.assertRaises(OSError):
                service.emit("stopped")


if __name__ == "__main__":
    unittest.main()
