@echo off
setlocal
set SCRIPT_DIR=%~dp0

set LAUNCHER=
if exist "%SCRIPT_DIR%desktop\desktop_launcher.py" set "LAUNCHER=%SCRIPT_DIR%desktop\desktop_launcher.py"
if not defined LAUNCHER if exist "%SCRIPT_DIR%desktop_launcher.py" set "LAUNCHER=%SCRIPT_DIR%desktop_launcher.py"
if not defined LAUNCHER if exist "%SCRIPT_DIR%..\desktop\desktop_launcher.py" set "LAUNCHER=%SCRIPT_DIR%..\desktop\desktop_launcher.py"
if not defined LAUNCHER if exist "%SCRIPT_DIR%..\desktop_launcher.py" set "LAUNCHER=%SCRIPT_DIR%..\desktop_launcher.py"

set PY_EXE=pythonw
if exist "%SCRIPT_DIR%python\pythonw.exe" (
    set "PY_EXE=%SCRIPT_DIR%python\pythonw.exe"
) else if exist "%SCRIPT_DIR%..\..\python\pythonw.exe" (
    set "PY_EXE=%SCRIPT_DIR%..\..\python\pythonw.exe"
) else if exist "%SCRIPT_DIR%..\python\pythonw.exe" (
    set "PY_EXE=%SCRIPT_DIR%..\python\pythonw.exe"
)

if not defined LAUNCHER (
    echo Error: desktop_launcher.py not found.
    pause
    exit /b 0
)

for %%I in ("%LAUNCHER%") do set "LAUNCHER_DIR=%%~dpI"
if "%LAUNCHER_DIR:~-1%"=="\" set "LAUNCHER_DIR=%LAUNCHER_DIR:~0,-1%"
set "APP_ROOT=%LAUNCHER_DIR%"
for %%I in ("%LAUNCHER_DIR%") do if /I "%%~nxI"=="desktop" set "APP_ROOT=%%~dpI"
if "%APP_ROOT:~-1%"=="\" set "APP_ROOT=%APP_ROOT:~0,-1%"

if defined PYTHONPATH (
    set "PYTHONPATH=%APP_ROOT%;%PYTHONPATH%"
) else (
    set "PYTHONPATH=%APP_ROOT%"
)
set "PYTHONDONTWRITEBYTECODE=1"
start "" "%PY_EXE%" "%LAUNCHER%"
exit /b 0
