> **Current Mega architecture (2026-11-16):** One Mega 2560 USB connection owns body, fingers, and the head PCA9685. The Nano/Uno three-board design below is historical. See `MEGA_2560_CONNECTION.md` and `mega_pinmap.json`.

# RoboAttis InMoov — full-robot architecture plan

**Goal.** An autonomous InMoov: it notices people, looks at them, greets and talks with them in Tamil or
English, gestures while speaking and performs coordinated whole-body moves — with no operator command.
The operator tools (camera mimic, sliders, calibrators) remain for calibration, teaching and override.

Three controllers were built separately and are integrated here, not rebuilt. Hardware safety rules in
CLAUDE.md, SETUP.md §6 and `Head/README.md` stay in force throughout. **Nothing in this plan moves a servo
until the step that says so, and every step that can move a servo says what the operator must check first.**

Decisions fixed on 2026-10-28 (see §12): IRIS is the single voice; speech and lip-sync stay on the head laptop;
gaze uses the head laptop's camera; head calibration code and values are kept exactly as they are; neck servos
go on the body Nano's D12/D13.

---

## 1. Inventory — what exists today

| Controller | Drives | Runs on | Code | State |
|---|---|---|---|---|
| **Hand controller** (camera → fingers + wrists) | Hands board: Nano, 12 servos D2–D13 | this laptop | `hands/controller_app.py`, `hands/hand_pose3d.py` | working; both hands; 3D angles; closure protocol |
| **Studio** (digital twin + calibrator) | Body board: Nano V9, 10 servos D2–D11 (arms + torso) | this laptop | `twin_server.py`, `arm_desktop.py`, `calibrator_motion.py`, `digital_twin/` | working; left arm calibrated and locked; right arm + torso uncalibrated |
| **IRIS** (face control + voice) | Head board: Uno + PCA9685, 16 face servos | **head laptop** (GPU, camera) | `Head/` (control_ui, firmware, voice, hardware) | working; all 16 channels calibrated (user-confirmed); face mimic from its camera; lip-synced speech |
| Mani (voice, intents) | — | this laptop | `voice/`, `voice_bridge.py` | Phase A; to be retired into IRIS (§7) |
| MediaPipe models | — | this laptop | `hands/*.task` (hand, face, pose) | downloaded |

Boards and pins:

| Board | MCU | Outputs | Protocol | Watchdog | Identity |
|---|---|---|---|---|---|
| Hands | Nano | D2–D7 robot right (thumb index middle ring pinky wrist), D8–D13 robot left | `POSE2 …12 values`, `POSE`, `HOME`, `PING`, `STATUS`, `BOARD` | none (servos always attached; power-up = open hand) | `BOARD HANDS` |
| Body | Nano V9 → **V10** | D2–D5 L arm (omoplate, rotate, shoulder, bicep), D6–D9 R arm, D10 torso lean, D11 waist rotate, **D12 neck (tilt), D13 head rotate (new in V10)** | `SET,pin,us` · `ANGLE,…` · `OFF` · `ALL_OFF` · `HEARTBEAT` · `STATUS`, optional CRC frames | 2 s → all off | `PONG,ROBOATTIS,NANO,ARMS,12,115200,D2-D13,V10` |
| Head | Uno + PCA9685 `0x40` | CH0–3 eyes L/R H+V, CH4–7 lids L/R upper+lower, CH8–9 brows, CH10 nose, CH11 jaw, CH12–13 forehead, CH14–15 cheeks | `0` off · `K<ch> <us>` · `C<ch> <us>` · `2` neutral · `1` animate · `B1/B0` · `E0–3` · `A1/A0` · EEPROM cal commands | none in firmware (added in the head agent) | banner `READY calibrated 16-servo face - outputs OFF` |

---

## 2. Final system architecture

