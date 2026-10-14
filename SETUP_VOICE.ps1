# Builds the Mani voice stack: .venv-voice + ~650 MB of offline models in models\.
# Safe to re-run; existing files are kept. Needs internet once, then runs offline.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$ProgressPreference = 'SilentlyContinue'

if (-not (Test-Path .venv-voice)) { python -m venv .venv-voice }
$py = '.\.venv-voice\Scripts\python.exe'
& $py -m pip install --upgrade pip --quiet
& $py -m pip install -r requirements-voice.txt --quiet

New-Item -ItemType Directory -Force models | Out-Null
if (-not (Test-Path models\vosk-model-small-en-in-0.4)) {
    Invoke-WebRequest https://alphacephei.com/vosk/models/vosk-model-small-en-in-0.4.zip -OutFile models\vosk.zip
    Expand-Archive models\vosk.zip -DestinationPath models -Force
    Remove-Item models\vosk.zip
}
$voices = @{
    'en_US-ryan-medium'      = 'https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/ryan/medium'
    'ta_IN-rasa_male-medium' = 'https://huggingface.co/tinisoft/piper-ta_IN-rasa_male-medium/resolve/main'
}
foreach ($name in $voices.Keys) {
    foreach ($ext in '.onnx', '.onnx.json') {
        if (-not (Test-Path "models\$name$ext")) { Invoke-WebRequest "$($voices[$name])/$name$ext" -OutFile "models\$name$ext" }
    }
}
$ta = 'models\indicconformer-ta'
New-Item -ItemType Directory -Force $ta | Out-Null
foreach ($f in 'config.json', 'vocab.txt', 'model.int8.onnx') {
    if (-not (Test-Path "$ta\$f")) { Invoke-WebRequest "https://huggingface.co/OpenVoiceOS/ai4bharat-indicconformer-ta-onnx/resolve/main/$f" -OutFile "$ta\$f" }
}
& $py -c "from faster_whisper import WhisperModel; WhisperModel('base', device='cpu', compute_type='int8', download_root='models/whisper')"
Write-Host 'Voice stack ready. Start Mani with TALK_TO_MANI.bat'
