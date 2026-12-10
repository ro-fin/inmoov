import argparse
import statistics
import math
import os
import time
from collections import deque
from dataclasses import dataclass

import cv2
import mediapipe as mp

try:
    import serial
    import serial.tools.list_ports
except ImportError:
    serial = None

try:
    from ros_bridge import RosBridgeConfig, RosPoseBridge
except ImportError:
    RosBridgeConfig = None
    RosPoseBridge = None


BaseOptions = mp.tasks.BaseOptions
HandLandmarker = mp.tasks.vision.HandLandmarker
HandLandmarkerOptions = mp.tasks.vision.HandLandmarkerOptions
VisionRunningMode = mp.tasks.vision.RunningMode

APP_NAME = "RoboAttis Gesture Control Tracker"
BRAND_ROBO = "Robo"
BRAND_ATTIS = "Attis"
BRAND_BLACK = (18, 22, 30)
BRAND_BLUE = (255, 160, 40)
BRAND_WHITE = (255, 255, 255)
BAUD_RATE = 115200
COMMAND_MAX_VALUE = 160
THUMB_COMMAND_MAX_VALUE = 60
WINDOW_NAME = APP_NAME
CAPTURE_WIDTH = 1280
CAPTURE_HEIGHT = 720
DISPLAY_WIDTH = 1440
DISPLAY_HEIGHT = 900
MODEL_FILENAME = "hand_landmarker.task"
THUMB_SCORE_FLOOR = 0.22
THUMB_SCORE_CEILING = 0.78
POSE_HISTORY_SIZE = 7
SERIAL_SEND_INTERVAL_SECONDS = 0.05
SERIAL_KEEPALIVE_SECONDS = 0.40
SERIAL_MIN_DELTA = 3
SERIAL_RECONNECT_INTERVAL_SECONDS = 1.0

SERVO_NAMES = ("thumb", "index", "middle", "ring", "pinky", "wrist")
SERVO_COLORS = {
    "thumb": (86, 210, 238),
    "index": (90, 208, 140),
    "middle": (82, 146, 255),
    "ring": (172, 118, 255),
    "pinky": (255, 124, 168),
    "wrist": (242, 196, 88),
}
SAFE_LIMITS = {
    "thumb": (0, THUMB_COMMAND_MAX_VALUE),
    "index": (0, COMMAND_MAX_VALUE),
    "middle": (0, COMMAND_MAX_VALUE),
    "ring": (0, COMMAND_MAX_VALUE),
    "pinky": (0, COMMAND_MAX_VALUE),
    "wrist": (0, COMMAND_MAX_VALUE),
}
NEUTRAL_POSE = {
    "thumb": 0,
    "index": 0,
    "middle": 0,
    "ring": 0,
    "pinky": 0,
    "wrist": 80,
}
HAND_CONNECTIONS = (
    (0, 1), (1, 2), (2, 3), (3, 4),
    (0, 5), (5, 6), (6, 7), (7, 8),
    (5, 9), (9, 10), (10, 11), (11, 12),
    (9, 13), (13, 14), (14, 15), (15, 16),
    (13, 17), (17, 18), (18, 19), (19, 20),
    (0, 17),
)
THUMB_CONNECTION_INDICES = {0, 1, 2, 3}
LANDMARK_TO_SERVO = {
    0: "wrist",
    1: "thumb",
    2: "thumb",
    3: "thumb",
    4: "thumb",
    5: "index",
    6: "index",
    7: "index",
    8: "index",
    9: "middle",
    10: "middle",
    11: "middle",
    12: "middle",
    13: "ring",
    14: "ring",
    15: "ring",
    16: "ring",
    17: "pinky",
    18: "pinky",
    19: "pinky",
    20: "pinky",
}


@dataclass
class TrackerConfig:
    camera_index: int
    capture_width: int
    capture_height: int
    port: str
    baud: int
    smoothing: float
    dead_zone: int
    mirror: bool
    send_when_no_hand: bool
    ros_enabled: bool
    ros_node_name: str
    ros_pose_topic: str
    ros_status_topic: str
    ros_command_topic: str


