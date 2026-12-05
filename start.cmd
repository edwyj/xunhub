@echo off
setlocal
if /I "%~1"=="--setup" goto desktop
if not "%~1"=="" goto web
:desktop
set "XUNHUB_DESKTOP_EXE=%~dp0desktop\XunHub.Desktop\bin\Release\net10.0-windows\publish\XunHub.exe"
if not exist "%XUNHUB_DESKTOP_EXE%" (
  echo XunHub.exe was not found. Build the desktop app from the project folder:
  echo   dotnet publish desktop/XunHub.Desktop -c Release
  pause
  exit /b 1
)
start "" "%XUNHUB_DESKTOP_EXE%" %*
exit /b %ERRORLEVEL%

:web
rem Preserve older command-line invocations of the Python runtime.
"%~dp0start-web.cmd" %*
