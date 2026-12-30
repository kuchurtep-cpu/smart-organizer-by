@echo off
setlocal EnableExtensions

rem === SmartLife BY: safe restart of backend and bot ===
rem Stops only this project's processes (matched by the full path to main.py in
rem their command line), waits for the API health check, then starts backend
rem and bot in their own console windows. Run by double-click or from a terminal.

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "BACKEND_DIR=%ROOT%\backend"
set "BOT_DIR=%ROOT%\bot"
set "PORT=8000"
set "HEALTH_URL=http://127.0.0.1:%PORT%/health"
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
powershell -NoProfile -ExecutionPolicy Bypass -Command "$root = $env:SMARTLIFE_ROOT; $needles = @([regex]::Escape($root + '\backend\main.py'), [regex]::Escape($root + '\bot\main.py')); $procs = Get-CimInstance Win32_Process | Where-Object { $c = $_.CommandLine; ($_.Name -like '*python*' -or $_.Name -eq 'cmd.exe') -and $c -and ($needles | Where-Object { $c -match $_ }) }; foreach ($p in $procs) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue; Write-Host ('[SmartLife] Stopped ' + $p.Name + ' (PID ' + $p.ProcessId + ')') }"

rem Wait until port 8000 is free (max ~15 s)
set /a WAITED=0
:waitport
netstat -ano -p tcp | findstr /R /C:":%PORT% .*LISTENING" >nul 2>&1
if errorlevel 1 goto portfree
set /a WAITED+=1
if %WAITED% geq 15 goto portbusy
ping -n 2 127.0.0.1 >nul
goto waitport
:portbusy
echo [SmartLife] WARNING: port %PORT% is still busy after 15 s - another program is listening there.
echo [SmartLife] Backend may fail to start; check the port owner with: netstat -ano ^| findstr :%PORT%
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

echo [SmartLife] Starting bot...
start "SmartLife Bot" /D "%BOT_DIR%" cmd /k %PYTHON% -X utf8 "%BOT_DIR%\main.py"

echo [SmartLife] Done. Backend: %HEALTH_URL%  ^|  Bot: check the "SmartLife Bot" window.
ping -n 4 127.0.0.1 >nul
endlocal
exit /b 0

:deps_failed
echo [SmartLife] Dependency installation failed. Check the pip output above and your internet connection.
echo [SmartLife] Old processes were NOT stopped. Fix the error and run restart.bat again.
ping -n 5 127.0.0.1 >nul
endlocal
exit /b 1
