@echo off
REM Launch coding agent shell or command under low-privilege LACA_Agent user.
REM LACA_COORD_ADMIN_TOKEN is intentionally cleared before invoking runas.
set LACA_COORD_ADMIN_TOKEN=
if "%~1"=="" (
    runas /user:LACA_Agent "cmd.exe /k cd /d "%CD%""
) else (
    runas /user:LACA_Agent "cmd.exe /c cd /d "%CD%" && %*"
)
