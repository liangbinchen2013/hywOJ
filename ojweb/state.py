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
# 「分片上传」允许的总大小（题目数据 zip、数据导入包等）。nginx 的
# client_max_body_size 必须 ≥ 单片大小；用环境变量 HYWOJ_MAX_UPLOAD_MB 调整。
MAX_UPLOAD_MB = max(1, int(os.environ.get("HYWOJ_MAX_UPLOAD_MB", "256")))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
# 非上传类 POST 的请求体上限：在鉴权/解析之前就按 Content-Length 拒绝，
# 避免未登录用户用超大 body 把服务内存打满（历史问题：/login 可被 512MB 打爆）。
#
# 关键：params() 会把整个 body 一次性 read 进内存再做 multipart 切分，所以
# 「单请求 body 上限」直接等于「单个请求最坏内存占用」。大文件一律走 /upload/begin
# + chunk + finish 分片（前端 form[data-big-upload] 自动启用），单片只有 4MB；
# 因此这里是单请求上限，不是文件大小上限。不要为了「方便传大包」把它放开到几百 MB，
# 否则任何未登录请求都能用 Content-Length 把进程撑爆（小内存服务器会直接 OOM）。
MAX_SMALL_BODY = 2 * 1024 * 1024          # 普通表单/提交代码/题面编辑
MAX_LOGIN_BODY = 64 * 1024                # 登录/注册/分片控制
CHUNK_SIZE = 4 * 1024 * 1024              # 分片大小（见下方「分片上传」说明）
MAX_CHUNK_BODY = CHUNK_SIZE + 1024 * 1024        # 单个分片请求（4MB + 1MB 余量）
MAX_DIRECT_UPLOAD = 32 * 1024 * 1024      # 未分片时的 multipart 直传上限（无 JS 兑底）
# Markdown 实时预览一次最多渲染多少字符（题面/专栏通常远小于这个数；
# 上限只是防止有人把几十 MB 的文本塞进来把渲染线程算到卡死）。
MD_PREVIEW_MAX_CHARS = 200 * 1000

# 登录 Cookie 的持久化时长（秒）。必须与 users.create_session 里 sessions.expires_at
# 的 30 天保持一致：Cookie 不带 Max-Age 就是会话 Cookie，浏览器一关登录态就丢。
SESSION_COOKIE_MAX_AGE = 30 * 24 * 3600

# 静态资源缓存策略：/static/ 下的文件名不带指纹（katex/codemirror 这类第三方文件
# 永不改变），用 7 天 + ETag 兜住；带 ?v=<内容哈希> 的内联资源（app.css/app.js）
# 可以按「一年 + immutable」缓存，浏览器不会再为它们发请求。
STATIC_CACHE_SECONDS = 7 * 24 * 3600
ASSET_CACHE_SECONDS = 365 * 24 * 3600

# 分片上传：浏览器把大 zip 切片后逐片 POST，单片远小于 Cloudflare Quick Tunnel 的
# ~100MB 单请求上限，因此公网也能传超过 100MB 的数据包（总大小仍受 MAX_UPLOAD_MB 约束）。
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

