@echo off
setlocal
set "PY=%~dp0guard\.venv\Scripts\python.exe"
if exist "%PY%" (
  "%PY%" -B "%~dp0scripts\preflight.py" %*
) else (
  py -3.11 -B "%~dp0scripts\preflight.py" %*
)
exit /b %errorlevel%
