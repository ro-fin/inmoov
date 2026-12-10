# RoboAttis Gesture Control System Handoff

This file is the compact full-system handoff for Claude or any other coding agent.

## Purpose

The system tracks one hand from a laptop camera, converts the hand pose into six actuator commands, and sends those commands to an Arduino Nano over serial. The Nano drives 12 servos directly from pins D2-D13 (two robot hands) with the Servo library.

## Main code files

- `gesture_control_tracker.py`
  The active standalone runtime for camera-to-serial control.
- `app.py`
  The larger Tkinter UI shell with live monitor, serial probing, servo travel controls, and camera fallback support.
- `arduino/gesture_control_via_camera/gesture_control_via_camera.ino`
  The board firmware that receives `POSE` and `HOME` commands and updates the servo outputs safely.
- `ros_bridge.py`
  Optional ROS 2 bridge for publishing gesture pose/status and accepting ROS command messages without changing the serial protocol.
- `hand_landmarker.task`
  MediaPipe Tasks model file required by both Python camera paths.

## System layers

### 1. Vision layer

Implemented in both Python entrypoints, but the active direct workflow is `gesture_control_tracker.py`.

Responsibilities:
- open the system camera with OpenCV
- fall back to Windows Camera app capture in the Tk app when direct camera access fails
- run MediaPipe Hand Landmarker in video mode
- compute six logical command values:
  - `thumb`
  - `index`
  - `middle`
  - `ring`
  - `pinky`
  - `wrist`

Key concepts:
- thumb uses a blended openness score, not a single distance check
- fingers use landmark curl/open metrics
- wrist uses horizontal hand-center position
- values are smoothed and dead-zoned before transmission

### 2. Transport layer

Implemented on the Python side by serial helpers in `gesture_control_tracker.py` and by UI serial code in `app.py`.

Responsibilities:
- find likely COM ports automatically
- open the Arduino serial link at `115200`
- wait for `READY` or confirm with `STATUS`
- send:
  - `POSE thumb index middle ring pinky wrist`
  - `HOME`
  - `PING`
  - `STATUS`

Important behavior:
- the tracker rate-limits serial writes
- unchanged poses are suppressed unless a keepalive is due
- if no hand is seen for a short interval, Python can send a neutral/home state

### 3. Firmware layer

Implemented in `arduino/gesture_control_via_camera/gesture_control_via_camera.ino`.

Responsibilities:
- attach 12 servos (Servo library), writing the home pulse before attach so nothing jumps at power-up
- receive serial commands
- keep target pose values separate from current servo values
- smooth movement in the firmware loop
- enforce per-channel safe servo ranges
- drive robot right (D2-D7) and robot left (D8-D13); POSE sets both hands, POSE2 sets each hand

Logical channels:
- `thumb`
- `index`
- `middle`
- `ring`
- `pinky`
- `wrist`

Physical servo pins (robot right, robot left; previously a Mega + PCA9685 on outputs 0-11):
- thumb -> `D2` and `D8`
- index -> `D3` and `D9`
- middle -> `D4` and `D10`
- ring -> `D5` and `D11`
- pinky -> `D6` and `D12`
- wrist -> `D7` and `D13`

Serial protocol accepted by firmware:
- `POSE t i m r p w` (same pose on both robot hands)
- `POSE2 t i m r p w t i m r p w` (robot right on pins D2-D7 first, then robot left on D8-D13; sent by controller_app.py in Both mode)
- `HOME`
- `PING`
- `STATUS`
- `HELP`

Firmware response examples:
- `GESTURE_CONTROL_VIA_CAMERA_READY`
- `STATUS READY`
- `HOME READY`
- `PONG`
- `ERR ...`

## Python architecture details

## `gesture_control_tracker.py`

Core objects:
- `TrackerConfig`
  Runtime configuration from CLI flags.
- `SerialPoseSender`
  Opens serial, auto-probes COM ports, sends `POSE`, and maintains keepalive behavior.
- `HandTracker`
  Opens camera, runs MediaPipe, extracts six command values, smooths them, classifies gestures, and renders the OpenCV HUD.

Main runtime flow:
1. Parse CLI args.
2. Open camera.
3. Optionally auto-connect Arduino serial.
4. Optionally create ROS 2 bridge.
5. For each frame:
   - detect hand landmarks
   - extract six command values
   - median-filter pose history
   - smooth values
   - send pose to serial
   - publish pose/status to ROS if enabled
   - render HUD

Value convention (protocol): commands are closure, 0 = open hand, channel max = closed; the
firmware maps them linearly onto each servo's safe angle range with no inversion. Tracking code
works in openness internally; `openness_to_closure()` converts right before sending
(tracker: in `SerialPoseSender.send_pose`; controller_app.py: in the camera worker; app.py: in
`_preview_pose_payload`). Keep all senders converting if this changes.

Important constants:
- `COMMAND_MAX_VALUE = 160`
- `THUMB_COMMAND_MAX_VALUE = 60`
- `BAUD_RATE = 115200`
- `POSE_HISTORY_SIZE = 7`

### `app.py`

This is the richer UI shell. It duplicates some gesture logic instead of importing the tracker module directly.

Responsibilities:
- render the branded Tk interface
- maintain a single app instance
- scan serial devices
- auto-probe the Arduino
- show the camera monitor
- apply six travel sliders before sending servo output
- send `HOME` when no hand is detected
- fall back to grabbing frames from the Windows `Camera` app window if direct OpenCV capture fails

Current design note:
- `app.py` and `gesture_control_tracker.py` share the same high-level job but do not yet share a common internal module. If a future refactor happens, extract shared pose math and serial protocol code into one reusable library.

## ROS 2 integration

Implemented in `ros_bridge.py` and wired into `gesture_control_tracker.py`.

Purpose:
- keep the Arduino protocol unchanged
- expose gesture data to ROS 2
- allow ROS 2 to command `HOME` or explicit pose values back into the existing serial sender

ROS topics:
- pose publisher: `/roboattis/gesture_pose`
  Type: `std_msgs/Int32MultiArray`
  Data order: `thumb,index,middle,ring,pinky,wrist`
- status publisher: `/roboattis/gesture_status`
  Type: `std_msgs/String`
  Payload: compact JSON status
- command subscriber: `/roboattis/gesture_command`
  Type: `std_msgs/String`

Supported ROS command messages:
- `HOME`
- `{"type":"home"}`
- `{"pose":{"thumb":10,"index":90,"middle":90,"ring":90,"pinky":90,"wrist":45}}`

CLI example:

```bat
py -3 gesture_control_tracker.py --port auto --ros-enable
```

Important ROS note:
- ROS 2 Python packages are not listed in `requirements.txt` because they are normally installed from a sourced ROS 2 environment, not from plain `pip`.

## Structural concepts Claude should preserve

- Keep `finger wave - hand` separate from this project.
- Do not change the Arduino serial text protocol unless both Python entrypoints are updated together.
- Keep hardware-safe ranges enforced on the firmware side even if Python changes.
- Treat the tracker script as the active direct control path.
- Treat the Tk app as a richer operator UI with calibration and fallback capture behavior.
- Preserve the Windows Camera fallback because direct laptop camera access is unreliable on this machine.
- Preserve `RoboAttis` branding in the UI path.

## Safe extension points

- Extract common gesture math into a shared Python module.
- Replace `std_msgs/String` status with a custom ROS message later if a proper ROS workspace is added.
- Add ROS launch files once the target ROS 2 distro and workspace layout are chosen.
- Add a dedicated Python package layout if the project grows beyond script scale.
