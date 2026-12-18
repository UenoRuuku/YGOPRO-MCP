@echo off
cd /d "%~dp0"
.venv\Scripts\python.exe -m ygo.catalog
if errorlevel 1 pause
