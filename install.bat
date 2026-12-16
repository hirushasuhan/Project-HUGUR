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

set "HUGUR_INSTALL_DIR=%INSTALL_DIR%"
if "%PAI_REG_SUBKEY%"=="" set "PAI_REG_SUBKEY=Environment"

powershell -NoProfile -Command ^
    "$ErrorActionPreference = 'Stop';" ^
    "$dir = $env:HUGUR_INSTALL_DIR;" ^
    "if (-not $dir) { Write-Error 'HUGUR_INSTALL_DIR is empty.'; exit 1 };" ^
    "$rawSub = if ($env:PAI_REG_SUBKEY) { $env:PAI_REG_SUBKEY.Trim().Trim([char]34).Trim([char]39) } else { 'Environment' };" ^
    "if (-not $rawSub -or $rawSub -ieq 'Environment') { $subKey = 'Environment' }" ^
    "elseif ($rawSub.StartsWith('Test_', [System.StringComparison]::OrdinalIgnoreCase) -or $rawSub.StartsWith('PAI_TEST_', [System.StringComparison]::OrdinalIgnoreCase)) { $subKey = $rawSub }" ^
    "else { Write-Error ('Rejected non-test PAI_REG_SUBKEY: ' + $rawSub); exit 1 };" ^
    "$key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($subKey, $true);" ^
    "if (-not $key) { Write-Error ('Cannot open HKCU:\' + $subKey); exit 1 };" ^
    "$raw = $key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames);" ^
    "$kind = try { $key.GetValueKind('Path') } catch { [Microsoft.Win32.RegistryValueKind]::ExpandString };" ^
    "if (-not $kind -or $kind -eq [Microsoft.Win32.RegistryValueKind]::None) { $kind = [Microsoft.Win32.RegistryValueKind]::ExpandString };" ^
    "$parts = if ($raw) { @($raw -split ';' | Where-Object { $_ }) } else { @() };" ^
    "$targetNorm = $dir.TrimEnd('\');" ^
    "$matched = $parts | Where-Object { $_.TrimEnd('\') -ieq $targetNorm -or [Environment]::ExpandEnvironmentVariables($_).TrimEnd('\') -ieq $targetNorm };" ^
    "if (-not $matched) {" ^
    "    $newVal = ((@($parts) + $dir) -join ';');" ^
    "    $key.SetValue('Path', $newVal, $kind);" ^
    "    Write-Host '[SUCCESS] HUGUR AI added to User PATH environment variable successfully!' -ForegroundColor Green;" ^
    "} else {" ^
    "    Write-Host '[INFO] HUGUR AI directory is already present in your User PATH.' -ForegroundColor Cyan;" ^
    "};" ^
    "$key.Close();" ^
    "$memberDef = '[DllImport(' + [char]34 + 'user32.dll' + [char]34 + ', SetLastError=true, CharSet=CharSet.Auto)] public static extern IntPtr SendMessageTimeout(IntPtr hWnd, uint Msg, UIntPtr wParam, string lParam, uint fuFlags, uint uTimeout, out UIntPtr lpdwResult);';" ^
    "Add-Type -Namespace Win32 -Name Native -MemberDefinition $memberDef -ErrorAction SilentlyContinue;" ^
    "$outRes = [UIntPtr]::Zero;" ^
    "[Win32.Native]::SendMessageTimeout([IntPtr]0xffff, 0x001A, [UIntPtr]::Zero, 'Environment', 2, 5000, [ref]$outRes) | Out-Null"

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
