# -*- coding: utf-8 -*-
"""hywOJ Web 子模块：分片上传辅助方法。

由原 oj_server.py 按页面资产 / 路由 / 上传 / 基础 Handler 拆分，行为不变。
"""

import os, sys, json, html, urllib.parse, re, time, threading, secrets, shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import datetime

import oj_core as core

from .state import *
from .assets import *
from .state import _UPLOADS, _UPLOAD_LOCK
from .dataimport import _IMPORT_WAIT_HTML



class UploadMixin:
    def _qget(self, name, default=""):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        return (q.get(name) or [default])[0]

    def _json(self, obj, status=200):
        return self.send(status, json.dumps(obj, ensure_ascii=False),
                         "application/json; charset=utf-8")

    def _take_upload(self, token, uid):
        """取走分片上传拼好的文件：校验归属与大小，读完即删。返回 (bytes, err)。"""
        token = str(token or "")
        if not token:
            return None, ""
        with _UPLOAD_LOCK:
            rec = _UPLOADS.get(token)
            if not rec or rec["uid"] != uid:
                return None, "上传凭证无效或已过期，请重新上传"
            if rec["got"] != rec["total"]:
                return None, f"上传未完成（{rec['got']}/{rec['total']} 字节），请重新上传"
            _UPLOADS.pop(token, None)
        try:
            data = Path(rec["path"]).read_bytes()
        except OSError as e:
            return None, f"读取上传内容失败：{e}"
        finally:
            try:
                os.unlink(rec["path"])
            except OSError:
                pass
        return data, ""

    def _data_msg(self, pid, msg):
        """测试数据页的小提示：带 msg 跳回，由页面顶部的 flash 显示。"""
        return self.send(303, "", headers=[("Location",
                        f"/problem/{pid}/data?msg=" + urllib.parse.quote(str(msg)))])

    def _parse_upload(self, prefer="datafile"):
        """取 multipart 里上传的文件字节（params 已把文件部分留成原始 bytes）。"""
        files = getattr(self, "_upload_files", None) or {}
        if prefer and files.get(prefer):
            return files[prefer][0]
        for v in files.values():
            if v:
                return v[0]
        # 兜底：老路径（例如某些自定义 POST 没有走 multipart 分支）
        try:
            ct = self.headers.get("Content-Type", "")
            m = re.search(r"boundary=(.+)", ct)
            if not m:
                return None
            boundary = m.group(1).strip('"').encode("utf-8")
            body = getattr(self, "_raw_body", b"")
            for part in body.split(b"--" + boundary):
                if b"filename=" in part and b"\r\n\r\n" in part:
                    data = part.split(b"\r\n\r\n", 1)[1]
                    if data.endswith(b"\r\n"):
                        data = data[:-2]
                    return data
        except Exception:
            pass
        return None

    def _take_upload_file(self, token, uid):
        """取走分片上传拼好的文件，返回路径而不是 bytes。

        数据快照包动辄几百 MB，读进内存会直接把进程撑爆；导入逻辑按文件流式解压。
        """
        token = str(token or "")
        if not token:
            return None, "缺少上传凭证"
        with _UPLOAD_LOCK:
            rec = _UPLOADS.get(token)
            if not rec or rec["uid"] != uid:
                return None, "上传凭证无效或已过期，请重新上传"
            if rec["got"] != rec["total"]:
                return None, f"上传未完成（{rec['got']}/{rec['total']} 字节），请重新上传"
            _UPLOADS.pop(token, None)
        path = Path(rec["path"])
        if not path.is_file():
            return None, "上传的临时文件已不存在，请重新上传"
        return path, ""

    def _import_wait_page(self):
        return self.send(503, _IMPORT_WAIT_HTML,
                         headers=[("Retry-After", "4"), ("Cache-Control", "no-store")])


