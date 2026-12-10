> **Mega 2560 update:** One Mega 2560 now handles body and fingers on D22–D45 plus the head PCA9685 on SDA20/SCL21. See `MEGA_2560_CONNECTION.md` and `mega_pinmap.json`; the older Nano details below remain for legacy hardware.

# CLAUDE.md: RoboAttis InMoov Studio

Physical robot controller (Arduino Nano **V10** body firmware, 12 servos: arms on D2–D9, torso lean D10, waist rotate D11,
neck D12, head rotate D13) with a browser digital twin. Studio still accepts a body Nano running V9 (D2–D11) and then
refuses the neck. Torso: NANO_V9_TORSO.md. Neck: NANO_V10_NECK.md.
**SETUP.md is the full reference**: wiring, servo limits, safety, protocol and troubleshooting.
**FULL_ROBOT_PLAN.md** is the whole-robot architecture (hands + body + head + autonomy) with per-step build status.

## Setting up on a fresh machine
1. Check for Python 3.12+ **with tkinter**: `python -c "import tkinter, sys; print(sys.version)"`. If it's missing,
   ask the user to install it from python.org (tick tcl/tk and Add to PATH). pyserial is vendored in `.runtime-packages/`.
   (On the current laptop Studio runs on `D:\inmoov\Python311`; the `py` launcher is broken there.)
2. Restore the JS deps: `cd digital_twin && npm.cmd ci --ignore-scripts --no-audit --no-fund`. Requires Node 18+.
   The page imports `./node_modules/three`, so the 3D view is blank without this step.
3. Run the tests (no hardware), with `PYTHONPATH=.runtime-packages` if pyserial isn't installed globally:
   `python -m unittest test_calibrator_motion test_arm_desktop test_twin_server test_session_access test_voice test_voice_bridge test_robot_registry test_robot_hub test_motion_player test_behavior test_review_fixes test_three_boards test_parent_watch`
   Hands: `cd hands && .venv\Scripts\python.exe -m unittest test_body_map test_service`. Head agent: `cd Head\bridge && python -m unittest test_head_agent`.
4. Offer to create a Desktop shortcut `.bat` that `call`s the repo's `LAUNCH_ARM_DESKTOP.bat` (Studio) or
   `LAUNCH_ROBOT.bat` (Studio + hand controller) by absolute path. Never copy a launcher itself.
5. Launch with `LAUNCH_ARM_DESKTOP.bat`, which serves http://127.0.0.1:8765. Logs: `studio-error.log`.
6. Firmware (only if needed, with servo power OFF): see SETUP.md §3 (`arduino-cli`, fqbn `arduino:avr:nano:cpu=atmega328`).

## Safety rules for any change
- **Never move servos without the user's explicit go-ahead.** `verify_nano_v8.py` and `Head/bridge/verify_head.py`
  send only queries and output-off commands.
- `standalone_motion/left_arm_safety.json` holds the tested left-arm limits and homes. Do not widen limits,
  change left homes or reverse left joints. The code rejects these on purpose.
