@echo off
rem Mani voice assistant: listens and talks back. Does NOT move any servo.
rem   TALK_TO_MANI.bat           microphone, say "Hey Mani"
rem   TALK_TO_MANI.bat --text    type instead of speaking
cd /d "%~dp0"
if not exist ".venv-voice\Scripts\python.exe" (
  echo Voice stack missing. Run: powershell -ExecutionPolicy Bypass -File SETUP_VOICE.ps1
  pause
  exit /b 1
)
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
".venv-voice\Scripts\python.exe" -m voice.assistant %*
pause
