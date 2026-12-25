@echo off
cd /d "%~dp0"
set "PATH=%LOCALAPPDATA%\Microsoft\WinGet\Links;%PATH%"
where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo Installing ffmpeg...
  winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements
)
where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo ffmpeg not found yet. Close this window and run the file again.
  pause
  exit /b
)
python -c "import tkinter" >nul 2>nul
if errorlevel 1 (
  echo Python not found. Run: winget install Python.Python.3.12
  echo Then close this window and run the file again.
  pause
  exit /b
)
python -c "import numpy, pedalboard, dawdreamer" 2>nul
if errorlevel 1 python -m pip install -r requirements.txt
if errorlevel 1 (
  echo Could not install the libraries, see the message above.
  pause
  exit /b
)
start "" pythonw mosh_studio.py
