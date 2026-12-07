@echo off
cd /d "%~dp0"
python -m pip install pyinstaller customtkinter pystray pillow
pyinstaller --noconsole --onedir --name SteamIdler --collect-all customtkinter --hidden-import pystray._win32 steam_idler.py
echo.
echo Pronto: dist\SteamIdler\SteamIdler.exe
pause
