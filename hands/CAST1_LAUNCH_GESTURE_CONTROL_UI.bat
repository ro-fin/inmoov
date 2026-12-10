@echo off
title RoboAttis Gesture Control - Cast1 Servo Travel
setlocal
cd /d "%~dp0"

set "PYTHON_CMD=py -3"
if exist "%~dp0.venv\Scripts\python.exe" set "PYTHON_CMD="%~dp0.venv\Scripts\python.exe""
set "APP_FILE=%~dp0app.py"
set "MPLCONFIGDIR=%~dp0.mplconfig"

if not exist "%APP_FILE%" (
  echo App file not found:
  echo %APP_FILE%
  pause
  exit /b 1
)

%PYTHON_CMD% "%APP_FILE%"

echo.
echo RoboAttis Gesture Control stopped.
pause
