# -*- coding: utf-8 -*-
"""hywOJ Web 子模块：HTTP Handler 基类：解析、鉴权、Cookie、CSRF、分派。

由原 oj_server.py 按页面资产 / 路由 / 上传 / 基础 Handler 拆分，行为不变。
"""

import os, sys, json, html, urllib.parse, re, time, threading, secrets, shutil
import zlib, hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import datetime

import oj_core as core

from .state import *
from .assets import *
from .jobs import _auto_rating_tick
from .dataimport import import_job_snapshot


# ---------- 响应压缩 ----------
_GZIP_MIN_BYTES = 1024
_GZIP_TYPES = ("text/", "application/json", "application/javascript", "image/svg+xml")
_GZIP_CACHE = {}          # blake2b(原文) -> gzip 结果（b"" 表示压了不划算）
_GZIP_CACHE_MAX = 384
_GZIP_LOCK = threading.Lock()


def _accepts_gzip(header):
    """解析 Accept-Encoding：只认 gzip，且尊重 gzip;q=0 的显式拒绝。"""
    if not header:
        return False
    h = header.lower()
    return ("gzip" in h) and ("gzip;q=0" not in h.replace(" ", ""))


def _gzip_cached(data, ctype):
    """返回 gzip 后的字节；太小/二进制/压不动时返回 None（照原样发）。"""
    if len(data) < _GZIP_MIN_BYTES or not ctype:
        return None
    if not any(ctype.startswith(t) for t in _GZIP_TYPES):
        return None
    key = hashlib.blake2b(data, digest_size=16).digest()
    with _GZIP_LOCK:
        if key in _GZIP_CACHE:
            hit = _GZIP_CACHE[key]
            return hit or None
    co = zlib.compressobj(6, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
    try:
        out = co.compress(data) + co.flush()
    except zlib.error:
        return None
    if len(out) >= len(data) * 0.95:      # 压不动，别浪费 CPU 也别让浏览器白解压
        out = b""
    with _GZIP_LOCK:
        if len(_GZIP_CACHE) >= _GZIP_CACHE_MAX:
            _GZIP_CACHE.clear()
        _GZIP_CACHE[key] = out
    return out or None



class BoundedHTTPServer(ThreadingHTTPServer):
    """限制并发请求线程数的 HTTP 服务。

    http.server 默认每个连接开一个线程、且数量不设上限：几十个慢速连接（只发
    `Content-Length` 不发 body）就能堆出上百个线程，在小内存机器上足够把进程拖死。
    这里用信号量给并发设个硬顶，超出的连接直接关掉——它只是被断开重试，不影响
    正常用户；服务端不会再被「连接洪水」撑爆。
    可用 HYWOJ_MAX_CONN 调整（默认 64）。
    """
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128

    def __init__(self, *args, **kwargs):
        self.max_conn = max(4, int(os.environ.get("HYWOJ_MAX_CONN", "64") or 64))
        self._conn_slots = threading.BoundedSemaphore(self.max_conn)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self._conn_slots.acquire(blocking=False):
            try:
                request.close()
            except OSError:
                pass
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._conn_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._conn_slots.release()


class HandlerBase(BaseHTTPRequestHandler):
    # 单次 socket 读写的等待超时。慢速连接（只发头不发 body）会一直占着工作线程，
    # 所以不能太长：分片上传单片 4MB，120 秒足够慢网传完；长任务走后台队列。
    timeout = 120

    def log_message(self, fmt, *args):
        pass

    def send(self, status, body, ctype="text/html; charset=utf-8", headers=None):
        self._resp_sent = True
        data = body.encode("utf-8") if isinstance(body, str) else body
        hdrs = list(headers or [])
        # 文本类响应做 gzip：页面（含内联 CSS/JS）动辄 40~80KB，压完只剩 1/6，
        # 服务器在境外时这一项对首屏时间的影响比任何后端优化都大。
        # 内容相同的响应（静态资源、公共 CSS）走内存缓存，不重复压缩。
        if status == 200 and data and _accepts_gzip(self.headers.get("Accept-Encoding")):
            z = _gzip_cached(data, ctype)
            if z is not None:
                data = z
                hdrs = [("Content-Encoding", "gzip"), ("Vary", "Accept-Encoding")] + hdrs
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in hdrs:
            self.send_header(k, v)
        self.end_headers()
        # HEAD 探测只回响应头，不写正文（避免 BaseHTTPRequestHandler 默认 501）
        if not getattr(self, "_head_only", False):
            self.wfile.write(data)

    def send_file(self, path, filename, ctype="application/zip", inline=False):
        """把磁盘文件以附件形式流式发给浏览器（不把整个包读进内存）。

        Content-Disposition 同时给 ASCII 兑底名和 RFC 5987 的 filename*，
        中文/空格文件名在 Chrome/Firefox/Edge 下都能正确保存（直接写进 header
        会因 latin-1 编码直接抛 UnicodeEncodeError）。
        """
        p = Path(path)
        try:
            size = p.stat().st_size
        except OSError:
            return None
        self._resp_sent = True
        disp_type = "inline" if inline else "attachment"
        ascii_name = re.sub(r"[^A-Za-z0-9._-]", "_", filename) or "download"
        quoted = urllib.parse.quote(filename, safe="")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition",
                         '%s; filename="%s"; filename*=UTF-8\'\'%s'
                         % (disp_type, ascii_name, quoted))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")   # 让 nginx 直接透传，不攒整个文件
        self.end_headers()
        if getattr(self, "_head_only", False):
            return None
        try:
            with open(p, "rb") as f:
                while True:
                    buf = f.read(256 * 1024)
                    if not buf:
                        break
                    self.wfile.write(buf)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            self.close_connection = True      # 下载中断（关页面/断网）属正常，不再补发错误页
        return None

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
        """按路由返回允许的请求体上限（在读取 body 之前判断）。

        原则：params() 会一次性把 body 读进内存，所以这里的数字就是「单请求
        最坏内存占用」。除分片端点外一律给很小的上限，大文件必须走分片上传。
        """
        path = urllib.parse.urlparse(self.path).path
        if path in ("/login", "/register"):
            return MAX_LOGIN_BODY
        if path.startswith("/upload/"):
            # begin/finish/abort 只有几个表单字段；chunk 是一片 4MB 的二进制
            return MAX_CHUNK_BODY if path == "/upload/chunk" else MAX_LOGIN_BODY
        if (path == "/create_problem" or path == "/admin/import_data"
                or path.endswith("/data/upload") or path.endswith("/attach/upload")):
            return MAX_DIRECT_UPLOAD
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
            '<div class="card"><p class="meta">大文件请用页面上传按钮（浏览器会自动分片上传，单片 4MB），'
            '不要一次性把整个文件塞进普通表单。'
            '如果是自建服务，可用环境变量 <code>HYWOJ_MAX_UPLOAD_MB</code> 调大「分片上传」的总大小上限，'
            '并把 nginx 的 <code>client_max_body_size</code> 设为不小于单片大小。</p>'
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
            names = {}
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
                    fm = re.search(rb'filename="([^"]*)"', head)
                    if fm and name not in names:
                        names[name] = fm.group(1).decode("utf-8", errors="replace")
                else:
                    fields.setdefault(name, []).append(val.decode("utf-8", errors="replace"))
            self._multi = fields
            self._upload_files = files
            self._upload_names = names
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
        """统一 Cookie 属性：HttpOnly + SameSite=Lax（HTTPS 时加 Secure）。

        必须带 Max-Age：不带过期时间的 Cookie 是「会话 Cookie」，浏览器一关就没了，
        哪怕数据库里 sessions 还有 30 天有效期，用户每次重开浏览器都要重新登录。
        这里与 create_session 的 30 天对齐。
        """
        if clear:
            return ("oj_token=; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT; "
                    "Path=/; HttpOnly; SameSite=Lax")
        secure = ""
        proto = (self.headers.get("X-Forwarded-Proto") or "").strip().lower()
        cf = (self.headers.get("CF-Visitor") or "").replace(" ", "")
        if proto == "https" or '"scheme":"https"' in cf:
            secure = "; Secure"
        return (f"oj_token={token}; Max-Age={SESSION_COOKIE_MAX_AGE}; "
                f"Path=/; HttpOnly; SameSite=Lax{secure}")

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

