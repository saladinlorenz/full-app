@echo off
setlocal
cd /d "%~dp0"
rem ---------------------------------------------------------------------------
rem Point d'entree CANONIQUE du systeme (see docs\DEMARRAGE.md).
rem Ne lance jamais un second superviseur : launcher.py detecte les services
rem deja sains et le superviseur deja vivant.
rem Usage : start.bat            toutes les apps
rem         start.bat --only gateway,rag
rem ---------------------------------------------------------------------------
rem L'interpreteur est verifie EN L'EXECUTANT : `where python` peut matcher le stub
rem Microsoft Store (WindowsApps\python.exe) qui echoue a l'execution.
set "PY=python"
"%PY%" -c "import sys" >nul 2>nul
if errorlevel 1 set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
"%PY%" -c "import sys" >nul 2>nul
if errorlevel 1 (
  echo ERREUR : aucun interprete Python trouve ^(ni PATH, ni %LOCALAPPDATA%^)
  echo          Installe Python 3.12 ou repare PATH, puis relance %~n0.bat.
  pause
  exit /b 2
)
"%PY%" launcher.py start %*
set "RC=%errorlevel%"
echo.
if "%RC%"=="0" (
  echo DEMARRAGE TERMINE - Portail : http://127.0.0.1:8000/
  start "" "http://127.0.0.1:8000/"
) else (
  echo ECHEC du demarrage, code %RC% : voir runtime\logs\ et le message ci-dessus.
)
echo.
pause
exit /b %RC%