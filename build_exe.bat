@echo off
REM ============================================================
REM  Builds WiFiJudge.exe from wifi_judge_live.py
REM  Put this file, wifi_judge_live.py and wifi_judge.ico in the
REM  same folder, then double-click this file.
REM ============================================================
cd /d "%~dp0"

echo.
echo [1/3] Installing required packages...
python -m pip install --upgrade pyside6 pyqtgraph pyinstaller
if errorlevel 1 goto :error

echo.
echo [2/3] Building WiFiJudge.exe (takes 1-3 minutes)...
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
    --name WiFiJudge ^
    --icon wifi_judge.ico ^
    wifi_judge_live.py
if errorlevel 1 goto :error

echo.
echo [3/3] Cleaning up build files...
rmdir /s /q build 2>nul
del /q WiFiJudge.spec 2>nul

echo.
echo ============================================================
echo  DONE!  Your app is here:  %~dp0dist\WiFiJudge.exe
echo  Copy that one file to any Windows PC and double-click it.
echo ============================================================
explorer dist
pause
exit /b 0

:error
echo.
echo BUILD FAILED. Scroll up to see the error message.
pause
exit /b 1
