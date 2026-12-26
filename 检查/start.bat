@echo off
chcp 65001 >nul 2>nul
cd /d "%~dp0"

REM 自动选择解释器：优先 py (Windows Python 启动器)，否则 python
where py >nul 2>nul && set PY=py || set PY=python

echo ============================================
echo   色纱缺陷检测  -  相机实时模式
echo   按 q 退出预览窗口
echo ============================================
echo.

%PY% main.py --source auto

echo.
echo 已退出。按任意键关闭此窗口...
pause >nul
