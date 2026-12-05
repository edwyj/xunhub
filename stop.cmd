@echo off
setlocal
pushd "%~dp0"
set "PYTHONDONTWRITEBYTECODE=1"
rem Request cooperative shutdown for the same data directory as start.cmd.
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m xunhub.runtime --stop %*
) else (
  python -m xunhub.runtime --stop %*
)
set "XUNHUB_STOP_EXIT=%ERRORLEVEL%"
popd
endlocal & exit /b %XUNHUB_STOP_EXIT%
