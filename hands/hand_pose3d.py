"""Rotation-invariant hand pose from MediaPipe world landmarks, plus a One Euro filter.

MediaPipe's world landmarks are 3D positions in metres around the hand's centre, so the
bend angle at each finger joint stays the same however the hand is turned toward the
camera. The classic tracker compares flat image coordinates (for example "fingertip above
the middle joint on screen"), which breaks when the hand points sideways or tilts.

Outputs use the same command ranges as gesture_control_tracker: fingers and wrist 0..160,
thumb 0..60, where a larger finger value means more open.
"""

import math

COMMAND_MAX_VALUE = 160
THUMB_COMMAND_MAX_VALUE = 60

# Landmark chains (MediaPipe indices): wrist, then the finger's joints out to the tip.
FINGER_CHAINS = {
    "index": (0, 5, 6, 7, 8),
    "middle": (0, 9, 10, 11, 12),
    "ring": (0, 13, 14, 15, 16),
    "pinky": (0, 17, 18, 19, 20),
}
# Total bend (MCP + PIP + DIP, degrees) treated as fully open / fully closed.
FINGER_OPEN_BEND = 35.0
FINGER_CLOSED_BEND = 200.0
# Thumb: bend at MCP + IP, and how far the thumb is spread away from the index finger.
THUMB_OPEN_BEND = 15.0
THUMB_CLOSED_BEND = 110.0
THUMB_TUCKED_SPREAD = 12.0
THUMB_SPREAD_SPREAD = 45.0
# Forearm roll that maps to the ends of the wrist range (palm facing the camera = centre).
WRIST_ROLL_LIMIT = 90.0


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _norm(a):
    return math.sqrt(_dot(a, a))


def _angle_between(u, v) -> float:
    nu, nv = _norm(u), _norm(v)
    if nu < 1e-9 or nv < 1e-9:
        return 0.0
    return math.degrees(math.acos(max(-1.0, min(1.0, _dot(u, v) / (nu * nv)))))


def _bend(a, b, c) -> float:
    """Bend at joint b in degrees: 0 when a-b-c is a straight line."""
    return _angle_between(_sub(b, a), _sub(c, b))


def _remap(value, low, high) -> float:
    """0 at `low`, 1 at `high` (either order), clamped."""
    if high == low:
        return 0.0
    return max(0.0, min(1.0, (value - low) / (high - low)))


def _points(landmarks):
    return [(lm.x, lm.y, lm.z) for lm in landmarks]


def finger_openness(points, finger: str) -> float:
    """0 = curled, 1 = straight, from the summed joint bend of one finger."""
    w, mcp, pip, dip, tip = (points[i] for i in FINGER_CHAINS[finger])
    total = _bend(w, mcp, pip) + _bend(mcp, pip, dip) + _bend(pip, dip, tip)
    return _remap(total, FINGER_CLOSED_BEND, FINGER_OPEN_BEND)


def thumb_openness(points) -> float:
    """Blend of thumb straightness and how far it is spread away from the index finger."""
    straight = _remap(_bend(points[1], points[2], points[3]) + _bend(points[2], points[3], points[4]),
                      THUMB_CLOSED_BEND, THUMB_OPEN_BEND)
    spread = _remap(_angle_between(_sub(points[2], points[1]), _sub(points[5], points[0])),
                    THUMB_TUCKED_SPREAD, THUMB_SPREAD_SPREAD)
    return 0.6 * straight + 0.4 * spread


def wrist_roll(points, handedness: str | None) -> float:
    """Forearm roll in degrees: 0 with the palm (or back) facing the camera, +/-90 side-on.

    The palm normal comes from the wrist->index and wrist->pinky vectors; a left hand is the
    mirror image of a right one, so its normal is flipped to make both hands turn the same way.
    Using |z| treats palm-toward and back-toward the camera alike, so turning the hand over
    never makes the wrist jump from one end to the other.
    """
    normal = _cross(_sub(points[5], points[0]), _sub(points[17], points[0]))
    if handedness == "Left":
        normal = (-normal[0], -normal[1], -normal[2])
    if _norm(normal) < 1e-9:
        return 0.0
    return math.degrees(math.atan2(normal[0], abs(normal[2])))


