@echo off
setlocal
cd /d "%~dp0"
rem ---------------------------------------------------------------------------
rem Etat sanitaire REEL : sonde les memes ports que le lanceur, ne demarre rien,
rem n'invente rien. Un service « KO » a ete sonde et n'a pas repondu.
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
"%PY%" launcher.py status %*
exit /b %errorlevel%
