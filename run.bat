@echo off
cd /d "%~dp0"
python -m pip install --quiet --disable-pip-version-check customtkinter pystray pillow
start "" pythonw steam_idler.py