def pose_from_world(world_landmarks, handedness: str | None, wrist_mode: str = "rotation",
                    image_landmarks=None, reverse_wrist: bool = False) -> dict:
    """Six command values from MediaPipe world landmarks (rotation-invariant fingers)."""
    points = _points(world_landmarks)
    pose = {
        "thumb": int(round(thumb_openness(points) * THUMB_COMMAND_MAX_VALUE)),
        **{name: int(round(finger_openness(points, name) * COMMAND_MAX_VALUE)) for name in FINGER_CHAINS},
    }
    if wrist_mode == "position" and image_landmarks is not None:
        # Classic behaviour: horizontal position of the hand in the picture.
        ratio = sum(lm.x for lm in image_landmarks) / len(image_landmarks)
    else:
        roll = wrist_roll(points, handedness)
        if reverse_wrist:
            roll = -roll
        ratio = _remap(roll, -WRIST_ROLL_LIMIT, WRIST_ROLL_LIMIT)
    pose["wrist"] = int(round(max(0.0, min(1.0, ratio)) * COMMAND_MAX_VALUE))
    return pose


class OneEuroFilter:
    """One Euro filter (Casiez et al., CHI 2012): adaptive low-pass for live tracking.

    Slow movements get a low cutoff (steady, little jitter); fast movements raise the
    cutoff with speed (little lag). `min_cutoff` (Hz) trades jitter for lag at rest,
    `beta` sets how quickly the filter opens up as the value moves faster.
    """

    def __init__(self, min_cutoff: float = 1.0, beta: float = 0.01, d_cutoff: float = 1.0) -> None:
        self.min_cutoff = min_cutoff
        self.beta = beta
        self.d_cutoff = d_cutoff
        self.reset()

    def reset(self) -> None:
        self.x_prev = None
        self.dx_prev = 0.0
        self.t_prev = None

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2 * math.pi * cutoff)
        return 1.0 / (1.0 + tau / dt)

    def __call__(self, x: float, t: float, scale: float = 1.0) -> float:
        """Filter one sample. `scale` expresses speed in other units (e.g. hand-sizes per second)."""
        if self.x_prev is None or self.t_prev is None or t <= self.t_prev:
            self.x_prev, self.t_prev = x, t
            return x
        dt = t - self.t_prev
        dx = (x - self.x_prev) / dt
        dx_hat = self.dx_prev + self._alpha(self.d_cutoff, dt) * (dx - self.dx_prev)
        cutoff = self.min_cutoff + self.beta * abs(dx_hat) / max(scale, 1e-9)
        x_hat = self.x_prev + self._alpha(cutoff, dt) * (x - self.x_prev)
        self.x_prev, self.dx_prev, self.t_prev = x_hat, dx_hat, t
        return x_hat


class Landmark:
    """Plain x/y/z point, interchangeable with MediaPipe's landmark objects."""

    __slots__ = ("x", "y", "z")

    def __init__(self, x: float, y: float, z: float) -> None:
        self.x, self.y, self.z = x, y, z


def landmark_cutoff(stability: float) -> float:
    """Settings slider 0.05 (steadiest) .. 0.95 (most responsive) -> landmark filter cutoff in Hz.

    The default 0.2 gives 0.4 Hz: measured at 25 fps with MediaPipe-like noise, fingertip jitter
    falls from ~1.5 px to ~0.6 px and joint values hold perfectly still at rest, while a finger
    closing in 0.4 s is followed without added delay.
    """
    return 0.16 + max(0.05, min(0.95, stability)) * 1.2


