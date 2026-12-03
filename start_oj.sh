#!/usr/bin/env bash
# 前台启动 hywOJ（默认 0.0.0.0:8000，可用 HYWOJ_PORT 修改端口）
cd "$(dirname "$0")"
exec python3 oj_server.py
