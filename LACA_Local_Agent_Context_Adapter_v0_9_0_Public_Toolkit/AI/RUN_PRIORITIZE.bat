@echo off
setlocal
cd /d "%~dp0.."
py AI\run.py prioritize .
exit /b %errorlevel%
