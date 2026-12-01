@echo off
rem ---------------------------------------------------------------------------
rem  Drohnenfeed (dronesim) unter Windows starten.
rem  Stream: rtsp://<IP-dieses-PCs>/drone  (Port 554)
rem  Weitere Optionen werden durchgereicht, z. B.:  start-windows.bat -s havelberg
rem  Beim ersten Start wird die Python-Umgebung (.venv) automatisch eingerichtet.
rem ---------------------------------------------------------------------------
setlocal
cd /d "%~dp0"

where ffmpeg >nul 2>nul
if errorlevel 1 (
    echo FFmpeg wurde nicht gefunden. Installieren mit:
    echo     winget install Gyan.FFmpeg
    echo Danach ein NEUES Eingabefenster oeffnen und dieses Skript erneut starten.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Richte die Python-Umgebung ein, einmalig ...
    py -3 -m venv .venv 2>nul || python -m venv .venv
    if not exist ".venv\Scripts\python.exe" (
        echo Python wurde nicht gefunden. Installieren mit:
        echo     winget install Python.Python.3.13
        pause
        exit /b 1
    )
    ".venv\Scripts\python.exe" -m pip install -e ".[geo]"
    if errorlevel 1 (
        echo Installation fehlgeschlagen, siehe Meldungen oben.
        pause
        exit /b 1
    )
)

rem OpenGL-Anbindung fuer reale 3D-Szenen (z. B. -s havelberg) nachinstallieren, falls sie fehlt
".venv\Scripts\python.exe" -c "import moderngl" 2>nul || ".venv\Scripts\python.exe" -m pip install -e ".[geo]"

echo Beenden mit Strg+C
".venv\Scripts\dronesim.exe" stream -o rtsp://0.0.0.0/drone %*
pause
