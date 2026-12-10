@echo off
rem RoboAttis InMoov - the integrated Studio (FULL_ROBOT_PLAN.md): opens on the Robot tab.
rem Studio owns the body Nano, the camera (Robot tab -> Camera -> Start camera), motions, autonomy,
rem the hands board (when handed to Studio) and the link to IRIS on the head laptop.
rem Head laptop: run Head\START_IRIS.bat and Head\START_HEAD_AGENT.bat there.
rem The hand controller window (hands\LAUNCH_CONTROLLER.bat) is optional; close Studio's camera first,
rem only one program can use the webcam.
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0launch_studio.ps1"
if errorlevel 1 (
  echo Studio could not start. See studio-error.log.
  pause
  exit /b 1
)
