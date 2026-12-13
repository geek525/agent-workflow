@echo off
setlocal
cd /d "%~dp0"
node bridge\install-skill.mjs --sync-both
if errorlevel 1 goto fail
call Preflight.cmd codex agent-workflow
if errorlevel 1 goto fail
echo Settings passed. Verify live tools in each client on collaboration start.
pause
exit /b 0
:fail
echo Setup blocked. Check the errors above.
pause
exit /b 1