class SerialPoseSender:
    """Handles serial communication with the Arduino Mega receiver."""

    def __init__(self, port_name: str, baud_rate: int) -> None:
        self.port_name = port_name
        self.baud_rate = baud_rate
        self.link = None
        self.ready = False
        self.last_payload = None
        self.last_send_time = 0.0
        self.last_read_time = 0.0
        self.last_connect_attempt = 0.0

    def connect(self) -> bool:
        if serial is None or self.port_name.lower() == "none":
            return False

        self.last_connect_attempt = time.time()
        self.link = serial.Serial(self.port_name, self.baud_rate, timeout=0.1, write_timeout=0.2)
        time.sleep(2.5)
        self.link.reset_input_buffer()
        self.link.reset_output_buffer()

        started = time.time()
        while time.time() - started < 2.0:
            line = self.read_line()
            if not line:
                continue
            print(f"[SERIAL] << {line}")
            if "READY" in line.upper():
                self.ready = True
                self.last_read_time = time.time()
                return True

        self.send_command("STATUS")
        started = time.time()
        while time.time() - started < 2.0:
            line = self.read_line()
            if not line:
                continue
            print(f"[SERIAL] << {line}")
            if "READY" in line.upper():
                self.ready = True
                self.last_read_time = time.time()
                return True

        if self.link is not None and self.link.is_open:
            print("[SERIAL] No READY response, but port is open. Assuming ready.")
            self.ready = True
            self.last_read_time = time.time()
            return True

        return False

    @classmethod
    def connect_auto(cls, baud_rate: int):
        if serial is None:
            return None

        candidates = find_candidate_ports()
        if not candidates:
            return None

        for port_name in candidates:
            print(f"[SERIAL] Trying {port_name}...")
            sender = cls(port_name, baud_rate)
            try:
                if sender.connect():
                    return sender
            except Exception as exc:
                print(f"[SERIAL] Failed on {port_name}: {exc}")
                sender.close()
        return None

    def close(self) -> None:
        if self.link is not None and self.link.is_open:
            self.link.close()
        self.link = None
        self.ready = False
        self.last_payload = None

    def read_line(self) -> str:
        if self.link is None or not self.link.is_open:
            return ""
        try:
            return self.link.readline().decode("ascii", errors="ignore").strip()
        except Exception:
            return ""

    def drain_and_print(self) -> None:
        if self.link is None or not self.link.is_open:
            return
        while self.link.in_waiting:
            line = self.read_line()
            if line:
                self.last_read_time = time.time()
                print(f"[SERIAL] << {line}")

    def send_command(self, command: str) -> None:
        if self.link is None or not self.link.is_open:
            return False
        try:
            self.link.write(f"{command}\n".encode("ascii"))
            self.link.flush()
            return True
        except Exception as exc:
            print(f"[SERIAL] Write error: {exc}")
            self.close()
            self.ready = False
            return False

    def ensure_connection(self) -> bool:
        if self.ready and self.link is not None and self.link.is_open:
            return True
        if self.port_name.lower() == "none":
            return False
        if (time.time() - self.last_connect_attempt) < SERIAL_RECONNECT_INTERVAL_SECONDS:
            return False
        try:
            return self.connect()
        except Exception as exc:
            print(f"[SERIAL] Reconnect failed on {self.port_name}: {exc}")
            self.close()
            return False

    def send_pose(self, pose: dict[str, int]) -> None:
        if not self.ensure_connection():
            return

        # Poses here are openness; the board expects closure (0 = open hand).
        command = openness_to_closure(pose)
        payload = tuple(command[name] for name in SERVO_NAMES)
        now = time.time()
        if (now - self.last_send_time) < SERIAL_SEND_INTERVAL_SECONDS:
            return

        payload_changed = self.last_payload is None or any(
            abs(current - previous) >= SERIAL_MIN_DELTA
            for current, previous in zip(payload, self.last_payload)
        )
        keepalive_due = (now - self.last_send_time) >= SERIAL_KEEPALIVE_SECONDS
        if not payload_changed and not keepalive_due:
            return

        line = "POSE {} {} {} {} {} {}".format(*payload)
        if not self.send_command(line):
            return
        self.last_payload = payload
        self.last_send_time = now

    def poll_serial(self) -> None:
        if self.ensure_connection() and (time.time() - self.last_read_time) >= 0.25:
            self.drain_and_print()


