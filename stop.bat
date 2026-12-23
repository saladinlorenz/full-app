@echo off
setlocal
cd /d "%~dp0"
rem ---------------------------------------------------------------------------
rem Arret CANONIQUE : ecrit runtime\STOP (drapeau cooperative lu par l'agent et
rem le superviseur), tue l'arbre du superviseur, puis chaque service dans
rem l'ordre inverse. Aucun orphan : verifie par ports libres apres l'arret.
rem Usage : stop.bat                     tout arreter
rem         stop.bat --only rag          un seul service (NE PAS d'ecrire STOP)
rem ---------------------------------------------------------------------------
rem L'interprete est verifie EN L'EXECUTANT : `if not exist python` ne resoud
rem pas le PATH et ferait echouer le script meme avec un Python correct.
set "PY=python"
"%PY%" -c "import sys" >nul 2>nul
if errorlevel 1 set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
"%PY%" -c "import sys" >nul 2>nul
if errorlevel 1 (
  echo ERREUR : aucun interprete Python trouve ^(ni PATH, ni %LOCALAPPDATA%^)
  echo          Installe Python 3.12 ou repare PATH, puis relance %~n0.bat.
  exit /b 2
)
"%PY%" launcher.py stop %*
set "RC=%errorlevel%"
echo.
echo Arret termine (code %RC%). Journal : runtime\logs\
exit /b %RC%
