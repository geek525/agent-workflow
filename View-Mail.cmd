@echo off
cd /d "%~dp0"
if exist "guard\.venv\Scripts\python.exe" (
  "guard\.venv\Scripts\python.exe" -B scripts\mail_viewer.py
) else (
  py -3 -B scripts\mail_viewer.py
)
if errorlevel 1 pause
