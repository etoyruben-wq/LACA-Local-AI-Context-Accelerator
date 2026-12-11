@echo off
cd /d "%~dp0"
cd ..
py AI\run.py skill
if errorlevel 1 (
  python AI\run.py skill
)
pause
