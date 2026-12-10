@echo off
rem Face Control (face mimic, gestures, sliders) through the head agent, which owns the Uno.
rem Start START_IRIS.bat (static UI on :8765) and START_HEAD_AGENT.bat first.
setlocal
cd /d "%~dp0"
for /f "usebackq delims=" %%T in (`powershell -NoProfile -Command "(Get-Content -Raw bridge\head_agent_config.json | ConvertFrom-Json).token"`) do set "AGENT_TOKEN=%%T"
if not defined AGENT_TOKEN (
  echo No head agent token yet: run START_HEAD_AGENT.bat once first.
  pause
  exit /b 1
)
set "EDGE=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
if exist "%EDGE%" (
  start "" "%EDGE%" --app="http://127.0.0.1:8765/#agent=%AGENT_TOKEN%"
) else (
  start "" "http://127.0.0.1:8765/#agent=%AGENT_TOKEN%"
)
