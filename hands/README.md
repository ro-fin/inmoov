# Gesture Controller Camera

A real-time camera-based hand gesture control system for robotic hand actuation, built with Python, MediaPipe, OpenCV, and Arduino Nano integration.

## Overview

This project tracks a human hand through a live camera feed, converts finger and wrist motion into pose values, and sends those values to an Arduino Nano for robotic hand actuation.

The repository includes:

- a standalone Python tracker for live camera-to-serial control
- a Tkinter-based application shell
- an Arduino Nano receiver sketch driving 12 servos directly from pins D2-D13
- optional ROS 2 bridge support for pose, status, and command messaging
- launchers, build specs, and project assets used by the current Windows workflow

## Current Capabilities

- Real-time hand tracking with MediaPipe Tasks
- OpenCV live preview with hand landmark overlay and pose HUD
- Pose extraction for thumb, index, middle, ring, pinky, and wrist
- Automatic serial-port scan for Arduino detection
- `POSE thumb index middle ring pinky wrist` serial protocol output
- Optional `HOME` command support when no hand is detected
- Optional ROS 2 bridge through `ros_bridge.py`
- Windows launcher scripts for the current development workflow

## Repository Structure

```text
app.py
gesture_control_tracker.py
ros_bridge.py
hand_landmarker.task
arduino/gesture_control_via_camera/gesture_control_via_camera.ino
assets/
README.md
SYSTEM_FOR_CLAUDE.md
```

## Requirements

- Python 3
- Arduino Nano (ATmega328P) on a Nano expansion board with 12 servo headers
- External 5-6 V supply for the servos
- Camera supported by OpenCV on Windows
- Dependencies listed in `requirements.txt`

## Installation

```bat
py -3 -m pip install -r requirements.txt
```

## Run

Standalone tracker with automatic COM-port detection:

```bat
py -3 gesture_control_tracker.py --port auto
```

Tracker without serial output:

```bat
py -3 gesture_control_tracker.py --port none
```

Tkinter application shell:

```bat
py -3 app.py
```

## Hand Controller (recommended UI)

`controller_app.py` is the main operator window: live camera with hand overlay, Gesture / Manual control,
six joint sliders, presets and saved poses, per-joint travel calibration, automatic Arduino connection,
a serial console, and a STOP button that sends `HOME` and pauses output.

```bat
LAUNCH_CONTROLLER.bat
```

or `py -3 controller_app.py`. Keyboard: `Esc` STOP, `Space` switch mode, `1`-`6` select joint,
arrow keys nudge (Shift = x10), `O` / `F` open hand / fist, `P` pause or resume output.
Settings are saved to `controller_settings.json`.
## Useful Options

```bat
py -3 gesture_control_tracker.py --port COM3
py -3 gesture_control_tracker.py --camera-index 1
py -3 gesture_control_tracker.py --port auto --ros-enable
py -3 gesture_control_tracker.py --no-mirror
```

## Arduino Integration

Arduino sketch:

```text
arduino/gesture_control_via_camera/gesture_control_via_camera.ino
```

Serial protocol:

```text
POSE thumb index middle ring pinky wrist        (same pose on both robot hands)
POSE2 <right: t i m r p w> <left: t i m r p w>  (each robot hand separately)
```

Two robot hands on one Nano: robot right on pins D2-D7, robot left on pins D8-D13.
In the Hand Controller, Robot follows -> Both maps your right hand to robot right and your left hand to robot left.

Current output ranges:

```text
thumb=0..60
index=0..160
middle=0..160
ring=0..160
pinky=0..160
wrist=0..160
```

Values sent to the board are closure: **0 = open hand, max = fully closed**. The firmware maps
0 to each servo's minimum safe angle and the max to its maximum safe angle (thumb 20-110 deg,
fingers 10-95 deg, wrist 60-150 deg), so an open palm puts every finger servo at its minimum and
a fist at its maximum. The wrist is rotation (80 = centre). `HOME` = open hand, wrist centred.

Servo pins (Nano expansion board, 12 servo headers):

| Joint  | Robot right hand | Robot left hand |
|--------|------------------|-----------------|
| thumb  | D2               | D8              |
| index  | D3               | D9              |
| middle | D4               | D10             |
| ring   | D5               | D11             |
| pinky  | D6               | D12             |
| wrist  | D7               | D13             |

Power the servos from the expansion board's external supply, not from USB.

## ROS 2 Support

The standalone tracker can optionally publish pose and status data and subscribe to command input through `ros_bridge.py`.

Example:

```bat
py -3 gesture_control_tracker.py --port auto --ros-enable
```

## Notes

- The standalone tracker is the active path for camera-to-serial control.
- The Tkinter app remains available as a separate UI shell.
- This project is intentionally separate from the `finger wave - hand` project.
- On this laptop, direct Python camera access may still depend on the current Windows camera permission and device state.
- The repository intentionally includes the current model file and project assets used by the working setup.

## About Us

we are learning by doing
