# Mani voice assistant (Phase A: listen, understand, talk back; no motion)

Offline on this laptop. Hearing: Vosk (English phrases), AI4Bharat IndicConformer (Tamil) and
faster-whisper `base` (everything else). Speech: Piper male voices `en_US-ryan` and `ta_IN-rasa_male`. Nothing in `voice/` talks to the Nano. Gestures are only printed.

## Run
| What | Command |
|---|---|
| First-time setup (~800 MB, internet once) | `powershell -ExecutionPolicy Bypass -File SETUP_VOICE.ps1` |
| Talk to Mani (mic, wake word "Hey Mani" / "ஹே மணி") | `TALK_TO_MANI.bat` |
| Type instead of speaking | `TALK_TO_MANI.bat --text` |
| Answer without the wake word | `TALK_TO_MANI.bat --always` |
| Pick mic / speaker | `TALK_TO_MANI.bat --devices`, then `--mic N --out N` |
| Text accuracy test (seconds) | `python -m voice.evaluate` |
| Full audio test (~12 min) | `.venv-voice\Scripts\python -m voice.evaluate --audio` |
| Unit tests | `python -m unittest test_voice` |

After "Hey Mani", follow-up questions work without the wake word for 15 seconds.
Say "stop" / "நிறுத்து" to cut Mani off. Every turn is logged to `voice-session.log`.

## Teach Mani (edit JSON, no code)
- **`voice/data/places.json`**: one entry per place. Add every name people say (`en`, `ta`, `tanglish`,
  `en_simple`); question templates ("where is {p}", "{p} எங்க இருக்கு", "where {p}") are applied automatically.
  Only add directions you have checked; Mani speaks the `reply` exactly.
- **`voice/data/intents.json`**: what people say (`examples`) and what Mani answers (`reply`, rotated).
  `en_simple` holds beginner English ("you name what", "me want go boss room").
- **`voice/data/dialogues.json`**: realistic conversations (visitor, interview, delivery, child, angry,
  emergency, late night, beginner English, Tamil, Tanglish). They are the test set: after any edit, run
  `python -m voice.evaluate`. **"wrong actions" must stay at 0.**

## How it decides (why it doesn't guess)
| Score | Mani does |
|---|---|
| ≥ 0.66 and clearly ahead of the 2nd guess | answers |
| 0.48 – 0.66 | asks "Did you mean the boss cabin?"; yes/ஆமா answers, no/இல்ல asks again |
| below 0.48 | "Sorry, say again" (or ignores it if nobody said "Mani") |

## Speed on this laptop (i5-8259U, no GPU)
- English phrases from the dataset: Vosk, about 0.1 s.
- Tamil: AI4Bharat IndicConformer, about 0.2 s (runs in parallel with Vosk).
- Anything neither is sure about (free English, Tanglish, loanwords): Whisper `base`, 1.3–2 s;
  Mani says "ம்ம்" after 0.35 s so there is no silent gap.
- Known replies are pre-rendered to `models/speech-cache/`, so speech starts at once. Time/date are rendered live.
- Bluetooth earbuds add roughly 0.2 s of playback delay.