```
 THIS LAPTOP (robot hub)                                                  HEAD LAPTOP (GPU, camera, speakers, mic)
 ┌──────────────────────────────────────────────────────────────┐        ┌──────────────────────────────────────────┐
 │ webcam ─► perception/service.py  (hands · pose · people)      │        │ camera ─► Face Control face-mimic (as now) │
 │              │ events, mimic targets, hand poses              │  LAN   │                 ▲ gaze/mimic in Mimic/Attend│
 │              ▼                                                │ :8767  │ Head/bridge/head_agent.py ── serial ──► Uno+PCA │
 │   twin_server.py  = HUB                                       │◄──────►│   · calibration from HEAD_CALIBRATION_LOG.csv│
 │   · registry · MotionPlayer · behaviour/engine.py             │ token  │   · watchdog, rate limit, /api/head/*       │
 │   · SerialLink body (V10)  · SerialLink hands  · HeadLink     │        │   · head_client of IRIS (jaw sync, emotions)│
 │   · digital twin (browser) · /api/robot /api/follow /api/action│        │ IRIS voice server :8766 (unchanged)         │
 │              │                      │                         │        │   whisper → qwen3 → Kokoro/MMS → speakers   │
 │              ▼                      ▼                         │        └──────────────────────────────────────────┘
 │        BODY Nano V10          HANDS Nano                      │
 │        D2–D13                 D2–D13                          │
 │                                                              │
 │ hands/controller_app.py = operator window (optional client)  │
 └──────────────────────────────────────────────────────────────┘
```

Rules:
1. **One owner per port.** Hub owns body and (from step 6) hands; the head agent owns the Uno. Boards are found
   by identity, never by COM number.
2. **Calibration stays where it is edited; everyone else reads it.** Body: Studio session. Hands: firmware
   safe angles + controller travel bands. Head: `HEAD_CALIBRATION_LOG.csv` + Uno EEPROM, **code untouched**.
3. **The owner is the safety layer.** Hub validates body/hands commands against calibration; the head agent
   validates head commands; firmware limits are the last line of defence on all three boards.
4. **Twin first, servos second.** Every target is drawn on the twin; a servo follows only when its joint is
   enabled at home and its Follow/autonomy switch is on (off at every start).
5. **Speech lives on the head laptop.** The hub sends text; IRIS speaks and lip-syncs locally.
6. **STOP everywhere:** Esc/STOP in any window, IRIS stop word, link fault → hands `HOME`, body `ALL_OFF`,
   head `0`; autonomy off until re-armed.

---

## 3. Boards and protocols

### 3.1 Hands (unchanged)
Values are closure: 0 = open, max = closed (thumb 0..60, fingers/wrist 0..160, wrist 80 = centre).
Already answers `BOARD` → `BOARD HANDS`. Hub speaks `POSE2` at ≤20 Hz, `HOME` on stop. No change.

### 3.2 Body — V10 firmware (`nano_arm_controller/`, step 10e)
V9 + two channels: **D12 = `i01.head.neck` (look up/down)**, **D13 = `i01.head.rothead` (turn left/right)**.
Same protocol, `COUNT = 12`, identity `…ARMS,12,115200,D2-D13,V10`, `VERSION,ARMS,V10,NECK,CRC16`.
Session becomes **v5** with 12 profiles; neck profiles default to MyRobotLab bounds (`neck` 20–160°, rest 90;
`rothead` 30–150°, rest 90 — `InMoov2FullStart.py`) and may be narrowed, never widened. Outputs off at boot.
Note: D13 drives the on-board LED and blinks during the bootloader — the neck servo gets a brief pulse glitch
at reset; keep servo power off while flashing (already the rule).

### 3.3 Head (unchanged firmware and calibration)
The user confirms all 16 channels are calibrated. **No change to `face_8_servo_uno.ino`, the EEPROM data,
`HEAD_CALIBRATION_LOG.csv` values or `control_ui/app.js` tables.** The CSV is not edited at all; its four `needs_recheck` status cells are
treated as confirmed per the user (decision log), via the head agent's config rather than the file.
The head agent (§5.4) adds, in software, what the firmware lacks: identity, heartbeat/watchdog, acks, rate limit.

---

## 4. Joint registry and calibration data flow

### 4.1 `robot_joints.json` (repo root; generated by `robot_registry.py`; read by hub, controller, twin, head agent)
One record per joint of the whole robot — 12 hands + 12 body + 16 head = 40 joints.

