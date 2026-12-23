[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
Set-Location -LiteralPath $PSScriptRoot

function Fail([string]$Message) {
    Write-Host "ERREUR : $Message" -ForegroundColor Red
    exit 1
}

$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if ($null -eq $pythonCmd) {
    Fail "Python est introuvable dans le PATH. Installe Python 3.12 puis relance."
}

$pythonVersion = & python -c "import sys; print(str(sys.version_info.major) + '.' + str(sys.version_info.minor))"
if ($LASTEXITCODE -ne 0) {
    Fail "Impossible d'executer Python."
}

& python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"
if ($LASTEXITCODE -ne 0) {
    Fail "Python 3.10 ou plus est requis (version detectee : $pythonVersion)."
}
Write-Host "Python $pythonVersion detecte."

foreach ($required in @("server.py", "localchat.spec")) {
    if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot $required))) {
        Fail "Fichier manquant : $required"
    }
}

Write-Host "Installation/mise a jour de PyInstaller..."
& python -m pip install --upgrade --disable-pip-version-check pyinstaller
if ($LASTEXITCODE -ne 0) {
    Fail "Installation de PyInstaller impossible."
}

Write-Host "Build PyInstaller (dossier one-folder)..."
& python -m PyInstaller --clean --noconfirm localchat.spec
if ($LASTEXITCODE -ne 0) {
    Fail "PyInstaller a echoue (code $LASTEXITCODE)."
}

$exe = Join-Path $PSScriptRoot "dist\LocalChat\LocalChat.exe"
if (-not (Test-Path -LiteralPath $exe)) {
    Fail "Build termine mais $exe est introuvable."
}

Write-Host ""
Write-Host "Build OK : $exe" -ForegroundColor Green
Write-Host "Place config.json, models_gguf, llama_bin, workspace et data a cote de l'exe (voir BUILD.md)."
