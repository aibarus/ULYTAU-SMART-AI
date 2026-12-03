@echo off
rem One-click start. First run downloads a portable Python 3.12 into .runtime\ and installs the
rem libraries into it (internet needed once, a few minutes). Nothing is installed system-wide.
cd /d "%~dp0"
set "PY=.runtime\python\python.exe"
"%PY%" -c "import sys" >nul 2>&1
if errorlevel 1 (
  echo Downloading portable Python 3.12 ^(one time^) ...
  if exist .runtime rmdir /s /q .runtime
  mkdir .runtime\tmp
  powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; Invoke-WebRequest -Uri 'https://github.com/astral-sh/python-build-standalone/releases/download/20241016/cpython-3.12.7+20241016-x86_64-pc-windows-msvc-install_only.tar.gz' -OutFile '.runtime\tmp\python.tar.gz'"
  if errorlevel 1 goto :fail
  tar -xzf .runtime\tmp\python.tar.gz -C .runtime\tmp
  if errorlevel 1 goto :fail
  move .runtime\tmp\python .runtime\python >nul
  if errorlevel 1 goto :fail
  rmdir /s /q .runtime\tmp
)
"%PY%" run.py %*
if errorlevel 1 goto :fail
goto :eof
:fail
echo.
echo Something went wrong. Check the internet connection and send the text above.
pause
