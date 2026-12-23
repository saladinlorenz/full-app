@echo off
chcp 65001 >nul
title Local Chat
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo Python est introuvable. Installe Python 3.10+ puis relance ce fichier.
  pause
  exit /b 1
)

python -c "import fastapi, uvicorn, requests, psutil" >nul 2>nul
if errorlevel 1 (
  echo Installation des dependances Python...
  python -m pip install --disable-pip-version-check fastapi uvicorn requests psutil
  if errorlevel 1 (
    echo Echec de l'installation. Verifie ta connexion ou installe les paquets manuellement.
    pause
    exit /b 1
  )
)

python server.py %*
set CODE=%errorlevel%
if not "%CODE%"=="0" (
  echo.
  echo Le serveur s'est arrete avec le code %CODE%.
  pause
)
