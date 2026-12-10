from __future__ import annotations

import json
import time
from dataclasses import dataclass

try:
    import rclpy
    from rclpy.node import Node
    from std_msgs.msg import Int32MultiArray, String
except ImportError as exc:  # pragma: no cover - depends on local ROS install
    rclpy = None
    Node = None
    Int32MultiArray = None
    String = None
    ROS_IMPORT_ERROR = exc
else:
    ROS_IMPORT_ERROR = None


SERVO_NAMES = ("thumb", "index", "middle", "ring", "pinky", "wrist")


@dataclass
class RosBridgeConfig:
    node_name: str
    pose_topic: str
    status_topic: str
    command_topic: str


class RosPoseBridge:
    def __init__(self, config: RosBridgeConfig) -> None:
        if ROS_IMPORT_ERROR is not None or rclpy is None or Node is None:
            raise RuntimeError(
                "ROS 2 Python packages are not available. "
                "Install and source ROS 2 before using --ros-enable."
            ) from ROS_IMPORT_ERROR

        self.config = config
        self.pending_commands: list[dict[str, object]] = []
        self._last_pose_payload: tuple[int, ...] | None = None
        self._last_status_payload = ""
        self._last_pose_time = 0.0
        self._last_status_time = 0.0

        rclpy.init(args=None)
        self.node = Node(self.config.node_name)
        self.pose_publisher = self.node.create_publisher(Int32MultiArray, self.config.pose_topic, 10)
        self.status_publisher = self.node.create_publisher(String, self.config.status_topic, 10)
        self.command_subscription = self.node.create_subscription(
            String,
            self.config.command_topic,
            self._on_command,
            10,
        )

    def _on_command(self, message: String) -> None:
        text = message.data.strip()
        if not text:
            return

        upper_text = text.upper()
        if upper_text == "HOME":
            self.pending_commands.append({"type": "home"})
            return

        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            self.publish_status(
                {
                    "warning": "ignored invalid ROS command",
                    "command": text,
                }
            )
            return

        if isinstance(payload, dict):
            if str(payload.get("type", "")).lower() == "home":
                self.pending_commands.append({"type": "home"})
                return
            if "pose" in payload and isinstance(payload["pose"], dict):
                self.pending_commands.append({"type": "pose", "pose": payload["pose"]})
                return

        self.publish_status(
            {
                "warning": "ignored unsupported ROS command payload",
                "command": text,
            }
        )

    def spin_once(self) -> None:
        if rclpy is None:
            return
        rclpy.spin_once(self.node, timeout_sec=0.0)

    def publish_pose(
        self,
        pose: dict[str, int],
        *,
        gesture_name: str,
        handedness: str | None,
        serial_port: str,
    ) -> None:
        payload = tuple(int(pose[name]) for name in SERVO_NAMES)
        now = time.time()
        if self._last_pose_payload != payload or (now - self._last_pose_time) >= 0.25:
            pose_message = Int32MultiArray()
            pose_message.data = list(payload)
            self.pose_publisher.publish(pose_message)
            self._last_pose_payload = payload
            self._last_pose_time = now

        self.publish_status(
            {
                "gesture": gesture_name,
                "handedness": handedness or "",
                "serial_port": serial_port,
                "pose": {name: int(pose[name]) for name in SERVO_NAMES},
                "hand_detected": True,
            }
        )

    def publish_status(self, payload: dict[str, object]) -> None:
        serialized = json.dumps(payload, separators=(",", ":"))
        now = time.time()
        if self._last_status_payload == serialized and (now - self._last_status_time) < 0.25:
            return
        message = String()
        message.data = serialized
        self.status_publisher.publish(message)
        self._last_status_payload = serialized
        self._last_status_time = now

    def drain_pending_serial_commands(self, sender) -> None:
        while self.pending_commands:
            command = self.pending_commands.pop(0)
            command_type = command.get("type")
            if command_type == "home":
                sender.send_command("HOME")
                continue
            if command_type == "pose":
                pose_payload = command.get("pose", {})
                if not isinstance(pose_payload, dict):
                    continue
                safe_pose = {}
                for name in SERVO_NAMES:
                    value = pose_payload.get(name, 0)
                    safe_pose[name] = max(0, min(180, int(value)))
                sender.send_pose(safe_pose)

    def close(self) -> None:
        if Node is not None:
            self.node.destroy_node()
        if rclpy is not None:
            rclpy.shutdown()