```json
{"id":"leftBicep",  "group":"leftArm",  "board":"body",  "channel":5,  "unit":"deg",  "angleRange":[68,149],
 "pulseRange":[1004,1604], "home":1604, "reversed":false, "locked":true, "twin":"leftBicep",
 "source":"arm_desktop_session.json"}
{"id":"rightIndex", "group":"rightHand","board":"hands", "channel":3,  "unit":"closure","range":[0,160],
 "travel":[0,160], "servoAngles":[10,95], "home":0, "twin":"rightIndex",
 "source":"hands/arduino/.../gesture_control_via_camera.ino + hands/controller_settings.json"}
{"id":"jaw",        "group":"head",     "board":"head",  "channel":11, "unit":"pos", "pulseRange":[1300,1700],
 "neutral":1300, "labels":["Closed","Open"], "twin":"jaw", "source":"Head/hardware/HEAD_CALIBRATION_LOG.csv"}
{"id":"neck",       "group":"head",     "board":"body",  "channel":12, "unit":"deg", "angleRange":[20,160],
 "pulseRange":[750,2194], "home":1472, "twin":"neck", "source":"arm_desktop_session.json (v6)"}
```
Units at the API: body/neck **degrees**, hands **closure**, head **pos** (0..1 from endpoint A to B).
Owners convert to µs. Generated after every calibration change; both apps regenerate on start.
*Built in step 1:* body degrees need **no session change** — each profile's `minUs/maxUs/restUs` are converted with the
servo's command scale (270° arm servos 500/2500 µs = 0/270°; MyRobotLab torso 544/2400 µs = 0/180°), which reproduces
the tested left-arm command ranges exactly. These are command degrees, not measured joint angles. The head CSV is read
as-is: its `status` column is reported but not edited (the user confirmed all 16 channels; values and file stay untouched).

### 4.2 Who edits, who reads

| Data | Edited in | File | Enforced by | Read by |
|---|---|---|---|---|
| Body + neck µs limits, home, reversed, `angleRange` | Studio Calibration panel | `arm_desktop_session.json` (v6) | hub `validate()`/`dispatch()` | registry, controller, twin |
| Left-arm lock, torso bounds, neck bounds | fixed | `standalone_motion/left_arm_safety.json`, `arm_desktop.TORSO/NECK` | hub | — |
| Hands servo safe angles | firmware (re-flash) | `hands/arduino/…/*.ino` | hands Nano | registry |
| Hands travel bands | controller Calibrate page (locked by default) | `hands/controller_settings.json` | hub (from step 6; controller before) | registry, twin |
| Head endpoints A/B, rest | head calibrator pages → recorded by hand, EEPROM `SAVE` for CH0–7 | `Head/hardware/HEAD_CALIBRATION_LOG.csv`, Uno EEPROM | head agent + Uno firmware | registry, twin |
| Jaw envelope → pulse curve | `control_ui/app.js`/`jarvis.js` today | copied verbatim into the head agent config | head agent | — |
| Enabled / Follow / Autonomy switches | controller, Studio | runtime only, never persisted | hub | — |

---

## 5. The hub — `twin_server.py` grows into the robot hub

### 5.1 Links
- `SerialLink` body (exists; V10 identity accepted, V9 refused once V10 is flashed).
- `SerialLink` hands (step 6): `POSE2`/`HOME`, fire-and-forget 20 Hz, dedups the FTDI replay at open (logic
  moves over from `controller_app.SerialLink`).
- `HeadLink` (step 10b): HTTP/WS client to the head agent on the LAN (configured IP + shared token in
  `robot_config.json`, gitignored), heartbeat 400 ms, reconnect, exposes head state and IRIS state.

### 5.2 API
| Route | Who calls | Purpose |
|---|---|---|
| `GET /api/robot` | controller, twin, tools | registry + live state of every joint and link + IRIS state + behaviour state |
| `POST /api/action` (exists) | controller, twin | manual `SET/OFF/ALL_OFF`, new `FOLLOW {pin,on}`, `HANDS_POSE`, `HEAD_POSE`, `AUTONOMY {on}` |
| `POST /api/follow` | perception service (and the controller in Mimic) | camera targets in degrees/closure/pos; twin always; servos only where Follow is on |
| `POST /api/perception` | perception service | people/events stream (§6) |
| `POST /api/motion/play {name,speed}` · `/stop` · `GET /api/motions` | behaviour engine, controller, twin | motion library |
| `GET /api/state`, `/api/heartbeat` (exist) | browser | unchanged |

