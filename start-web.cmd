@echo off
setlocal
pushd "%~dp0"
set "PYTHONDONTWRITEBYTECODE=1"
rem Run the development browser entry with the same settings and data as the desktop app.
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m xunhub.runtime --port 18767 %*
) else (
  python -m xunhub.runtime --port 18767 %*
)
set "XUNHUB_WEB_EXIT=%ERRORLEVEL%"
if not "%XUNHUB_WEB_EXIT%"=="0" pause
popd
exit /b %XUNHUB_WEB_EXIT%
