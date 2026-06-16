@echo off
setlocal
cd /d "%~dp0"
echo [AIPack] Build Windows EXE
python --version || goto :fail
python -m pip install --upgrade pyinstaller || goto :fail
python -m PyInstaller --noconfirm --clean --onedir --windowed --name AIPack_Texts aipack_gui.py || goto :fail
echo.
echo DONE: dist\AIPack_Texts\AIPack_Texts.exe
pause
exit /b 0
:fail
echo.
echo BUILD FAILED
pause
exit /b 1