- The right arm (D6–D9) is the mirror of the tested left arm (2026-10-29, user's choice): min/max/home = 3000 − left µs
  (registry deg = 270 − left deg); `motions/vanakkam.json` and `wave_right.json` use the same mirror. Not yet verified on
  the physical robot: check its direction with servo power on and the user present before trusting it.
- Torso D10/D11 and neck D12 (`i01.head.neck`) / D13 (`i01.head.rothead`) are bounded by the MyRobotLab ranges in
  `arm_desktop.TORSO` / `NECK`. Do not widen them. They are uncalibrated on the physical robot. D13 pulses with the
  on-board LED during the bootloader: keep servo power off while resetting or flashing.
- Camera Follow, motions and autonomy only move body joints that are enabled at home **and** calibrated
  (`robot_hub.calibrated`: limits narrowed from factory defaults, or the locked left arm). Keep that gate.
- Head calibration (`Head/hardware/HEAD_CALIBRATION_LOG.csv`, Uno EEPROM, `Head/firmware`, `Head/control_ui`) is the
  user's confirmed calibration: read it, never edit it.
- Before editing `arm_desktop_session.json`, back it up (`arm_desktop_session.before-<reason>-<timestamp>.json`).
- Keep twin visual direction separate from hardware reversal.

## Layout
- `twin_server.py` is the HTTP API plus body serial owner (the hub). `arm_desktop.py` holds SerialLink (V9 + V10
  identities), session v5 validation, the 12 joint names and the `TORSO` / `NECK` bounds.
- `robot_hub.py` (mixed into Studio): camera Follow, hands link, head link, perception, motions, autonomy, stop paths.
  `hands_link.py` = hub-owned hands board (`POSE2`); `head_link.py` = client of the head agent (`robot_config.json`).
  Connect dialog = three boards, one port each, at the same time: Head (Studio runs `Head/bridge/head_agent.py`
  locally via `head_local.py` on 127.0.0.1:8767), Body (Studio's own link), Fingers (`hands_link`). A port can belong
  to one board only (`robot_hub.check_port_free`).
- The robot's spoken name is **Thing** (the voice software is still IRIS in code: `iris_local.py`, `iris_*` actions,
  `data-tab="iris"`). Visible Studio text says Thing. The Thing tab has Studio's own microphone
  (`digital_twin/thing-voice.js`, IRIS's orb.js protocol on ws://127.0.0.1:8766; sends `jaw_level` while the reply
  plays). Check: `node digital_twin/dev/verify-thing-voice.mjs <spoken .wav> <shots dir>` (Thing answers aloud).
- Thing's speed on this CPU-only laptop: Whisper `base` (~1.2 s) with Gemini re-hearing Tamil/unsure speech
  (`whisper_model`/`gemini_stt_model` in api_keys.json; large-v3-turbo took ~35 s per sentence). Web search only for
  live topics. Scripted answers: edit `Head/voice/memory/thing_scripts.json`, run `Head/voice/LOAD_SCRIPTS.bat`,
  restart Thing.
- Studio uses the sage theme (tokens + `--page` gradient in `app.css :root`, Cormorant Garamond serif headings, gold = selected, cream = primary; 3D backdrop `sageBackdrop()` in `stage.js`). Entrance motion is `digital_twin/animate.js` (anime.js, reduced-motion = fade only). E-STOP must stay on screen at
  every width: `node digital_twin/dev/verify-topbar-fit.mjs`.
- IRIS can run on this laptop: IRIS tab -> Start IRIS (`iris_local.py`: `Head/voice/server.py` + tray mic client from
  `Head/voice/venv`, Gemini key only in `Head/voice/api_keys.json`, offline brain `qwen2.5:3b` via Ollama). Until a head
  board is connected, Studio runs the head agent in voice-only mode (`--port none`).
- Every child Studio starts must exit with Studio, however Studio ends: the camera service and head agent watch
  Studio's PID (`--parent-pid`, the head agent switches face outputs off first); IRIS runs under `child_guard.py`.
  The webcam driver hangs if its process is killed mid-capture, so never force-kill the camera service.
- Character modes (`Head/voice/characters.py`, tests `cd Head/voice && python -m unittest test_characters`): calm
  (default at every start), aggressive, polite, strategic, motivated, positive. Switched by voice/text ("be aggressive",
  "strategic mode", "be yourself"). A character changes the prompt, voice and face emotion only; body motions still
  come from the behaviour engine's emotion mapping and its safety gates. Taught answers are re-said in character.
- PC agent (`Head/voice/pc_agent.py`, tests `test_pc_agent`): Gemini function calling over a fixed allow-list of
  Windows tools (windows, apps, typing, keys, volume, settings, files, system info, screen, timers, power).
  Never add a shell/script tool; shells/terminals can't be opened or typed into; only non-executable files under
  the user's home open; close_app/sleep/shutdown/restart wait for a spoken yes (`{"type":"approval"}` to pages).
  Free Gemini quota is tiny (gemini-3.6-flash: 20 requests/day); `api_keys.json` "agent_models" overrides the list.
- `robot_registry.py`: read-only registry of all 40 joints (body session, hands firmware/settings, head CSV) → `GET /api/robot`.
- `motion_player.py` + `motions/*.json` (whole-robot keyframes in registry units); `behavior/engine.py` (autonomy states).
- `calibrator_motion.py` is the bounded left-arm gesture planner (10 units / 250 ms, ack-gated). `serial_protocol.py` does CRC-16 frames.
- `hands/`: camera hand controller (own `.venv` with MediaPipe; `hands/SYSTEM_FOR_CLAUDE.md`), its Studio client, and
  `hands/perception/` (body mapping + headless service). `hands/arduino/` = hands firmware.
- `Head/`: IRIS head project (cloned from github uk-ux/inmoov-head; runs on the head laptop). Only `Head/bridge/`
  (head agent, verify, Mani import, Face Control route), `Head/START_HEAD_AGENT.bat`, `Head/START_FACE_CONTROL.bat`,
  a 25-line agent mode in `Head/control_ui/app.js` and the 17-line `head_event` broadcast in `Head/voice/server.py`
  were added here. Both of those files mix CRLF/LF: edit them byte-exactly, never rewrite whole files.
- `digital_twin/` is the Three.js UI. Its **Robot** tab (`robot.js`, default tab) is the integrated whole-robot studio:
  link status, **camera** (Studio runs `hands/perception/service.py` via `perception_bridge.py`; preview on 127.0.0.1:8769),
  autonomy, motions, body joints (enable/follow), hands, head. The **IRIS** tab (`iris.js`) replaced Mani: ask / say / face /
  conversation through the head agent. Checks: `digital_twin/dev/verify-robot-tab.mjs`, `verify-iris-camera.mjs`.
  The rest of `digital_twin/` is the twin UI. `nano_arm_controller/` holds the body firmware (V10; V9 copy in `nano_arm_controller_v9/`).
  Mani is no longer run by Studio (no `/api/voice`, no Voice tab); `voice/` stays only as the data source for
  `Head/bridge/import_mani.py`, and `voice_bridge.py` / `TALK_TO_MANI.bat` are unused. Everything else is legacy (see SETUP.md §1).
