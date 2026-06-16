@echo off
setlocal
cd /d "%~dp0"
python aipack_gui.py
if errorlevel 1 pause
