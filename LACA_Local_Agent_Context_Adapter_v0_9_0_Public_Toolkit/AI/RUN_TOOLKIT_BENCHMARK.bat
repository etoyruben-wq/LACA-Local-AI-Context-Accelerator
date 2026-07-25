@echo off
setlocal
cd /d "%~dp0.."
py AI\run.py toolkit-benchmark
exit /b %errorlevel%
