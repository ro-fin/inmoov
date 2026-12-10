@echo off
rem InMoov head agent - owns the face Uno serial port, API on :8767, IRIS head_client.
rem Outputs stay OFF until the hub/operator sends a pose or action.
rem Token: Head\bridge\head_agent_config.json (created on first run).
title InMoov head agent
cd /d "%~dp0bridge"
if exist "%~dp0voice\venv\Scripts\python.exe" (
  "%~dp0voice\venv\Scripts\python.exe" head_agent.py %*
) else (
  py -3 head_agent.py %*
)
pause
