@echo off
cd /d "%~dp0"
echo ============================================
echo   Color Sorter - starting
echo ============================================
python app.py --auto
echo.
echo Exit code: %errorlevel%
pause
