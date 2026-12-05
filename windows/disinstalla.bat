@echo off
rem Toglie collegamenti e avvio automatico di scada-lite. La cartella non viene cancellata.
call "%~dp0scada.bat" stop
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\installa.ps1" -Rimuovi
echo.
pause
