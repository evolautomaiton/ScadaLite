@echo off
rem Installazione di scada-lite (utente corrente). Opzioni: -AvvioAutomatico  -Online  -Rimuovi  -AccettaEula
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\installa.ps1" %*
set "RC=%ERRORLEVEL%"
echo.
pause
exit /b %RC%
