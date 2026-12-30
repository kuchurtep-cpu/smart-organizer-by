@echo off
setlocal EnableExtensions

rem === SmartLife BY: safe restart of backend and bot ===
rem Stops this project's processes: owners of ports 8000/8085 (only if they run
rem main.py or live under this folder) and processes whose command line contains
rem the full path to backend\main.py or bot\main.py. Waits for the port to free,
rem starts backend and bot, then waits for both health checks. Run by double-click
rem or from a terminal.

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "BACKEND_DIR=%ROOT%\backend"
set "BOT_DIR=%ROOT%\bot"
set "PORT=8000"
set "HEALTH_URL=http://127.0.0.1:%PORT%/health"
set "SYNC_PORT=8085"
if exist "%BOT_DIR%\.env" for /f "usebackq tokens=1,* delims==" %%A in ("%BOT_DIR%\.env") do if /i "%%A"=="SYNC_PORT" set "SYNC_PORT=%%B"
set "SYNC_HEALTH_URL=http://127.0.0.1:%SYNC_PORT%/healthz"
set "PYTHON=python"

for %%F in ("%BACKEND_DIR%\main.py" "%BOT_DIR%\main.py" "%BACKEND_DIR%\.env" "%BOT_DIR%\.env") do (
    if not exist "%%~F" (
        echo [SmartLife] Missing file: %%~F
        echo [SmartLife] Aborting restart. Copy .env.example to .env and fill it in first.
        ping -n 4 127.0.0.1 >nul
        exit /b 1
    )
)

%PYTHON% --version >nul 2>&1
if errorlevel 1 (
    echo [SmartLife] Python not found in PATH. Install Python or add it to PATH.
    ping -n 4 127.0.0.1 >nul
    exit /b 1
)

echo [SmartLife] Checking Python dependencies...
%PYTHON% -c "import fastapi, uvicorn, dotenv, openai, httpx, pydantic" >nul 2>&1
if not errorlevel 1 goto backend_deps_ok
echo [SmartLife] Installing backend dependencies (pip install -r backend\requirements.txt)...
%PYTHON% -m pip install -r "%BACKEND_DIR%\requirements.txt"
if errorlevel 1 goto deps_failed
:backend_deps_ok

%PYTHON% -c "import aiogram, aiosqlite, apscheduler, dotenv, httpx" >nul 2>&1
if not errorlevel 1 goto bot_deps_ok
echo [SmartLife] Installing bot dependencies (pip install -r bot\requirements.txt)...
%PYTHON% -m pip install -r "%BOT_DIR%\requirements.txt"
if errorlevel 1 goto deps_failed
:bot_deps_ok

echo [SmartLife] Stopping old backend and bot...
set "SMARTLIFE_ROOT=%ROOT%"
set "SMARTLIFE_PORTS=%PORT% %SYNC_PORT%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference = 'SilentlyContinue'; $root = $env:SMARTLIFE_ROOT; $procs = @(Get-CimInstance Win32_Process); $rootRe = [regex]::Escape($root); $needles = @([regex]::Escape($root + '\backend\main.py'), [regex]::Escape($root + '\bot\main.py')); $targets = New-Object 'System.Collections.Generic.HashSet[int]'; foreach ($port in ($env:SMARTLIFE_PORTS -split ' ')) { if (-not $port) { continue }; $owners = @(); try { $owners = @(Get-NetTCPConnection -State Listen -LocalPort ([int]$port) -ErrorAction Stop | ForEach-Object { [int]$_.OwningProcess }) } catch { $owners = @(netstat -ano -p tcp | Select-String -Pattern (':' + $port + '\s+.*LISTENING\s+(\d+)\s*$') | ForEach-Object { [int]$_.Matches[0].Groups[1].Value }) }; foreach ($ownerPid in $owners) { if ($ownerPid -le 4 -or $ownerPid -eq $PID) { continue }; $op = $procs | Where-Object { $_.ProcessId -eq $ownerPid } | Select-Object -First 1; if ($op -and $op.CommandLine -and ($op.CommandLine -match 'main\.py' -or $op.CommandLine -match $rootRe)) { [void]$targets.Add($ownerPid) } elseif ($op) { Write-Host ('[SmartLife] WARNING: port ' + $port + ' is held by PID ' + $ownerPid + ' (' + $op.Name + '), not a SmartLife main.py - not stopping it') } } }; foreach ($p in $procs) { $c = $p.CommandLine; if ($p.ProcessId -eq $PID -or -not $c) { continue }; if (($p.Name -like '*python*' -or $p.Name -eq 'cmd.exe') -and ($needles | Where-Object { $c -match $_ })) { [void]$targets.Add([int]$p.ProcessId) } }; foreach ($tp in $targets) { $p = $procs | Where-Object { $_.ProcessId -eq $tp } | Select-Object -First 1; $label = if ($p) { $p.Name + ' (PID ' + $tp + '): ' + $p.CommandLine } else { 'PID ' + $tp }; Stop-Process -Id $tp -Force -ErrorAction SilentlyContinue; Write-Host ('[SmartLife] Stopped ' + $label) }; foreach ($p in $procs) { $c = $p.CommandLine; if ($p.ProcessId -eq $PID -or -not $c -or $targets.Contains([int]$p.ProcessId)) { continue }; if ($p.Name -like '*python*' -and $c -match '(^|[\\/ ])main\.py(\s|$)' -and $c -notmatch $rootRe) { Write-Host ('[SmartLife] WARNING: python ' + $c + ' (PID ' + $p.ProcessId + ') runs main.py with a relative path or from another folder; if it is SmartLife, stop it manually before starting') } }"

