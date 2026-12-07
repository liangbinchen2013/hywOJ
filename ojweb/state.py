# -*- coding: utf-8 -*-
"""hywOJ Web 子模块：进程级状态、上传常量与分片目录。

由原 oj_server.py 按页面资产 / 路由 / 上传 / 基础 Handler 拆分，行为不变。
"""


# -*- coding: utf-8 -*-
"""hywOJ v2 - 类洛谷在线评测系统 Web 服务"""
import os, sys, json, html, urllib.parse, re, time, threading, secrets, shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import datetime

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import oj_core as core

BASE = Path(__file__).resolve().parent.parent   # ojweb/ 的上一级才是仓库根
PORT = int(os.environ.get("HYWOJ_PORT", "8000"))
# 单个请求体上限（题目数据 zip 上传等）。nginx 的 client_max_body_size 必须 ≥ 该值，
# 否则会先被 nginx 拦成 413；用环境变量 HYWOJ_MAX_UPLOAD_MB 可按磁盘/内存调整。
MAX_UPLOAD_MB = max(1, int(os.environ.get("HYWOJ_MAX_UPLOAD_MB", "512")))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
# 非上传类 POST 的请求体上限：在鉴权/解析之前就按 Content-Length 拒绝，
# 避免未登录用户用超大 body 把服务内存打满（历史问题：/login 可被 512MB 打爆）。
MAX_SMALL_BODY = 2 * 1024 * 1024          # 普通表单/提交代码
MAX_LOGIN_BODY = 64 * 1024                # 登录/注册

# 分片上传：浏览器把大 zip 切片后逐片 POST，单片远小于 Cloudflare Quick Tunnel 的
# ~100MB 单请求上限，因此公网也能传超过 100MB 的数据包（总大小仍受 MAX_UPLOAD_MB 约束）。
CHUNK_SIZE = 4 * 1024 * 1024
UPLOAD_TTL = 2 * 3600          # 未消费的分片临时文件保留时长（秒）
UPLOAD_MAX_ACTIVE = 3          # 同一用户同时进行中的上传数上限
_UPLOADS = {}                  # token -> {uid, path, total, got, chunks, ts}
_UPLOAD_LOCK = threading.Lock()
# 半屏 IDE /api/run 的每用户最小间隔（秒），防止把自测口子当成免费算力
_RUN_LOCK = threading.Lock()
_RUN_LAST = {}
RUN_MIN_GAP = 1.0


def upload_dir():
    d = core.RUN_DIR / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def purge_uploads():
    """清掉过期/遗留的分片临时文件（每次 begin 顺手做一次，不需要后台线程）。"""
    now = time.time()
    dead = []
    with _UPLOAD_LOCK:
        for tok, rec in list(_UPLOADS.items()):
            if now - rec["ts"] > UPLOAD_TTL:
                dead.append(_UPLOADS.pop(tok))
    for rec in dead:
        try:
            os.unlink(rec["path"])
        except OSError:
            pass
# 公网模式：总开关由 VM 的 systemd 设置；经 nginx 反代（带 X-Hywoj-Public 头）的请求
# 会启用提交间隔与自测登录校验。注册、管理在公网同样开放（用户要求）。
PUBLIC_MODE = os.environ.get("HYWOJ_PUBLIC", "0") == "1"
SUBMIT_MIN_GAP = int(os.environ.get("HYWOJ_SUBMIT_GAP", "5"))  # 同一用户两次提交最小间隔(秒)

