@echo off
cd /d "%~dp0"
echo ===== Colour Pro Studio AI v3 - Build =====

where python >nul 2>nul
if errorlevel 1 goto nopython

python -m pip install --upgrade pip
python -m pip install pillow numpy "opencv-python-headless<5" rawpy tkinterdnd2 pyinstaller
if errorlevel 1 goto fail

python -m PyInstaller --noconfirm --clean --onefile --windowed --name ColourProStudioAI --icon icon.ico --version-file version_info.txt --add-data "icon.ico;." --add-data "haarcascade_frontalface_alt2.xml;." --collect-all tkinterdnd2 --collect-all rawpy colour_pro_studio_ai.py
if errorlevel 1 goto fail

echo.
echo EXE ready: dist\ColourProStudioAI.exe

set ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe
if not exist "%ISCC%" set ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe
if not exist "%ISCC%" goto noinno

"%ISCC%" installer.iss
if errorlevel 1 goto fail
echo.
echo SETUP ready: installer_output\ColourProStudioAI_Setup.exe
goto end

:noinno
echo.
echo Inno Setup not found, so only the EXE was made.
echo For the Setup installer: install Inno Setup 6 (free) from https://jrsoftware.org/isdl.php
echo then run this file again.
goto end

:nopython
echo Python not found. Install Python 3.10+ from python.org (tick "Add Python to PATH"), then run again.
goto end

:fail
echo Something went wrong. Please check the messages above.

:end
pause
