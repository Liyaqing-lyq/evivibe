@echo off
rem EviVibe web UI launcher. This file lives INSIDE the repo, so it ships with the source.
rem Steps: stop stale server -> re-render offline reports with current code -> start -> open.
rem Keep all messages ASCII so cmd never mangles them under any code page.
setlocal
set "ROOT=%~dp0"
cd /d "%ROOT%"

set "PY=C:\Users\85984\.workbuddy\binaries\python\envs\evivibe\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

echo [1/4] Stopping any old server on port 8400 ...
for /f "tokens=5" %%P in ('netstat -ano ^| findstr ":8400" ^| findstr "LISTENING"') do taskkill /PID %%P /F >nul 2>&1

echo [2/4] Re-rendering existing reports with the current source ...
"%PY%" -c "import os,glob; from evivibe import gui; gui._setup(os.getcwd(),None,None); fs=glob.glob(os.path.join(gui._STATE['out_dir'],'*.json')); [gui._refresh_report_with_disputes(os.path.splitext(os.path.basename(p))[0]) for p in fs]; print('    refreshed',len(fs),'reports')"

echo [3/4] Publishing the client-facing record into the report folder ...
"%PY%" -c "import os,glob,shutil; out=os.path.join(os.getcwd(),'evivibe-gui-output'); s=glob.glob(os.path.join('..','*'+'\u5ba2\u6237\u7248'+'.html')); shutil.copyfile(s[0],os.path.join(out,'client-record.html')) if s else None; print('    client record:', 'ok' if s else 'not found')"

echo [4/4] Starting console at http://127.0.0.1:8400 ...
start "EviVibe Console" /MIN "%PY%" -m evivibe.gui

set /a tries=0
:wait
set /a tries+=1
if %tries% GTR 20 goto ready
netstat -ano | findstr ":8400" | findstr "LISTENING" >nul
if errorlevel 1 (
  timeout /t 1 /nobreak >nul
  goto wait
)
:ready
start "" "http://127.0.0.1:8400/?v=%RANDOM%"
start "" "http://127.0.0.1:8400/report/client-record.html?v=%RANDOM%"
echo.
echo Console is up. Close the "EviVibe Console" window to stop it.
echo If a page still looks old, press Ctrl+F5 in the browser.
echo Reports folder: %ROOT%evivibe-gui-output
pause
