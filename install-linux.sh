#!/usr/bin/env bash
# ---------------------------------------------------------------------------
#  Drohnenfeed (dronesim) unter Linux Mint / Ubuntu einrichten.
#  Doppelklick auf diese Datei und "Im Terminal ausführen" wählen
#  (oder im Terminal: ./install-linux.sh).
#
#  Das Skript
#   - installiert fehlende Systempakete (ffmpeg, python3-venv, python3-tk),
#   - richtet eine eigene Python-Umgebung im Projektordner ein,
#   - erlaubt nur dieser Umgebung, Port 554 (RTSP) zu öffnen,
#   - legt "Drohnenfeed" im Startmenü und auf dem Schreibtisch an
#   - und startet die Anwendung.
# ---------------------------------------------------------------------------
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
APP_DIR="$PWD"
PY=python3

finish() {
    echo
    read -r -p "Enter drücken, um dieses Fenster zu schließen ... " _ || true
}
trap finish EXIT

echo "== Drohnenfeed wird eingerichtet ($APP_DIR) =="

missing=()
command -v ffmpeg >/dev/null 2>&1 || missing+=(ffmpeg)
$PY -c "import ensurepip, venv" >/dev/null 2>&1 || missing+=(python3-venv)
$PY -c "import tkinter" >/dev/null 2>&1 || missing+=(python3-tk)
command -v setcap >/dev/null 2>&1 || missing+=(libcap2-bin)
if [ ${#missing[@]} -gt 0 ]; then
    echo "Installiere Systempakete: ${missing[*]} (dein Passwort wird abgefragt)"
    sudo apt-get update
    sudo apt-get install -y "${missing[@]}"
fi

$PY -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" || {
    echo "Python 3.10 oder neuer wird benötigt."; exit 1; }

# Eigene Kopie des Interpreters (--copies): die Port-Berechtigung gilt dann nur für dronesim.
if [ -L .venv/bin/python ]; then
    echo "Ersetze die vorhandene Python-Umgebung durch eine eigenständige Kopie ..."
    rm -rf .venv
fi
if [ ! -x .venv/bin/python ]; then
    $PY -m venv --copies .venv
fi
echo "Installiere dronesim (das dauert beim ersten Mal etwas) ..."
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -e ".[geo]"

VENV_PY="$(readlink -f .venv/bin/python)"
if ! getcap "$VENV_PY" 2>/dev/null | grep -q cap_net_bind_service; then
    echo "Erlaube Port 554 für die Drohnenfeed-Umgebung (dein Passwort wird abgefragt) ..."
    sudo setcap cap_net_bind_service=+ep "$VENV_PY" || \
        echo "Hinweis: Port 554 konnte nicht freigegeben werden. In der Anwendung dann Port 8554 wählen."
fi

ICON="$APP_DIR/src/dronesim/assets/icon.png"
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$APPS"
DESKTOP_FILE="$APPS/dronesim.desktop"
cat > "$DESKTOP_FILE" <<DESKTOP
[Desktop Entry]
Type=Application
Version=1.0
Name=Drohnenfeed
GenericName=Drohnen-Videofeed
Comment=Simulierter Drohnen-Videofeed (RTSP) mit Position und Sichtkegel
Exec="$APP_DIR/.venv/bin/python" -m dronesim.gui
Path=$APP_DIR
Icon=$ICON
Terminal=false
Categories=AudioVideo;Video;Network;
StartupWMClass=Drohnenfeed
DESKTOP
chmod +x "$DESKTOP_FILE"
update-desktop-database "$APPS" >/dev/null 2>&1 || true

DESK="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
[ -n "$DESK" ] || DESK="$HOME/Desktop"
if [ -d "$DESK" ]; then
    cp "$DESKTOP_FILE" "$DESK/dronesim.desktop"
    chmod +x "$DESK/dronesim.desktop"
    gio set "$DESK/dronesim.desktop" metadata::trusted true >/dev/null 2>&1 || true
fi

echo
echo "Fertig. \"Drohnenfeed\" findest du jetzt im Startmenü (Multimedia) und auf dem Schreibtisch."
if [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] && [ -z "${DRONESIM_NO_LAUNCH:-}" ]; then
    echo "Die Anwendung wird gestartet ..."
    nohup "$APP_DIR/.venv/bin/python" -m dronesim.gui >/dev/null 2>&1 &
fi
