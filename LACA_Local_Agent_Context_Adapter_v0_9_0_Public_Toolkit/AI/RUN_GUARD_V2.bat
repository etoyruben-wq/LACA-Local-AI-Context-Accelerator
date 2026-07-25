@echo off
setlocal
cd /d "%~dp0.."
py AI\run.py guard-v2 .
exit /b %errorlevel%
