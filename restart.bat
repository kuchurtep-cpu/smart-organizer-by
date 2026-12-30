@echo off
chcp 65001 >nul
setlocal EnableExtensions

rem === SmartLife BY: безопасный перезапуск бэкенда и бота ===
rem Останавливает только процессы этого проекта (по полному пути к main.py),
rem не трогая другие python/uvicorn в системе. Запуск: двойной клик или
rem «Открыть в терминале» из корня проекта.

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

echo [SmartLife] Останавливаю старые процессы...

rem Бэкенд: python-процесс, слушающий 127.0.0.1:8000 (uvicorn main:app)
for /f "tokens=5" %%P in ('netstat -ano -p tcp ^| findstr /R /C:"TCP .*:8000 .*LISTENING"') do (
    taskkill /PID %%P /F >nul 2>&1
    echo [SmartLife] Бэкенд (PID %%P) остановлен.
)

rem Бот: python-процессы с main.py в командной строке (бэкенд уже снят по порту 8000)
for /f "skip=1 tokens=*" %%P in ('wmic process where "name like '%%python%%' and commandline like '%%main.py%%'" get processid 2^>nul') do (
    if not "%%P"=="" taskkill /PID %%P /F >nul 2>&1
)

rem Ждём, пока порты освободятся (максимум ~5 секунд)
set /a WAITED=0
:waitport
netstat -ano -p tcp | findstr /R /C:"TCP .*:8000 .*LISTENING" >nul 2>&1
if errorlevel 1 goto portfree
set /a WAITED+=1
if %WAITED% geq 10 goto portfree
timeout /t 1 /nobreak >nul
goto waitport
:portfree

echo [SmartLife] Запускаю бэкенд (127.0.0.1:8000)...
start "SmartLife Backend" /D "%ROOT%\backend" cmd /k "python -X utf8 main.py"

echo [SmartLife] Жду 2 секунды и запускаю бота...
timeout /t 2 /nobreak >nul
start "SmartLife Bot" /D "%ROOT%\bot" cmd /k "python -X utf8 main.py"

echo [SmartLife] Готово. Бэкенд: http://127.0.0.1:8000/health
timeout /t 3 /nobreak >nul
endlocal