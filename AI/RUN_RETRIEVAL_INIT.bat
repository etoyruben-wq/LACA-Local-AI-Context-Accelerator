@echo off
setlocal
cd /d "%~dp0.."
py AI\run.py retrieval-init AI_STATE\evidence.db
exit /b %errorlevel%
