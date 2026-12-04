@echo off
rem HeyListen launcher.
rem   Double-click:              starts in the tray (no console window), reminders before meetings.
rem   HeyListen.bat --listen     open the captions window and listen now.
rem   HeyListen.bat --calendar   check what it sees on the calendar.
rem   Any other options from README.md work the same way.
setlocal
cd /d "%~dp0"
set "PY=%USERPROFILE%\venvs\heylisten\Scripts\python.exe"
set "PYW=%USERPROFILE%\venvs\heylisten\Scripts\pythonw.exe"
if not exist "%PY%" goto novenv
if "%~1"=="" goto tray

"%PY%" -m heylisten %*
if errorlevel 1 pause
goto :eof

:tray
start "" "%PYW%" -m heylisten
goto :eof

:novenv
echo HeyListen's Python environment was not found:
echo   %PY%
echo.
echo Set it up once, in PowerShell, from this folder:
echo   py -3.12 -m venv $HOME\venvs\heylisten
echo   $HOME\venvs\heylisten\Scripts\pip install -e ".[dev]"
pause