class HandTracker:
    def __init__(self, config: TrackerConfig) -> None:
        self.config = config
        self.capture = None
        self.landmarker = None
        self.current_pose = dict(NEUTRAL_POSE)
        self.last_hand_seen_at = 0.0
        self.current_gesture = "No gesture"
        self.current_thumb_score = 0.0
        self._backend_name = ""
        self.pose_history = deque(maxlen=POSE_HISTORY_SIZE)

    def _create_landmarker(self, num_hands: int = 1) -> HandLandmarker:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        model_path = os.path.join(script_dir, MODEL_FILENAME)
        if not os.path.isfile(model_path):
            raise FileNotFoundError(
                f"Model file not found at {model_path}. "
                "Download it from: https://storage.googleapis.com/mediapipe-models/"
                "hand_landmarker/hand_landmarker/float16/latest/hand_landmarker.task"
            )
        options = HandLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=model_path),
            running_mode=VisionRunningMode.VIDEO,
            num_hands=num_hands,
            min_hand_detection_confidence=0.5,
            min_hand_presence_confidence=0.5,
            min_tracking_confidence=0.5,
        )
        return HandLandmarker.create_from_options(options)

    def open_camera(self) -> tuple[cv2.VideoCapture | None, str]:
        attempts = []
        if hasattr(cv2, "CAP_DSHOW"):
            attempts.append(("DSHOW", cv2.CAP_DSHOW))
        if hasattr(cv2, "CAP_MSMF"):
            attempts.append(("MSMF", cv2.CAP_MSMF))
        attempts.append(("DEFAULT", cv2.CAP_ANY))

        cam_index = self.config.camera_index
        for backend_name, backend_flag in attempts:
            print(f"[CAM] Trying camera index {cam_index} via {backend_name}...")
            capture = cv2.VideoCapture(cam_index, backend_flag)
            if not capture or not capture.isOpened():
                if capture is not None:
                    capture.release()
                continue

            for _ in range(5):
                ok, _ = capture.read()
                if ok:
                    break
                time.sleep(0.1)

            # MJPG keeps USB webcams at full frame rate; cameras without it ignore the request.
            capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            capture.set(cv2.CAP_PROP_FRAME_WIDTH, self.config.capture_width)
            capture.set(cv2.CAP_PROP_FRAME_HEIGHT, self.config.capture_height)
            capture.set(cv2.CAP_PROP_FPS, 30)
            capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            print(f"[CAM] Opened camera index {cam_index} via {backend_name}")
            return capture, backend_name

        return None, ""

    def close(self) -> None:
        if self.capture is not None:
            self.capture.release()
        if self.landmarker is not None:
            self.landmarker.close()

    def run(self, sender: SerialPoseSender | None, ros_bridge=None) -> None:
        if self.capture is None:
            self.capture, self._backend_name = self.open_camera()
            if self.capture is None:
                raise RuntimeError("Could not open the camera.")

        self.landmarker = self._create_landmarker()

        cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL)
        cv2.resizeWindow(WINDOW_NAME, DISPLAY_WIDTH, DISPLAY_HEIGHT)
        fps = 0.0
        last_frame_time = time.perf_counter()
        frame_timestamp_ms = 0

        while True:
            ok, frame = self.capture.read()
            if not ok:
                print("[WARN] Dropped frame, retrying...")
                time.sleep(0.05)
                continue

            if self.config.mirror:
                frame = cv2.flip(frame, 1)

            rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb_frame)

            frame_timestamp_ms += 33
            results = self.landmarker.detect_for_video(mp_image, frame_timestamp_ms)

            pose = None
            handedness = None

            if results.hand_landmarks:
                landmarks = results.hand_landmarks[0]
                if results.handedness:
                    handedness = results.handedness[0][0].category_name
                pose = self._extract_pose(landmarks, handedness)
                self._draw_hand_overlay(frame, landmarks)
                self.current_gesture = self._classify_gesture(pose, landmarks, handedness)
                self.last_hand_seen_at = time.time()
            elif self.config.send_when_no_hand and (time.time() - self.last_hand_seen_at) > 0.35:
                pose = dict(NEUTRAL_POSE)
                self.current_thumb_score = 0.0
                self.current_gesture = "Idle"
                self.pose_history.clear()
            else:
                self.current_thumb_score = 0.0
                self.current_gesture = "No gesture"
                self.pose_history.clear()

            if pose is not None:
                filtered_pose = self._filter_pose(pose)
                self.current_pose = self._apply_smoothing(filtered_pose)
                if ros_bridge is not None:
                    ros_bridge.publish_pose(
                        self.current_pose,
                        gesture_name=self.current_gesture,
                        handedness=handedness,
                        serial_port=sender.port_name if sender is not None and sender.ready else "",
                    )
                if sender is not None:
                    sender.send_pose(self.current_pose)
                    sender.poll_serial()

            elif ros_bridge is not None:
                ros_bridge.publish_status(
                    {
                        "gesture": self.current_gesture,
                        "handedness": handedness or "",
                        "serial_port": sender.port_name if sender is not None and sender.ready else "",
                        "camera_backend": self._backend_name,
                        "hand_detected": False,
                    }
                )

            if ros_bridge is not None:
                ros_bridge.spin_once()
                if sender is not None:
                    ros_bridge.drain_pending_serial_commands(sender)

            now = time.perf_counter()
            fps = 1.0 / max(now - last_frame_time, 1e-6)
            last_frame_time = now
            self._draw_status(frame, fps, self._backend_name, sender, handedness)
            cv2.imshow(WINDOW_NAME, frame)

            key = cv2.waitKey(1) & 0xFF
            if key in (27, ord("q")):
                break

    def _extract_pose(self, landmarks, handedness: str | None) -> dict[str, int]:
        lm = landmarks

        palm_size = max(
            distance_between(lm[0], lm[9]),
            distance_between(lm[5], lm[17]),
            1e-6,
        )
        thumb_score = self._estimate_thumb_openness(lm, palm_size, handedness)
        self.current_thumb_score = thumb_score
        thumb_value = int(
            round(
                remap_clamped(
                    thumb_score,
                    THUMB_SCORE_FLOOR,
                    THUMB_SCORE_CEILING,
                    0.0,
                    THUMB_COMMAND_MAX_VALUE,
                )
            )
        )

        index_open = lm[8].y < lm[6].y
        middle_open = lm[12].y < lm[10].y
        ring_open = lm[16].y < lm[14].y
        pinky_open = lm[20].y < lm[18].y

        xs = [lm_pt.x for lm_pt in landmarks]
        center_x = sum(xs) / len(xs)
        wrist_value = int(center_x * COMMAND_MAX_VALUE)

        return {
            "thumb": clamp_pose_value("thumb", thumb_value),
            "index": self._finger_value(lm[8], lm[6], lm[5], index_open),
            "middle": self._finger_value(lm[12], lm[10], lm[9], middle_open),
            "ring": self._finger_value(lm[16], lm[14], lm[13], ring_open),
            "pinky": self._finger_value(lm[20], lm[18], lm[17], pinky_open),
            "wrist": clamp_pose_value("wrist", wrist_value),
        }

    def _finger_value(self, tip, pip, mcp, is_open: bool) -> int:
        tip_to_pip_score = remap_clamped(pip.y - tip.y, 0.02, 0.20, 0.0, 1.0)
        tip_to_mcp_score = remap_clamped(mcp.y - tip.y, 0.04, 0.34, 0.0, 1.0)
        openness_score = clamp_unit((tip_to_pip_score * 0.65) + (tip_to_mcp_score * 0.35))
        if not is_open:
            openness_score *= 0.35
        return clamp_pose_value("index", int(round(openness_score * COMMAND_MAX_VALUE)))

    def _filter_pose(self, pose: dict[str, int]) -> dict[str, int]:
        self.pose_history.append(dict(pose))
        filtered = {}
        for name in SERVO_NAMES:
            samples = [sample[name] for sample in self.pose_history]
            filtered[name] = clamp_pose_value(name, int(round(statistics.median(samples))))
        return filtered

    def _estimate_thumb_openness(self, landmarks, palm_size: float, handedness: str | None) -> float:
        tip = landmarks[4]
        ip = landmarks[3]
        mcp = landmarks[2]
        index_mcp = landmarks[5]
        pinky_mcp = landmarks[17]

        reach_ratio = distance_between(tip, mcp) / palm_size
        spread_ratio = distance_between(tip, index_mcp) / palm_size
        away_ratio = distance_between(tip, pinky_mcp) / palm_size
        bend_angle = angle_degrees(mcp, ip, tip)

        reach_score = remap_clamped(reach_ratio, 0.48, 1.05, 0.0, 1.0)
        spread_score = remap_clamped(spread_ratio, 0.36, 0.92, 0.0, 1.0)
        away_score = remap_clamped(away_ratio, 0.70, 1.35, 0.0, 1.0)
        straight_score = remap_clamped(bend_angle, 122.0, 176.0, 0.0, 1.0)

        thumb_tip_delta_x = tip.x - ip.x
        outward_score = 0.5
        if handedness == "Right":
            outward_score = remap_clamped(-thumb_tip_delta_x, 0.01, 0.16, 0.0, 1.0)
        elif handedness == "Left":
            outward_score = remap_clamped(thumb_tip_delta_x, 0.01, 0.16, 0.0, 1.0)

        return clamp_unit(
            (reach_score * 0.28)
            + (spread_score * 0.22)
            + (away_score * 0.24)
            + (straight_score * 0.16)
            + (outward_score * 0.10)
        )

    def _apply_smoothing(self, target_pose: dict[str, int]) -> dict[str, int]:
        smoothed = {}
        smoothing = max(0.05, min(0.95, self.config.smoothing))
        for name in SERVO_NAMES:
            current = self.current_pose[name]
            target = clamp_pose_value(name, target_pose[name])
            if abs(target - current) <= self.config.dead_zone:
                target = current
            value = int(current + (target - current) * smoothing)
            smoothed[name] = clamp_pose_value(name, value)
        return smoothed

    def _classify_gesture(self, pose: dict[str, int], landmarks, handedness: str | None) -> str:
        fingers_open = {
            "thumb": pose["thumb"] > THUMB_COMMAND_MAX_VALUE // 2,
            "index": pose["index"] > COMMAND_MAX_VALUE // 2,
            "middle": pose["middle"] > COMMAND_MAX_VALUE // 2,
            "ring": pose["ring"] > COMMAND_MAX_VALUE // 2,
            "pinky": pose["pinky"] > COMMAND_MAX_VALUE // 2,
        }

        open_count = sum(1 for value in fingers_open.values() if value)

        if open_count == 0:
            return "Rock (Fist)"
        if all(fingers_open.values()):
            return "Paper (Open)"
        if fingers_open["thumb"] and not fingers_open["index"] and not fingers_open["middle"] and not fingers_open["ring"] and not fingers_open["pinky"]:
            return "Thumb Out"

        if fingers_open["thumb"] and not any(fingers_open[name] for name in ("index", "middle", "ring", "pinky")):
            thumb_tip = landmarks[4]
            thumb_ip = landmarks[3]
            if thumb_tip.y < thumb_ip.y:
                return "Thumbs Up"
            if thumb_tip.y > thumb_ip.y:
                return "Thumbs Down"

        if fingers_open["index"] and fingers_open["middle"] and not fingers_open["ring"] and not fingers_open["pinky"]:
            return "Scissors / Peace" if not fingers_open["thumb"] else "Scissors"
        if fingers_open["index"] and not fingers_open["middle"] and not fingers_open["ring"] and not fingers_open["pinky"]:
            return "Point"
        if fingers_open["middle"] and not fingers_open["index"] and not fingers_open["ring"] and not fingers_open["pinky"]:
            return "Middle Finger"
        if fingers_open["thumb"] and fingers_open["pinky"] and open_count == 2:
            return "Call Me"
        if not fingers_open["thumb"] and fingers_open["index"] and not fingers_open["middle"] and not fingers_open["ring"] and fingers_open["pinky"]:
            return "Spider-Man"
        if fingers_open["thumb"] and fingers_open["index"] and fingers_open["pinky"] and not fingers_open["middle"] and not fingers_open["ring"]:
            return "Rock On"
        if fingers_open["thumb"] and fingers_open["index"] and fingers_open["middle"] and not fingers_open["ring"] and not fingers_open["pinky"]:
            return "Three Gun"
        if not fingers_open["thumb"] and not fingers_open["index"] and not fingers_open["middle"] and not fingers_open["ring"] and fingers_open["pinky"]:
            return "Pinky"
        if fingers_open["thumb"] and not fingers_open["index"] and not fingers_open["middle"] and not fingers_open["ring"] and fingers_open["pinky"]:
            return "Shaka"
        if not fingers_open["thumb"] and fingers_open["index"] and fingers_open["middle"] and not fingers_open["ring"] and fingers_open["pinky"]:
            return "W"
        if fingers_open["index"] and fingers_open["middle"] and fingers_open["ring"] and not fingers_open["pinky"]:
            return "Three"
        if fingers_open["index"] and fingers_open["middle"] and fingers_open["ring"] and fingers_open["pinky"] and not fingers_open["thumb"]:
            return "Four"
        if fingers_open["thumb"] and fingers_open["index"] and not fingers_open["middle"] and not fingers_open["ring"] and not fingers_open["pinky"]:
            return "Gun Sign"
        if not fingers_open["thumb"] and fingers_open["index"] and fingers_open["middle"] and fingers_open["ring"] and fingers_open["pinky"]:
            return "Stop"
        if fingers_open["thumb"] and fingers_open["index"] and fingers_open["middle"] and fingers_open["ring"] and not fingers_open["pinky"]:
            return "Three Crown"
        return f"Custom ({open_count} open)"

    def _draw_hand_overlay(self, frame, landmarks) -> None:
        frame_height, frame_width = frame.shape[:2]
        points = []
        for landmark in landmarks:
            x = int(landmark.x * frame_width)
            y = int(landmark.y * frame_height)
            points.append((x, y))

        overlay = frame.copy()
        for start_index, end_index in HAND_CONNECTIONS:
            start_servo = LANDMARK_TO_SERVO.get(start_index, "wrist")
            end_servo = LANDMARK_TO_SERVO.get(end_index, "wrist")
            if start_servo == end_servo:
                line_color = SERVO_COLORS[start_servo]
            else:
                line_color = SERVO_COLORS["wrist"]
            cv2.line(overlay, points[start_index], points[end_index], line_color, 3, cv2.LINE_AA)
        cv2.addWeighted(overlay, 0.72, frame, 0.28, 0, frame)

        for point_index, (x, y) in enumerate(points):
            radius = 6 if point_index in (4, 8, 12, 16, 20) else 4
            fill_color = SERVO_COLORS[LANDMARK_TO_SERVO.get(point_index, "wrist")]
            cv2.circle(frame, (x, y), radius, fill_color, -1, cv2.LINE_AA)
            cv2.circle(frame, (x, y), radius + 2, (16, 22, 28), 1, cv2.LINE_AA)

    def _draw_brand_badge(self, frame, badge_left: int, badge_top: int, badge_width: int, badge_height: int) -> None:
        overlay = frame.copy()
        cv2.rectangle(
            overlay,
            (badge_left, badge_top),
            (badge_left + badge_width, badge_top + badge_height),
            BRAND_WHITE,
            -1,
        )
        cv2.addWeighted(overlay, 0.96, frame, 0.04, 0, frame)
        cv2.rectangle(
            frame,
            (badge_left, badge_top),
            (badge_left + badge_width, badge_top + badge_height),
            (222, 226, 232),
            1,
        )

        text_y = badge_top + 48
        text_x = badge_left + 22
        cv2.putText(frame, BRAND_ROBO.upper(), (text_x, text_y), cv2.FONT_HERSHEY_DUPLEX, 1.08, BRAND_BLACK, 2, cv2.LINE_AA)
        robo_width = cv2.getTextSize(BRAND_ROBO.upper(), cv2.FONT_HERSHEY_DUPLEX, 1.12, 2)[0][0]
        cv2.putText(frame, BRAND_ATTIS.upper(), (text_x + robo_width + 6, text_y), cv2.FONT_HERSHEY_DUPLEX, 1.08, BRAND_BLUE, 2, cv2.LINE_AA)
    def _draw_status(self, frame, fps: float, backend_name: str, sender: SerialPoseSender | None, handedness: str | None) -> None:
        frame_height, frame_width = frame.shape[:2]

        header_width = 320
        header_height = 72
        header_left = frame_width - header_width
        header_top = 0
        self._draw_brand_badge(frame, header_left, header_top, header_width, header_height)

        gesture_x = header_left + 18
        gesture_label_y = header_top + header_height + 24
        gesture_text_y = header_top + header_height + 54
        cv2.putText(frame, "Gesture", (gesture_x, gesture_label_y), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (22, 28, 34), 2, cv2.LINE_AA)
        cv2.putText(frame, "Gesture", (gesture_x, gesture_label_y), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (130, 144, 156), 1, cv2.LINE_AA)
        cv2.putText(frame, self.current_gesture, (gesture_x, gesture_text_y), cv2.FONT_HERSHEY_DUPLEX, 0.72, (20, 26, 34), 3, cv2.LINE_AA)
        cv2.putText(frame, self.current_gesture, (gesture_x, gesture_text_y), cv2.FONT_HERSHEY_DUPLEX, 0.72, (244, 248, 252), 1, cv2.LINE_AA)

        metrics_left = 0
        metrics_top = 0
        metrics_width = 320
        metrics_height = 186
        overlay = frame.copy()
        cv2.rectangle(overlay, (metrics_left, metrics_top), (metrics_left + metrics_width, metrics_top + metrics_height), (22, 30, 38), -1)
        cv2.addWeighted(overlay, 0.58, frame, 0.42, 0, frame)
        cv2.rectangle(frame, (metrics_left, metrics_top), (metrics_left + metrics_width, metrics_top + metrics_height), (74, 168, 192), 1)
        cv2.putText(frame, "Control Monitor", (metrics_left + 16, metrics_top + 28), cv2.FONT_HERSHEY_DUPLEX, 0.70, (242, 244, 247), 1, cv2.LINE_AA)

        details = [
            ("Camera", backend_name or "not ready"),
            ("FPS", f"{fps:0.1f}"),
            ("Hand", handedness or "not detected"),
            ("Serial", sender.port_name if sender is not None and sender.ready else "not connected"),
        ]
        row_y = metrics_top + 56
        for label, value in details:
            cv2.putText(frame, label.upper(), (metrics_left + 16, row_y), cv2.FONT_HERSHEY_SIMPLEX, 0.46, (131, 164, 177), 1, cv2.LINE_AA)
            cv2.putText(frame, value, (metrics_left + 118, row_y), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (246, 247, 249), 1, cv2.LINE_AA)
            row_y += 30

        panel_width = 320
        panel_left = 0
        panel_top = metrics_top + metrics_height + 12
        panel_height = 246
        overlay = frame.copy()
        cv2.rectangle(overlay, (panel_left, panel_top), (panel_left + panel_width, panel_top + panel_height), (15, 20, 24), -1)
        cv2.addWeighted(overlay, 0.62, frame, 0.38, 0, frame)
        cv2.rectangle(frame, (panel_left, panel_top), (panel_left + panel_width, panel_top + panel_height), (214, 169, 74), 1)
        cv2.putText(frame, "Servo Levels", (panel_left + 16, panel_top + 28), cv2.FONT_HERSHEY_DUPLEX, 0.70, (244, 246, 248), 1, cv2.LINE_AA)

        row_y = panel_top + 58
        for name in SERVO_NAMES:
            value = self.current_pose[name]
            max_value = THUMB_COMMAND_MAX_VALUE if name == "thumb" else COMMAND_MAX_VALUE
            ratio = value / max(max_value, 1)
            bar_left = panel_left + 88
            bar_right = panel_left + panel_width - 20
            bar_width = bar_right - bar_left
            fill_width = int(bar_width * ratio)
            state = "OPEN" if value > max_value // 2 else "SHUT"
            color_fill = SERVO_COLORS[name]
            label_color = SERVO_COLORS[name] if name != "wrist" else (242, 214, 132)
            cv2.putText(frame, name.upper(), (panel_left + 14, row_y), cv2.FONT_HERSHEY_SIMPLEX, 0.48, label_color, 1, cv2.LINE_AA)
            cv2.rectangle(frame, (bar_left, row_y - 12), (bar_right, row_y - 2), (47, 60, 72), -1)
            cv2.rectangle(frame, (bar_left, row_y - 12), (bar_left + fill_width, row_y - 2), color_fill, -1)
            cv2.putText(frame, f"{value:>3} {state}", (bar_left, row_y + 16), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (247, 249, 250), 1, cv2.LINE_AA)
            row_y += 30

        footer_text = "Press Q or ESC to quit"
        text_size, _ = cv2.getTextSize(footer_text, cv2.FONT_HERSHEY_SIMPLEX, 0.58, 1)
        footer_left = 0
        footer_top = frame_height - 32
        footer_width = text_size[0] + 30
        footer_height = 32
        overlay = frame.copy()
        cv2.rectangle(overlay, (footer_left, footer_top), (footer_left + footer_width, footer_top + footer_height), (19, 26, 32), -1)
        cv2.addWeighted(overlay, 0.55, frame, 0.45, 0, frame)
        cv2.rectangle(frame, (footer_left, footer_top), (footer_left + footer_width, footer_top + footer_height), (86, 208, 240), 1)
        cv2.putText(frame, footer_text, (footer_left + 12, footer_top + 21), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (244, 247, 249), 1, cv2.LINE_AA)


