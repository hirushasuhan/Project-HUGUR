@echo off
setlocal disabledelayedexpansion

echo ===================================================================
echo                  HUGUR AI - One-Click Setup
echo ===================================================================
echo.

set "INSTALL_DIR=%~dp0"
if "%INSTALL_DIR:~-1%"=="\" set "INSTALL_DIR=%INSTALL_DIR:~0,-1%"

echo Target Directory: %INSTALL_DIR%
echo.

if "%PAI_REG_SUBKEY%"=="" set "PAI_REG_SUBKEY=Environment"

set "UPDATE_PATH_SCRIPT=%INSTALL_DIR%\packaging\update_path.ps1"
if not exist "%UPDATE_PATH_SCRIPT%" (
    echo [ERROR] PATH update helper script packaging\update_path.ps1 was not found!
    if not "%PAI_NONINTERACTIVE%"=="1" pause
    exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%UPDATE_PATH_SCRIPT%" -Action Add -TargetDir "%INSTALL_DIR%" -RegSubKey "%PAI_REG_SUBKEY%"

if errorlevel 1 (
    echo [ERROR] Failed to register HUGUR AI in User PATH.
    if not "%PAI_NONINTERACTIVE%"=="1" pause
    exit /b 1
)

echo.
echo ===================================================================
echo Setup Complete!
echo You can now open a new Command Prompt or PowerShell window and run:
echo.
echo    hugur --help
echo    hugur progress
echo    hugur docs README.md
echo.
echo (Legacy 'pai' command alias also remains supported.)
echo ===================================================================
echo.
if not "%PAI_NONINTERACTIVE%"=="1" pause
exit /b 0
