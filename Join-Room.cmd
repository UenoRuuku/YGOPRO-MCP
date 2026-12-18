@echo off
cd /d "%~dp0"
.venv\Scripts\python.exe -m ygo.online --watch --replay-dir replays
pause