rem Wait until ports 8000 and 8085 are free (max ~15 s)
set /a WAITED=0
:waitport
netstat -ano -p tcp | findstr /R /C:":%PORT% .*LISTENING" /C:":%SYNC_PORT% .*LISTENING" >nul 2>&1
if errorlevel 1 goto portfree
set /a WAITED+=1
if %WAITED% geq 15 goto portbusy
ping -n 2 127.0.0.1 >nul
goto waitport
:portbusy
echo [SmartLife] WARNING: ports %PORT%/%SYNC_PORT% are still busy after 15 s - another program is listening there.
echo [SmartLife] Backend or bot may fail to start; check the port owner with: netstat -ano ^| findstr /R /C:":%PORT% .*LISTENING" /C:":%SYNC_PORT% .*LISTENING"
:portfree

echo [SmartLife] Starting backend (%HEALTH_URL%)...
start "SmartLife Backend" /D "%BACKEND_DIR%" cmd /k %PYTHON% -X utf8 "%BACKEND_DIR%\main.py"

echo [SmartLife] Waiting for backend health check...
powershell -NoProfile -ExecutionPolicy Bypass -Command "for ($i = 0; $i -lt 20; $i++) { try { $r = Invoke-WebRequest -UseBasicParsing -Uri '%HEALTH_URL%' -TimeoutSec 2; if ($r.StatusCode -eq 200) { exit 0 } } catch {}; Start-Sleep -Milliseconds 500 }; exit 1"
if errorlevel 1 (
    echo [SmartLife] WARNING: backend is not healthy yet - check the "SmartLife Backend" window for errors.
) else (
    echo [SmartLife] Backend is healthy.
)

echo [SmartLife] Starting bot (%SYNC_HEALTH_URL%)...
start "SmartLife Bot" /D "%BOT_DIR%" cmd /k %PYTHON% -X utf8 "%BOT_DIR%\main.py"

echo [SmartLife] Waiting for bot Sync API health check...
powershell -NoProfile -ExecutionPolicy Bypass -Command "for ($i = 0; $i -lt 30; $i++) { try { $r = Invoke-WebRequest -UseBasicParsing -Uri '%SYNC_HEALTH_URL%' -TimeoutSec 2; if ($r.StatusCode -eq 200) { exit 0 } } catch {}; Start-Sleep -Milliseconds 500 }; exit 1"
if errorlevel 1 (
    echo [SmartLife] WARNING: bot Sync API is not healthy yet - check the "SmartLife Bot" window for errors.
) else (
    echo [SmartLife] Bot Sync API is healthy.
)

echo [SmartLife] Done. Backend: %HEALTH_URL%  ^|  Bot Sync API: %SYNC_HEALTH_URL%  ^|  Telegram: the "SmartLife Bot" window.
ping -n 4 127.0.0.1 >nul
endlocal
exit /b 0

:deps_failed
echo [SmartLife] Dependency installation failed. Check the pip output above and your internet connection.
echo [SmartLife] Old processes were NOT stopped. Fix the error and run restart.bat again.
ping -n 5 127.0.0.1 >nul
endlocal
exit /b 1
