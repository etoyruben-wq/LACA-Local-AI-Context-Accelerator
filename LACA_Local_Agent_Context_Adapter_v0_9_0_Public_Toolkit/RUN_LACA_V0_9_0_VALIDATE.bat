@echo off
setlocal
cd /d "%~dp0"
call RUN_LACA_V0_9_0_TESTS.bat
if errorlevel 1 exit /b %errorlevel%
py AI\run.py toolkit-benchmark
if errorlevel 1 exit /b %errorlevel%
py AI\run.py guard-v2 .
exit /b %errorlevel%
