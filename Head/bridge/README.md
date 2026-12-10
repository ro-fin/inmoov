> **Current Mega architecture:** The face PCA9685 now shares the body Mega USB link. This separate Uno head-agent serial workflow is legacy; the agent may still run in voice-only mode.

# Head agent (`Head/bridge/`)

`head_agent.py` runs on the **head laptop** next to IRIS. It owns the face Uno's serial port (so the
browser no longer has to), exposes a token-protected HTTP API on `:8767` for the robot hub, and joins
IRIS as a `head_client` for jaw sync, speech emotions and voice head actions. Nothing else in `Head/`
is changed: firmware, `hardware/HEAD_CALIBRATION_LOG.csv`, `control_ui/` and `voice/` stay as they are.
The CSV is only read.

| File | Purpose |
|---|---|
| `head_agent.py` | the agent (HTTP API, serial owner, IRIS link, watchdog) |
| `verify_head.py` | read-only check: banner + EEPROM CH0–7 vs CSV (sends only `ALL` and `0`) |
| `test_head_agent.py` | unit tests (fake serial, fake IRIS, real HTTP server on port 0) |
| `head_agent_config.json` | created on first run with a random token. **Not committed** (`.gitignore`) |
| `IRIS_PATCH.md` | optional server.py change for more events (not applied) |
| `../START_HEAD_AGENT.bat` | launcher (`voice\venv\Scripts\python.exe` if present, else `py -3`) |

## Run on the head laptop

1. Close Face Control / jarvis / calibrator tabs that hold the Uno, and the Arduino Serial Monitor
   (one owner per port).
2. Optional first check: `voice\venv\Scripts\python.exe bridge\verify_head.py --port COM9`
3. Start IRIS as usual (`START_IRIS.bat`), then `START_HEAD_AGENT.bat`.
4. The first run writes `bridge\head_agent_config.json`. Copy its `token` into the hub's HeadLink config.
   Set `"port": "COM9"` there if auto-detect is not wanted (auto opens each COM port and looks for the
   face firmware's `READY calibrated 16-servo face` banner. Opening resets the Uno, and outputs are OFF
   at boot).
5. Allow inbound TCP 8767 in Windows Firewall for the hub laptop only (private network).

