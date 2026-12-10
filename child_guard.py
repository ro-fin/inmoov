"""Run a script so that it exits when its parent (Studio) exits, however Studio ends.

    python child_guard.py <parent pid> <script.py> [args...]

Used for IRIS's server and microphone client, which hold no serial port or webcam, so a hard exit is safe.
"""
import os
import runpy
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from parent_watch import wait_for_exit  # noqa: E402


def main():
    parent, script, args = int(sys.argv[1]), sys.argv[2], sys.argv[3:]

    def watch():
        wait_for_exit(parent)
        os._exit(0)
    threading.Thread(target=watch, daemon=True).start()
    script_path = str(Path(script).resolve())
    sys.argv = [script_path, *args]
    sys.path.insert(0, str(Path(script_path).parent))
    runpy.run_path(script_path, run_name="__main__")


if __name__ == "__main__":
    main()