def openness_to_closure(pose: dict[str, int]) -> dict[str, int]:
    """Convert tracking values (0 = closed, max = open) to robot commands (0 = open, max = closed).

    The firmware maps command 0 to each servo's minimum angle and the channel max to its maximum
    angle, so an open palm drives every finger servo to its minimum. The wrist is rotation, not
    open/closed, and passes through unchanged.
    """
    return {
        name: (SAFE_LIMITS[name][1] - value if name != "wrist" else value)
        for name, value in pose.items()
    }


def clamp_pose_value(name: str, value: int) -> int:
    minimum, maximum = SAFE_LIMITS[name]
    return max(minimum, min(maximum, int(value)))


def clamp_unit(value: float) -> float:
    return max(0.0, min(1.0, value))


def remap_clamped(value: float, in_min: float, in_max: float, out_min: float, out_max: float) -> float:
    if in_max <= in_min:
        return out_min
    normalized = clamp_unit((value - in_min) / (in_max - in_min))
    return out_min + normalized * (out_max - out_min)


def distance_between(point_a, point_b) -> float:
    return math.hypot(point_a.x - point_b.x, point_a.y - point_b.y)


def angle_degrees(point_a, point_b, point_c) -> float:
    vector_ab = (point_a.x - point_b.x, point_a.y - point_b.y)
    vector_cb = (point_c.x - point_b.x, point_c.y - point_b.y)
    magnitude_ab = math.hypot(*vector_ab)
    magnitude_cb = math.hypot(*vector_cb)
    if magnitude_ab <= 1e-6 or magnitude_cb <= 1e-6:
        return 0.0
    cosine = ((vector_ab[0] * vector_cb[0]) + (vector_ab[1] * vector_cb[1])) / (magnitude_ab * magnitude_cb)
    cosine = max(-1.0, min(1.0, cosine))
    return math.degrees(math.acos(cosine))


