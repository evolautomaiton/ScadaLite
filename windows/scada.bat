@echo off
rem scada-lite: scada start [--demo --sim --dry-run --no-logger --no-hmi --edit] ^| stop ^| restart ^| status ^| logs [daemon^|hmi^|sim]
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\scada.ps1" %*
set "RC=%ERRORLEVEL%"
rem aperto da un collegamento (doppio clic): in caso di errore la finestra resta aperta
echo %CMDCMDLINE% | find /i "/c" >nul
if errorlevel 1 goto :fine
if not "%RC%"=="0" (
    echo.
    pause
    goto :fine
)
if /i "%~1"=="status" pause
if /i "%~1"=="start" timeout /t 4 >nul
:fine
exit /b %RC%
