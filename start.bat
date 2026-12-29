@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  python -m venv .venv || goto :failed
)
.venv\Scripts\python -m pip install -q --disable-pip-version-check -r requirements.txt || goto :failed
.venv\Scripts\python -m tracker serve --open
pause
exit /b
:failed
echo.
echo Setup failed. Check that Python 3.9 or newer is installed and that this computer is online.
pause
