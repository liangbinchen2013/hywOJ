# -*- coding: utf-8 -*-
"""hywOJ Web 子模块：GET 路由。

由原 oj_server.py 按页面资产 / 路由 / 上传 / 基础 Handler 拆分，行为不变。
"""

import os, sys, json, html, urllib.parse, re, time, threading, secrets, shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import datetime

import oj_core as core

from .state import *
from .assets import *
from .assets import _first_diff
from .jobs import *
from .dataimport import import_job_snapshot






class GetRoutesMixin:
    # ===================== GET 路由 =====================
    def route_get(self, path):
        if path == "/admin/import_status":
            # 导入进度：只读内存状态，不碰数据库（导入正把 data/ 换掉的瞬间也能用）
            return self._json(import_job_snapshot(self._qget("job")))
        if path == "/admin/rejudge_status":
            user = self.current_user()
            if not core.has_any_perm(user):
                return self.send(403, "{}", "application/json; charset=utf-8")
            return self.send(200, json.dumps(job_snapshot(), ensure_ascii=False),
                             "application/json; charset=utf-8")
        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            f = (BASE / "static" / rel).resolve()
            if f.is_file() and str(f).startswith(str((BASE / "static").resolve())):
                ctype = "text/css" if f.suffix == ".css" else ("application/javascript" if f.suffix == ".js" else
                        ("font/woff2" if f.suffix == ".woff2" else "application/octet-stream"))
                return self.send(200, f.read_bytes(), ctype)
            return self.send(404, "not found", "text/plain")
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
