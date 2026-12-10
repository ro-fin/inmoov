# Nano Arms V10: neck (look up/down) and head rotation

V10 adds the two InMoov neck servos to the body Nano. Arms (D2–D9) and torso (D10/D11) are unchanged.
Protocol, CRC frames, 2 s watchdog and "outputs off at boot" are the same as V9.

## Pin allocation

| Pin | Studio name | MyRobotLab servo | Motion | MRL range | MRL rest | Pulse range (µs) | Home (µs) |
|---|---|---|---|---|---|---|---|
| **D12** | Neck | `i01.head.neck` | Look up / down | 20–160° | 90° | 750–2194 | 1472 |
| **D13** | Head rotate | `i01.head.rothead` | Turn left / right | 30–150° | 90° | 853–2091 | 1472 |

Angles come from MyRobotLab `InMoov2/system/InMoov2FullStart.py` (`neck.map(20,160,…)`, `rothead.map(30,150,…)`,
both `setRest(90)`). Degrees convert with the MyRobotLab/Arduino 180° servo scale `us = 544 + deg × 1856 / 180`
(`arm_desktop.mrl_us`). The bounds live in `arm_desktop.NECK`. In Calibration & limits you can narrow them but never
widen them. Home and direction (Reverse servo) stay editable inside them.

## D13 caveat (on-board LED)

D13 also drives the Nano's on-board LED. The bootloader blinks it after every reset (USB connect, upload, reset
button), so the rothead signal line sees a few short pulse glitches before the sketch starts. The sketch then holds the
pin LOW with outputs off.
**Keep servo power off whenever the Nano resets or is being flashed.** Apply servo power only after Studio reports the
board as connected with outputs off.

## Wiring

- Signal (white/orange/yellow): neck servo → D12, rothead servo → D13 on the expansion shield's S row.
- Red → external servo supply V+. Brown/black → supply negative, joined to Nano GND.
- Never power the neck servos from USB or the Nano 5V pin. Give them a fused lead sized from stall current.
- The neck linkage is limited mechanically well inside 20–160°, so the MRL range is only an upper bound. Calibrate
  before you use it (below).

## Upload and verify (the user does this, with servo power OFF)

```powershell
"C:\Program Files\Arduino CLI\arduino-cli.exe" compile --fqbn arduino:avr:nano:cpu=atmega328 --build-path build-nano-arms-v10 nano_arm_controller
"C:\Program Files\Arduino CLI\arduino-cli.exe" upload  -p COM3 --fqbn arduino:avr:nano:cpu=atmega328 --input-dir build-nano-arms-v10
python verify_nano_v8.py --port COM3   # queries and output-off only; accepts V10 (and V9) identities
```

Use `cpu=atmega328old` for clones with the old bootloader. Build size (atmega328): 9700 bytes flash (31 %), 766 bytes
RAM (37 %). Expected replies:

- `PING` → `PONG,ROBOATTIS,NANO,ARMS,12,115200,D2-D13,V10`
- `VERSION` → `VERSION,ARMS,V10,NECK,CRC16`
- boot line `BOOT,ARMS,V10`; `STATUS` lists 12 `STATE,pin,0` lines.

To roll back, flash `nano_arm_controller_v9/` the same way. Its identity is `…ARMS,10,115200,D2-D11,V9`.

## Backward compatibility (V9 still on the board)

Studio accepts either identity and reports the result as `firmware` (`"V9"` / `"V10"`) in `/api/state`.
With V9, the neck joints appear in Studio and on the twin but cannot be enabled or moved
("Neck needs firmware V10"). Recordings that use D12/D13 will not play, and Off on a neck joint sends nothing,
because V9 would reject the pin and drop every output.

## Sessions

Session files are now version 5 with twelve profiles. Version 3 (eight joints) and version 4 (ten joints) load
unchanged and gain the neck profiles at the MRL defaults. Studio does not rewrite the file. Save once to keep the
upgrade (back up `arm_desktop_session.json` first, as `arm_desktop_session.before-neck-<timestamp>.json`).

## First calibration (neck is uncalibrated)

1. Servo power off. Connect Studio and confirm V10 is reported.
2. In Calibration & limits, with the joint released, narrow D12 to about **1420–1520 µs** (home 1472) and do the same
   for D13. These limits may be narrowed, never widened past the table above.
3. With the user present and servo power on, enable at home. Check that the head sits at its mechanical centre and that
   the slider direction matches. If it doesn't, use Reverse servo for the hardware, or the twin's own visual-direction
   switch for the model only.
4. Widen in small steps (about 25 µs). Stop well before any linkage, cable or neck-frame contact, and save the session.
