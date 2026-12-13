@echo off
setlocal disabledelayedexpansion

echo ===================================================================
echo                  HUGUR AI - One-Click Setup
echo ===================================================================
echo.

set "INSTALL_DIR=%~dp0"
if "%INSTALL_DIR:~-1%"=="\" set "INSTALL_DIR=%INSTALL_DIR:~0,-1%"
set "HUGUR_INSTALL_DIR=%INSTALL_DIR%"

echo Target Directory: %INSTALL_DIR%
echo.

powershell -NoProfile -Command ^
    "$ErrorActionPreference = 'Stop';" ^
    "$dir = $env:HUGUR_INSTALL_DIR;" ^
    "if (-not $dir) { Write-Error 'HUGUR_INSTALL_DIR is empty.'; exit 1 };" ^
    "$userPath = [Environment]::GetEnvironmentVariable('Path', 'User');" ^
    "$paths = if ($userPath) { @($userPath -split ';' | Where-Object { $_ }) } else { @() };" ^
    "$dirNorm = $dir.TrimEnd('\');" ^
    "$matched = $paths | Where-Object { $_.TrimEnd('\') -ieq $dirNorm };" ^
    "if (-not $matched) {" ^
    "    $newPath = if ($userPath) { $userPath.TrimEnd(';') + ';' + $dir } else { $dir };" ^
    "    [Environment]::SetEnvironmentVariable('Path', $newPath, 'User');" ^
    "    Write-Host '[SUCCESS] HUGUR AI added to User PATH environment variable successfully!' -ForegroundColor Green;" ^
    "} else {" ^
    "    Write-Host '[INFO] HUGUR AI directory is already present in your User PATH.' -ForegroundColor Cyan;" ^
    "}"
if errorlevel 1 (
    echo [ERROR] Failed to update User PATH.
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
if not "%PAI_NO_PAUSE%"=="1" pause
