# -*- coding: utf-8 -*-
"""hywOJ Web 子模块：HTTP Handler 基类：解析、鉴权、Cookie、CSRF、分派。

由原 oj_server.py 按页面资产 / 路由 / 上传 / 基础 Handler 拆分，行为不变。
"""

import os, sys, json, html, urllib.parse, re, time, threading, secrets, shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import datetime

import oj_core as core

from .state import *
from .assets import *
from .jobs import _auto_rating_tick
from .dataimport import import_job_snapshot



class HandlerBase(BaseHTTPRequestHandler):
    # 单次请求的 socket 读写超时：67MB 的 zip 经隧道上传可能要好几分钟，
    # 这里只限制「两次成功读取之间的间隔」，慢速但持续的上传不受影响。
    timeout = 600

    def log_message(self, fmt, *args):
        pass

    def send(self, status, body, ctype="text/html; charset=utf-8", headers=None):
        self._resp_sent = True
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or []):
            self.send_header(k, v)
        self.end_headers()
        # HEAD 探测只回响应头，不写正文（避免 BaseHTTPRequestHandler 默认 501）
        if not getattr(self, "_head_only", False):
            self.wfile.write(data)

    def _drain(self, n, limit=1024 * 1024, timeout=1.0):
        """响应发出后，限时限量读掉残余 body，避免对端写一半被 RST、读不到响应。

        必须在 send() 之后调用：先回 413 再排空。预算 1MB / 1 秒封顶，
        绝不按声明的 Content-Length 排空，否则超大 body 就能把工作线程挂死。
        """
        left = min(int(n), limit)
        try:
            self.connection.settimeout(timeout)
            while left > 0:
                chunk = self.rfile.read(min(65536, left))
                if not chunk:
                    break
                left -= len(chunk)
        except Exception:
            pass

    def _body_limit(self):
        """按路由返回允许的请求体上限（在读取 body 之前判断）。"""
        path = urllib.parse.urlparse(self.path).path
        if path in ("/login", "/register"):
            return MAX_LOGIN_BODY
        if (path.startswith("/upload/") or path == "/create_problem"
                or path == "/admin/import_data" or path.endswith("/data/upload")):
            return MAX_UPLOAD_BYTES
        return MAX_SMALL_BODY

    def _reject_too_large(self, n, limit=None):
        """请求体超过该路由上限：不回 500，也不把 body 读进内存，直接给可读页面。"""
        limit = int(limit or MAX_UPLOAD_BYTES)
        mb = n / (1024.0 * 1024.0)
        lim_mb = limit / (1024.0 * 1024.0)
        self.close_connection = True
        self.send(413, page("请求内容过大", (
            f'<div class="err"><b>请求内容过大</b>：本次 {mb:.1f} MB，'
            f'上限 {lim_mb:.1f} MB。</div>'
            '<div class="card"><p class="meta">普通表单与登录请求不支持超大 body；'
            '测试数据请在题目数据页用上传功能，并压缩后再传。'
            '如果是自建服务，可以调大环境变量 <code>HYWOJ_MAX_UPLOAD_MB</code>，'
            '并把 nginx 的 <code>client_max_body_size</code> 设为不小于它的值。</p>'
            '<p><a class="btn grey" href="javascript:history.back()">返回修改</a></p></div>'),
            self.current_user()),
            headers=[("Connection", "close")])
        try:
            self.wfile.flush()      # 先让对端读到 413，再排空残余 body
        except Exception:
            pass
        self._drain(n)
        raise RequestTooLarge()

    def params(self):
        ct = self.headers.get("Content-Type", "")
        if self.command == "POST":
            try:
                n = int(self.headers.get("Content-Length", 0) or 0)
            except (TypeError, ValueError):
                n = 0
            if n < 0:          # 非法负长度：不能落到 rfile.read(-1) 无界读取
                n = 0
            limit = self._body_limit()
            if n > limit:
                self._reject_too_large(n, limit)
        if self.command == "POST" and "multipart/form-data" in ct:
            body = self.rfile.read(n)
            m = re.search(r"boundary=(.+)", ct)
            boundary = m.group(1).strip('"').encode() if m else b""
            fields, files = {}, {}
            for part in body.split(b"--" + boundary):
                if b"Content-Disposition:" not in part or b"\r\n\r\n" not in part:
                    continue
                head, val = part.split(b"\r\n\r\n", 1)
                hm = re.search(rb'name="([^"]+)"', head)
                if not hm:
                    continue
                name = hm.group(1).decode("utf-8", errors="replace")
                if val.endswith(b"\r\n"):
                    val = val[:-2]
                if b"filename=" in head:
                    # 文件部分保留原始字节：几十 MB 的 zip 解码成 str 会白白多占一倍内存
                    files.setdefault(name, []).append(val)
                else:
                    fields.setdefault(name, []).append(val.decode("utf-8", errors="replace"))
            self._multi = fields
            self._upload_files = files
            self._raw_body = b""
            return {k: v[0] for k, v in fields.items()}
        if self.command == "POST":
            body_bytes = self.rfile.read(n)
            self._raw_body = body_bytes
            # 只有表单编码才当文本解析；分片上传的二进制 body 保持原样给 _raw_body 用
            raw = body_bytes.decode("utf-8", errors="replace") if (
                (not ct) or "application/x-www-form-urlencoded" in ct) else ""
        else:
            raw = urllib.parse.urlparse(self.path).query
        self._multi = urllib.parse.parse_qs(raw, keep_blank_values=True)
        return {k: v[0] for k, v in self._multi.items()}

    def client_ip(self):
        """真实访客 IP。

        公网链路是 cloudflared → nginx(127.0.0.1) → OJ，nginx 已用 real_ip 还原并写入
        X-Real-IP；只有请求确实来自本机回环时才采信这些头，避免直连时伪造 IP。
        """
        addr = ""
        try:
            addr = self.client_address[0]
        except (IndexError, TypeError, AttributeError):
            pass
        if addr in ("127.0.0.1", "::1", "localhost"):
            for h in ("X-Real-IP", "CF-Connecting-IP", "X-Forwarded-For"):
                v = (self.headers.get(h) or "").strip()
                if v:
                    return v.split(",")[0].strip()[:64]
        return (addr or "")[:64]

    def current_user(self):
        cookie = self.headers.get("Cookie", "")
        token = ""
        for part in cookie.split(";"):
            if part.strip().startswith("oj_token="):
                token = part.strip().split("=", 1)[1]
        u = core.get_session(token)
        self._viewer = u  # 供 shown() 判断「非管理员显示封禁用户」
        return u

    def shown(self, row, name_key="username", uid_key="uid"):
        """署名显示（已 HTML 转义）：被封禁用户显示「封禁用户」；
        作弊者棕名 > 管理员紫名 > 咕值颜色。"""
        try:
            uid = row[uid_key]
        except (KeyError, IndexError, TypeError):
            uid = None
        try:
            name = row[name_key]
        except (KeyError, IndexError, TypeError):
            name = ""
        text = esc(core.display_name(uid, name, getattr(self, "_viewer", None)))
        if not uid or text == "封禁用户":
            return text
        cache = getattr(self, "_gz_cache", None)
        if cache is None:
            cache = self._gz_cache = {}
        if uid not in cache:
            cache[uid] = core.user_name_class(uid)
        cls = cache[uid]
        if not cls:
            return text
        tip = ' title="作弊者（已被处罚）"' if cls == "name-cheater" else ""
        return f'<span class="{cls}"{tip}>{text}</span>'

    def need_login(self, user):
        if not user:
            self.send(303, "", headers=[("Location", "/login")])
            return True
        return False

    def is_public(self):
        """是否来自公网穿透入口（nginx 注入专用头，外部无法伪造：8000 不对外）"""
        return PUBLIC_MODE and self.headers.get("X-Hywoj-Public") == "1"

    def _limit_error(self, user, tl_ms, mem_bytes):
        """普通用户编辑题目/测试点时的时限与空间上限（管理员不受限）。"""
        if core.has_perm(user, "problem"):
            return ""
        if int(tl_ms) > 60000:
            return "单测试点时限不得超过 60s"
        if int(mem_bytes) > core.GB:
            return "空间限制不得超过 1GiB"
        return ""

    def _cookie_header(self, token, clear=False):
        """统一 Cookie 属性：HttpOnly + SameSite=Lax（HTTPS 时加 Secure）。"""
        if clear:
            return "oj_token=; Max-Age=0; Path=/; HttpOnly; SameSite=Lax"
        secure = ""
        proto = (self.headers.get("X-Forwarded-Proto") or "").strip().lower()
        cf = (self.headers.get("CF-Visitor") or "").replace(" ", "")
        if proto == "https" or '"scheme":"https"' in cf:
            secure = "; Secure"
        return f"oj_token={token}; Path=/; HttpOnly; SameSite=Lax{secure}"

    def _safe_back(self, back, default):
        """只允许站内绝对路径，拒绝 //evil.example 这类协议相对 URL。"""
        back = (back or "").strip()
        if not back.startswith("/") or back.startswith("//") or "\\" in back:
            return default
        return back

    def do_GET(self):
        import traceback
        path = urllib.parse.urlparse(self.path).path
        if core.IMPORT_FLAG.is_set():
            # 数据导入进行中：数据库/目录可能正被整体换掉，只放行进度查询与静态资源
            if path == "/admin/import_status":
                return self._json(import_job_snapshot(self._qget("job")))
            if not path.startswith("/static/"):
                return self._import_wait_page()
        if not path.startswith("/static/"):
            _auto_rating_tick()
        if not path.startswith("/static/") and core.ip_banned(self.client_ip()):
            return self.send(403, page("访问受限",
                '<div class="card"><h1>访问受限</h1>'
                f'<p>你的 IP（<code>{esc(self.client_ip())}</code>）已被本站封禁。</p>'
                '<p class="meta">如有异议，请通过其它网络访问并提交申诉。</p></div>', None))
        try:
            self.route_get(path)
        except ValueError as e:
            # URL 里的编号参数被塞了非数字（典型：?problem_id=1 OR 1=1）
            traceback.print_exc()
            return self.send(400, page("参数错误",
                f'<div class="card"><h1>参数格式不正确</h1>'
                f'<p class="meta">{esc(e)}</p>'
                f'<p><a class="btn grey sm" href="/">返回首页</a></p></div>', None))
        except Exception as e:
            traceback.print_exc()
            self.send(500, page("错误", f'<div class="card"><h1>服务器错误</h1><pre>{esc(e)}</pre></div>'))

    def do_POST(self):
        import traceback
        path = urllib.parse.urlparse(self.path).path
        if core.IMPORT_FLAG.is_set():
            return self._import_wait_page()      # 导入期间不接受任何写操作
        _auto_rating_tick()
        if core.ip_banned(self.client_ip()):
            return self.send(403, page("访问受限",
                '<div class="card"><h1>访问受限</h1>'
                f'<p>你的 IP（<code>{esc(self.client_ip())}</code>）已被本站封禁。</p></div>', None))
        # CSRF 纵深防御：浏览器跨站 POST 会带 Origin；与本站 Host 不一致直接拒绝。
        # 配合 Cookie 的 SameSite=Lax，跨站表单无法携带登录态。
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            try:
                origin_netloc = urllib.parse.urlparse(origin).netloc.lower()
            except ValueError:
                origin_netloc = ""
            host = (self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "")
            host = host.split(",")[0].strip().lower()
            if not origin_netloc or not host or origin_netloc != host:
                return self.send(403, "跨站请求被拒绝", "text/plain; charset=utf-8")
        try:
            self.route_post(path)
        except RequestTooLarge:
            return                      # 已经在 params() 里回过 413 页面，不必再写一次
        except ValueError as e:
            # 表单里的编号/时限等字段被塞了非数字（典型：problem_id=1 OR 1=1）
            traceback.print_exc()
            return self.send(400, page("参数错误",
                f'<div class="card"><h1>参数格式不正确</h1>'
                f'<p class="meta">{esc(e)}</p>'
                f'<p><a class="btn grey sm" href="/">返回首页</a></p></div>'))
        except Exception as e:
            traceback.print_exc()
            self.send(500, page("错误", f'<div class="card"><h1>服务器错误</h1><pre>{esc(e)}</pre></div>'))

    def do_HEAD(self):
        """健康检查/探测：走与 GET 相同的路由，但只返回响应头。"""
        import traceback
        self._head_only = True
        path = urllib.parse.urlparse(self.path).path
        try:
            self.route_get(path)
        except Exception:
            traceback.print_exc()
            self.send(500, "")

