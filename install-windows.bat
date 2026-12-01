@echo off
rem ---------------------------------------------------------------------------
rem  Drohnenfeed (dronesim) unter Windows 10/11 einrichten: Doppelklick genuegt.
rem  Danach startet man die Anwendung ueber das Startmenue oder den Desktop.
rem ---------------------------------------------------------------------------
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\install-windows.ps1"
echo.
pause
