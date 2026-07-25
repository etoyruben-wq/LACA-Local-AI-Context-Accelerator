@echo off
setlocal
cd /d "%~dp0"
set PYTHONPATH=%CD%\AI\src
py -m unittest discover -s tests -v
exit /b %errorlevel%
