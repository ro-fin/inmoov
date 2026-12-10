# Mega 2560 whole robot controller

Twin/autonomy update 2026-11-19: confirmed torso lean on physical D22 uses
1163-1781 us with home 1472; confirmed waist on D24 uses 544-2400 us with home
1472. These were read from live Calibration mode and confirmed by the user.
`body_calibration_confirmations.json` records that confirmation against the
exact min/max/home/direction, so factory-looking values need not be falsely
labelled uncalibrated. Neck and other unconfirmed factory profiles retain their
existing restrictions. No saved range was widened or changed.

New gestures `waist_sway` (82-98), `torso_lean` (87-93), and `torso_sway`
(waist 84-96 with lean 88-92) use MyRobotLab command coordinates around home
90 and return home. They are not measured mechanical joint angles. Autonomy
cycles them alongside breathing/look gestures. Twin-only and Robot output modes
are explicit; twin-only emits no servo targets. Robot mode still moves only
enabled, calibrated outputs. STOP and link loss disable autonomy as before.
The twin's mirrored arms are now home-anchored, and connected polling no longer
overrides a user's Preview selection. Live Robot view follows acknowledged
pulses, not encoder feedback.

Potentiometer feedback audit 2026-11-19: the current Mega sketch does not call
`analogRead`, the pin map defines no analog feedback pins, and the Studio serial
protocol reports commanded pulses only. No potentiometer reading or measured
joint position has been validated. User confirmation of safe calibration does
not establish a feedback connection. Identify each potentiometer's actual
connection (servo electronics versus Mega analog input) before adding telemetry
or claiming that the twin follows measured position.

Firmware build `HARDENED_20261119` was compiled and uploaded to the verified Mega
on COM3 on 2026-11-19, with external servo power off. Protocol identity remains
V4 for Studio compatibility. `VERSION` reports the build marker; `SAFETY` reports
enabled body/hand/face outputs, configured-profile count, reset cause and WDTCSR.
The updated sketch uses 18,818 bytes flash and 1,778 bytes SRAM.

Hardening: movement and profile commands require CRC frames; individual hand
and face controls participate in sequence/replay protection; empty fields are
rejected before parsing; expired partial frames are discarded; serial input is
budgeted so heartbeat timeout checks cannot be starved by an endless stream.
A one-second AVR hardware watchdog recovers a stalled loop. A two-second loss
of valid heartbeat turns outputs off and invalidates profiles. Body servos must
first be enabled at their saved home, and profiles cannot change while their
output is active. Calibration values and physical pin assignments were kept.

`verify_mega_firmware.py --port COM3` performs queries, profile-only commands,
output-off commands and rejection tests; it sends no valid movement command.
The uploaded board passed 34 serial checks with all outputs off. Report:
`C:\tmp\inmoov-mega-v4-hardened-verification.json`. Previous sketch and compiled
V4 images: `C:\tmp\inmoov-firmware-backup\20261119`. Studio subsequently connected
and acknowledged all 40 saved profiles without enabling outputs. Raw `ALL_OFF`
is retained for emergency/session reset and also clears profile authorization;
normal Studio stop commands use the framed protocol.

One ATmega2560 replaces the body, fingers, and head Uno. The existing PCA9685 remains on I²C address 0x40 (Mega SDA20/SCL21).

Calibration controls updated 2026-11-19: **Home position** in the Calibration tab
returns enabled body joints and active peripheral controls to their saved homes.
Body returns use acknowledgement-gated steps of at most 20 us; inactive outputs
stay off. Camera follow and hand mimic are paused. Stop other motions first.
**Restore saved calibration** reloads `arm_desktop_session.json`, the original
hand settings/firmware, the head CSV and any validated `mega_calibration.json`
overrides. All outputs must be released. Restoring does not write the original
records, enable outputs or widen ranges to old factory defaults. The legacy
Desktop `R.bat` face-channel table is a different wiring/calibration layout and
is not interchangeable with this Studio profile.

Whole-arm mapping updated 2026-11-19: the Calibration position slider now uses
the same InMoov coordinates on both arms: omoplate 10/10/80, rotate 40/90/180,
shoulder 0/30/180, bicep 0/0/90 (minimum/home/maximum). Reference:
https://inmoov.fr/logic-and-pinout/ and MyRobotLab's upstream
`src/main/java/org/myrobotlab/service/config/InMoov2ArmConfig.java`.
Each command maps through the measured local home and endpoints, not directly
to an Arduino servo angle. The left and mirrored right arms have opposite pulse
directions at matching command ratios. These coordinates are not measured joint
degrees. Raw calibration fields still show microseconds; saved pulse limits,
homes, the left-arm safety record and the firmware are unchanged. Camera body
mapping now respects the saved `reversed` flag, fixing the mirrored right arm's
previously incorrect direction (including bicep lift from its minimum home).

The confirmed wiring is recorded in `mega_pinmap.json`. Side 1 is right; side 2 is left.
Front means rotate, top means shoulder, chin means head rotation, and neck tilt means neck.

Firmware: `mega_all_controller/mega_all_controller.ino`. Studio connects to its single
USB port at 115200 baud. The firmware accepts the existing body command slots D2–D13
and routes them to the physical Mega pins. This keeps the saved calibration and left-arm
safety limits associated with the same joints. The finger commands share that serial
port, using `HANDS` with twelve closure values (right first, then left).

The sketch leaves all 24 direct outputs and every PCA face channel off at boot and after the two-second watchdog expires.
`ALL_OFF` releases all outputs; `HANDS_OFF` releases finger outputs. The hand controller's
old pulse conversion (900–2100 us with per-finger safe angle bands) is retained. The
body calibration values are unchanged.

Studio requires the CRC16 framed Mega V4 protocol. On connection it sends the saved
minimum, maximum, and home for all 40 outputs with `PROFILE_BODY`, `PROFILE_HAND`, and
`PROFILE_FACE`. Firmware rejects motion until the relevant profile arrives and rejects
commands outside its saved limits. Hand motion ramps by at most five closure units every
50 ms. `HAND_MOTION` and `FACE_MOTION` let Studio wait for both ramps to finish before
marking a gesture complete. Older V1–V3 firmware is refused by this Studio version.

The Digital Twin Calibration tab shows all 12 body joints, 12 hand channels, and 16
head calibration records. Body limits remain in `arm_desktop_session.json`; original hand
travel comes from `hands/controller_settings.json` and the hand firmware; original head
pulses come from `Head/hardware/HEAD_CALIBRATION_LOG.csv`. New hand/head adjustments are
saved in `mega_calibration.json` and can only narrow the firmware's recorded safe ranges.
Release the channel before saving. The twin shows an expected pose, not measured servo
feedback. Head signal leads must be checked individually before enabling a face channel;
Studio remembers those checks for the current Mega connection and blocks unverified
face channels in motions and preset actions.

V4 was uploaded to the Mega on COM3 through Arduino CLI with external servo power off.
Read-only `PING` and `VERSION` checks returned V4, and Studio connected and acknowledged
all 40 saved profiles. The last PCA9685 status was unavailable, so face motion remains
unverified. Check its power, ground, SDA/SCL wiring and I²C address before enabling face outputs.
