# -*- coding: utf-8 -*-
"""hywOJ Web 子模块：POST 路由。

由原 oj_server.py 按页面资产 / 路由 / 上传 / 基础 Handler 拆分，行为不变。
"""

import os, sys, json, html, urllib.parse, re, time, threading, secrets, shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import datetime

import oj_core as core

from .state import *
from .assets import *
from .jobs import *
from .state import _UPLOADS, _UPLOAD_LOCK, _RUN_LOCK, _RUN_LAST
from .dataimport import IMPORT_CONFIRM_WORD, _IMPORT_JOBS, _IMPORT_JOBS_LOCK, _run_import_job
from .snapshot import start_snapshot_job, snapshot_busy



class PostRoutesMixin:
    # ===================== POST 路由 =====================
    def route_post(self, path):
        user = self.current_user()

        # ===================== 私信 / 拉黑 =====================
        if self._post_messages(path, user):
            return

        # ===================== 数据导入（仅超管）：上传快照包 → 后台整体覆写 data/ =====================
        if path == "/admin/import_data":
            if not user:
                return self.send(403, page("请先登录",
                    '<div class="card"><h1>请先登录</h1><p><a href="/login">去登录</a></p></div>', None))
            if user["uid"] != 1:
                return self.send(403, page("403",
                    '<div class="card"><h1>无权限</h1><p>只有超级管理员可以导入数据。</p></div>', user))
            p = self.params()
            back = ('<div class="card"><a class="btn grey" href="/manage?tab=import">'
                    '返回数据导入</a></div>')
            if core.IMPORT_FLAG.is_set():
                return self.send(409, page("正在导入",
                    '<div class="err">已有一个导入任务在进行，请等它结束后再试。</div>' + back, user))
            if snapshot_busy():
                return self.send(409, page("正在生成快照",
                    '<div class="err">正在生成数据快照，请等它结束（通常一两分钟）再导入，'
                    '否则会把正在打包的数据换掉。</div>' + back, user))
            word = (p.get("confirm", "") or "").strip()
            if word != IMPORT_CONFIRM_WORD:
                return self.send(400, page("导入未开始",
                    f'<div class="err">确认口令不正确：请输入「{IMPORT_CONFIRM_WORD}」四个字。</div>'
                    + back, user))
            src, err = None, ""
            tok = (p.get("upload_token", "") or "").strip()
            if tok:
                # 大包走分片上传：文件已经在 run/uploads/<token>.part，直接拿来用（不读内存）
                src, err = self._take_upload_file(tok, user["uid"])
            else:
                blob = (getattr(self, "_upload_files", None) or {}).get("datafile") or []
                if not blob or not blob[0]:
                    err = "请选择要导入的 .zip 数据快照包"
                else:
                    try:
                        upload_dir().mkdir(parents=True, exist_ok=True)
                        dest = upload_dir() / f"import_{secrets.token_urlsafe(10)}.zip"
                        dest.write_bytes(blob[0])
                        src = dest
                    except OSError as e:
                        err = f"服务器无法保存上传文件：{e}"
            if not src:
                return self.send(400, page("导入未开始",
                    f'<div class="err">{esc(err or "上传内容无效")}</div>' + back, user))
            now = time.time()
            with _IMPORT_JOBS_LOCK:
                for k in [k for k, v in _IMPORT_JOBS.items()
                          if now - v.get("started", now) > 86400]:
                    _IMPORT_JOBS.pop(k, None)
                job_id = secrets.token_urlsafe(12)
                _IMPORT_JOBS[job_id] = {"state": "running", "text": "准备中…", "pct": 0,
                                        "started": now, "result": None}
            core.IMPORT_FLAG.set()          # 立刻挡住其它请求，避免换库过程中读写半套数据
            try:
                core.cancel_all_judges()    # 正在跑的评测先停掉（记为已中止）
            except Exception:
                pass
            threading.Thread(target=_run_import_job, args=(job_id, Path(src)),
                             daemon=True).start()
            return self.send(303, "", headers=[("Location", f"/manage?tab=import&job={job_id}")])

        # ===================== 保存 OJ 快照：需要「备份服务器数据」权限 =====================
        if path == "/admin/snapshot":
            if not user:
                return self.send(403, page("请先登录",
                    '<div class="card"><h1>请先登录</h1><p><a href="/login">去登录</a></p></div>', None))
            if not core.has_perm(user, "backup"):
                return self.send(403, page("403",
                    '<div class="card"><h1>无权限</h1><p>需要「备份服务器数据」权限（可向超级管理员申请）。</p></div>', user))
            job_id, err = start_snapshot_job()
            if not job_id:
                return self.send(409, page("快照未开始",
                    f'<div class="err">{esc(err)}</div>'
                    '<div class="card"><a class="btn grey" href="/manage?tab=snapshot">返回保存快照</a></div>',
                    user))
            return self.send(303, "", headers=[("Location", f"/manage?tab=snapshot&job={job_id}")])

        # ===================== Markdown 实时预览：把编辑器里的原文渲染成「发布后的样子」 =====================
        # 站内所有支持 Markdown 的输入框都带 data-md-preview，前端点「预览」时把原文 POST 过来，
        # 这里复用与正式展示完全相同的 core.md_render，保证预览 = 发布后的效果。
        if path == "/md_preview":
            if not user:
                return self._json({"ok": False, "msg": "请先登录后再预览"}, 403)
            p = self.params()
            text = p.get("text", "")
            if not isinstance(text, str):
                text = "" if text is None else str(text)
            limit = MD_PREVIEW_MAX_CHARS
            cut = len(text) > limit
            if cut:
                text = text[:limit]
            try:
                rendered = core.md_render(text)
            except Exception as e:
                return self._json({"ok": False, "msg": "渲染失败：%s" % e}, 200)
            return self._json({"ok": True, "html": rendered, "cut": cut, "limit": limit}, 200)

        # ===================== 分片上传（大 zip 穿越 Cloudflare 单请求上限） =====================
        if path in ("/upload/begin", "/upload/chunk", "/upload/finish", "/upload/abort"):
            if not user:
                return self._json({"ok": False, "msg": "请先登录后再上传"}, 403)
            if path == "/upload/begin":
                p = self.params()
                try:
                    total = int(p.get("total", 0) or 0)
                except ValueError:
                    total = 0
                if total <= 0:
                    return self._json({"ok": False, "msg": "文件大小无效"})
                # 数据导入（整站快照）默认不限制；题目数据/附件按 MAX_UPLOAD_MB 卡。
                kind = (p.get("kind") or "").strip()
                limit = upload_limit_bytes(kind)
                if limit and total > limit:
                    # 四舍五入后可能都显示成「1.0 GB」，超过一点点时补上精确字节数
                    msg = f"文件 {human_size(total)} 超过上限 {human_size(limit)}"
                    if human_size(total) == human_size(limit):
                        msg += f"（上限 {limit} 字节，本次 {total} 字节）"
                    return self._json({"ok": False, "msg": msg})
                purge_uploads()
                with _UPLOAD_LOCK:
                    mine = [t for t, r in _UPLOADS.items() if r["uid"] == user["uid"]]
                    for old in mine[UPLOAD_MAX_ACTIVE - 1:]:
                        rec = _UPLOADS.pop(old, None)
                        if rec:
                            try:
                                os.unlink(rec["path"])
                            except OSError:
                                pass
                    token = secrets.token_urlsafe(18)
                    dest = upload_dir() / f"{token}.part"
                    rec = {"uid": user["uid"], "path": str(dest), "total": total,
                           "got": 0, "chunks": 0, "ts": time.time()}
                    _UPLOADS[token] = rec
                try:
                    dest.write_bytes(b"")
                except OSError as e:
                    with _UPLOAD_LOCK:
                        _UPLOADS.pop(token, None)
                    return self._json({"ok": False, "msg": f"服务器无法写入临时文件：{e}"})
                return self._json({"ok": True, "token": token, "chunk": CHUNK_SIZE})
            if path == "/upload/chunk":
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                token = (q.get("token") or [""])[0]
                try:
                    idx = int((q.get("index") or ["0"])[0] or 0)
                except ValueError:
                    idx = -1
                self.params()                       # 读掉 body（二进制内容留在 _raw_body）
                body = getattr(self, "_raw_body", b"") or b""
                if not body:
                    return self._json({"ok": False, "msg": "空分片"})
                with _UPLOAD_LOCK:
                    rec = _UPLOADS.get(token)
                    if not rec or rec["uid"] != user["uid"]:
                        return self._json({"ok": False, "msg": "上传凭证无效或已过期"})
                    if rec["chunks"] > 0 and idx == rec["chunks"] - 1:
                        # 浏览器重试：这一片其实已经收过了（上一次响应在路上丢了），
                        # 直接回成功，避免"分片顺序错误"卡死。
                        return self._json({"ok": True, "got": rec["got"],
                                           "chunks": rec["chunks"], "dup": True})
                    if idx != rec["chunks"]:
                        return self._json({"ok": False,
                                           "msg": f"分片顺序错误（期望 {rec['chunks']}，收到 {idx}）"})
                    if rec["got"] + len(body) > rec["total"]:
                        return self._json({"ok": False, "msg": "分片总大小超出申报的文件大小"})
                try:
                    with open(rec["path"], "ab") as f:
                        f.write(body)
                except OSError as e:
                    try:
                        os.truncate(rec["path"], rec["got"])   # 回滚半截写入
                    except OSError:
                        pass
                    return self._json({"ok": False, "msg": f"写入失败：{e}"})
                with _UPLOAD_LOCK:
                    rec["got"] += len(body)
                    rec["chunks"] += 1
                    rec["ts"] = time.time()
                    got, chunks = rec["got"], rec["chunks"]
                return self._json({"ok": True, "got": got, "chunks": chunks})
            if path == "/upload/finish":
                p = self.params()
                token = p.get("token", "") or self._qget("token")
                with _UPLOAD_LOCK:
                    rec = _UPLOADS.get(token)
                    if not rec or rec["uid"] != user["uid"]:
                        return self._json({"ok": False, "msg": "上传凭证无效或已过期"})
                    if rec["got"] != rec["total"]:
                        return self._json({"ok": False,
                                           "msg": f"上传不完整（{rec['got']}/{rec['total']} 字节）"})
                    rec["ts"] = time.time()
                return self._json({"ok": True, "token": token, "size": rec["total"]})
            # /upload/abort
            p = self.params()
            token = p.get("token", "") or self._qget("token")
            with _UPLOAD_LOCK:
                rec = _UPLOADS.pop(token, None) if token else None
            if rec and rec["uid"] == user["uid"]:
                try:
                    os.unlink(rec["path"])
                except OSError:
                    pass
            return self._json({"ok": True})

        # ===================== 题单 POST =====================
        if path == "/list/new":
            if self.need_login(user):
                return
            p = self.params()
            lid, err = core.create_list(user["uid"], user["username"], p.get("title", ""),
                                        p.get("description", ""), p.get("domain", "public"))
            if not lid:
                return self.send(200, page("创建失败", f"<div class='err'>{esc(err)}</div>"
                                           "<div class='card'><a href='/list/new'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/list/{lid}")])

        m = re.fullmatch(r"/list/(\d+)/(edit|delete|add_problem|remove_problem|reorder)", path)
        if m:
            lid, act = int(m.group(1)), m.group(2)
            l = core.get_list(lid)
            if not l:
                return self.send(404, page("404", "<div class='card'>题单不存在</div>", user))
            if self.need_login(user):
                return
            is_owner = (user["uid"] == l["owner_uid"] or core.has_perm(user, "problem"))
            p = self.params()
            if not is_owner:
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            if act == "edit":
                ok, err = core.update_list(lid, p.get("title", ""), p.get("description", ""),
                                           p.get("domain", "public"))
                if not ok:
                    return self.send(200, page("保存失败", f"<div class='err'>{esc(err)}</div>"
                                               f"<div class='card'><a href='/list/{lid}/edit?tab=basic'>返回</a></div>", user))
                return self.send(303, "", headers=[("Location",
                                 f"/list/{lid}/edit?tab=basic&msg=" + urllib.parse.quote("基本信息已保存"))])
            if act == "delete":
                core.delete_list(lid)
                back = self._safe_back(p.get("back"), "/lists")
                sep = "&" if "?" in back else "?"
                return self.send(303, "", headers=[("Location", back + sep + "msg=" +
                                                   urllib.parse.quote("题单已删除"))])
            if act == "reorder":
                order = [x.strip() for x in (p.get("order", "") or "").split(",") if x.strip()]
                n = core.reorder_list_items(lid, order)
                return self.send(303, "", headers=[("Location",
                                 f"/list/{lid}/edit?tab=arrange&msg=" +
                                 urllib.parse.quote(f"顺序已保存（{n} 道题）"))])
            if act == "add_problem":
                raw = (p.get("problem_id", "") or "").strip()
                if not re.fullmatch(r"\d+", raw):
                    return self.send(303, "", headers=[("Location",
                                     f"/list/{lid}/edit?tab=arrange&err=" +
                                     urllib.parse.quote("请输入合法的题号"))])
                pid = int(raw)
                if not self.visible(user, "problem", pid):
                    return self.hidden_404(user, "题目")
                limit = None if core.has_perm(user, "problem") else core.MAX_LIST_ITEMS
                ok, err = core.add_list_problem(lid, pid, p.get("note", ""), limit=limit)
                if not ok:
                    return self.send(303, "", headers=[("Location",
                                     f"/list/{lid}/edit?tab=arrange&err=" + urllib.parse.quote(err))])
                dest = (f"/list/{lid}?tab=problems" if p.get("tab") == "problems"
                        else f"/list/{lid}/edit?tab=arrange")
                sep = "&" if "?" in dest else "?"
                return self.send(303, "", headers=[("Location", dest + sep + "msg=" +
                                                   urllib.parse.quote(f"已添加题目 #{pid}"))])
            # remove_problem
            raw = (p.get("problem_id", "") or "").strip()
            if raw.isdigit():
                core.remove_list_problem(lid, int(raw))
            dest = (f"/list/{lid}?tab=problems" if p.get("tab") == "problems"
                    else f"/list/{lid}/edit?tab=arrange")
            sep = "&" if "?" in dest else "?"
            return self.send(303, "", headers=[("Location", dest + sep + "msg=" +
                                               urllib.parse.quote("已从题单移除"))])

        # ===================== 账号设置 POST =====================
        if path == "/settings/profile":
            if self.need_login(user):
                return
            ok, err = core.set_nickname(user["uid"], self.params().get("nickname", ""))
            msg = "昵称已保存" if ok else err
            key = "msg" if ok else "err"
            return self.send(303, "", headers=[("Location", f"/settings?{key}=" +
                                               urllib.parse.quote(msg))])

        if path == "/settings/username":
            if self.need_login(user):
                return
            p = self.params()
            ok, msg = core.rename_self(user["uid"], p.get("username", "").strip(),
                                       p.get("password", ""))
            key = "msg" if ok else "err"
            return self.send(303, "", headers=[("Location", f"/settings?{key}=" +
                                               urllib.parse.quote(msg))])

        if path == "/settings/password":
            if self.need_login(user):
                return
            p = self.params()
            new, confirm = p.get("new_password", ""), p.get("confirm_password", "")
            if new != confirm:
                return self.send(303, "", headers=[("Location", "/settings?err=" +
                                                   urllib.parse.quote("两次输入的新密码不一致"))])
            ok, err = core.change_password(user["uid"], p.get("old_password", ""), new)
            if not ok:
                return self.send(303, "", headers=[("Location", "/settings?err=" +
                                                   urllib.parse.quote(err))])
            token = core.create_session(user["uid"])
            return self.send(303, "", headers=[
                ("Location", "/settings?msg=" + urllib.parse.quote("密码已修改，其它设备已强制下线")),
                ("Set-Cookie", self._cookie_header(token))])

        # ===================== 题单加入 =====================
        m = re.fullmatch(r"/problem/(\d+)/add_to_list", path)
        if m:
            pid = int(m.group(1))
            if self.need_login(user):
                return
            p = self.params()
            lid = int(p.get("list_id", 0) or 0)
            l = core.get_list(lid)
            if not l or not (user["uid"] == l["owner_uid"] or core.has_perm(user, "problem")):
                return self.send(403, page("403", "<div class='card'>无权修改该题单</div>", user))
            if not self.visible(user, "problem", pid):
                return self.hidden_404(user, "题目")
            limit = None if core.has_perm(user, "problem") else core.MAX_LIST_ITEMS
            ok, err = core.add_list_problem(lid, pid, limit=limit)
            if not ok:
                return self.send(303, "", headers=[("Location", f"/list/{lid}?err=" +
                                                   urllib.parse.quote(err))])
            return self.send(303, "", headers=[("Location", f"/list/{lid}?tab=problems&msg=" +
                                               urllib.parse.quote(f"已加入题单：#{pid}"))])

        # ===================== 专栏文章 POST =====================
        if path == "/articles/new":
            if self.need_login(user):
                return
            p = self.params()
            cat = p.get("category", "personal")
            pid_chk = int(p.get("problem_id", "0") or 0)
            if cat == "solution" and pid_chk > 0 and not core.problem_allow_solution(pid_chk):
                return self.send(200, page("发布失败",
                    "<div class='err'>这道题没有开放题解通道，不能提交题解。</div>"
                    "<div class='card'><a href='/articles/new'>返回</a></div>", user))
            dom = p.get("domain", "public") if core.has_any_perm(user) else "public"
            aid, err = core.create_article(user["uid"], user["username"],
                                           cat, p.get("problem_id", "0"),
                                           p.get("title", ""), p.get("content", ""), domain=dom)
            if not aid:
                return self.send(200, page("发布失败", f"<div class='err'>{esc(err)}</div>"
                                           "<div class='card'><a href='/articles/new'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/article/{aid}")])

        m = re.fullmatch(r"/article/(\d+)/edit", path)
        if m:
            aid = int(m.group(1))
            a = core.get_article(aid)
            if not a:
                return self.send(404, page("404", "<div class='card'>文章不存在</div>", user))
            if self.need_login(user):
                return
            if user["uid"] != a["uid"] and not core.has_any_perm(user):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            p = self.params()
            dom = p.get("domain") if core.has_any_perm(user) else None
            ok, err = core.update_article(aid, p.get("category", "personal"), p.get("problem_id", "0"),
                                          p.get("title", ""), p.get("content", ""), domain=dom)
            if not ok:
                return self.send(200, page("保存失败", f"<div class='err'>{esc(err)}</div>"
                                           f"<div class='card'><a href='/article/{aid}/edit'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/article/{aid}")])

        m = re.fullmatch(r"/article/(\d+)/request_audit", path)
        if m:
            aid = int(m.group(1))
            if self.need_login(user):
                return
            tid, err = core.request_article_audit(aid, user)
            if not tid:
                a = core.get_article(aid)
                back = f"/article/{aid}" if a else "/articles"
                return self.send(200, page("无法申请审核",
                    f"<div class='err'>{esc(err)}</div><div class='card'><a href='{back}'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/ticket/{tid}")])

        m = re.fullmatch(r"/article/(\d+)/delete", path)
        if m:
            aid = int(m.group(1))
            a = core.get_article(aid)
            if not a:
                return self.send(404, page("404", "<div class='card'>文章不存在</div>", user))
            if self.need_login(user):
                return
            if user["uid"] != a["uid"] and not core.has_any_perm(user):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            core.delete_article(aid)
            return self.send(303, "", headers=[("Location", "/articles")])

        # ===================== 工单 POST =====================
        if path == "/tickets/new":
            if self.need_login(user):
                return
            p = self.params()
            # 「专栏/题解审核」工单只能由文章页的「申请审核」按钮生成（带文章编号），
            # 不允许在新建工单里手填类型，避免伪造审核单。
            if p.get("kind", "") == "article":
                return self.send(200, page("提交失败",
                    "<div class='err'>专栏审核工单请在文章页点「申请审核」发起。</div>"
                    "<div class='card'><a href='/articles'>去专栏</a></div>", user))
            tid, err = core.create_ticket(user["uid"], user["username"],
                                          p.get("kind", "consult"), p.get("title", ""), p.get("content", ""),
                                          p.get("problem_id", "0"), p.get("contest_id", "0"),
                                          p.get("perm_target", ""), p.get("perm_action", ""),
                                          p.get("improve_item", ""), mute_days=p.get("mute_days", "7"))
            if not tid:
                return self.send(200, page("提交失败", f"<div class='err'>{esc(err)}</div>"
                                           "<div class='card'><a href='/tickets/new'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/ticket/{tid}")])

        m = re.fullmatch(r"/ticket/(\d+)/reply", path)
        if m:
            tid = int(m.group(1))
            t = core.get_ticket(tid)
            if not t or not core.can_see_ticket(t, user["uid"] if user else None,
                                                core.can_manage_tickets(user)):
                return self.send(404, page("404", "<div class='card'>工单不存在</div>", user))
            if self.need_login(user):
                return
            p = self.params()
            ok, err = core.add_ticket_reply(tid, user["uid"], user["username"], p.get("content", ""),
                                            is_admin=core.can_manage_tickets(user))
            if not ok:
                return self.send(200, page("回复失败", f"<div class='err'>{esc(err)}</div>"
                                           f"<div class='card'><a href='/ticket/{tid}'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/ticket/{tid}")])

        m = re.fullmatch(r"/ticket/(\d+)/status", path)
        if m:
            if not core.can_manage_tickets(user):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            tid = int(m.group(1))
            p = self.params()
            core.set_ticket_status(tid, p.get("status", "open"), actor=user, note=p.get("note", ""))
            return self.send(303, "", headers=[("Location", f"/ticket/{tid}")])

        m = re.fullmatch(r"/ticket/(\d+)/article_audit", path)
        if m:
            if not core.can_manage_tickets(user):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            tid = int(m.group(1))
            t = core.get_ticket(tid)
            if not t or t["kind"] != "article":
                return self.send(404, page("404", "<div class='card'>工单不存在</div>", user))
            aid = int(t["article_id"] or 0)
            p = self.params()
            status = p.get("status", "")
            note = p.get("note", "")
            ok, err, info = core.audit_article_by_ticket(tid, aid, status, user, note)
            if not ok:
                return self.send(200, page("处理失败", f"<div class='err'>{esc(err)}</div>"
                                           f"<div class='card'><a href='/ticket/{tid}'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/ticket/{tid}")])

        m = re.fullmatch(r"/ticket/(\d+)/approve_perm", path)
        if m:
            if not core.can_manage_tickets(user):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            tid = int(m.group(1))
            ok, msg = core.approve_perm_ticket(tid, user)
            if not ok:
                return self.send(200, page("处理失败", f"<div class='err'>{esc(msg)}</div>"
                                           f"<div class='card'><a href='/ticket/{tid}'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/ticket/{tid}")])

        m = re.fullmatch(r"/ticket/(\d+)/make_public", path)
        if m:
            if not core.can_manage_tickets(user):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            tid = int(m.group(1))
            p = self.params()
            cid = int(p.get("contest_id", "0") or 0)
            if cid:
                conn = core.db()
                conn.execute("UPDATE contests SET domain='public' WHERE id=?", (cid,))
                conn.commit()
                conn.close()
                core.add_ticket_reply(tid, user["uid"], user["username"],
                                      f"已通过申请，比赛 #{cid} 已设为公开。", is_admin=True)
                core.set_ticket_status(tid, "done", actor=user, note=f"比赛 #{cid} 已设为公开")
            return self.send(303, "", headers=[("Location", f"/ticket/{tid}")])

        m = re.fullmatch(r"/ticket/(\d+)/approve_deactivate", path)
        if m:
            if not core.has_perm(user, "user"):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            tid = int(m.group(1))
            t = core.get_ticket(tid)
            if not t or t["kind"] != "deactivate":
                return self.send(404, page("404", "<div class='card'>工单不存在</div>", user))
            # 工单由本人发起，等价于自主注销；只打标记，不删除任何数据
            ok, msg = core.ban_user(t["uid"], by_uid=t["uid"], self_ban=True)
            if ok:
                core.add_ticket_reply(tid, user["uid"], user["username"],
                                      "注销申请已批准：账号已封禁，所有信息完整保留，UID 不复用；管理员可随时解封恢复。",
                                      is_admin=True)
                core.set_ticket_status(tid, "done", actor=user, note="注销申请已批准")
            else:
                core.add_ticket_reply(tid, user["uid"], user["username"],
                                      f"处理失败：{msg}", is_admin=True)
            return self.send(303, "", headers=[("Location", f"/ticket/{tid}")])

        # ---------- 讨论区 ----------
        if path == "/discuss/new":
            if self.need_login(user):
                return
            if core.is_muted(user):
                return self.send(200, page("已被禁言",
                                           f"<div class='err'>你当前处于禁言状态（{esc(core.mute_left_text(user))}），"
                                           f"无法发布讨论。</div><div class='card'>"
                                           f"<a href='/tickets/new?kind=perm'>提交权限变更工单申请解除 →</a></div>", user))
            p = self.params()
            if p.get("board", "") == "problem":
                try:
                    pid_check = int(p.get("problem_id", "0") or 0)
                except (TypeError, ValueError):
                    pid_check = 0
                if pid_check <= 0 or not self.visible(user, "problem", pid_check):
                    return self.send(404, page("404",
                        "<div class='card'><h1>题目不存在或不可见</h1></div>", user))
            new_id, err = core.create_post(user["uid"], user["username"], p.get("board", ""),
                                           p.get("problem_id", "0"), p.get("title", ""), p.get("content", ""),
                                           is_admin=core.has_perm(user, "discuss"))
            if not new_id:
                return self.send(200, page("发表失败", f"<div class='err'>{esc(err)}</div>"
                                           "<div class='card'><a href='/discuss/new'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/discuss/{new_id}")])

        m = re.fullmatch(r"/discuss/(\d+)/reply", path)
        if m:
            if self.need_login(user):
                return
            if core.is_muted(user):
                return self.send(200, page("已被禁言",
                                           f"<div class='err'>你当前处于禁言状态（{esc(core.mute_left_text(user))}），"
                                           f"无法回复讨论。</div><div class='card'>"
                                           f"<a href='/tickets/new?kind=perm'>提交权限变更工单申请解除 →</a></div>", user))
            pid = int(m.group(1))
            post = core.get_post(pid)
            if not post:
                return self.send(404, page("404", "<div class='card'>讨论不存在</div>", user))
            if post["board"] == "problem" and not self.visible(user, "problem", post["problem_id"]):
                return self.hidden_404(user, "讨论")
            p = self.params()
            ok, err = core.add_reply(pid, user["uid"], user["username"], p.get("content", ""))
            if not ok:
                return self.send(200, page("回复失败", f"<div class='err'>{esc(err)}</div>"
                                           f"<div class='card'><a href='/discuss/{pid}'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/discuss/{pid}")])

        m = re.fullmatch(r"/discuss/(\d+)/delete", path)
        if m:
            if not core.has_perm(user, "discuss"):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            core.delete_post(int(m.group(1)), actor_uid=user["uid"], actor_name=user["username"])
            return self.send(303, "", headers=[("Location", "/discuss")])

        if path == "/notifications/read_all":
            if user:
                core.mark_notifications_read(user["uid"])
            return self.send(303, "", headers=[("Location", "/notifications")])

        if path == "/login":
            p = self.params()
            u = core.check_login(p.get("username", ""), p.get("password", ""))
            if not u:
                return self.send(200, page("登录", "<div class='err'>用户名 / UID 或密码错误</div><div class='card'><a href='/login'>返回登录</a></div>", None))
            core.record_login(u["uid"], self.client_ip(), self.headers.get("User-Agent", ""))
            token = core.create_session(u["uid"])
            return self.send(303, "", headers=[("Location", "/"),
                                               ("Set-Cookie", self._cookie_header(token))])

        if path == "/register":
            p = self.params()
            uid, err = core.register_user(p.get("username", "").strip(), p.get("password", ""), p.get("nickname", "").strip())
            if not uid:
                return self.send(200, page("注册", f"<div class='err'>{esc(err)}</div><div class='card'><a href='/register'>返回注册</a></div>", None))
            core.record_login(uid, self.client_ip(), self.headers.get("User-Agent", ""))
            token = core.create_session(uid)
            return self.send(303, "", headers=[("Location", "/"),
                                               ("Set-Cookie", self._cookie_header(token))])

        if path == "/api/run":
            # 自测口子一律要求登录，并按用户限速（以前匿名即可编译运行，等于免费算力/DoS 入口）
            if not user:
                return self.send(403, json.dumps({"output": "请登录后再使用自测"}, ensure_ascii=False),
                                 "application/json; charset=utf-8")
            now_ts = time.time()
            with _RUN_LOCK:
                last_ts = _RUN_LAST.get(int(user["uid"]), 0.0)
                if now_ts - last_ts < RUN_MIN_GAP:
                    return self.send(429, json.dumps({"output": "自测过于频繁，请 1 秒后再试"},
                                                     ensure_ascii=False),
                                     "application/json; charset=utf-8")
                _RUN_LAST[int(user["uid"])] = now_ts
            if core.judge_globally_paused():
                return self.send(200, json.dumps({"output": "站点已暂停评测，请稍后再试"},
                                                 ensure_ascii=False),
                                 "application/json; charset=utf-8")
            p = self.params()
            code, lang = p.get("code", ""), p.get("language", p.get("lang", "cpp14"))
            safe, reason = core.check_code_safety(code, lang)
            if not safe:
                return self.send(200, json.dumps({"output": reason}, ensure_ascii=False), "application/json; charset=utf-8")
            inp = p.get("input", "")
            import tempfile as _tf, shutil as _sh, subprocess as _sp
            wd = Path(_tf.mkdtemp(prefix="run_", dir=str(core.RUN_DIR)))
            _job = {"sid": 0, "uid": (user or {}).get("uid", 0),
                    "username": (user or {}).get("username", ""), "kind": "selftest"}
            try:
                ok, msg, run_cmd = core.compile_code(lang, code, wd, job=_job)
                if not ok:
                    _pre = "沙箱异常:\n" if msg.startswith(core.SB_ERR_PREFIX) else "编译错误:\n"
                    return self.send(200, json.dumps({"output": _pre + msg}, ensure_ascii=False), "application/json; charset=utf-8")
                # 快速自测同样进沙箱，避免绕过评测用自测口子提权/读服务器数据
                r = core._sb_run(run_cmd, workdir=wd, stdin_data=inp.encode("utf-8"),
                                 timeout=5, mem_bytes=256 * core.MB,
                                 cpu_seconds=6, writable=True, job=_job, phase="run")
                if getattr(r, "anomalies", None):
                    return self.send(200, json.dumps(
                        {"output": core._sandbox_reject(r.anomalies).detail},
                        ensure_ascii=False), "application/json; charset=utf-8")
                out = core._decode_console(r.stdout)
                if getattr(r, "truncated", False):
                    out += "\n[输出超过 128MB，已截断]"
                if r.stderr:
                    out += "\n[stderr]\n" + core._decode_console(r.stderr)
            except _sp.TimeoutExpired as e:
                _an = getattr(e, "anomalies", None)
                out = core._sandbox_reject(_an).detail if _an else "运行超时（5s）"
            except Exception as e:
                out = "运行错误: " + str(e)
            finally:
                _sh.rmtree(wd, ignore_errors=True)
            return self.send(200, json.dumps({"output": out}, ensure_ascii=False), "application/json; charset=utf-8")

        if path == "/submit":
            if self.need_login(user):
                return
            if self.is_public() and SUBMIT_MIN_GAP > 0:
                conn = core.db()
                last = conn.execute("SELECT created_at FROM submissions WHERE uid=? ORDER BY id DESC LIMIT 1",
                                    (user["uid"],)).fetchone()
                conn.close()
                if last:
                    try:
                        gap = (datetime.now() - datetime.strptime(last["created_at"], "%Y-%m-%d %H:%M:%S")).total_seconds()
                        if gap < SUBMIT_MIN_GAP:
                            return self.send(429, page("提交过快",
                                f"<div class='err'>提交过于频繁，请 {int(SUBMIT_MIN_GAP-gap)+1} 秒后再试</div>", user))
                    except ValueError:
                        pass
            p = self.params()
            pid = int(p.get("problem_id", 0))
            if not self.visible(user, "problem", pid):
                return self.hidden_404(user, "题目")
            chk_cid = int(p.get("contest_id", 0) or 0)
            if chk_cid and not self.visible(user, "contest", chk_cid):
                return self.hidden_404(user, "比赛")
            lang = p.get("language", p.get("lang", "cpp14"))
            code = p.get("code", "")
            conn = core.db()
            c = conn.cursor()
            got = core.read_problem_text(pid)     # 只读配置；测试数据评测时逐个读盘
            if not got or not code.strip():
                conn.close()
                return self.send(400, page("错误", "<div class='card'>题目不存在或代码为空</div>", user))
            cfg = got[2]
            cases = core.get_cases_for_judge(pid, lazy=True)
            if not cases:
                # 只有样例、没有正式测试点：不产生"空评测 AC"的假记录
                conn.close()
                return self.send(400, page("无法评测",
                    '<div class="err">本题还没有测试数据，暂时无法提交评测。</div>'
                    f'<div class="card"><a class="btn grey sm" href="/problem/{pid}">返回题目</a></div>',
                    user, "problems"))
            contest_id = int(p.get("contest_id", 0) or 0)
            vp_sid = 0
            if contest_id:
                ctrow = c.execute("SELECT start_time,end_time FROM contests WHERE id=?", (contest_id,)).fetchone()
                if ctrow:
                    now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    # 赛前/赛后不再产生比赛提交（赛后提交锁定，Hack 阶段榜单固定），转为普通练习提交；
                    # 但比赛结束后处于 VP 窗口内的提交，记在 VP 名下（单独榜单，不影响正式成绩）
                    if not (ctrow["start_time"] <= now_s <= ctrow["end_time"]):
                        vp = core.active_vp(conn, contest_id, user["uid"], now_s)
                        if vp:
                            vp_sid = vp["id"]
                        else:
                            contest_id = 0
            if contest_id and not vp_sid:
                locked = c.execute("""SELECT 1 FROM submissions WHERE contest_id=? AND uid=?
                    AND problem_id=? AND COALESCE(locked,0)=1 LIMIT 1""",
                    (contest_id, user["uid"], pid)).fetchone()
                if locked:
                    conn.close()
                    return self.send(200, page("提交被拒绝",
                        '<div class="err">该题已锁题，本场比赛内不能再提交。</div>'
                        f'<div class="card"><a href="/problem/{pid}?contest={contest_id}">返回题目</a></div>',
                        user, "problems"))
            blocked = core.judge_block_reason(pid, contest_id)
            if blocked:
                conn.close()
                return self.send(200, page("评测已暂停",
                    f'<div class="err">{esc(blocked)}</div>'
                    f'<div class="card"><p class="meta">评测恢复后可以重新提交，本次不会产生提交记录。</p>'
                    f'<a class="btn grey sm" href="/problem/{pid}">返回题目</a></div>',
                    user, "problems"))
            cur = c.execute("""INSERT INTO submissions (uid,username,problem_id,contest_id,language,status,vp)
                VALUES (?,?,?,?,?,'PENDING',?)""", (user["uid"], user["username"], pid, contest_id, lang, vp_sid))
            sid = cur.lastrowid
            conn.commit()
            conn.close()
            result = core.judge(code, lang, cases, cfg.get("scoring", "average"),
                                job={"sid": sid, "uid": user["uid"], "username": user["username"]})
            conn = core.db()
            conn.execute("UPDATE submissions SET status=?,score=?,runtime=?,detail=? WHERE id=?",
                         (result.status, result.score, result.runtime, result.detail, sid))
            conn.commit()
            conn.close()
            core.save_submission_files(user["uid"], user["username"], sid, code, lang, result)
            return self.send(303, "", headers=[("Location", f"/result/{sid}")])

        m = re.fullmatch(r"/problem/(\d+)/edit", path)
        if m:
            pid = int(m.group(1))
            got = core.read_problem_text(pid)     # 只读题面：测试数据可能几十 MB，不能在这里加载
            if not got:
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            if not self.visible(user, "problem", pid):
                return self.hidden_404(user, "题目")
            if not user or (not core.has_perm(user, "problem") and user["uid"] != got[0].get("owner_uid", 0)):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            p = self.params()
            tags_str = core.normalize_tag_string(",".join(getattr(self, "_multi", {}).get("tags", [])))
            meta = {"title": p.get("title", "").strip(), "difficulty": core.normalize_difficulty(p.get("difficulty", "入门")),
                    "tags": tags_str}
            st = {"description": p.get("description", ""), "input_desc": p.get("input_desc", ""),
                  "output_desc": p.get("output_desc", ""), "data_range": p.get("data_range", ""),
                  "background": p.get("background", "")}
            cfg = {"time_limit": int(p.get("time_limit", 1000) or 1000),
                   "memory_limit": int(float(p.get("memory_limit", 256) or 256) * core.MB)}
            limit_err = self._limit_error(user, cfg["time_limit"], cfg["memory_limit"])
            if limit_err:
                return self.send(400, page("错误", f"<div class='err'>{esc(limit_err)}</div>", user))
            # 多组样例：整份替换（空行忽略），正式测试点一个不动（只按文件名平移序号）
            m_in = getattr(self, "_multi", {}).get("sample_in")
            m_out = getattr(self, "_multi", {}).get("sample_out")
            core.update_problem(pid, meta=meta, statement=st, config=cfg)
            if m_in is not None or m_out is not None:
                m_in, m_out = (m_in or [""]), (m_out or [""])
                new_samples = []
                for i in range(max(len(m_in), len(m_out))):
                    si = m_in[i] if i < len(m_in) else ""
                    so = m_out[i] if i < len(m_out) else ""
                    if si.strip() or so.strip():
                        new_samples.append((si, so))
                core.replace_samples(pid, new_samples, time_limit=cfg["time_limit"],
                                     memory_limit=cfg["memory_limit"])
            if core.has_perm(user, "problem") and "domain" in p:
                core.set_problem_domain(pid, p.get("domain", "public"))
            core.set_problem_allow_solution(pid, "allow_solution" in p)
            return self.send(303, "", headers=[("Location", f"/problem/{pid}")])

        m = re.fullmatch(r"/problem/(\d+)/data/(\d+)", path)
        if m:
            pid, idx = int(m.group(1)), int(m.group(2))
            got = core.read_problem_text(pid)
            if not got:
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            if not self.visible(user, "problem", pid):
                return self.hidden_404(user, "题目")
            if not user or (not core.has_perm(user, "problem") and user["uid"] != got[0].get("owner_uid", 0)):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            p = self.params()
            _, cfg = core._load_case_cfg(pid)
            if cfg and idx < len(cfg):
                old = cfg[idx]
                # 只写提交上来的字段：超大文件在页面上是预览（没有 textarea），
                # 这里的 input/output 就是 None，绝不会用预览把真文件覆盖掉
                tl = p.get("time_limit") or old.get("time_limit", 1000)
                ml = p.get("memory_limit")
                ml = int(float(ml) * core.MB) if ml else old.get("memory_limit", 256 * core.MB)
                limit_err = self._limit_error(user, int(tl), int(ml))
                if limit_err:
                    return self.send(400, page("错误", f"<div class='err'>{esc(limit_err)}</div>", user))
                sc = p.get("score")
                core.update_case(pid, idx,
                                 input_text=p.get("input"),
                                 output_text=p.get("output"),
                                 time_limit=int(tl),
                                 memory_limit=int(ml),
                                 score=0 if sc in (None, "") else int(sc))
            return self.send(303, "", headers=[("Location", f"/problem/{pid}/data")])

        m = re.fullmatch(r"/problem/(\d+)/data/add", path)
        if m:
            pid = int(m.group(1))
            got = core.read_problem_text(pid)
            if not got:
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            if not self.visible(user, "problem", pid):
                return self.hidden_404(user, "题目")
            if not user or (not core.has_perm(user, "problem") and user["uid"] != got[0].get("owner_uid", 0)):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            p = self.params()
            cfg = got[2]
            _, tcfg = core._load_case_cfg(pid)
            core.insert_case(pid, len(tcfg or []), p.get("input", ""), p.get("output", ""),
                             is_sample=0,
                             time_limit=cfg.get("time_limit", 1000),
                             memory_limit=cfg.get("memory_limit", 256 * core.MB))
            return self.send(303, "", headers=[("Location", f"/problem/{pid}/data")])

        # ===================== 题目附件（上传 / 删除，仅出题人与管理员） =====================
        m = re.fullmatch(r"/problem/(\d+)/attach/upload", path)
        if m:
            pid = int(m.group(1))
            got = core.read_problem_text(pid)
            if not got:
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            if not self.visible(user, "problem", pid):
                return self.hidden_404(user, "题目")
            owner = (got[0] or {}).get("owner_uid", 0)
            if not user or (not core.has_perm(user, "problem") and user["uid"] != owner):
                return self.send(403, page("403", "<div class='card'>只有出题人或管理员可以上传附件</div>", user))
            p = self.params()
            tok = (p.get("upload_token") or "").strip()
            src_path, data = None, None
            if tok:
                # 大附件走分片：传上来的是临时文件，直接流式拷进去，不读内存
                src_path, up_err = self._take_upload_file(tok, user["uid"])
                if up_err:
                    return self.send(400, page("上传失败", f"<div class='err'>{esc(up_err)}</div>"
                                                          f"<div class='card'><a class='btn grey' href='/problem/{pid}/edit'>返回编辑页</a></div>", user))
                fname = (p.get("upload_name") or "").strip() or "attachment.bin"
            else:
                data = self._parse_upload("attfile")
                fname = ((getattr(self, "_upload_names", None) or {}).get("attfile") or "").strip()
                if not fname:
                    fname = "attachment.bin"
            try:
                ok, msg, _row = core.add_problem_file(pid, fname, data if data is not None else b"",
                                                      note=p.get("note", ""), uid=user["uid"],
                                                      src_path=src_path)
            finally:
                if src_path:
                    try:
                        os.unlink(src_path)
                    except OSError:
                        pass
            return self.send(303, "", headers=[("Location",
                            f"/problem/{pid}/edit?msg=" + urllib.parse.quote(msg))])

        m = re.fullmatch(r"/problem/(\d+)/attach/(\d+)/delete", path)
        if m:
            pid, fid = int(m.group(1)), int(m.group(2))
            got = core.read_problem_text(pid)
            if not got:
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            if not self.visible(user, "problem", pid):
                return self.hidden_404(user, "题目")
            owner = (got[0] or {}).get("owner_uid", 0)
            if not user or (not core.has_perm(user, "problem") and user["uid"] != owner):
                return self.send(403, page("403", "<div class='card'>只有出题人或管理员可以删除附件</div>", user))
            ok, msg = core.delete_problem_file(pid, fid)
            return self.send(303, "", headers=[("Location",
                            f"/problem/{pid}/edit?msg=" + urllib.parse.quote(msg))])

        # 题目创建后仍可上传 zip：覆盖全部正式测试点，样例保留
        m = re.fullmatch(r"/problem/(\d+)/data/upload", path)
        if m:
            pid = int(m.group(1))
            got = core.read_problem_text(pid)
            if not got:
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            if not self.visible(user, "problem", pid):
                return self.hidden_404(user, "题目")
            if not user or (not core.has_perm(user, "problem") and user["uid"] != got[0].get("owner_uid", 0)):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            meta, st, cfg = got
            p = self.params()                   # 读完 body（分片上传时只有一个 token 字段）
            zip_src, zip_data = None, b""
            tok = p.get("upload_token", "")
            if tok:
                # 1GB 级的包必须走「临时文件路径」，读进内存会直接把进程撑爆
                zip_src, up_err = self._take_upload_file(tok, user["uid"])
                if up_err:
                    return self._data_msg(pid, "上传失败：" + up_err)
            else:
                zip_data = self._parse_upload() or b""
            if not zip_src and not zip_data:
                return self._data_msg(pid, "没有收到 zip 文件，请重新选择")
            tl = int(cfg.get("time_limit", 1000) or 1000)
            ml = int(cfg.get("memory_limit", 256 * core.MB) or 256 * core.MB)
            n_samples = core.sample_count(pid)
            # 流式解压落盘：1GB 级别的数据包也不会把内存打满（样例文件原地保留）
            try:
                n_tests, err = core.import_zip_cases(
                    pid, zip_src or zip_data, time_limit=tl, memory_limit=ml,
                    scoring=cfg.get("scoring", "average"),
                    is_admin=core.has_perm(user, "problem"))
            finally:
                if zip_src:
                    try:
                        os.unlink(zip_src)
                    except OSError:
                        pass
            if err:
                return self._data_msg(pid, "上传失败：" + err)
            return self._data_msg(pid, f"已用压缩包覆盖 {n_tests} 个测试点（保留 {n_samples} 组样例）")

        m = re.fullmatch(r"/problem/(\d+)/data/add_sample", path)
        if m:
            pid = int(m.group(1))
            got = core.read_problem_text(pid)
            if not got:
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            if not self.visible(user, "problem", pid):
                return self.hidden_404(user, "题目")
            if not user or (not core.has_perm(user, "problem") and user["uid"] != got[0].get("owner_uid", 0)):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            cfg = got[2]
            p = self.params()
            ip, op = p.get("input", ""), p.get("output", "")
            if not (ip.strip() or op.strip()):
                return self._data_msg(pid, "样例内容为空，没有添加")
            # 插在最后一个样例之后，正式测试点整体后移（只改名，不读内容）
            core.insert_case(pid, core.sample_count(pid), ip, op, is_sample=1,
                             time_limit=cfg.get("time_limit", 1000),
                             memory_limit=cfg.get("memory_limit", 256 * core.MB))
            return self._data_msg(pid, "已添加一组样例")

        m = re.fullmatch(r"/problem/(\d+)/data/(\d+)/delete", path)
        if m:
            pid, idx = int(m.group(1)), int(m.group(2))
            got = core.read_problem_text(pid)
            if not got:
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            if not self.visible(user, "problem", pid):
                return self.hidden_404(user, "题目")
            if not user or (not core.has_perm(user, "problem") and user["uid"] != got[0].get("owner_uid", 0)):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            if core.delete_case(pid, idx, only_sample=True):
                return self._data_msg(pid, "已删除该样例")
            return self._data_msg(pid, "只能删除样例（测试点请直接覆盖上传）")

        if path == "/create_problem":
            if self.need_login(user):
                return
            ok, msg = core.quota_check(user["uid"], "problem")
            if not ok:
                return self.send(403, page("403", f"<div class='err'>{esc(msg)}</div>", user))
            p = self.params()
            title = p.get("title", "").strip()
            if not title:
                return self.send(400, page("错误", "<div class='card'>标题不能为空</div>", user))
            tags_str = core.normalize_tag_string(",".join(getattr(self, "_multi", {}).get("tags", [])))
            # 数据包来源：优先用分片上传拼好的临时文件（浏览器把大 zip 切块传上来），
            # 否则读常规 multipart 单请求上传
            zip_src, zip_data = None, b""
            tok = p.get("upload_token", "")
            if tok:
                zip_src, up_err = self._take_upload_file(tok, user["uid"])
                if up_err:
                    return self.send(400, page("错误", f"<div class='err'>{esc(up_err)}</div>"
                                                         "<div class='card'><a href='/create_problem'>返回重试</a></div>", user))
            elif "multipart/form-data" in self.headers.get("Content-Type", ""):
                zip_data = self._parse_upload() or b""
            tl = int(p.get("time_limit", 1000) or 1000)
            ml = int(float(p.get("memory_limit", 256) or 256) * core.MB)
            scoring = p.get("scoring", "average")
            # 校验限额（普通用户）；zip 里的测试点数量/总量在下面流式导入时再校验
            if not core.has_perm(user, "problem"):
                if tl > 60000:
                    return self.send(400, page("错误", "<div class='err'>单测试点时限不得超过 60s</div>", user))
                if ml > core.GB:
                    return self.send(400, page("错误", "<div class='err'>空间限制不得超过 1GiB</div>", user))
            conn = core.db()
            c = conn.cursor()
            is_admin = core.has_perm(user, "problem")
            owner_uid = user["uid"]
            if is_admin:
                raw_provider = (p.get("provider", "") or "").strip()
                if raw_provider:
                    if raw_provider.isdigit():
                        prow = c.execute("SELECT uid FROM users WHERE uid=?", (int(raw_provider),)).fetchone()
                    else:
                        prow = c.execute("SELECT uid FROM users WHERE username=?", (raw_provider,)).fetchone()
                    if not prow:
                        conn.close()
                        return self.send(400, page("错误",
                            f"<div class='err'>题目提供者不存在：{esc(raw_provider)}</div>"
                            "<div class='card'><a href='/create_problem'>返回重试</a></div>", user))
                    owner_uid = prow["uid"]
            dom = core.normalize_domain(p.get("domain", "public")) if is_admin else "public"
            cur = c.execute("""INSERT INTO problems (owner_uid,title,description,difficulty,tags,time_limit,memory_limit,scoring,domain)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (owner_uid, title, p.get("description", ""), core.normalize_difficulty(p.get("difficulty", "入门")),
                 tags_str, tl, ml, scoring, dom))
            pid = cur.lastrowid
            conn.commit()
            conn.close()
            # 写独立文件夹：样例（支持多组），正式数据从 zip 流式导入
            samples = []
            m_in = getattr(self, "_multi", {}).get("sample_in") or [p.get("sample_in", "")]
            m_out = getattr(self, "_multi", {}).get("sample_out") or [p.get("sample_out", "")]
            for i in range(max(len(m_in), len(m_out))):
                si = m_in[i] if i < len(m_in) else ""
                so = m_out[i] if i < len(m_out) else ""
                if si.strip() or so.strip():
                    samples.append((si, so, tl, ml, 0, 1))
            meta = {"id": pid, "title": title, "difficulty": core.normalize_difficulty(p.get("difficulty", "入门")),
                    "tags": tags_str, "owner_uid": owner_uid}
            statement = {"description": p.get("description", ""), "input_desc": p.get("input_desc", ""),
                         "output_desc": p.get("output_desc", ""), "data_range": p.get("data_range", ""),
                         "background": p.get("background", ""), "hint": p.get("hint", "")}
            config = {"time_limit": tl, "memory_limit": ml, "scoring": scoring}
            core.set_problem_allow_solution(pid, "allow_solution" in p)
            core.write_problem_files(pid, meta, statement, config, samples)
            if zip_src or zip_data:
                try:
                    n_tests, zerr = core.import_zip_cases(
                        pid, zip_src or zip_data, time_limit=tl, memory_limit=ml, scoring=scoring,
                        is_admin=core.has_perm(user, "problem"))
                finally:
                    if zip_src:
                        try:
                            os.unlink(zip_src)
                        except OSError:
                            pass
                if zerr:
                    core.delete_problem(pid)      # 回滚，别留半成品
                    return self.send(400, page("错误", f"<div class='err'>{esc(zerr)}</div>"
                                                       "<div class='card'><a href='/create_problem'>返回重试</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/problem/{pid}")])

        # ===================== 预设标签管理 =====================
        if path == "/tags/add":
            if not core.has_perm(user, "problem"):
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
            p = self.params()
            ok, err = core.add_tag(p.get("name", ""), p.get("color", ""))
            if not ok:
                return self.send(200, page("添加标签失败", f"<div class='err'>{esc(err)}</div>"
                                           "<div class='card'><a href='/tags'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", "/tags")])

        if path == "/tags/delete":
            if not core.has_perm(user, "problem"):
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
            raw = (self.params().get("id", "") or "").strip()
            if raw.isdigit():
                core.delete_tag(int(raw))
            return self.send(303, "", headers=[("Location", "/tags")])

        # ===================== 管理员操作 =====================
        ADMIN_POSTS = ("/admin/delete_problem", "/admin/delete_contest", "/admin/ban_user",
                       "/admin/unban_user", "/admin/rejudge_one", "/admin/rejudge_problem",
                       "/admin/rejudge_contest", "/admin/rejudge_all", "/admin/rejudge_clear",
                       "/admin/set_domain",
                       "/admin/set_perms", "/admin/mute_user", "/admin/unmute_user",
                       "/admin/punish_user", "/admin/unpunish_user", "/admin/sandbox_test",
                       "/admin/sandbox_bench", "/admin/judge_pause", "/admin/judge_stop",
                       "/admin/bulk_user", "/admin/bulk_delete", "/admin/delete_ticket",
                       "/admin/rename_user", "/admin/reset_password",
                       "/admin/ip_ban", "/admin/ip_unban")
        if path in ADMIN_POSTS:
            if self.need_login(user):
                return
            # 各操作映射到具体权限
            _NEED = {"/admin/delete_problem": "problem", "/admin/delete_contest": "contest",
                     "/admin/set_domain": None,  # 根据 kind 再判
                     "/admin/ban_user": "user", "/admin/unban_user": "user",
                     "/admin/mute_user": "user", "/admin/unmute_user": "user",
                     "/admin/punish_user": "user", "/admin/unpunish_user": "user",
                     "/admin/rejudge_one": "rejudge", "/admin/rejudge_problem": "rejudge",
                     "/admin/rejudge_contest": "rejudge", "/admin/rejudge_all": "rejudge",
                     "/admin/rejudge_clear": "rejudge",
                     "/admin/set_perms": "GRANT", "/admin/sandbox_test": "SUPER",
                     "/admin/sandbox_bench": "SUPER", "/admin/ip_ban": "SUPER",
                     "/admin/ip_unban": "SUPER",
                     "/admin/judge_pause": "rejudge", "/admin/judge_stop": "rejudge",
                     "/admin/bulk_user": None, "/admin/bulk_delete": None,
                     "/admin/rename_user": "user", "/admin/reset_password": "user",
                     "/admin/delete_ticket": "ticket"}
            need = _NEED.get(path)
            if need == "SUPER":
                if user["uid"] != 1:
                    return self.send(403, page("403", "<div class='card'><h1>无权限</h1><p>仅超级管理员可分配权限</p></div>", user))
            elif need == "GRANT":
                # 「分配权限」本身可以下放给他人，但被授权者只能分配常规管理权限；
                # backup / grant 两项的授予与撤销仍然只有超级管理员能做（核心层再兜一次）。
                if not (user["uid"] == 1 or core.has_perm(user, "grant")):
                    return self.send(403, page("403", "<div class='card'><h1>无权限</h1>"
                                               "<p>需要「分配权限」权限（可向超级管理员申请）。</p></div>", user))
            elif need is None:
                pass   # set_domain / bulk_user / bulk_delete 在各自分支里按 kind/action 校验
            elif need and not core.has_perm(user, need):
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
            p = self.params()
            msg = ""
            # 操作完回到原来的选项卡（表单里由页面脚本自动带上 tab）
            _tb = (p.get("tab") or "").strip()
            MSGBACK = ("/manage?" + (("tab=" + urllib.parse.quote(_tb) + "&") if _tb else "") + "msg=")

            if path == "/admin/set_domain":
                kind = p.get("kind", "")
                if kind not in ("problem", "contest") or not core.has_perm(user, kind):
                    return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))

            if path == "/admin/set_perms":
                uid = int(p.get("uid", 0))
                if uid == 1:
                    return self.send(303, "", headers=[("Location", MSGBACK +
                                                       urllib.parse.quote("超级管理员权限不可修改"))])
                pd = {k: bool(p.get("p_" + k)) for k, _, _ in core.PERMISSIONS}
                core.set_perms(uid, pd, actor_uid=user["uid"])
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote("已更新用户权限"))])

            if path == "/admin/set_domain":
                kind, ident, d = p.get("kind", ""), p.get("id", ""), p.get("domain", "public")
                if kind not in ("problem", "contest") or not str(ident).isdigit():
                    return self.send(303, "", headers=[("Location", MSGBACK +
                                                       urllib.parse.quote("参数不合法"))])
                nd = (core.set_problem_domain(int(ident), d) if kind == "problem"
                      else core.set_contest_domain(int(ident), d))
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote("已设为「" + core.DOMAIN_LABELS[nd] + "」域"))])

            if path == "/admin/judge_pause":
                scope = p.get("scope", "")
                on = str(p.get("on", "0")) == "1"
                try:
                    target = int(p.get("target", 0) or 0)
                except ValueError:
                    target = 0
                if scope == "global":
                    core.set_judge_global_paused(on)
                    msg = "已暂停全站评测" if on else "已恢复全站评测"
                elif scope == "problem" and target:
                    core.set_problem_judge_paused(target, on)
                    msg = "题目 #%d 评测已%s" % (target, "暂停" if on else "恢复")
                elif scope == "contest" and target:
                    core.set_contest_judge_paused(target, on)
                    msg = "比赛 #%d 评测已%s" % (target, "暂停" if on else "恢复")
                else:
                    msg = "参数不正确"
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg))])

            if path == "/admin/judge_stop":
                try:
                    stop_sid = int(p.get("sid", 0) or 0)
                except ValueError:
                    stop_sid = 0
                if stop_sid > 0:
                    killed = core.cancel_judge(stop_sid)
                    msg = "已停止提交 #%d 的评测（结束 %d 个容器）" % (stop_sid, killed)
                else:
                    killed = core.cancel_all_judges()
                    msg = "已停止全部运行中的评测（结束 %d 个容器）" % killed
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg))])

            if path == "/admin/sandbox_test":
                r = core.sandbox_selftest()
                if r.get("ok"):
                    msg = "沙箱自检通过（%s）：容器内看不到 OJ 数据、无网络、无法提权。" % r.get("backend", "")
                else:
                    msg = "沙箱自检未通过：%s" % (r.get("err") or r.get("out") or "未知原因")[:160]
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg))])

            if path == "/admin/sandbox_bench":
                b = core.sandbox_bench(10)
                msg = ("容器启动开销：平均 %sms（最快 %sms / 最慢 %sms，%d 次）。"
                       "每个测试点都是全新容器，整题评完还会再收尾重建一次，"
                       "这个开销可以直接接受。" % (b.get("avg_ms"), b.get("min_ms"),
                                                    b.get("max_ms"), b.get("rounds")))
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg))])

            if path == "/admin/delete_problem":
                ok, msg = core.delete_problem(int(p.get("pid", 0)))
                return self.send(303, "", headers=[("Location", MSGBACK + urllib.parse.quote(msg))])

            if path == "/admin/delete_contest":
                ok, msg = core.delete_contest(int(p.get("cid", 0)))
                return self.send(303, "", headers=[("Location", MSGBACK + urllib.parse.quote(msg))])

            if path == "/admin/ban_user":
                ok, msg = core.ban_user(int(p.get("uid", 0)), by_uid=user["uid"])
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg or "已封禁该用户"))])

            if path == "/admin/unban_user":
                ok, msg = core.unban_user(int(p.get("uid", 0)))
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg or "已解封该用户"))])

            if path == "/admin/rename_user":
                ok, msg = core.admin_rename_user(int(p.get("uid", 0)), p.get("username", ""))
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg))])

            if path == "/admin/reset_password":
                ok, pwd, who = core.admin_reset_password(int(p.get("uid", 0)), p.get("length", "12"))
                if not ok:
                    return self.send(303, "", headers=[("Location", MSGBACK +
                                                       urllib.parse.quote(who))])
                self_note = ('<div class="warnbox">你重置的是自己的密码，当前登录态已失效 —— '
                             '请记住新密码，下一次跳转后需要重新登录。</div>'
                             if user and int(p.get("uid", 0)) == user["uid"] else "")
                body = f"""<div class="card" style="max-width:640px;margin:36px auto">
<h1>密码已重置</h1>{self_note}
<p>用户 <b>{esc(who)}</b>（UID {int(p.get("uid", 0))}）的新密码：</p>
<p><code id="newPw" style="font-size:17px;letter-spacing:.5px;padding:6px 12px">{esc(pwd)}</code></p>
<p class="meta">这条密码只显示这一次，请转告用户并让他尽快到「设置」里改掉；
该用户在其他设备上的登录态已全部失效。</p>
<div class="btnline"><button class="btn" type="button"
 onclick="ojCopyText(document.getElementById('newPw').textContent, this)">复制密码</button>
<a class="btn grey" href="/manage">返回管理面板</a></div></div>"""
                return self.send(200, page("密码已重置", body, user, "manage"))

            if path == "/admin/bulk_user":
                ids = [x.strip() for x in self._multi.get("uids", []) if x.strip().isdigit()]
                action = p.get("action", "ban")
                if not ids:
                    return self.send(303, "", headers=[("Location", MSGBACK +
                                                       urllib.parse.quote("没有选中任何用户"))])
                if action == "delete":
                    if user["uid"] != 1:
                        return self.send(403, page("403", "<div class='card'><h1>无权限</h1>"
                                                   "<p>彻底删除用户仅超级管理员可用</p></div>", user))
                    okn, fail = 0, []
                    for one in ids:
                        good, msg = core.purge_user(int(one))
                        if good:
                            okn += 1
                        else:
                            fail.append(msg)
                    msg = f"已彻底删除 {okn} 个用户及其全部内容"
                    if fail:
                        msg += "；跳过：" + "；".join(fail[:3])
                elif action == "unban":
                    if not core.has_perm(user, "user"):
                        return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
                    okn = 0
                    for one in ids:
                        good, _ = core.unban_user(int(one))
                        okn += 1 if good else 0
                    msg = f"已解封 {okn} 个用户"
                else:
                    if not core.has_perm(user, "user"):
                        return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
                    okn, fail = core.bulk_ban([int(x) for x in ids], by_uid=user["uid"])
                    msg = f"已封禁 {okn} 个用户"
                    if fail:
                        msg += "；跳过：" + "；".join(fail[:3])
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg))])

            if path == "/admin/bulk_delete":
                kind = p.get("kind", "")
                ids = [x.strip() for x in self._multi.get("ids", []) if x.strip().isdigit()]
                need = {"discussion": "discuss", "ticket": "ticket", "article": "solution",
                        "submission": "submit"}.get(kind)
                if not need:
                    return self.send(303, "", headers=[("Location", MSGBACK +
                                                       urllib.parse.quote("不支持的类型"))])
                if not core.has_perm(user, need):
                    return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
                if not ids:
                    return self.send(303, "", headers=[("Location", MSGBACK +
                                                       urllib.parse.quote("没有选中任何条目"))])
                okn, fail = core.bulk_delete(kind, [int(x) for x in ids],
                                             actor_uid=user["uid"], actor_name=user["username"])
                label = {"discussion": "讨论", "ticket": "工单", "article": "专栏",
                         "submission": "提交"}[kind]
                msg = f"已删除 {okn} 条{label}"
                if fail:
                    msg += "；失败 " + str(len(fail)) + " 条"
                back = self._safe_back(p.get("back"), "/manage")
                if back == "/manage":    # 回管理面板时保留当前选项卡
                    loc = MSGBACK + urllib.parse.quote(msg)
                else:
                    sep = "&" if "?" in back else "?"
                    loc = back + sep + "msg=" + urllib.parse.quote(msg)
                return self.send(303, "", headers=[("Location", loc)])

            if path == "/admin/delete_ticket":
                ok, msg = core.delete_ticket(int(p.get("tid", 0)), actor_name=user["username"])
                back = self._safe_back(p.get("back"), "/tickets")
                if back == "/manage":
                    loc = MSGBACK + urllib.parse.quote(msg or "已删除工单")
                else:
                    sep = "&" if "?" in back else "?"
                    loc = back + sep + "msg=" + urllib.parse.quote(msg or "已删除工单")
                return self.send(303, "", headers=[("Location", loc)])

            if path == "/admin/ip_ban":
                ip, reason = p.get("ip", "").strip(), p.get("reason", "").strip()
                ok, msg = core.ban_ip(ip, reason, by_uid=user["uid"])
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg))])

            if path == "/admin/ip_unban":
                ok, msg = core.unban_ip(p.get("ip", "").strip())
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg))])

            if path == "/admin/mute_user":
                try:
                    days = int(p.get("days", "0") or 0)
                except ValueError:
                    days = 0
                ok, msg = core.mute_user(int(p.get("uid", 0)), days=days,
                                         reason=p.get("reason", ""), by_uid=user["uid"])
                back = self._safe_back(p.get("back"), "/manage")
                body_msg = msg or ("已禁言" if ok else "操作失败")
                if back == "/manage":
                    loc = MSGBACK + urllib.parse.quote(body_msg)
                else:
                    sep = "&" if "?" in back else "?"
                    loc = back + sep + "msg=" + urllib.parse.quote(body_msg)
                return self.send(303, "", headers=[("Location", loc)])

            if path == "/admin/unmute_user":
                ok, msg = core.unmute_user(int(p.get("uid", 0)), by_uid=user["uid"])
                back = self._safe_back(p.get("back"), "/manage")
                body_msg = msg or "已解除禁言"
                if back == "/manage":
                    loc = MSGBACK + urllib.parse.quote(body_msg)
                else:
                    sep = "&" if "?" in back else "?"
                    loc = back + sep + "msg=" + urllib.parse.quote(body_msg)
                return self.send(303, "", headers=[("Location", loc)])

            if path == "/admin/punish_user":
                ok, msg = core.punish_user(int(p.get("uid", 0)), reason=p.get("reason", ""),
                                           credit_delta=p.get("delta", "20"),
                                           by_uid=user["uid"], by_name=user["username"])
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg or ("已处罚" if ok else "操作失败")))])

            if path == "/admin/unpunish_user":
                ok, msg = core.unpunish_user(int(p.get("uid", 0)), by_uid=user["uid"],
                                             by_name=user["username"])
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg or ("已撤销处罚" if ok else "操作失败")))])

            if path == "/admin/rejudge_one":
                ok, status, msg = core.rejudge_one(int(p.get("sid", 0)))
                return self.send(303, "", headers=[("Location", f"/result/{p.get('sid', 0)}")])

            if path == "/admin/rejudge_clear":
                n = cancel_rejudge_jobs()
                return self.send(303, "", headers=[("Location", MSGBACK + urllib.parse.quote(
                    ("已取消 %d 个未完成的重测任务" % n) if n else "没有排队中的重测任务"))])

            if path in ("/admin/rejudge_problem", "/admin/rejudge_contest", "/admin/rejudge_all"):
                # 范围：单题 / 单场 / 全站；全站默认静默（不在页面上把一切刷成「评测中」）
                if path == "/admin/rejudge_problem":
                    kind, target, base_label = "problem", p.get("pid", ""), "题目"
                elif path == "/admin/rejudge_contest":
                    kind, target, base_label = "contest", p.get("cid", ""), "比赛"
                else:
                    kind = (p.get("kind", "") or "").strip()
                    target = (p.get("target", "") or "").strip()
                    base_label = {"problem": "题目", "contest": "比赛", "all": "全站"}.get(kind, "")
                if kind not in ("problem", "contest", "all"):
                    return self.send(303, "", headers=[("Location", MSGBACK +
                                                       urllib.parse.quote("参数不合法"))])
                if kind != "all" and not str(target).isdigit():
                    return self.send(303, "", headers=[("Location", MSGBACK +
                                                       urllib.parse.quote("参数不合法"))])
                status_filter = (p.get("only", "") or "").strip()
                if status_filter not in ("nonac", "ac"):
                    status_filter = ""
                if kind == "all" and path == "/admin/rejudge_all":
                    silent = True
                else:
                    silent = str(p.get("silent", "0")) == "1"
                if kind == "all":
                    label = "全站" + ({"nonac": "（跳过 AC）", "ac": "（仅 AC）"}.get(status_filter, ""))
                else:
                    label = "%s #%s" % (base_label, target)
                tid, n, err = start_rejudge_job(kind, int(target or 0), label,
                                                silent=silent, status_filter=status_filter)
                if err:
                    msg = err
                else:
                    snap = job_snapshot()
                    msg = "已加入重测队列：%s%s 共 %d 条提交（队列中还有 %d 条待处理）" % (
                        label, "（静默）" if silent else "", n, snap["queued"])
                return self.send(303, "", headers=[("Location", MSGBACK + urllib.parse.quote(msg))])

        # ===================== 普通用户：编辑/删除自己的比赛 =====================
        m = re.fullmatch(r"/contest/(\d+)/edit", path)
        if m:
            cid = int(m.group(1))
            if self.need_login(user):
                return
            conn = core.db()
            ct = conn.execute("SELECT owner_uid FROM contests WHERE id=?", (cid,)).fetchone()
            conn.close()
            if not ct:
                return self.send(404, page("404", "<div class='card'>比赛不存在</div>", user))
            if not self.visible(user, "contest", cid):
                return self.hidden_404(user, "比赛")
            if not core.has_perm(user, "contest") and user["uid"] != ct["owner_uid"]:
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
            p = self.params()
            fields = {"title": p.get("title", "").strip(),
                      "description": p.get("description", ""),
                      "start_time": p.get("start_time", ""),
                      "end_time": p.get("end_time", "")}
            fields.update(core.parse_contest_form(p))
            if not core.has_perm(user, "contest"):
                fields["rated"] = 0
                fields["hack_enabled"] = 0
            st_norm = core.normalize_contest_time_strict(fields.get("start_time", ""))
            et_norm = core.normalize_contest_time_strict(fields.get("end_time", ""))
            if not st_norm or not et_norm or st_norm >= et_norm:
                return self.send(400, page("错误",
                    "<div class='err'>比赛开始/结束时间不合法（需为 YYYY-MM-DD HH:MM:SS，且开始早于结束）</div>", user))
            fields["start_time"], fields["end_time"] = st_norm, et_norm
            # 每题满分：按当前赛题顺序对齐写入 problem_scores（ICPC 不使用，值仍保留）
            conn2 = core.db()
            cur_ct = conn2.execute("SELECT problem_ids,problem_scores FROM contests WHERE id=?", (cid,)).fetchone()
            conn2.close()
            if cur_ct:
                pids = [x.strip() for x in str(cur_ct["problem_ids"] or "").split(",") if x.strip()]
                old_scores = core.contest_scores_map(cur_ct)
                mp = {}
                for pid in pids:
                    key = "score_" + pid
                    if key in p:
                        try:
                            mp[pid] = max(0, min(100000, int(float(p[key]))))
                        except (ValueError, TypeError):
                            mp[pid] = old_scores.get(pid, 100)
                    else:
                        mp[pid] = old_scores.get(pid, 100)
                fields["problem_scores"] = core.serialize_scores(pids, mp)
            core.update_contest(cid, fields)  # problem_ids 由 add/remove 接口单独维护
            if core.has_perm(user, "contest") and "domain" in p:
                core.set_contest_domain(cid, p.get("domain", "public"))
            return self.send(303, "", headers=[("Location", f"/contest/{cid}")])

        m = re.fullmatch(r"/contest/(\d+)/add_problem", path)
        if m:
            cid = int(m.group(1))
            if self.need_login(user):
                return
            conn = core.db()
            ct = conn.execute("SELECT owner_uid,domain,problem_ids,problem_scores FROM contests WHERE id=?", (cid,)).fetchone()
            conn.close()
            if not ct:
                return self.send(404, page("404", "<div class='card'>比赛不存在</div>", user))
            if not core.can_see_row(user, ct, "contest"):
                return self.hidden_404(user, "比赛")
            is_admin = core.has_perm(user, "contest")
            if not is_admin and user["uid"] != ct["owner_uid"]:
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
            raw = (self.params().get("problem_id", "") or "").strip()
            err = ""
            if not re.fullmatch(r"\d+", raw):
                err = "只能输入题号（数字）"
            else:
                pid = int(raw)
                conn = core.db()
                pp = conn.execute("SELECT id,domain FROM problems WHERE id=?", (pid,)).fetchone()
                conn.close()
                chosen = [x.strip() for x in ct["problem_ids"].split(",") if x.strip()]
                if not pp or not core.can_see_row(user, pp, "problem"):
                    err = "题目不存在或不可见"
                elif str(pid) in chosen:
                    err = "该题目已在赛题列表中"
                elif not is_admin and len(chosen) >= MAX_CONTEST_PROBLEMS:
                    err = f"普通用户最多添加 {MAX_CONTEST_PROBLEMS} 道赛题"
                else:
                    chosen.append(str(pid))
                    mp = core.contest_scores_map(ct)
                    mp[str(pid)] = 100
                    new_scores = core.serialize_scores(chosen, mp)
                    conn = core.db()
                    conn.execute("UPDATE contests SET problem_ids=?, problem_scores=? WHERE id=?",
                                 (",".join(chosen), new_scores, cid))
                    conn.commit()
                    conn.close()
                    return self.send(303, "", headers=[("Location", f"/contest/{cid}/edit")])
            return self.send(200, page("添加赛题失败", f"<div class='err'>{esc(err)}</div>"
                                       f"<div class='card'><a href='/contest/{cid}/edit'>返回编辑</a></div>", user))

        m = re.fullmatch(r"/contest/(\d+)/remove_problem", path)
        if m:
            cid = int(m.group(1))
            if self.need_login(user):
                return
            conn = core.db()
            ct = conn.execute("SELECT owner_uid,domain,problem_ids,problem_scores FROM contests WHERE id=?", (cid,)).fetchone()
            conn.close()
            if not ct:
                return self.send(404, page("404", "<div class='card'>比赛不存在</div>", user))
            if not core.can_see_row(user, ct, "contest"):
                return self.hidden_404(user, "比赛")
            is_admin = core.has_perm(user, "contest")
            if not is_admin and user["uid"] != ct["owner_uid"]:
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
            p = self.params()  # POST body 只能读一次，后续都用同一个 dict
            raw = (p.get("problem_id", "") or "").strip()
            if re.fullmatch(r"\d+", raw):
                drop = str(int(raw))
                chosen = [x.strip() for x in ct["problem_ids"].split(",") if x.strip() and x.strip() != drop]
                mp = core.contest_scores_map(ct)
                new_scores = core.serialize_scores(chosen, mp)
                conn = core.db()
                conn.execute("UPDATE contests SET problem_ids=?, problem_scores=? WHERE id=?",
                             (",".join(chosen), new_scores, cid))
                conn.commit()
                conn.close()
            back = (p.get("back", "") or "").strip()
            dest = f"/contest/{cid}?tab=problems" if back == "detail" else f"/contest/{cid}/edit"
            return self.send(303, "", headers=[("Location", dest)])

        m = re.fullmatch(r"/contest/(\d+)/delete", path)
        if m:
            cid = int(m.group(1))
            if self.need_login(user):
                return
            conn = core.db()
            ct = conn.execute("SELECT owner_uid,domain FROM contests WHERE id=?", (cid,)).fetchone()
            conn.close()
            if not ct:
                return self.send(404, page("404", "<div class='card'>比赛不存在</div>", user))
            if not core.can_see_row(user, ct, "contest"):
                return self.hidden_404(user, "比赛")
            if not core.has_perm(user, "contest") and user["uid"] != ct["owner_uid"]:
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
            core.delete_contest(cid)
            return self.send(303, "", headers=[("Location", "/contests")])

        m = re.fullmatch(r"/contest/(\d+)/vp", path)
        if m:
            cid = int(m.group(1))
            if self.need_login(user):
                return
            conn = core.db()
            ct = conn.execute("SELECT * FROM contests WHERE id=?", (cid,)).fetchone()
            if not ct or not core.can_see_row(user, ct, "contest"):
                conn.close()
                return self.hidden_404(user, "比赛")
            act = self.params().get("action", "start")
            ok = True
            if act == "stop":
                core.stop_vp(conn, cid, user["uid"])
                msg = "已结束本次 VP"
            elif act == "reset":
                sid, err = core.reset_vp(conn, ct, user)
                ok = bool(sid)
                msg = err or "已重置并重新开始 VP"
            else:
                sid, err = core.start_vp(conn, ct, user)
                ok = bool(sid)
                msg = err or "VP 已开始，计时 %d 分钟" % core.contest_duration_minutes(ct)
            conn.close()
            key = "msg" if ok else "err"
            return self.send(303, "", headers=[("Location", f"/contest/{cid}?tab=vp&{key}=" +
                                               urllib.parse.quote(msg))])

        m = re.fullmatch(r"/contest/(\d+)/rate", path)
        if m:
            cid = int(m.group(1))
            if self.need_login(user):
                return
            # 兼容旧链接：不再需要人工审批，仅触发一次系统自动结算（幂等）
            done = core.auto_settle_ratings()
            msg = ("已自动完成本场 Rating 结算" if cid in done
                   else "Rating 由系统在比赛结束后自动结算，无需手动操作")
            return self.send(303, "", headers=[("Location", f"/contest/{cid}?tab=rank&msg=" +
                                               urllib.parse.quote(msg))])

        m = re.fullmatch(r"/contest/(\d+)/hack_open", path)
        if m:
            cid = int(m.group(1))
            if self.need_login(user):
                return
            if not core.has_perm(user, "contest"):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            conn = core.db()
            ct = conn.execute("SELECT domain FROM contests WHERE id=?", (cid,)).fetchone()
            conn.close()
            if not ct:
                return self.send(404, page("404", "<div class='card'>比赛不存在</div>", user))
            if not core.can_see_row(user, ct, "contest"):
                return self.hidden_404(user, "比赛")
            p = self.params()
            core.set_hack_open(cid, str(p.get("value", "0")) == "1")
            return self.send(303, "", headers=[("Location", f"/contest/{cid}?tab=hack")])

        m = re.fullmatch(r"/contest/(\d+)/hack", path)
        if m:
            cid = int(m.group(1))
            if self.need_login(user):
                return
            conn = core.db()
            ct = conn.execute("SELECT * FROM contests WHERE id=?", (cid,)).fetchone()
            if not ct:
                conn.close()
                return self.send(404, page("404", "<div class='card'>比赛不存在</div>", user))
            if not core.can_see_row(user, ct, "contest"):
                conn.close()
                return self.hidden_404(user, "比赛")
            p = self.params()
            try:
                sid = int(p.get("sid", 0) or 0)
            except (ValueError, TypeError):
                sid = 0
            ok, verdict, msg, delta = core.perform_hack(
                conn, ct, user, sid, p.get("input_data", ""))
            conn.close()
            if ok and verdict == "success":
                box, extra = "flash", f"（+{delta} 分）"
            elif ok:
                box, extra = "err", f"（{delta} 分）"
            else:
                box, extra = "warnbox", ""
            body = (f'<div class="{box}">{esc(msg)}{esc(extra)}</div>'
                    f'<div class="card"><a href="/contest/{cid}?tab=hack">← 返回 Hack 页</a></div>')
            return self.send(200, page("Hack 结果", body, user, "contests"))

        m = re.fullmatch(r"/result/(\d+)/lock", path)
        if m:
            sid = int(m.group(1))
            if self.need_login(user):
                return
            conn = core.db()
            ok, msg = core.lock_submission(conn, sid, user["uid"],
                                           core.has_perm(user, "contest"))
            conn.close()
            flash = (f'<div class="flash">{esc(msg)}</div>' if ok
                     else f'<div class="err">{esc(msg)}</div>')
            return self.send(200, page("锁题", flash +
                                       f'<div class="card"><a href="/result/{sid}">← 返回评测结果</a></div>',
                                       user, "submissions"))

        m = re.fullmatch(r"/user/(\d+)/home", path)
        if m:
            uid = int(m.group(1))
            if self.need_login(user):
                return
            if user["uid"] != uid:
                return self.send(403, page("403", "<div class='card'>无权限编辑他人主页</div>", user))
            p = self.params()
            core.set_home_text(uid, p.get("home_text", ""))
            return self.send(303, "", headers=[("Location", f"/user/{uid}?tab=home")])

        # ===================== 普通用户：申请注销（发工单，不直接封禁） =====================
        if path == "/user/deactivate":
            if self.need_login(user):
                return
            p = self.params()
            if user.get("is_admin"):
                return self.send(403, page("403", "<div class='card'>管理员账号不可注销</div>", user))
            if p.get("confirm_name", "").strip() != user["username"]:
                return self.send(200, page("提交失败", "<div class='err'>用户名不匹配</div>"
                                          "<div class='card'><a href='/user/" + str(user["uid"]) + "'>返回</a></div>", user))
            # 已有未关闭的注销申请时不重复提交，直接跳到该工单
            conn = core.db()
            dup = conn.execute("SELECT id FROM tickets WHERE uid=? AND kind='deactivate' "
                               "AND status NOT IN ('done','closed','rejected')",
                               (user["uid"],)).fetchone()
            conn.close()
            if dup:
                return self.send(303, "", headers=[("Location", f"/ticket/{dup['id']}")])
            reason = (p.get("reason", "") or "").strip() or "本人申请注销账号，请管理员处理。"
            tid, err = core.create_ticket(user["uid"], user["username"], "deactivate",
                                          f"申请注销账号 · UID {user['uid']}", reason)
            if not tid:
                return self.send(200, page("提交失败", f"<div class='err'>{esc(err)}</div>"
                                          "<div class='card'><a href='/user/" + str(user["uid"]) + "'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/ticket/{tid}")])

        if path == "/create_contest":
            if self.need_login(user):
                return
            ok, msg = core.quota_check(user["uid"], "contest")
            if not ok:
                return self.send(403, page("403", f"<div class='err'>{esc(msg)}</div>", user))
            p = self.params()
            title = p.get("title", "").strip()
            if not title:
                return self.send(400, page("错误", "<div class='card'>比赛名称不能为空</div>", user))
            conn = core.db()
            dom = core.normalize_domain(p.get("domain", "hidden")) if core.has_perm(user, "contest") else "hidden"
            rs = core.parse_contest_form(p)
            # rated / Hack 属于竞赛关键开关，只有赛管可以设置；普通用户创建的比赛强制关闭
            if not core.has_perm(user, "contest"):
                rs["rated"] = 0
                rs["hack_enabled"] = 0
            st_norm = core.normalize_contest_time_strict(p.get("start_time", "2026-01-01 00:00:00"))
            et_norm = core.normalize_contest_time_strict(p.get("end_time", "2099-12-31 23:59:59"))
            if not st_norm or not et_norm or st_norm >= et_norm:
                return self.send(400, page("错误",
                    "<div class='err'>比赛开始/结束时间不合法（需为 YYYY-MM-DD HH:MM:SS，且开始早于结束）</div>", user))
            cur = conn.execute("""INSERT INTO contests
                (owner_uid,title,description,start_time,end_time,problem_ids,domain,rule,
                 freeze_time,penalty_min,leduo_decay,leduo_floor,cf_submit_penalty,
                 cf_time_penalty,cf_min_ratio,hack_enabled,hack_success_score,hack_fail_penalty,rated)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (user["uid"], title, p.get("description", ""),
                 st_norm, et_norm,
                 "", dom, rs["rule"],
                 rs["freeze_time"], rs["penalty_min"], rs["leduo_decay"], rs["leduo_floor"],
                 rs["cf_submit_penalty"], rs["cf_time_penalty"], rs["cf_min_ratio"],
                 rs["hack_enabled"], rs["hack_success_score"], rs["hack_fail_penalty"], rs["rated"]))
            cid = cur.lastrowid
            conn.commit()
            conn.close()
            return self.send(303, "", headers=[("Location", f"/contest/{cid}/edit")])

        self.send(404, page("404", "<div class='card'>页面不存在</div>", user))

