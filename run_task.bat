@echo off
rem ==== dev-tracer v20.3 - mau chay tu dong bang Task Scheduler (thay cho run_v20_task.bat cu) ====
rem Khong can Tee-Object / PowerShell nua: Python tu ghi ban log UTF-8 (--log-file) va
rem tu giu may khong ngu trong luc chay (SetThreadExecutionState), tra lai khi xong/loi/Ctrl+C.
rem Task Scheduler: Action = Start a program -> chuong trinh: duong dan toi file nay;
rem "Start in" = thu muc dev-tracer. Muon them CA: them  --holders CA1,CA2  vao dong duoi.
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
if not exist logs mkdir logs
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"') do set STAMP=%%i
if "%STAMP%"=="" set STAMP=task
.venv\Scripts\python trace.py --all --log-file "logs\run_task_%STAMP%.log" %*
exit /b %errorlevel%
