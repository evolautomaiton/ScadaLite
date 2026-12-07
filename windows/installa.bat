@echo off
rem Installazione di scada-lite (utente corrente). Opzioni: -AvvioAutomatico  -Online  -Rimuovi  -AccettaEula
setlocal
cd /d "%~dp0"
rem Controllo del pacchetto: chi apre lo zip con doppio clic e lancia installa.bat da li'
rem fa partire una copia temporanea senza gli altri file.
set "MANCA="
for %%F in ("tools\installa.ps1" "EULA.txt" "LICENZA.txt" "config") do if not exist "%~dp0%%~F" set "MANCA=%%~F"
if defined MANCA goto incompleto
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\installa.ps1" %*
set "RC=%ERRORLEVEL%"
echo.
pause
exit /b %RC%

:incompleto
rem fuori da blocchi tra parentesi: il percorso puo' contenere ( ) come "Program Files (x86)"
echo.
echo   ERRORE: file mancante: %MANCA%
echo   Cartella: %~dp0
echo.
echo   Probabilmente installa.bat e' stato aperto dall'interno dello zip.
echo   Prima estrai lo zip: tasto destro sul file .zip, Estrai tutto...
echo   poi apri la cartella estratta e fai doppio clic su installa.bat.
echo.
pause
exit /b 1