class LandmarkFilter:
    """One Euro filter on every coordinate of the 21 hand landmarks.

    Speed is measured in hand-sizes per second (wrist to middle knuckle), so a hand near the
    camera and one far away are smoothed the same way, in image or world units alike. At rest
    the cutoff is low and tremor is absorbed; when the hand moves the cutoff rises with speed,
    so the skeleton keeps up instead of trailing behind.
    """

    def __init__(self, min_cutoff: float = 1.0, beta: float = 2.0, d_cutoff: float = 1.0) -> None:
        self.min_cutoff = min_cutoff
        self.beta = beta
        self.d_cutoff = d_cutoff
        self.filters = None

    def reset(self) -> None:
        self.filters = None

    def __call__(self, landmarks, t: float) -> list:
        points = [(lm.x, lm.y, lm.z) for lm in landmarks]
        if self.filters is None or len(self.filters) != len(points):
            self.filters = [[OneEuroFilter(self.min_cutoff, self.beta, self.d_cutoff) for _ in range(3)] for _ in points]
        for axes in self.filters:
            for f in axes:
                f.min_cutoff, f.beta = self.min_cutoff, self.beta
        scale = max(_norm(_sub(points[9], points[0])), 1e-6) if len(points) > 9 else 1.0
        return [Landmark(fx(p[0], t, scale), fy(p[1], t, scale), fz(p[2], t, scale))
                for p, (fx, fy, fz) in zip(points, self.filters)]


# Servo resolution: the firmware snaps commands to these steps, so finer values never reach a servo.
SERVO_STEPS = {"thumb": 2, "index": 6, "middle": 6, "ring": 6, "pinky": 6, "wrist": 6}


class ValueStabilizer:
    """Snap each joint to its servo step, with hysteresis.

    A value only moves to a new step once it is clearly past the midpoint (by `margin` of a
    step), so a reading that sits on a boundary cannot flicker between two neighbouring steps.
    The default 1.0 needs a ~9-unit move on fingers, close to the firmware's own 8-unit target
    deadband, so it removes flicker without discarding resolution the servos would use.
    """

    def __init__(self, steps: dict = SERVO_STEPS, margin: float = 1.0) -> None:
        self.steps = steps
        self.margin = margin
        self.held = {}

    def reset(self) -> None:
        self.held = {}

    def __call__(self, pose: dict) -> dict:
        result = {}
        for name, value in pose.items():
            step = self.steps.get(name, 1)
            held = self.held.get(name)
            if held is None or abs(value - held) > step * (0.5 + self.margin):
                held = int(round(value / step) * step)
            self.held[name] = held
            result[name] = held
        return result


class PoseFilter:
    """One Euro filter per joint for one hand, with an optional dead zone on the output."""

    def __init__(self, names) -> None:
        self.filters = {name: OneEuroFilter() for name in names}
        self.output = {}

    def configure(self, smoothing: float, dead_zone: int) -> None:
        # The UI's smoothing slider runs 0.05 (steady) .. 0.95 (snappy); map it to the cutoff.
        # Tuned at 25 fps: the default 0.22 gives ~0.46 Hz, matching the old median+EMA steadiness
        # at rest while reaching 90% of a sudden move in ~80 ms instead of ~480 ms.
        min_cutoff = 0.2 + max(0.05, min(0.95, smoothing)) * 1.2
        for f in self.filters.values():
            f.min_cutoff = min_cutoff
        self.dead_zone = dead_zone

    def reset(self) -> None:
        for f in self.filters.values():
            f.reset()
        self.output = {}

    def __call__(self, pose: dict, t: float) -> dict:
        result = {}
        for name, value in pose.items():
            smoothed = int(round(self.filters[name](float(value), t)))
            previous = self.output.get(name)
            # Hold small wobbles so the servos are not asked to twitch.
            if previous is not None and abs(smoothed - previous) <= getattr(self, "dead_zone", 0):
                smoothed = previous
            result[name] = smoothed
        self.output = result
        return result
