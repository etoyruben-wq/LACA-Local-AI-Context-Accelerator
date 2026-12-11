@echo off
setlocal
cd /d "%~dp0.."
py AI\run.py metrics .
exit /b %errorlevel%
