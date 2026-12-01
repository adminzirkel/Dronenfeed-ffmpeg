# ---------------------------------------------------------------------------
#  Drohnenfeed (dronesim) unter Windows 10/11 einrichten.
#  Wird von install-windows.bat gestartet (Doppelklick genuegt).
#
#  - installiert bei Bedarf Python 3.13 und FFmpeg ueber winget
#  - richtet die Python-Umgebung im Projektordner ein
#  - legt "Drohnenfeed" im Startmenue und auf dem Desktop an
#  - startet die Anwendung
# ---------------------------------------------------------------------------
$ErrorActionPreference = 'Continue'
$App = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $App

function Say([string]$msg) { Write-Host $msg -ForegroundColor Cyan }
function Fail([string]$msg) { Write-Host ""; Write-Host "FEHLER: $msg" -ForegroundColor Red; exit 1 }

function Update-SessionPath {
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = "$machine;$user"
}

function Test-Python([string]$exe) {
    if (-not $exe) { return $false }
    $exe = $exe.Trim()
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { return $false }
    & $exe -c "import sys, tkinter; sys.exit(0 if sys.version_info >= (3, 10) else 1)" *> $null
    return ($LASTEXITCODE -eq 0)
}

function Find-Python {
    $candidates = New-Object System.Collections.Generic.List[string]
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $out = & py -3 -c "import sys; print(sys.executable)" 2> $null
        if ($LASTEXITCODE -eq 0 -and $out) { $candidates.Add("$out") }
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notlike '*WindowsApps*') {
        $out = & python -c "import sys; print(sys.executable)" 2> $null
        if ($LASTEXITCODE -eq 0 -and $out) { $candidates.Add("$out") }
    }
    foreach ($root in @("$env:LOCALAPPDATA\Programs\Python", "$env:ProgramFiles", "${env:ProgramFiles(x86)}")) {
        if ($root -and (Test-Path -LiteralPath $root)) {
            Get-ChildItem -LiteralPath $root -Directory -Filter 'Python3*' -ErrorAction SilentlyContinue |
                Sort-Object Name -Descending | ForEach-Object { $candidates.Add((Join-Path $_.FullName 'python.exe')) }
        }
    }
    foreach ($c in $candidates) { if (Test-Python $c) { return $c.Trim() } }
    return $null
}

function Find-FFmpeg {
    $cmd = Get-Command ffmpeg -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $link = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links\ffmpeg.exe'
    if (Test-Path -LiteralPath $link) { return $link }
    $pkgs = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'
    if (Test-Path -LiteralPath $pkgs) {
        $exe = Get-ChildItem -LiteralPath $pkgs -Recurse -Filter ffmpeg.exe -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($exe) { return $exe.FullName }
    }
    return $null
}

function Install-WithWinget([string]$id, [string]$name) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Fail "winget ist nicht verfuegbar. Bitte $name von Hand installieren und dieses Skript erneut starten."
    }
    Say "Installiere $name ueber winget (das kann einige Minuten dauern) ..."
    & winget install -e --id $id --accept-source-agreements --accept-package-agreements
    Update-SessionPath
}

Say "== Drohnenfeed wird eingerichtet =="
Say "Ordner: $App"

$python = Find-Python
if (-not $python) {
    Install-WithWinget 'Python.Python.3.13' 'Python 3.13'
    $python = Find-Python
    if (-not $python) {
        Fail "Python wurde nicht gefunden. Bitte Python 3.13 von python.org installieren (mit 'tcl/tk') und das Skript erneut starten."
    }
}
Say "Python: $python"

if (-not (Find-FFmpeg)) {
    Install-WithWinget 'Gyan.FFmpeg' 'FFmpeg'
    if (-not (Find-FFmpeg)) {
        Fail "FFmpeg wurde nicht gefunden. Bitte neu anmelden oder FFmpeg von Hand installieren und das Skript erneut starten."
    }
}
Say "FFmpeg: $(Find-FFmpeg)"

$venvPy = Join-Path $App '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $venvPy)) {
    Say "Richte die Python-Umgebung ein ..."
    & $python -m venv (Join-Path $App '.venv')
    if ($LASTEXITCODE -ne 0) { Fail "Die Python-Umgebung konnte nicht angelegt werden." }
}
Say "Installiere dronesim (beim ersten Mal dauert das etwas) ..."
& $venvPy -m pip install --quiet --upgrade pip
& $venvPy -m pip install --quiet -e ".[geo]"
if ($LASTEXITCODE -ne 0) { Fail "Die Installation ist fehlgeschlagen (siehe Meldungen oben)." }

$gui = Join-Path $App '.venv\Scripts\dronesim-gui.exe'
if (-not (Test-Path -LiteralPath $gui)) { Fail "Startprogramm $gui fehlt." }
$icon = Join-Path $App 'src\dronesim\assets\icon.ico'
$shell = New-Object -ComObject WScript.Shell
foreach ($dir in @([Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('Desktop'))) {
    if (-not $dir) { continue }
    $lnk = $shell.CreateShortcut((Join-Path $dir 'Drohnenfeed.lnk'))
    $lnk.TargetPath = $gui
    $lnk.WorkingDirectory = $App
    $lnk.IconLocation = "$icon,0"
    $lnk.Description = 'Simulierter Drohnen-Videofeed (RTSP) mit Position und Sichtkegel'
    $lnk.Save()
}

Write-Host ""
Say "Fertig. 'Drohnenfeed' ist jetzt im Startmenue und auf dem Desktop."
Say "Beim ersten Start fragt die Windows-Firewall nach: bitte 'Zugriff zulassen' waehlen."
Start-Process -FilePath $gui -WorkingDirectory $App
