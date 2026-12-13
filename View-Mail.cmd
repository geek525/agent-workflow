@echo off
cd /d "%~dp0"
if exist "guard\.venv\Scripts\pythonw.exe" (
  start "" "guard\.venv\Scripts\pythonw.exe" -B "%~dp0scripts\mail_viewer.py"
) else (
  py -3 -B scripts\mail_viewer.py
  if errorlevel 1 pause
)
