@echo off
chcp 936 >nul
cd /d %~dp0
echo ============================================
echo   hywOJ 在线评测系统
echo   首次打开浏览器后注册：第一个账号即超级管理员
echo ============================================
echo.
set HYWOJ_PORT=8000
REM Windows is for local development only; production Linux must keep sandbox fail-closed.
set HYWOJ_ALLOW_UNSANDBOXED=1
python oj_server.py
echo.
echo 服务已退出。
pause
