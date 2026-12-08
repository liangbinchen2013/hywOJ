# -*- coding: utf-8 -*-
"""hywOJ Web 子模块：GET 路由。

由原 oj_server.py 按页面资产 / 路由 / 上传 / 基础 Handler 拆分，行为不变。
"""

import os, sys, json, html, urllib.parse, re, time, threading, secrets, shutil
import email.utils
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import datetime

import oj_core as core

from .state import *
from .assets import *
from .assets import _first_diff
from .jobs import *
from .dataimport import import_job_snapshot
from .snapshot import snapshot_job_snapshot, resolve_snapshot_file


# ---------- 静态资源：内存缓存 + ETag/304 ----------
# 整个 static/ 只有几百 KB（katex + codemirror + 字体），把内容缓存在进程里，
# 省掉每次请求的 open/read；文件被替换时 mtime/size 变化会自动重新读。
_STATIC_CTYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
}
_STATIC_CACHE = {}
_STATIC_CACHE_BYTES = [0]
_STATIC_CACHE_MAX = 16 * 1024 * 1024
_STATIC_LOCK = threading.Lock()


def _read_static(path, mtime_ns, size):
    key = str(path)
    with _STATIC_LOCK:
        hit = _STATIC_CACHE.get(key)
        if hit and hit[0] == mtime_ns and hit[1] == size:
            return hit[2]
    with open(path, "rb") as fh:
        data = fh.read()
    with _STATIC_LOCK:
        old = _STATIC_CACHE.pop(key, None)
        if old:
            _STATIC_CACHE_BYTES[0] -= len(old[2])
        if _STATIC_CACHE_BYTES[0] + len(data) > _STATIC_CACHE_MAX:
            _STATIC_CACHE.clear()
            _STATIC_CACHE_BYTES[0] = 0
        if len(data) <= _STATIC_CACHE_MAX:
            _STATIC_CACHE[key] = (mtime_ns, size, data)
            _STATIC_CACHE_BYTES[0] += len(data)
    return data






class GetRoutesMixin:
    # ---------- 静态资源 / 带版本号的动态资源 ----------
    def _not_modified(self, etag, cache):
        """304：内容没变，浏览器直接用本地缓存，一个字节都不用传。"""
        self._resp_sent = True
        self.send_response(304)
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_versioned_asset(self, body, ctype, version):
        """内容由版本号标识的资源（app.css）：一年 + immutable，永不回源。"""
        data = body.encode("utf-8") if isinstance(body, str) else body
        etag = '"%s"' % version
        cache = "public, max-age=%d, immutable" % ASSET_CACHE_SECONDS
        if (self.headers.get("If-None-Match") or "").strip() == etag:
            return self._not_modified(etag, cache)
        return self.send(200, data, ctype, headers=[("ETag", etag), ("Cache-Control", cache)])

    def _send_static(self, rel):
        root = (BASE / "static").resolve()
        f = (root / rel).resolve()
        if not (f.is_file() and str(f).startswith(str(root) + os.sep)):
            return self.send(404, "not found", "text/plain; charset=utf-8")
        try:
            st = f.stat()
            data = _read_static(f, st.st_mtime_ns, st.st_size)
        except OSError:
            return self.send(404, "not found", "text/plain; charset=utf-8")
        etag = '"%x-%x"' % (st.st_mtime_ns, st.st_size)
        cache = "public, max-age=%d" % STATIC_CACHE_SECONDS
        if (self.headers.get("If-None-Match") or "").strip() == etag:
            return self._not_modified(etag, cache)
        return self.send(200, data,
                         _STATIC_CTYPES.get(f.suffix.lower(), "application/octet-stream"),
                         headers=[("ETag", etag), ("Cache-Control", cache),
                                  ("Last-Modified",
                                   email.utils.formatdate(st.st_mtime, usegmt=True))])

    # ===================== GET 路由 =====================
    def route_get(self, path):
        if path == "/admin/import_status":
            # 导入进度：只读内存状态，不碰数据库（导入正把 data/ 换掉的瞬间也能用）
            return self._json(import_job_snapshot(self._qget("job")))
        if path == "/admin/snapshot_status":
            user = self.current_user()
            if not user or not core.has_perm(user, "backup"):
                return self._json({"state": "error", "text": "需要「备份服务器数据」权限", "pct": 0}, 403)
            return self._json(snapshot_job_snapshot(self._qget("job")))
        if path == "/admin/snapshot_download":
            user = self.current_user()
            if not user or not core.has_perm(user, "backup"):
                return self.send(403, page("403",
                    "<div class='card'><h1>无权限</h1><p>需要「备份服务器数据」权限（可向超级管理员申请）。</p></div>", user))
            got = resolve_snapshot_file(self._qget("job"), self._qget("f"))
            if not got:
                return self.send(404, page("快照不存在",
                    "<div class='card'><h1>快照不存在或还没生成完</h1>"
                    "<p class='meta'>可能已被清理（服务器只保留最近几份）。</p>"
                    "<p><a class='btn grey sm' href='/manage?tab=snapshot'>返回保存快照</a></p></div>", user))
            fpath, fname = got
            return self.send_file(fpath, fname)
        if path == "/admin/rejudge_status":
            user = self.current_user()
            if not core.has_any_perm(user):
                return self.send(403, "{}", "application/json; charset=utf-8")
            return self.send(200, json.dumps(job_snapshot(), ensure_ascii=False),
                             "application/json; charset=utf-8")
        if path.startswith("/static/"):
            rel = urllib.parse.unquote(path[len("/static/"):])
            # 全局样式表：以前每页内联 20 多 KB，现在固定地址 + 内容哈希版本号，
            # 浏览器按「一年 + immutable」缓存，整站只下载一次。
            if rel == "app.css":
                return self._send_versioned_asset(CSS, "text/css; charset=utf-8", CSS_VERSION)
            return self._send_static(rel)
        user = self.current_user()
        conn = core.db()
        c = conn.cursor()
        self._resp_sent = False
        try:
            for _seg in (self._get_site, self._get_content, self._get_user,
                         self._get_problem, self._get_contest, self._get_admin,
                         self._get_messages):
                _seg(path, user, conn, c)
                if self._resp_sent:
                    return
        finally:
            conn.close()
        self.send(404, page("404", "<div class='card'><h1>页面不存在</h1></div>", user))
