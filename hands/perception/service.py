"""Headless perception service (FULL_ROBOT_PLAN.md step 7).

Runs the same camera pipeline as the hand controller (hands x2 + body pose, same filters) without a
window, and streams to the Studio hub:
  * people count / nearest face position / distance  -> /api/perception (behaviour engine: greet, gaze)
  * appeared / left events (debounced)
  * body joint targets                                -> /api/follow (twin; servos only where Follow is on)
  * with --mimic: the tracked hands                   -> hub-owned hands board (Studio "hands_pose")

Only one program can use the webcam: this refuses to start while the hand controller window is open.
Run:  hands\\.venv\\Scripts\\python.exe -m perception.service [--mimic] [--camera N]
"""
import argparse
import ctypes
import http.server
import json
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import controller_app as ca          # noqa: E402  (camera worker, settings; no window is created)
from perception import body_map      # noqa: E402
from studio_client import StudioClient  # noqa: E402

SERVICE_MUTEX = "RoboAttisPerceptionService"


def controller_running() -> bool:
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenMutexW(0x00100000, False, ca.SINGLE_INSTANCE_MUTEX)   # SYNCHRONIZE
    if handle:
        kernel32.CloseHandle(handle)
        return True
    return False


class PeopleTracker:
    """Debounced appeared / left events, same rule as the controller."""

    def __init__(self):
        self.present, self.changed = False, 0.0

    def events(self, count, nearest, now):
        out = [dict(kind="people", count=count, nearest=nearest)]
        if count and not self.present and now - self.changed >= 0.5:
            out.append(dict(kind="appeared"))
            self.present, self.changed = True, now
        elif not count and self.present and now - self.changed >= 2.0:
            out.append(dict(kind="left"))
            self.present, self.changed = False, now
        elif bool(count) == self.present:
            self.changed = now
        return out


TRACE = None


