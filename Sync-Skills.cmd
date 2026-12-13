@echo off
cd /d "%~dp0"
node bridge\install-skill.mjs --sync-both
pause