### 5.3 MotionPlayer (`motion_player.py`, step 8)
Whole-robot keyframes in `motions/*.json`, registry units, 50 ms ticks, per-joint max step (gesture planner's
10 units / 250 ms scaled by `speed` 0.2–1.0), body acks awaited, head via `/api/head/pose`, hands via `POSE2`.
Skips joints not enabled / locked / unknown and reports it. Aborts on STOP, stop word, link fault, near-person
rule. `speak` cue → `/api/head/speak`. First entries: the existing left-arm Hi, Stop, Go left; head blink,
smile, sad, surprised (from `voice/skills.py` pose tables); `vanakkam`, `hi`, `nod`, `listen_lean`, `idle_breath`.
**Teaching by demonstration:** in Mimic mode "Record motion" stores the camera-driven twin pose as keyframes.

### 5.4 Head agent — `Head/bridge/head_agent.py` (runs on the head laptop, step 10a)
- Owns the Uno serial port (browser pages get it back via `calibrate_release`).
- Loads `HEAD_CALIBRATION_LOG.csv`; on connect sends `ALL`, compares CH0–7 with EEPROM and refuses mismatch.
- API `:8767`: `GET /api/head` · `POST /api/head/pose` (pos 0..1 → µs via A/B, then `C<ch> <us>`) ·
  `POST /api/head/action` (`blink`, `wink_l/r`, `lids_open/closed`, `autoblink on/off`, `neutral`, `off`,
  `calibrate_release`, `mimic on/off`) · `POST /api/head/speak {text, lang}` → IRIS typed turn ·
  `GET /api/head/events` (WS): `user_said`, `reply`, `emotion`, `listening`, `speaking`, `speech_done`.
- Registers with IRIS :8766 as `head_client`: `head_jaw` → `C11` with the same curve as `jarvis.js`;
  `head_speech` emotion → brows/cheeks; `head_action` → moves. Lip-sync path unchanged in behaviour.
- Face mimic/gaze: runs the existing Face Control page logic (or the same MediaPipe pipeline in Python) on
  the head camera; mimic targets go to the Uno locally and the face position goes to the hub (for neck + torso).
- Watchdog: no hub/IRIS contact 3 s → neutral, auto-blink on; STOP → `0`. Max µs step per 50 ms per channel.

### 5.5 Behaviour engine — `behavior/engine.py` (step 9)
| State | Enters | Does |
|---|---|---|
| Idle | nobody 20 s | `idle_breath`, look-around (eyes + neck), auto-blink, hands open |
| Attend | `appeared` | eyes + neck (D12/D13) + slight torso toward the face |
| Greet | stays 1.5 s and "new" | `vanakkam`/`hi` by time of day + `speak` greeting |
| Converse | IRIS `listening`/`user_said` | hold gaze, `nod` while listening; on `reply`: motion chosen from IRIS `emotion` + reply keywords, synced to `speaking`…`speech_done` |
| Perform | asked ("show …") or scheduled | named library motion |
| Mimic | operator chooses | camera Follow (hub) + head mimic (head agent) |
| Stopped | STOP / stop word / fault | hands HOME, body hold, head `0`; re-arm required |

Arbitration: Stopped > stop word > safety caps (distance, speed, limits) > Converse > Greet > Idle.
Greeting rate-limited (same person ≈ nobody seen for 60 s; face recognition optional later).
Autonomy switch: off at start, requires body joints enabled at home, logged.

---

## 6. Perception

- **This laptop** (`perception/service.py`, hands `.venv`, headless, same child-process pattern as
  `voice_bridge.py`): HandLandmarker ×2 (crop around pose wrists, upscale), PoseLandmarker lite, FaceLandmarker
  only as fallback for people/face position. Posts `people` (count, nearest box, distance from shoulder width,
  face centre), debounced `events` (`appeared`, `left`, `wave`, `hand_raised`), and `mimic` targets in Mimic.
  640x480, expected 12–18 fps on the i5; face/pose alternate frames if < 12.
- **Head laptop**: the existing face mimic (eyes, lids, brows, mouth from blendshapes) and gaze from its camera;
  it reports face position to the hub so neck and torso can follow too. In Converse, mimic is off and the agent
  only tracks gaze.
- The Tk controller shows the laptop camera stream from the perception service instead of running its own models.

---

## 7. Voice — IRIS is the single voice

