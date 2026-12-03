@echo off
chcp 936 >nul
cd /d %~dp0
echo ============================================
echo   hywOJ 在线评测系统
echo   首次打开浏览器后注册：第一个账号即超级管理员
echo ============================================
echo.
set HYWOJ_PORT=8000
python oj_server.py
echo.
echo 服务已退出。
pause
