@echo off
rem Starts Swords of Justice Hunter and shows today's log in this window.
rem Closing this window does not stop the app: close the app window for that.
cd /d "%~dp0"
start "" "Swords of Justice Hunter.exe"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$f = Join-Path 'data\logs' ('app-' + (Get-Date -Format yyyyMMdd) + '.log');" ^
  "while (-not (Test-Path $f)) { Start-Sleep -Milliseconds 300 };" ^
  "Get-Content $f -Wait -Tail 40 -Encoding UTF8"