def trace(step):
    """Shutdown steps with timestamps, when started with --trace FILE (diagnostics)."""
    if TRACE:
        with open(TRACE, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%H:%M:%S')} {time.monotonic():.2f} {step}\n")


def emit(kind, **fields):
    """One JSON status line on stdout (Studio's PerceptionBridge reads these)."""
    print(json.dumps(dict(kind=kind, **fields)), flush=True)


class Preview:
    """Latest annotated frame as a localhost-only MJPEG stream, for Studio's Robot tab."""

    def __init__(self, port):
        self.jpeg = None
        self.cond = threading.Condition()
        preview = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path.split("?")[0] != "/stream.mjpg":
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                last = None
                try:
                    while True:
                        with preview.cond:
                            preview.cond.wait_for(lambda: preview.jpeg is not last, timeout=2.0)
                            frame = last = preview.jpeg
                        if frame is None:
                            continue
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                         + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n")
                except (ConnectionError, OSError):
                    return

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def push(self, rgb):
        ok, buffer = ca.cv2.imencode(".jpg", ca.cv2.cvtColor(rgb, ca.cv2.COLOR_RGB2BGR), [ca.cv2.IMWRITE_JPEG_QUALITY, 70])
        if ok:
            with self.cond:
                self.jpeg = buffer.tobytes()
                self.cond.notify_all()

    def close(self):
        self.server.shutdown()


def watch_stdin(stop):
    """Studio stops the service by writing "stop" (or closing stdin): the webcam is released cleanly."""
    try:
        for line in sys.stdin:
            if line.strip().lower() == "stop":
                break
    except (OSError, ValueError):
        pass
    stop.set()


def watch_parent(pid, stop):  # noqa: D401
    """Stop when Studio exits for any reason (crash, kill, shutdown), so the webcam is always released."""
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    try:
        handle = kernel32.OpenProcess(0x00100000, False, pid)      # SYNCHRONIZE
        if not handle:
            return                                                  # parent already gone
        kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)            # INFINITE (explicit DWORD, no overflow)
        kernel32.CloseHandle(handle)
    finally:
        trace("parent exited -> stop")
        stop.set()                                                  # whatever happened: release the webcam


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--mimic", action="store_true", help="drive the hub-owned hands board from the camera")
    parser.add_argument("--camera", type=int, default=None, help="webcam index (default: controller setting)")
    parser.add_argument("--seconds", type=float, default=0, help="stop after N seconds (testing)")
    parser.add_argument("--preview-port", type=int, default=0, help="serve the annotated video on 127.0.0.1:<port>")
    parser.add_argument("--list", action="store_true", help="print the connected webcams as JSON and exit")
    parser.add_argument("--stdin-control", action="store_true", help="stop on a 'stop' line or when stdin closes")
    parser.add_argument("--parent-pid", type=int, default=0, help="stop when this process (Studio) exits")
    parser.add_argument("--trace", default="", help="append shutdown diagnostics to this file")
    args = parser.parse_args(argv)
    global TRACE
    TRACE = args.trace or None
    if args.list:
        names = ca.list_webcams()
        emit("webcams", names=names or [], selected=ca.load_settings().get("camera_index", 0))
        return 0
    if controller_running():
        emit("error", text="The hand controller window is open and is using the webcam. Close it, then start the camera here.")
        return 1
    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, SERVICE_MUTEX)
    if ctypes.windll.kernel32.GetLastError() == 183:
        emit("error", text="The camera service is already running.")
        return 1

    settings = ca.load_settings()
    if args.camera is not None:
        settings["camera_index"] = args.camera
    names = ca.list_webcams() or []
    camera_name = names[settings["camera_index"]] if settings["camera_index"] < len(names) else f"camera {settings['camera_index']}"
    studio = StudioClient()
    studio.start()
    worker = ca.CameraWorker(settings)
    worker.display_size = (640, 480) if args.preview_port else (320, 240)
    worker.start()
    preview = Preview(args.preview_port) if args.preview_port else None
    stop = threading.Event()
    if args.stdin_control:
        threading.Thread(target=watch_stdin, args=(stop,), daemon=True).start()
    if args.parent_pid:
        threading.Thread(target=watch_parent, args=(args.parent_pid, stop), daemon=True).start()
    people = PeopleTracker()
    last_seq = last_people = last_hands = last_status = 0
    started = time.time()
    emit("starting", camera=settings["camera_index"], name=camera_name, mimic=args.mimic)
    try:
        while not stop.is_set() and (not args.seconds or time.time() - started < args.seconds):
            time.sleep(0.02)
            now = time.time()
            if now - last_status >= 1.0:
                emit("status", camera=settings["camera_index"], name=camera_name, state=worker.status,
                     fps=round(getattr(worker, "fps", 0) or 0, 1), studio=studio.connected, error=worker.error or "")
                last_status = now
            snap = worker.snapshot()
            if worker.status == "error":
                emit("error", text=f"Camera error: {worker.error}")
                return 2
            if snap is None or snap["seq"] == last_seq:
                continue
            last_seq = snap["seq"]
            worker.fps = snap["fps"]
            if preview is not None:
                preview.push(snap["image"])
            if not studio.connected:
                continue
            if snap.get("body"):
                targets = body_map.joint_targets(snap["body"], studio.joints("body"), settings.get("body_overrides"))
                if targets:
                    studio.stream("follow", dict(source="perception", joints=targets))
            if now - last_people >= ca.PEOPLE_SECONDS:
                count, nearest = snap.get("people") or (0, None)
                count = max(count, 1 if snap["hands"] else 0)
                studio.stream("perception", people.events(count, nearest, now))
                last_people = now
            tracked = {label: pose for label, _g, _d, pose in snap["hands"]}
            right = tracked.get("Right") or tracked.get("Left")
            left = tracked.get("Left") or tracked.get("Right")
            if right and left and now - last_hands >= ca.STUDIO_HANDS_SECONDS:
                # The twin copies the hands; with --mimic the hub-owned hands board follows them too.
                studio.stream("hands", dict(right=dict(right), left=dict(left), source="camera", board={}))
                if args.mimic:
                    studio.stream("hands_pose", dict(right=dict(right), left=dict(left), source="perception"))
                last_hands = now
    except KeyboardInterrupt:
        pass
    finally:
        trace(f"loop ended (stop={stop.is_set()})")
        try:
            emit("stopped")
        except OSError:
            pass                            # Studio is gone: nobody reads stdout any more
        trace("emitted stopped")
        worker.stop()
        worker.join(timeout=2.0)
        trace(f"camera worker joined (alive={worker.is_alive()})")
        if preview is not None:
            preview.close()
        trace("preview closed")
        studio.stop()
        ctypes.windll.kernel32.CloseHandle(mutex)
        trace("main done")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(line_buffering=True)
    code = main()
    trace("exiting process")
    try:
        sys.stdout.flush()
    except OSError:
        pass
    import os
    os._exit(code)              # a webcam driver stuck in a read must not keep the process alive