def find_candidate_ports() -> list[str]:
    if serial is None:
        return []
    ports = list(serial.tools.list_ports.comports())
    scored_ports: list[tuple[int, str]] = []
    preferred_keywords = (
        ("mega", 7),
        ("arduino", 6),
        ("ch340", 5),
        ("wch", 4),
        ("cp210", 4),
        ("ftdi", 4),
        ("usb serial", 4),
        ("serial", 2),
    )
    for port in ports:
        text = " ".join(filter(None, [port.device, port.description, port.manufacturer, port.hwid])).lower()
        score = 0
        for keyword, weight in preferred_keywords:
            if keyword in text:
                score += weight
        if port.device.upper().startswith("COM"):
            score += 1
        scored_ports.append((score, port.device))
        print(f"[PORT] {port.device}  score={score}  desc={port.description}")
    scored_ports.sort(key=lambda item: (-item[0], item[1]))
    return [device for _, device in scored_ports]


def parse_args() -> TrackerConfig:
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--camera-index", type=int, default=0, help="OpenCV camera index.")
    parser.add_argument("--capture-width", type=int, default=CAPTURE_WIDTH, help="Requested camera frame width.")
    parser.add_argument("--capture-height", type=int, default=CAPTURE_HEIGHT, help="Requested camera frame height.")
    parser.add_argument("--port", default="auto", help="Serial port like COM3, auto, or none.")
    parser.add_argument("--baud", type=int, default=BAUD_RATE, help="Serial baud rate.")
    parser.add_argument("--smoothing", type=float, default=0.22, help="Pose smoothing factor from 0.05 to 0.95.")
    parser.add_argument("--dead-zone", type=int, default=7, help="Ignore small pose changes smaller than this value.")
    parser.add_argument("--no-mirror", action="store_true", help="Disable mirrored camera preview.")
    parser.add_argument("--no-idle-pose", action="store_true", help="Do not send neutral pose when no hand is detected.")
    parser.add_argument("--ros-enable", action="store_true", help="Enable optional ROS 2 publish/subscribe bridge.")
    parser.add_argument("--ros-node-name", default="roboattis_gesture_tracker", help="ROS 2 node name.")
    parser.add_argument("--ros-pose-topic", default="/roboattis/gesture_pose", help="ROS 2 pose topic.")
    parser.add_argument("--ros-status-topic", default="/roboattis/gesture_status", help="ROS 2 JSON status topic.")
    parser.add_argument("--ros-command-topic", default="/roboattis/gesture_command", help="ROS 2 command topic for HOME or JSON pose commands.")
    args = parser.parse_args()

    return TrackerConfig(
        camera_index=args.camera_index,
        capture_width=args.capture_width,
        capture_height=args.capture_height,
        port=args.port,
        baud=args.baud,
        smoothing=args.smoothing,
        dead_zone=args.dead_zone,
        mirror=not args.no_mirror,
        send_when_no_hand=not args.no_idle_pose,
        ros_enabled=args.ros_enable,
        ros_node_name=args.ros_node_name,
        ros_pose_topic=args.ros_pose_topic,
        ros_status_topic=args.ros_status_topic,
        ros_command_topic=args.ros_command_topic,
    )