- IRIS stays on the head laptop unchanged: mic, whisper (GPU), qwen3, Kokoro/MMS, lip-sync.
- Mani's data (`voice/data/places.json`, `intents.json`, `dialogues.json`) is converted into IRIS trained Q&A
  and skills (`training.py` format); Mani's process is no longer launched. `voice/` stays in the repo as fallback.
- Hands-free conversation: the behaviour engine tells IRIS (via the agent) when a face is present so no wake
  word is needed (IRIS already has `FOLLOWUP_S` hands-free logic); wake word required otherwise.
- Conversation events (§5.4) are the only thing the hub needs from IRIS; the hub never touches audio.

---

## 8. Operator tools

- **Controller window** (`hands/controller_app.py`): camera view, tabs Hands · Body · Head, degree/closure/pos
  sliders with Enabled/Follow switches and read-only calibration bands, presets, motion library buttons,
  Mimic / Autonomy switches, status pills (Hands, Body, Head, IRIS, Twin), STOP. From step 6 it is a pure
  client of the hub.
- **Studio twin** (browser): full robot incl. fingers and face, camera ghost pose, Follow badges, motion
  timeline, Calibration panel (body + neck), Emergency off.
- **Head pages** (head laptop): calibrators unchanged; Face Control remains the manual/mimic tool when the
  agent releases the port.
- **Launchers:** `LAUNCH_ROBOT.bat` (this laptop: Studio hub + perception + controller), `START_IRIS.bat` +
  `START_HEAD_AGENT.bat` (head laptop).

---

## 9. Safety

- Only calibrated limits, only enabled joints, only library motions in autonomy; speed capped by distance
  (≈0.8 m → 30 %, within reach → arms pause, head and voice continue).
- Stop paths: Esc/STOP (controller, Studio, head pages), IRIS stop word, link fault, perception loss > 3 s
  (arms hold, head idles), head-agent watchdog; recommended hardware kill switch on every servo rail.
- Right arm and torso: no camera Follow or autonomy until calibrated in Studio. Left arm within its lock.
- Neck: calibrate from a narrow band around 1472 µs first (same procedure as the torso).
- Power: one fused rail per board, common ground to its controller at one point, never through USB.

---

## 10. Repository layout

```
D:\claude projects\inmoov\
  FULL_ROBOT_PLAN.md            this document
  robot_joints.json             generated registry (§4)        robot_registry.py
  twin_server.py  arm_desktop.py  calibrator_motion.py  motion_player.py  behavior/  motions/
  digital_twin/                 twin (+ face, fingers, ghost pose)
  nano_arm_controller/          body firmware V9 → V10 (neck D12/D13)
  hands/                        controller_app.py, hand_pose3d.py, perception/, arduino/ (hands firmware), *.task, .venv
  Head/                         IRIS: control_ui/, firmware/, hardware/ (calibration, untouched), voice/, bridge/head_agent.py (new)
  voice/                        Mani (fallback; content imported into IRIS)
  LAUNCH_ROBOT.bat              hub + perception + controller
```

---

## 11. Build order with acceptance checks

Status 2026-10-28: **all software steps built and tested without hardware** (no board was plugged in).
Every servo-moving path stays behind Enable + Follow / Motion / Autonomy switches; nothing was run on servos.

