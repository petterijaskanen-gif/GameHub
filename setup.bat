@echo off
cd /d "%~dp0"
py -m pip install -r requirements.txt pyinstaller
if errorlevel 1 pause & exit /b 1
py -m PyInstaller --noconfirm --clean --windowed --name GameHub --collect-all customtkinter gamehub.py
if errorlevel 1 pause & exit /b 1
echo.
echo EXE created in dist\GameHub\GameHub.exe
pause
