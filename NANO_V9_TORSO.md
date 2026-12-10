# Nano Arms V9: torso lean and waist rotation

V9 adds the two InMoov torso servos to the same Nano. The arm pins (D2–D9) are unchanged.

## Pin allocation

| Pin | Studio name | MyRobotLab servo | Motion | MRL range | MRL rest | Pulse range (µs) | Home (µs) |
|---|---|---|---|---|---|---|---|
| **D10** | Torso lean | `i01.torso.topStom` | Side-to-side lean of the upper body (front pivot) | 60–120° | 90° | 1163–1781 | 1472 |
| **D11** | Waist rotate | `i01.torso.midStom` | Hip/waist rotation about the vertical axis (base bearing ring) | 0–180° | 90° | 544–2400 | 1472 |

Source of the angles: MyRobotLab `InMoov2/system/InMoov2FullStart.py`
(`i01_torso_topStom.map(60,120,…)`, `setRest(90)`; `i01_torso_midStom.map(0,180,…)`, `setRest(90)`).
Degrees convert with the MyRobotLab/Arduino 180° servo scale: `us = 544 + deg × 1856 / 180`.
`lowStom` is not wired; MyRobotLab's own torso gestures keep it at 90°.

Why D10/D11: they are the next consecutive free pins. D0/D1 carry USB serial and D13 drives the
onboard LED (it blinks during the bootloader). D12, D13 and A0–A5 remain free.

## Wiring

- Signal (white/orange/yellow) → D10 or D11 on the expansion shield's S row.
- Red → external servo supply V+. Brown/black → supply negative, joined to Nano GND.
- The torso servos are high-torque (InMoov uses HS-805BB class). Give them their own supply lead
  and fuse, sized from stall current. Never power them from USB or the Nano 5V pin.
- If two servos drive one torso motion (for example the two worm-screw columns for lean),
  feed both from the same signal pin with a Y-lead and confirm they turn the same way first.

## Safety behaviour

- Outputs stay off at boot and after the 2-second watchdog, exactly as for the arms.
- Torso limits can be narrowed in Calibration & limits but never widened past the MRL range above.
  Home and direction (Reverse servo) are editable within that range.
- Left-arm hand signs refuse to start while the right arm **or** the torso is enabled.
- The torso is uncalibrated on this robot. Before the first enable, narrow the limits to a small band
  around 1472 µs, check the mechanical centre, then widen step by step.

## Upload and verify (servo power OFF)

```powershell
D:\inmoov\ArduinoCLI\arduino-cli.exe compile --fqbn arduino:avr:nano:cpu=atmega328 nano_arm_controller
D:\inmoov\ArduinoCLI\arduino-cli.exe upload  --fqbn arduino:avr:nano:cpu=atmega328 -p COM3 nano_arm_controller
python verify_nano_v8.py --port COM3   # queries and output-off only; checks the V9 identity
```

Use `cpu=atmega328old` for clones with the old bootloader. Expected identity:
`PONG,ROBOATTIS,NANO,ARMS,10,115200,D2-D11,V9`. The studio refuses V8 firmware.

## Sessions

Session files are now version 4 with ten profiles. A saved eight-joint (version 3) session loads
unchanged for the arms and gains the two torso profiles at the MRL defaults. Save once to keep it.