def main() -> int:
    config = parse_args()

    tracker = HandTracker(config)
    tracker.capture, tracker._backend_name = tracker.open_camera()
    if tracker.capture is None:
        print("[ERROR] Could not open the camera.")
        return 1
    print("[INFO] Camera ready.")

    sender = None
    if config.port.lower() != "none":
        try:
            if config.port.lower() == "auto":
                sender = SerialPoseSender.connect_auto(config.baud)
                if sender is None:
                    print("[WARN] No Arduino found on any COM port. Running camera-only mode.")
                else:
                    print(f"[INFO] Serial ready on {sender.port_name} at {config.baud} baud.")
            else:
                sender = SerialPoseSender(config.port, config.baud)
                if not sender.connect():
                    print(f"[WARN] Serial link on {config.port} not ready. Running camera-only mode.")
                    sender.close()
                    sender = None
                else:
                    print(f"[INFO] Serial ready on {config.port} at {config.baud} baud.")
        except Exception as exc:
            print(f"[WARN] Serial connect failed: {exc}")
            if sender is not None:
                sender.close()
            sender = None

    ros_bridge = None
    if config.ros_enabled:
        if RosPoseBridge is None or RosBridgeConfig is None:
            print("[ERROR] ROS bridge requested, but ros_bridge.py or ROS 2 dependencies are unavailable.")
            if sender is not None:
                sender.close()
            tracker.close()
            cv2.destroyAllWindows()
            return 1
        try:
            ros_bridge = RosPoseBridge(
                RosBridgeConfig(
                    node_name=config.ros_node_name,
                    pose_topic=config.ros_pose_topic,
                    status_topic=config.ros_status_topic,
                    command_topic=config.ros_command_topic,
                )
            )
            print(
                "[INFO] ROS enabled on "
                f"{config.ros_pose_topic}, {config.ros_status_topic}, {config.ros_command_topic}."
            )
        except Exception as exc:
            print(f"[ERROR] ROS bridge initialization failed: {exc}")
            if sender is not None:
                sender.close()
            tracker.close()
            cv2.destroyAllWindows()
            return 1

    try:
        tracker.run(sender, ros_bridge=ros_bridge)
    finally:
        tracker.close()
        if ros_bridge is not None:
            ros_bridge.close()
        if sender is not None:
            sender.close()
        cv2.destroyAllWindows()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
