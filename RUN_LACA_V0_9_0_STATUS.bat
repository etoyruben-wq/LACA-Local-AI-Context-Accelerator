@echo off
setlocal
cd /d "%~dp0"
py AI\run.py status
py AI\run.py retrieval-status AI_STATE\evidence.db
exit /b 0
