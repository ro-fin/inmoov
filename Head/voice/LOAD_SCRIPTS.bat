@echo off
rem Feed memory\thing_scripts.json into Thing's saved answers, then restart Thing in Studio (Stop Thing, Start Thing).
cd /d "%~dp0"
venv\Scripts\python.exe load_scripts.py
pause
