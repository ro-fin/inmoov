@echo off
title RoboAttis Hand Controller
setlocal
cd /d "%~dp0"

set "PYTHON_CMD=py -3"
if exist "%~dp0.venv\Scripts\python.exe" set "PYTHON_CMD="%~dp0.venv\Scripts\python.exe""
set "MPLCONFIGDIR=%~dp0.mplconfig"

%PYTHON_CMD% "%~dp0controller_app.py"

echo.
echo RoboAttis Hand Controller stopped.
pause