Needs: Python 3.8+, `pyserial` (already in IRIS's venv), and `websockets` ≥ 12 for the IRIS link (also
in IRIS's venv, which uses 17.1). The HTTP side is stdlib `http.server`. Without websockets the agent
still runs, but IRIS is shown as disconnected.

Tests: `cd Head\bridge` then `python -m unittest -v`. They need neither pyserial nor websockets. On this
machine: `D:\inmoov\Python311\python.exe -m unittest` (22 tests).

### Config (`head_agent_config.json`, defaults in `DEFAULT_CONFIG`)

| key | default | meaning |
|---|---|---|
| `token` | random | required in header `X-Head-Token` on every request |
| `port` | `auto` | `auto` (find by banner) or `COMx` |
| `http_host` / `http_port` | `0.0.0.0` / `8767` | API bind |
| `iris_url` | `ws://127.0.0.1:8766` | IRIS voice server |
| `trust_all_channels` | `true` | the user confirmed all 16 channels. CSV rows marked `needs_recheck` (CH10 nose, CH11 jaw, CH14/15 cheeks) are usable. `false` refuses those channels (poses → 409, expressions skip them) |
| `max_step_us` | `{"default":40,"jaw":120,"lids":160}` | max µs change per channel per 50 ms tick. A channel number key (for example `"9": 20`) overrides one channel |
| `watchdog_s` | `3.0` | watchdog timeout |
| `iris_may_enable_outputs` | `false` | when `true`, an IRIS voice head action (for example "blink") may switch the outputs on |
| `play_speech_audio` | `true` | play `/speak` audio on this laptop |

## Safety behaviour

* **Connect:** open the port, read the banner, send **only `ALL`**. The CH0–7 rows (`ch,endpointA,rest,endpointB`)
  must equal the CSV exactly. Otherwise the state is `calibration_mismatch`, and both tables plus the
  differences are in `GET /api/head` → `calibration`. Every move is refused (409) until the EEPROM or the
  CSV is fixed and `calibrate_reclaim` is sent. `I2C FAULT` or an incomplete table → `fault`.
  Mismatch and fault are never retried automatically. A lost port (USB unplugged) is retried every 2 s,
  and the outputs stay off after reconnect.
* **Outputs stay off** until a `pose` or a moving `action` arrives. IRIS jaw, emotion and voice actions
  only move the head while the outputs are already on (see `iris_may_enable_outputs`). As in the
  firmware, the first movement command enables every channel at its saved rest pulse.
* **Limits:** every `C<ch> <us>` lies inside the CSV `[min(A,B), max(A,B)]`. Expression tables copied from
  `skills.py` / `app.js` / `jarvis.js` contain values outside that range; they are clamped (the
  response lists them in `clamped`). Firmware limits remain the last line of defence. CH8–15 compiled
  ranges in `face_8_servo_uno.ino` equal the CSV, and CH0–7 come from EEPROM, which is checked on connect.
* **Rate limit:** per 50 ms tick each channel moves at most 40 µs (jaw 120, lids 160). The firmware
  smooths each `C` command (90 ms, lids 130 ms).
* **Firmware commands used:** `C<ch> <us>` (moves), `0` (off), `2` (neutral), `B1/B0`, `E0`–`E3`, `A1/A0`,
  `ALL`. Never `K`, `1`, `S`/`ARM`/`M`/`SAVE`.
* **Watchdog:** if the outputs are on and there has been no authenticated hub request **and** no IRIS motion
  activity (`head_jaw`/`head_speech`/`head_action`/`status`/`user`/`reply`; the 3 s `sys` stats do not
  count) for 3 s → `2` then `A1` (neutral + auto-blink). It fires once per idle period.
* **STOP:** action `off` (alias `stop`) → `0`. This is allowed in every state, including mismatch. Ctrl+C on the agent also sends `0`.

## API (JSON; header `X-Head-Token` required, 401 otherwise)

* `GET /api/head` returns `{"identity":"HEAD_AGENT,V1","serial":{port,state,banner,released},"channels":[{id,channel,name,pulseA,pulseB,labels,homeUs,commandUs|null,csvStatus,trusted}],"iris":{connected,state},"mimic","outputs":"off|on","autoblink","watchdogIdle","calibration":{csv,eeprom,mismatches},"lastError"}`.
  `serial.state` ∈ `disconnected|connecting|ready|calibration_mismatch|fault`.
  Channel ids: 0 eyeLeftX, 1 eyeLeftY, 2 eyeRightX, 3 eyeRightY, 4 lidLeftUpper, 5 lidLeftLower,
  6 lidRightUpper, 7 lidRightLower, 8 browLeft, 9 browRight, 10 nose, 11 jaw, 12 foreheadLeft,
  13 foreheadRight, 14 cheekLeft, 15 cheekRight.
* `POST /api/head/pose` with `{"joints":{"jaw":0.3,"eyeLeftY":1}}` sets values 0..1 from endpoint A to endpoint B
  (`us = round(A + (B−A)·v)`, so reversed channels work: eyeLeftY 0 = 1715 Up, 1 = 1375 Down). Values are
  clamped to 0..1, and unknown ids → 400. The pulses are rate-limited and sent by the tick. Returns `{"accepted":n,"clamped":[ids]}`.
  Not ready → 409.
* `POST /api/head/action` with `{"action":...}`:
  `blink` (B1, B0 after 190 ms, then auto-blink is restored if it was on) · `wink_left`/`wink_right` (E1/E2, E0 after
  550 ms) · `lids_open` (B0) · `lids_closed` (B1) · `autoblink_on` (A1) · `autoblink_off` (A0) ·
  `neutral` (2) · `off` (0) · `smile`/`sad`/`surprised` (`skills.py` SMILE/SAD/SURPRISE pulses, held until the
  next command) · `calibrate_release` (sends 0, closes the port so a browser calibrator can open it) ·
  `calibrate_reclaim` (reopens: banner + `ALL` check, outputs off; also the retry after mismatch/fault) ·
  `mimic_on` / `mimic_off` (see below).
* `POST /api/head/speak` with `{"text":..., "lang":"auto|en|ta"}` makes IRIS **say** the text (it does not answer it).
  It uses IRIS's existing `{"type":"say"}` message on a separate client socket. IRIS synthesises the WAV,
  and the agent plays it here and moves the jaw from the WAV envelope (`speech_envelope` ported from
  server.py, curve from app.js line 235). `lang` is validated but IRIS picks the voice from the text's
  script (Tamil letters → Tamil voice). Queued, so it returns `{"queued":true,...}`. IRIS not connected → 503.
* `POST /api/head/heartbeat` returns `{"alive":true}`.
* `GET /api/head/events?after=<seq>` returns `{"seq":n,"events":[{"id","kind","text"?,"emotion"?,"t"}]}`. It long-polls up to 1 s
  and keeps the last 100 events. Kinds: `user_said|reply|emotion|listening|speaking|speech_done|state`. See
  `IRIS_PATCH.md` for which kinds IRIS delivers to a head client today (`user_said`, `reply` and `listening`
  need the optional patch).

## IRIS link

The agent connects to `ws://127.0.0.1:8766`, sends `{"type":"head_client"}` exactly like Face Control
(`app.js` `connectIrisHead`) and reconnects every 2 s.

* `head_jaw` → CH11 with the browser curve (jarvis.js line 192–193 `driveHeadJaw`, identical to app.js line
  249–251 `applyLiveJaw`): `level=clamp(level,0,1); if(level<0.005)level=0;`
  `pulse = round(rest + (B − rest) · level^0.78 · 0.88)`, with rest 1300 and B 1700 from the CSV. A level of 1.0 gives 1652.
  After 180 ms without a level, the jaw closes to rest (app.js `jawSilenceTimer`).
* `head_speech` emotion → app.js `applySpeechEmotion`: Happy/Curious/Surprised/Concerned/Calm gesture
  pulses from app.js (everything else → Calm), jaw excluded. Calm is applied 350 ms after speech ends.
* `head_action` → jarvis.js `applyHeadAction` (close/open eyes, blink, winks, look_*, happy/sad/surprised/
  focused/calm with jarvis's strength formula), using CSV endpoints instead of jarvis's older table.
  Up = endpoint A for CH1/CH3 (CSV label "Up" on CH1; same direction app.js uses once EEPROM is loaded).

## Mimic (face follow)

The face-follow pipeline (MediaPipe in Face Control, `app.js` `trackFrame`) runs in the browser and
needs the serial port itself. `mimic_on` therefore **releases the port to the browser** (the same as
`calibrate_release` plus `mimic:true`). The operator then connects Face Control and presses
*Follow my face*. While released, poses and actions return 409, and the watchdog and IRIS motion are inactive. `mimic_off`
reclaims the port (close Face Control's connection first) and runs the normal connect check. Mimic
without releasing would need the agent to run its own MediaPipe face pipeline on the head camera. That is not
built yet.

## Notes and known limits

* `jarvis.js` and `skills.py` carry older pulse tables. The agent uses only the CSV for limits, rest and endpoints.
* With the agent owning the port, the jarvis page cannot open the Uno. It then forwards its playback
  level as `jaw_level`, IRIS relays it as `head_jaw`, and the agent moves the jaw, so lip sync is unchanged in behaviour.
* `voice/server.py`'s own `JAW_SERIAL` / `motion` serial paths must stay unused (they would fight for the port).