| Step | Deliverable (files) | Verified | Still needs the user / hardware |
|---|---|---|---|
| 0 ✔ | `hands/`, `Head/` inside this repo | hands tests | — |
| 1 ✔ | `robot_registry.py`, `GET /api/robot`, `POST /api/follow`, `follow` action | `test_robot_registry.py` | — |
| 2 ✔ | Controller **Hands · Body · Robot** rail (`hands/controller_app.py`, `hands/studio_client.py`), Studio pill, STOP → Studio `stop_all`, `LAUNCH_ROBOT.bat` | e2e controller↔Studio 17/17 | — |
| 3 ✔ | `POST /api/hands`; twin fingers/wrists follow the real hands (`digital_twin/app.js applyLiveInputs`) | e2e | look at the twin once |
| 4 ✔ | `hands/perception/body_map.py` (pose → body targets anchored at calibrated home), body tracking in the camera worker, twin copies the camera in Preview | `hands/test_body_map.py` 9/9 | flip right-arm/torso directions in settings `body_overrides` if mirrored |
| 5 ✔ | Body Follow: enabled + Follow + **calibrated** joint only, ≤2 command-deg per 50 ms (`robot_hub.follow_tick`) | `test_robot_hub.py` | **calibrate right arm + torso in Studio**, then test one joint at a time, arms supported |
| 6 ✔ | `hands_link.py`: Studio can own the hands board (Robot panel → "Studio hub") | fake-board tests | try with the hands Nano |
| 7 ✔ | `hands/perception/service.py` headless (people, appeared/left, body targets, `--mimic`) | 15 s live run against Studio | — |
| 8 ✔ | `motion_player.py`, 15 `motions/*.json`, `motion_play/stop`, Robot panel buttons | `test_motion_player.py`, hub tests | right-arm/torso/neck directions in vanakkam, wave_right, listen, idle_breath, look_* are guesses: preview on the twin, run at 0.2–0.3 |
| 9 ✔ | `behavior/engine.py` (Idle/Attend/Greet/Converse/Perform/Mimic/Stopped), autonomy switch, stop word → emergency | `test_behavior.py`, hub tests | — |
| 10a ✔ | `Head/bridge/head_agent.py`, `verify_head.py`, `START_HEAD_AGENT.bat` (IRIS `say` + local lip-sync, CSV/EEPROM check, watchdog) | `test_head_agent.py` 22/22 | run on the head laptop; `verify_head.py --port COMx` first |
| 10b ✔ | `head_link.py` (hub ↔ head agent), head state in `/api/robot`, twin face | contract test 6/6 against the real agent | `robot_config.json` with the head laptop's address + token |
| 10c ✔ | Head motions (smile/sad/surprised/look), greeting `speak`, engine head actions | hub tests | — |
| 10d ✔ | `Head/bridge/import_mani.py`: 1089 Mani answers → IRIS trained Q&A, renamed to IRIS | dry run | run `--apply` on the head laptop; optional `IRIS_PATCH.md` so IRIS reports user/reply events for Converse |
| 10e ✔ | Body firmware **V10** (neck D12, rothead D13), session v5 (12 profiles), Studio accepts V9 and V10 | compiled (31 % flash); 86 Studio tests | flash V10 with servo power off (`NANO_V10_NECK.md`), calibrate the neck from a narrow band |

| 11 ✔ | Software integration completion: IRIS conversation events (`Head/voice/server.py`, +17 lines, `head_event`), Face Control through the head agent (`POST /api/head/face`, CORS for the head UI only, `Head/START_FACE_CONTROL.bat`; Web Serial path unchanged), per-joint camera direction + body swap in the controller, `InMoov Robot` desktop shortcut, UI polish (ui-ux-pro-max: whole status pills, text labels, autonomy confirmation, success toasts, disabled states with reasons, grouped joints) | agent 29/29, Face Control in Edge 6/6 (`digital_twin/dev/verify-face-agent.mjs`), e2e 17/17, live run with webcam | — |

**Software integration is complete.** What remains is the hardware phase, in this order: flash body V10 → calibrate right arm,
torso, neck in Studio → head laptop: head agent + `verify_head.py`, `import_mani.py --apply`, `robot_config.json` here →
first motions at 0.2–0.3 with the arms supported → autonomy.

Note: the session format became **v5** (12 profiles), not "v6" as written in §3.2/§4. The head CSV is never edited.

## 12. Decision log

| Date | Decision |
|---|---|
| 2026-10-28 | Hands board stays direct-drive Nano (12/12 pins); body = existing Nano V9; head = existing Uno + PCA9685 |
| 2026-10-28 | Studio is the robot hub and the only safety layer for body (and hands from step 6) |
| 2026-10-28 | Head agent on the head laptop owns the Uno; speech + lip-sync stay there; IRIS is the single voice, Mani retired |
| 2026-10-28 | Gaze/face mimic from the head laptop's camera; this laptop's camera does hands + body |
| 2026-10-28 | Head calibration code and values kept unchanged (all 16 channels confirmed by the user; CSV status cells only) |
| 2026-10-28 | Neck + rothead servos on body Nano D12/D13 (firmware V10, session v6) |

Remaining small items to collect when building starts: head laptop IP/hostname for `HeadLink`, the shared
token, and the neck servo models for the V10 bounds.
