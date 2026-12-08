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





class GetSiteRoutesMixin:
    def _get_site(self, path, user, conn, c):
        if path == "/":
            notices = core.list_notices(limit=3)
            notice_html = "".join(
                f"""<div class="post-item"><span class="tag diff-1" style="color:#fff">公告</span>
<a class="post-title" href="/discuss/{p['id']}">{esc(p['title'])}</a>
<div class="meta">{esc(p['created_at'])}</div></div>""" for p in notices)
            posts = self.visible_posts(user, core.list_posts(limit=10), c)
            items = ""
            for p in posts:
                tag = (f'<a href="/problem/{p["problem_id"]}" class="tag">题目 #{p["problem_id"]}</a>'
                       if p["board"] == "problem" else ('<span class="tag diff-1" style="color:#fff">公告</span>'
                       if p["board"] == "notice" else '<span class="tag">学术</span>'))
                items += f"""<div class="post-item">{tag}
<a class="post-title" href="/discuss/{p['id']}">{esc(p['title'])}</a>
<div class="meta">{self.shown(p)} · {esc(p['created_at'])} · 回复 {p['replies']}</div></div>"""
            new_tab = ('<a class="tab" href="/discuss/new">发表讨论</a>' if user else "")
            friends = core.FRIEND_LINKS
            friend_html = "".join(
                f'<a class="tag" href="{esc(l["url"])}" target="_blank" '
                f'rel="noopener noreferrer">{esc(l["name"])}</a>' for l in friends)
            friend_card = ('<div class="card"><h2>友链</h2>'
                           f'<div class="btnline">{friend_html}</div></div>') if friends else ""
            body = f"""<div class="tabs"><a class="tab sel" href="/">最新讨论</a>
<a class="tab" href="/discuss">全部讨论</a>{new_tab}</div>
{('<div class="card"><h2>站务公告</h2>' + notice_html + '</div>') if notices else ''}
<div class="card"><h1>最新讨论</h1>
{items or '<p class="meta">还没有讨论，来发第一条吧。</p>'}</div>
{friend_card}"""
            conn.close()
            return self.send(200, page("首页", body, user, "home"))

        # ---------- 讨论区 ----------
        if path == "/discuss" or path.startswith("/discuss?"):
            q = self.params()
            board = q.get("board", "").strip()
            pid_filter = q.get("problem_id", "").strip()
            if not pid_filter.isdigit():      # 非法题号直接忽略筛选，不抛异常
                pid_filter = ""
            posts = core.list_posts(board if board in ("academic", "problem", "notice") else None,
                                    pid_filter or None, limit=1000000)
            posts = self.visible_posts(user, posts, c)
            posts, pager = self.paginate(posts)
            items = ""
            for p in posts:
                tag = (f'<a href="/problem/{p["problem_id"]}" class="tag">题目 #{p["problem_id"]}</a>'
                       if p["board"] == "problem" else ('<span class="tag diff-1" style="color:#fff">公告</span>'
                       if p["board"] == "notice" else '<span class="tag">学术</span>'))
                items += f"""<div class="post-item">{tag}
<a class="post-title" href="/discuss/{p['id']}">{esc(p['title'])}</a>
<div class="meta">{self.shown(p)} · {esc(p['created_at'])} · 回复 {p['replies']}</div></div>"""
            bsel = "".join(f'<option value="{v}" {"selected" if v==board else ""}>{n}</option>'
                           for v, n in (("", "全部"), ("notice", "站务板"), ("academic", "学术版"), ("problem", "题目版")))
            new_tab = ('<a class="tab" href="/discuss/new">+ 发表讨论</a>' if user else "")
            body = f"""<div class="tabs"><a class="tab sel" href="/discuss">讨论区</a>{new_tab}</div>
<div class="card"><form method="get" action="/discuss" class="row" style="align-items:end">
<div><label>版块</label><select name="board">{bsel}</select></div>
<div><label>题目编号（题目版）</label><input name="problem_id" value="{esc(pid_filter)}" placeholder="如 4"></div>
<div style="flex:0 0 auto"><button class="btn" type="submit">筛选</button><a href="/discuss" class="btn grey">重置</a></div></form></div>
<div class="card">{items or '<p class="meta">暂无讨论</p>'}{pager}</div>"""
            conn.close()
            return self.send(200, page("讨论区", body, user, "discuss"))

        if path == "/discuss/new":
            if self.need_login(user):
                conn.close()
                return
            rows = c.execute("SELECT id,title,domain,owner_uid FROM problems ORDER BY id").fetchall()
            opts = "".join(f'<option value="{r["id"]}">{r["id"]}. {esc(r["title"])}</option>'
                           for r in rows if core.can_see_row(user, r, "problem"))
            notice_opt = '<option value="notice">站务板（发布公告，所有人可见）</option>' if core.has_perm(user, "discuss") else ""
            if core.is_muted(user):
                body = (f'<h1>发表讨论</h1><div class="mutebox"><b>你当前处于禁言状态（{esc(core.mute_left_text(user))}）</b>'
                        f'<br>禁言期间无法发布讨论与回复。如需解除，请提交「权限变更」工单说明情况。</div>'
                        f'<div class="card"><a class="btn" href="/tickets/new?kind=perm">提交权限变更工单</a> '
                        f'<a class="btn grey" href="/discuss">返回讨论区</a></div>')
                conn.close()
                return self.send(200, page("发表讨论", body, user, "discuss"))
            body = f"""<h1>发表讨论</h1>
<div class="card"><form method="post" action="/discuss/new">
<label>版块</label><select name="board" id="boardSel" onchange="document.getElementById('pidRow').style.display=this.value==='problem'?'':'none'">
{notice_opt}<option value="academic">学术版（其他问题）</option><option value="problem">题目版（绑定题号）</option></select>
<div id="pidRow" style="display:none"><label>题目编号</label><select name="problem_id">{opts}</select></div>
<label>标题</label><input name="title" required>
<label>内容（支持 Markdown）</label><textarea name="content" rows="10" placeholder="支持 Markdown；用 @用户名 可以让对方收到通知" required data-md-preview></textarea>
<div style="margin-top:14px"><button class="btn" type="submit">发布</button>
<a href="/discuss" class="btn grey">取消</a></div></form></div>"""
            conn.close()
            return self.send(200, page("发表讨论", body, user, "discuss"))

        m = re.fullmatch(r"/discuss/(\d+)", path)
        if m:
            pid = int(m.group(1))
            post = core.get_post(pid)
            if not post:
                conn.close()
                return self.send(404, page("404", "<div class='card'>讨论不存在</div>", user))
            if post["board"] == "problem" and not self.visible(user, "problem", post["problem_id"]):
                conn.close()
                return self.hidden_404(user, "讨论")
            tag = (f'<a href="/problem/{post["problem_id"]}" class="tag">题目 #{post["problem_id"]}</a>'
                   if post["board"] == "problem" else ('<span class="tag diff-1" style="color:#fff">公告</span>'
                   if post["board"] == "notice" else '<span class="tag">学术</span>'))
            replies = core.list_replies(pid)
            rhtml = "".join(f"""<div class="post-item"><b>{self.shown(r)}</b>
<span class="meta">{esc(r['created_at'])}</span><div class="post-body">{core.md_render(r['content'])}</div></div>"""
                            for r in replies)
            admin_del = (f'<form class="inline" method="post" action="/discuss/{pid}/delete" '
                         f'onsubmit="return confirm(\'删除该讨论？\')"><button class="btn red sm" type="submit">删除</button></form>'
                         if core.has_perm(user, "discuss") else "")
            reply_form = ""
            if user:
                if core.is_muted(user):
                    reply_form = (f'<div class="mutebox">你当前处于禁言状态（{esc(core.mute_left_text(user))}），无法回复讨论。'
                                  f'<a href="/tickets/new?kind=perm">提交权限变更工单申请解除 →</a></div>')
                else:
                    reply_form = (f"""<div class="card"><h3>回复</h3><form method="post" action="/discuss/{pid}/reply">
<textarea name="content" rows="4" placeholder="支持 Markdown，可用 @用户名 通知对方" required data-md-preview></textarea>
<div style="margin-top:10px"><button class="btn" type="submit">回复</button></div></form></div>""")
            body = f"""<div class="tabs"><a class="tab" href="/discuss">← 返回讨论区</a></div>
<div class="card">{tag}<h1>{esc(post['title'])}</h1>
<p class="meta">{self.shown(post)} · {esc(post['created_at'])}</p>
<div class="post-body">{core.md_render(post['content'])}</div><div style="margin-top:12px">{admin_del}</div></div>
{reply_form}
<div class="card"><h2>回复（{len(replies)}）</h2>{rhtml or '<p class="meta">暂无回复</p>'}</div>"""
            conn.close()
            return self.send(200, page(post["title"], body, user, "discuss"))

        if path == "/login":
            if user:
                conn.close()
                return self.send(303, "", headers=[("Location", "/")])
            body = """<div class="card" style="max-width:440px;margin:40px auto"><h1>登录</h1>
<form method="post" action="/login"><label>用户名或 UID</label>
<input name="username" required autofocus placeholder="用户名，或 UID（如 3 / UID 3）">
<p class="meta" style="margin:-4px 0 10px">支持用户名与 UID 两种写法，忘记用户名时可直接用 UID 登录。</p>
<label>密码</label><input name="password" type="password" required>
<div style="margin-top:16px"><button class="btn" type="submit">登录</button>
<a href="/register" class="btn grey">注册</a></div></form></div>"""
            conn.close()
            return self.send(200, page("登录", body, user, ""))

        if path == "/register":
            if user:
                conn.close()
                return self.send(303, "", headers=[("Location", "/")])
            # 公网与内网均开放自助注册（用户要求）
            body = """<div class="card" style="max-width:460px;margin:40px auto"><h1>注册</h1>
<form method="post" action="/register">
<label>用户名</label><input name="username" required pattern="[A-Za-z0-9_.\\-]{2,24}"
  title="只能包含英文字母、数字、下划线、短横线、点，长度 2~24 位">
<p class="meta" style="margin:-4px 0 10px">只能包含英文字母、数字、下划线、短横线、点，长度 2~24 位；不能含中文或 / \\ ? ! 等特殊字符（会影响文件路径）。</p>
<label>昵称</label><input name="nickname" maxlength="24">
<p class="meta" style="margin:-4px 0 10px">可选，显示用，可用中文。留空则与用户名相同。</p>
<label>密码</label><input name="password" type="password" required minlength="6" maxlength="64"
  title="6~64 位，可用字母、数字与 . - ? ! 等特殊字符，不能有空格或中文">
<p class="meta" style="margin:-4px 0 10px">长度 6~64 位，可用英文字母、数字与 <code>. - ? ! @ # $ %</code> 等特殊字符；不能含空格或中文。</p>
<div style="margin-top:16px"><button class="btn" type="submit">注册</button></div></form></div>"""
            conn.close()
            return self.send(200, page("注册", body, user, ""))

        if path == "/logout":
            token = self._token()
            if token:
                core.delete_session(token)
            conn.close()
            return self.send(303, "", headers=[("Location", "/"),
                                               ("Set-Cookie", self._cookie_header("", clear=True))])

        # ===================== 通知 =====================
        if path == "/notifications":
            if self.need_login(user):
                conn.close()
                return
            only = self.params().get("unread", "")
            rows = core.list_notifications(user["uid"], limit=200, unread_only=(only == "1"))
            rows, pager = self.paginate(rows, per_page=30)
            items = ""
            for n in rows:
                unread_cls = "" if n["is_read"] else " unread"
                link = n["link"] or "/notifications"
                body = f'<div class="nbody">{esc(n["body"])}</div>' if n["body"] else ""
                items += (f'<div class="notif{unread_cls}"><div class="dot"></div><div style="flex:1">'
                          f'<a class="ntitle" href="/notifications/{n["id"]}">{esc(n["title"])}</a>'
                          f'{body}<div class="nmeta">{esc(n["created_at"])}'
                          f'{(" · " + esc(n["actor_name"])) if n["actor_name"] else ""}'
                          f'</div></div></div>')
            total_unread = core.unread_count(user["uid"])
            body = f"""<div class="tabs"><a class="tab sel" href="/notifications">通知中心</a>
<a class="tab" href="/notifications?unread=1">只看未读（{total_unread}）</a></div>
<div class="card" style="padding:0">
<div style="display:flex;justify-content:space-between;align-items:center;padding:12px 14px;border-bottom:1px solid #eef2f5">
<b>共 {len(core.list_notifications(user["uid"], limit=1000))} 条通知 · 未读 {total_unread}</b>
<form class="inline" method="post" action="/notifications/read_all">
<button class="btn grey sm" type="submit">全部标为已读</button></form></div>
{items or '<div style="padding:24px" class="meta">还没有通知。被 @ 提及、讨论被删除、工单状态变更、题解审核结果都会在这里提醒你。</div>'}
</div>{pager}
<p class="meta">在讨论、工单、文章中写 <b>@用户名</b> 即可通知对方（用户名需与注册名完全一致）。</p>"""
            conn.close()
            return self.send(200, page("通知", body, user, "notify"))

        m = re.fullmatch(r"/notifications/(\d+)", path)
        if m:
            if self.need_login(user):
                conn.close()
                return
            nid = int(m.group(1))
            n = core.get_notification(nid)
            if not n or n["uid"] != user["uid"]:
                conn.close()
                return self.send(404, page("404", "<div class='card'>通知不存在</div>", user))
            core.mark_notifications_read(user["uid"], nid)
            conn.close()
            return self.send(303, "", headers=[("Location", n["link"] or "/notifications")])

        # ===================== 专栏文章 =====================
        return False
