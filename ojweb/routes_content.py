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





class GetContentRoutesMixin:
    def _get_content(self, path, user, conn, c):
        if path == "/articles" or path.startswith("/articles?"):
            q = self.params()
            cat = q.get("category", "").strip()
            uid_filter = q.get("uid", "").strip()
            # 专栏区只展示「公开域 + 已通过审核」；按作者筛选或管理员查看时可以看到自己的全部文章
            show_all = bool(user and (core.has_any_perm(user)
                                      or (uid_filter.isdigit() and int(uid_filter) == user["uid"])))
            rows = [a for a in core.list_articles(uid=int(uid_filter) if uid_filter.isdigit() else None,
                                                  category=cat if cat in core.ARTICLE_CATEGORY_LABELS else None)
                    if core.article_listable(a, user, show_all=show_all)]
            rows, pager = self.paginate(rows, per_page=20)
            items = ""
            for a in rows:
                label = core.ARTICLE_CATEGORY_LABELS.get(a["category"], a["category"])
                prob = (f' · <a href="/problem/{a["problem_id"]}">题目 #{a["problem_id"]}</a>'
                        if a["category"] == "solution" and a["problem_id"] else "")
                stat = core.article_audit_state(a)
                abadge = ""
                if stat != "approved":
                    cls = {"pending": "t-open", "rejected": "t-rejected"}.get(stat, "t-closed")
                    abadge = (f' <span class="tstat {cls}">{esc(core.AUDIT_LABELS.get(stat, stat))}</span>')
                dom = (a["domain"] if "domain" in a.keys() else "public") or "public"
                if show_all and dom == "hidden":
                    abadge += self.domain_badge(dom)
                items += f"""<div class="card"><h2><a href="/article/{a['id']}">{esc(a['title'])}</a></h2>
<p class="meta">{esc(label)}{prob}{abadge} · <a href="/user/{a['uid']}">{self.shown(a)}</a> · {esc(a['created_at'])}</p>
<div class="desc">{core.md_render(a['content'][:400])}</div></div>"""
            cat_opts = '<option value="">全部分类</option>' + "".join(
                f'<option value="{k}" {"selected" if k==cat else ""}>{esc(v)}</option>'
                for k, v in core.ARTICLE_CATEGORIES)
            body = f"""<h1>专栏</h1>
<div class="tabs"><a class="tab sel" href="/articles">专栏文章</a>
{('<a class="tab" href="/articles/new">+ 写文章</a>' if user else '')}</div>
<div class="rulebox">专栏区只展示<b>已通过审核</b>的公开文章。新文章默认<b>不展示</b>，你可以把
<code>/article/&lt;编号&gt;</code> 链接直接分享给别人阅读；确认内容没问题后点「申请审核」提交工单，
审核通过后才会出现在这里被推荐。</div>
<div class="card"><form method="get" action="/articles" class="row" style="align-items:end">
<div><label>分类</label><select name="category">{cat_opts}</select></div>
<div><label>作者 UID</label><input name="uid" value="{esc(uid_filter)}" placeholder="可选"></div>
<div style="flex:0 0 auto"><button class="btn" type="submit">筛选</button><a href="/articles" class="btn grey">重置</a></div></form></div>
{items or '<div class="card">暂无文章</div>'}{pager}"""
            conn.close()
            return self.send(200, page("专栏", body, user, "articles"))

        if path == "/articles/new":
            if self.need_login(user):
                conn.close()
                return
            qq = self.params()
            pre_pid = qq.get("problem_id", "").strip()
            cat_opts = "".join(
                f'<option value="{k}" {"selected" if (k == "solution" and pre_pid.isdigit()) else ""}>{esc(v)}</option>'
                for k, v in core.ARTICLE_CATEGORIES)
            prob_opts = "".join(
                f'<option value="{r["id"]}" {"selected" if pre_pid.isdigit() and int(pre_pid)==r["id"] else ""}>'
                f'{r["id"]}. {esc(r["title"])}</option>'
                for r in c.execute("""SELECT p.id,p.title,p.domain,p.allow_solution,p.owner_uid FROM problems p
                                      ORDER BY p.id""").fetchall()
                if core.can_see_row(user, r, "problem"))
            # 只有管理员能设域；普通用户发的一律公开
            dom_field = self.domain_select("public") if core.has_any_perm(user) else ""
            body = f"""<h1>写文章</h1>
<div class="card"><form method="post" action="/articles/new">
<label>标题</label><input name="title" required>
<label>分类</label><select name="category" id="catSel" onchange="document.getElementById('pidRow').style.display=this.value==='solution'?'':'none'">{cat_opts}</select>
<div id="pidRow" style="display:{('block' if pre_pid.isdigit() else 'none')}"><label>题目编号（题解必填）</label>
<select name="problem_id" id="problem_id"><option value="0">请选择题目</option>{prob_opts}</select></div>
{dom_field}
<label>内容（支持 Markdown 与 LaTeX）</label><textarea name="content" rows="14" placeholder="支持 Markdown：标题、列表、链接、加粗、公式、代码块等" data-md-preview></textarea>
<p class="meta" style="margin-top:6px">标题与内容均不能为空。代码块加语言标注即可获得 IDE 同款代码框（行号 / 语法高亮 / 复制）：<code>```python</code>、<code>```cpp</code>、<code>```cqq</code> 等；不带标注的代码块保持纯文本。
<br><b>发布后默认不展示在专栏区</b>：你可以直接把链接分享给别人；想被推荐展示，点文章页的「申请审核」提交工单，审核通过后才会出现在专栏区（题解则出现在题目页）。
未开放题解通道的题目不能提交题解。用 <code>@用户名</code> 可以通知其他用户。</p>
<div style="margin-top:14px"><button class="btn" type="submit">发布</button> <a href="/articles" class="btn grey">取消</a></div></form></div>"""
            conn.close()
            return self.send(200, page("写文章", body, user, "articles"))

        m = re.fullmatch(r"/article/(\d+)/edit", path)
        if m:
            aid = int(m.group(1))
            a = core.get_article(aid)
            if not a:
                conn.close()
                return self.send(404, page("404", "<div class='card'>文章不存在</div>", user))
            if self.need_login(user):
                conn.close()
                return
            if user["uid"] != a["uid"] and not core.has_any_perm(user):
                conn.close()
                return self.send(403, page("403", "<div class='card'>只能编辑自己的文章</div>", user))
            cat_opts = "".join(
                f'<option value="{k}" {"selected" if k==a["category"] else ""}>{esc(v)}</option>'
                for k, v in core.ARTICLE_CATEGORIES)
            prob_opts = "".join(
                f'<option value="{r["id"]}" {"selected" if str(r["id"])==str(a["problem_id"]) else ""}>'
                f'{r["id"]}. {esc(r["title"])}</option>'
                for r in c.execute("SELECT id,title,domain,owner_uid FROM problems ORDER BY id").fetchall()
                if core.can_see_row(user, r, "problem"))
            cur_dom = (a["domain"] if "domain" in a.keys() else "public") or "public"
            dom_field = self.domain_select(cur_dom) if core.has_any_perm(user) else ""
            body = f"""<h1>编辑文章 #{aid}</h1>
<div class="card"><form method="post" action="/article/{aid}/edit">
<label>标题</label><input name="title" value="{esc(a['title'])}" required>
<label>分类</label><select name="category" id="catSel" onchange="document.getElementById('pidRow').style.display=this.value==='solution'?'':'none'">{cat_opts}</select>
<div id="pidRow" style="display:{('block' if a['category']=='solution' else 'none')}"><label>题目编号（题解必填）</label>
<select name="problem_id"><option value="0">请选择题目</option>{prob_opts}</select></div>
{dom_field}
<label>内容（支持 Markdown 与 LaTeX）</label><textarea name="content" rows="14" data-md-preview>{esc(a['content'])}</textarea>
<p class="meta" style="margin-top:6px">代码块加语言标注即可获得 IDE 同款代码框（行号 / 语法高亮 / 复制）：<code>```python</code>、<code>```cpp</code>、<code>```cqq</code> 等；不带标注的代码块保持纯文本。
<br><b>改动内容会回到「未审核」状态</b>：改完需要重新点「申请审核」，通过后才会再次出现在专栏区/题目页。</p>
<div style="margin-top:14px"><button class="btn" type="submit">保存修改</button>
<a href="/article/{aid}" class="btn grey">取消</a></div></form></div>"""
            conn.close()
            return self.send(200, page("编辑文章", body, user, "articles"))

        m = re.fullmatch(r"/article/(\d+)", path)
        if m:
            aid = int(m.group(1))
            a = core.get_article(aid)
            if not a:
                conn.close()
                return self.send(404, page("404", "<div class='card'>文章不存在</div>", user))
            if not core.article_can_view(a, user):
                conn.close()
                return self.hidden_404(user, "文章")
            label = core.ARTICLE_CATEGORY_LABELS.get(a["category"], a["category"])
            prob = (f' · <a href="/problem/{a["problem_id"]}">题目 #{a["problem_id"]}</a>'
                    if a["category"] == "solution" and a["problem_id"] else "")
            stat = core.article_audit_state(a)
            dom = (a["domain"] if "domain" in a.keys() else "public") or "public"
            state_cls = {"pending": "t-open", "approved": "t-done", "rejected": "t-rejected"}.get(stat, "t-closed")
            bar = [f'<b>审核状态：</b><span class="tstat {state_cls}">{esc(core.AUDIT_LABELS.get(stat, stat))}</span>']
            if stat == "approved":
                bar.append(' · 已通过审核，展示在' + ('题目页题解区' if a["category"] == "solution" else '专栏区'))
            elif stat == "pending":
                bar.append(' · 已提交审核工单，管理员处理后会通知你')
            elif stat == "rejected":
                bar.append(' · 审核未通过，修改后可重新申请')
            else:
                bar.append(' · 未审核：<b>不会</b>出现在' + ('题目页题解区' if a["category"] == "solution" else '专栏区')
                           + '，可以先把链接分享给别人阅读')
            if a["audit_note"]:
                bar.append(f' · 评语：{esc(a["audit_note"])}')
            if core.has_any_perm(user):
                bar.append(f' · 域：{esc(core.DOMAIN_LABELS.get(dom, dom))}')
            bar.append(f' · 分享链接：<code>/article/{aid}</code>')
            audit_bar = '<div class="rulebox">' + "".join(bar) + '</div>'

            audit_tools = ""
            if stat in ("", "rejected") and user and (user["uid"] == a["uid"] or core.has_any_perm(user)):
                audit_tools = (f'<form method="post" action="/article/{aid}/request_audit" style="margin-top:10px">'
                               f'<button class="btn sm" type="submit">申请审核（提交工单）</button>'
                               f'<span class="meta" style="margin-left:8px">通过后会出现在专栏区并被推荐展示</span>'
                               f'</form>')
            elif stat == "pending":
                atid = core.article_open_audit_ticket(aid)
                if atid:
                    audit_tools = (f'<div style="margin-top:10px" class="meta">审核工单：'
                                   f'<a href="/ticket/{atid}">#{atid}</a>（管理员在工单里处理）</div>')
            tools = ""
            if user and (user["uid"] == a["uid"] or core.has_any_perm(user)):
                tools = f"""<div class="btnline" style="margin-top:12px">
<a class="btn blue sm" href="/article/{aid}/edit">编辑</a>
<form class="inline" method="post" action="/article/{aid}/delete" data-confirm="删除文章《{esc(a['title'])}》？">
<button class="btn red sm" type="submit">删除</button></form></div>"""
            body = f"""<div class="tabs"><a class="tab" href="/articles">专栏文章</a>
<a class="tab" href="/articles?uid={a['uid']}">该作者的文章</a>{tools}</div>
{audit_bar}{audit_tools}
<div class="card"><h1>{esc(a['title'])}</h1>
<p class="meta">{esc(label)}{prob} · <a href="/user/{a['uid']}">{self.shown(a)}</a> · {esc(a['created_at'])}</p>
<div class="desc md-body">{core.md_render(a['content'])}</div></div>"""
            core.bump_article_views(aid)
            conn.close()
            return self.send(200, page(a["title"], body, user, "articles"))

        # ===================== 工单 =====================
        if path == "/tickets" or path.startswith("/tickets?"):
            rows = core.list_tickets(uid=user["uid"] if user else None,
                                     is_admin=core.can_manage_tickets(user))
            q = self.params()
            st_filter = q.get("status", "").strip()
            kd_filter = q.get("kind", "").strip()
            if st_filter:
                rows = [r for r in rows if (r["status"] or "open") == st_filter]
            if kd_filter in core.TICKET_TYPE_LABELS:
                rows = [r for r in rows if (r["kind"] or "") == kd_filter]
            rows, pager = self.paginate(rows, per_page=30)
            items = ""
            for t in rows:
                label = core.TICKET_TYPE_LABELS.get(t["kind"], t["kind"])
                vis = "公开" if core.TICKET_PUBLIC.get(t["kind"]) else "隐藏"
                st = t["status"] or "open"
                rel = ""
                if t["problem_id"]:
                    rel = f' · <a href="/problem/{t["problem_id"]}">题目 #{t["problem_id"]}</a>'
                    if t["kind"] == "problem":
                        imp = t["improve_item"] if "improve_item" in t.keys() else ""
                        rel += f' · {esc(core.PROBLEM_IMPROVE_LABELS.get(imp or "other", "其它题目相关事项"))}'
                elif t["contest_id"]:
                    rel = f' · <a href="/contest/{t["contest_id"]}">比赛 #{t["contest_id"]}</a>'
                items += f"""<div class="card"><h2><a href="/ticket/{t['id']}">{esc(t['title'])}</a></h2>
<p class="meta"><span class="tag">{esc(label)}</span> <span class="tag {'hide' if vis=='隐藏' else ''}">{vis}</span>
 <span class="tstat {core.ticket_status_badge(st)}">{esc(core.ticket_status_label(st))}</span>
 · {self.shown(t)} · {esc(t['created_at'])} · 回复 {t['replies']}{rel}</p></div>"""
            st_opts = '<option value="">全部状态</option>' + "".join(
                f'<option value="{k}" {"selected" if k==st_filter else ""}>{esc(v)}</option>'
                for k, v in core.TICKET_STATUSES)
            muted_note = ""
            if core.is_muted(user):
                muted_note = (f'<div class="mutebox"><b>你当前处于禁言状态（{esc(core.mute_left_text(user))}）</b>'
                              f'：无法发布讨论与普通工单，只能提交「权限变更」工单申请解除。</div>')
            body = f"""<div class="tabs"><a class="tab sel" href="/tickets">工单列表</a>
{('<a class="tab" href="/tickets/new">+ 提交工单</a>' if user else '')}</div>{muted_note}
<div class="card"><form method="get" action="/tickets" class="row" style="align-items:end">
<div><label>状态</label><select name="status">{st_opts}</select></div>
<div style="flex:0 0 auto"><button class="btn" type="submit">筛选</button><a href="/tickets" class="btn grey">重置</a></div></form></div>
<p class="meta" style="margin-bottom:12px">一般咨询、建议/反馈、题目完善公开可见；申请题解、申请比赛、权限变更、申请注销仅本人与工单管理员可见。
「题目完善」工单需选择相关题号与完善事项，用于题面修缮、要求配置/加强数据、要求配置/加强交互逻辑或 SPJ 等题目相关事项；「申请比赛」工单只关联比赛。
状态含义：<b>待处理</b> 刚提交 · <b>处理中</b> 已有人跟进 · <b>已完成</b> 处理完毕关闭 · <b>已关闭</b> 无意义/不再处理 · <b>已驳回</b> 申请未通过。</p>
{items or '<div class="card">暂无工单</div>'}{pager}"""
            conn.close()
            return self.send(200, page("工单", body, user, "tickets"))

        if path == "/tickets/new":
            if self.need_login(user):
                conn.close()
                return
            muted = core.is_muted(user)
            q = self.params()
            preselect = q.get("kind", "").strip()
            preselect_pid = q.get("problem_id", "").strip()
            types = [t for t in core.TICKET_TYPES
                     if (not muted or t[0] == "perm") and t[0] != "article"]
            if muted:
                preselect = "perm"
            type_opts = "".join(
                f'<option value="{k}" {"selected" if k == preselect else ""}>'
                f'{esc(v)}（{"公开" if pub else "隐藏"}）</option>'
                for k, v, pub in types)
            prob_opts = "".join(
                f'<option value="{r["id"]}" {"selected" if str(r["id"]) == preselect_pid else ""}>'
                f'{r["id"]}. {esc(r["title"])}</option>'
                for r in c.execute("SELECT id,title,domain,owner_uid FROM problems ORDER BY id").fetchall()
                if core.can_see_row(user, r, "problem"))
            ct_opts = "".join(f'<option value="{r["id"]}">{r["id"]}. {esc(r["title"])}</option>'
                              for r in c.execute("SELECT id,title,domain,owner_uid FROM contests ORDER BY id DESC").fetchall()
                              if core.can_see_row(user, r, "contest"))
            improve_opts = "".join(f'<option value="{k}">{esc(v)}</option>'
                                   for k, v in core.PROBLEM_IMPROVE_ITEMS)
            perm_opts = "".join(
                f'<option value="{k}" {"selected" if (muted and k == "mute") else ""}>{esc(lbl)}</option>'
                for k, lbl in core.PERM_TARGETS)
            mute_box = ""
            unfinished = core.unfinished_ticket_count(user["uid"]) if muted else 0
            if muted:
                mute_box = (f'<div class="mutebox"><b>你已被禁言（{esc(core.mute_left_text(user))}）</b><br>'
                            f'禁言期间无法发布讨论与普通工单，只能在下方提交「权限变更」工单申请解除禁言；'
                            f'并且同时只能有一个处理中的工单。'
                            + (f'<br>当前已有 {unfinished} 个处理中的工单，请等待处理完毕后再提交。'
                               if unfinished else "") + '</div>')
            body = f"""<h1>提交工单</h1>{mute_box}
<div class="card"><form method="post" action="/tickets/new">
<label>工单类型</label><select name="kind" id="kindSel" onchange="ticketKind(this.value)">{type_opts}</select>
<div id="permRow" style="display:none"><div class="row">
<div><label>申请项</label><select name="perm_target" id="permTarget" onchange="ticketKind(document.getElementById('kindSel').value)">{perm_opts}</select></div>
<div><label>申请 / 申请解除</label><select name="perm_action" id="permAction" onchange="ticketKind(document.getElementById('kindSel').value)">
<option value="grant" {'selected' if not muted else ''}>申请获得</option>
<option value="revoke" {'selected' if muted else ''}>申请解除</option></select></div></div>
<div id="muteDayRow" style="display:none">
<label>自请禁言天数（1~30，0 为永久）</label><input name="mute_days" type="number" min="0" max="30" value="7">
<p class="meta">仅用于自己申请禁言；管理员批准后生效。想提前结束仍可提交「禁言状态 + 申请解除」。</p></div>
<p class="meta">申请管理权限：选对应权限项 +「申请获得」；撤销已有权限：选「申请解除」；
<b>自己申请禁言</b>：选「禁言状态」+「申请获得」并填天数；被禁言后申请解除：选「禁言状态」+「申请解除」，不需要申请任何管理权限。</p></div>
<div id="probRow" style="display:none">
<label>相关题目</label><select name="problem_id" id="problem_id"><option value="0">不指定</option>{prob_opts}</select>
<p class="meta">「题目完善」与「申请/撤销题解」需选择相关题目，其中<b>题目完善必须选择</b>。</p></div>
<div id="ctRow" style="display:none">
<label>相关比赛</label><select name="contest_id" id="contest_id"><option value="0">不指定</option>{ct_opts}</select>
<p class="meta">申请比赛公开时请指定对应比赛，管理员可在工单内一键设为公开。</p></div>
<div id="improveRow" style="display:none">
<label>完善事项</label><select name="improve_item" id="improve_item">{improve_opts}</select>
<p class="meta">适用于题面修缮、要求配置 / 加强数据、要求配置 / 加强交互逻辑或 SPJ，以及其它题目相关事项；具体说明请写在下方内容里。</p></div>
<label>标题</label><input name="title" required>
<label>内容（支持 Markdown 与 LaTeX）</label><textarea name="content" id="content" rows="12" placeholder="请描述清楚你的问题或申请内容" data-md-preview></textarea>
<p class="meta" style="margin-top:6px">标题与内容均不能为空。用 <b>@用户名</b> 可以让对方收到通知。</p>
<div style="margin-top:14px"><button class="btn" type="submit">提交</button> <a href="/tickets" class="btn grey">取消</a></div></form></div>
<script>
function ticketKind(v){{
  var isProb=(v==='solution'||v==='problem'), isCt=(v==='contest'),
      isImp=(v==='problem'), isPerm=(v==='perm');
  document.getElementById('probRow').style.display=isProb?'':'none';
  document.getElementById('ctRow').style.display=isCt?'':'none';
  document.getElementById('improveRow').style.display=isImp?'':'none';
  document.getElementById('permRow').style.display=isPerm?'':'none';
  var mu = isPerm && document.getElementById('permTarget').value==='mute'
    && document.getElementById('permAction').value==='grant';
  document.getElementById('muteDayRow').style.display=mu?'':'none';
  document.querySelector('[name="mute_days"]').disabled=!mu;
  // 隐藏的关联项一并禁用，避免误提交：申请比赛工单不再携带「相关题目」字段
  document.getElementById('problem_id').disabled=!isProb;
  document.getElementById('contest_id').disabled=!isCt;
  document.getElementById('improve_item').disabled=!isImp;
  document.getElementById('content').placeholder=isImp
    ?'请描述需要完善的内容：例如题面表述勘误、数据范围/测试点需要加强、需要配置交互题或 SPJ 等，越具体越好'
    :'请描述清楚你的问题或申请内容';
}}
ticketKind(document.getElementById('kindSel').value);
</script>"""
            conn.close()
            return self.send(200, page("提交工单", body, user, "tickets"))

        m = re.fullmatch(r"/ticket/(\d+)", path)
        if m:
            tid = int(m.group(1))
            t = core.get_ticket(tid)
            if not t:
                conn.close()
                return self.send(404, page("404", "<div class='card'>工单不存在</div>", user))
            is_admin = core.can_manage_tickets(user)
            if not core.can_see_ticket(t, user["uid"] if user else None, is_admin):
                conn.close()
                return self.hidden_404(user, "工单")
            label = core.TICKET_TYPE_LABELS.get(t["kind"], t["kind"])
            vis = "公开" if core.TICKET_PUBLIC.get(t["kind"]) else "隐藏"
            st = t["status"] or "open"
            replies_html = ""
            for r in core.list_ticket_replies(tid):
                replies_html += f"""<div class="post-item"><p class="meta">{self.shown(r)} · {esc(r['created_at'])}</p>
<div class="post-body">{core.md_render(r['content'])}</div></div>"""
            reply_box = ""
            if user:
                reply_box = f"""<div class="card"><h3>回复工单</h3><form method="post" action="/ticket/{tid}/reply">
<textarea name="content" rows="6" placeholder="支持 Markdown，可用 @用户名 通知对方" required data-md-preview></textarea>
<div style="margin-top:10px"><button class="btn" type="submit">回复</button></div></form></div>"""
            perm_info = ""
            if t["kind"] == "perm":
                act = {"grant": "申请获得", "revoke": "申请解除", "unmute": "申请解除"}.get(
                    (t["perm_action"] or "grant"), "申请获得")
                target = dict(core.PERM_TARGETS).get((t["perm_target"] or ""), "（未指定）")
                extra = ""
                if (t["perm_target"] or "") == "mute" and (t["perm_action"] or "") == "grant":
                    md = int(t["mute_days"] or 0)
                    extra = f'，期限 {"永久" if md <= 0 else str(md) + " 天"}'
                perm_info = (f'<div class="rulebox"><b>权限变更申请：</b>{esc(act)} · '
                             f'申请项 {esc(target)}{esc(extra)}</div>')
            rel_info = ""
            pid_rel = int(t["problem_id"] or 0)
            cid_rel = int(t["contest_id"] or 0)
            if pid_rel:
                prow = c.execute("SELECT title,domain,owner_uid FROM problems WHERE id=?", (pid_rel,)).fetchone()
                ptitle = (esc(prow["title"]) if prow and core.can_see_row(user, prow, "problem")
                          else "（题目不可见或已删除）")
                rel_info += (f'<div class="rulebox"><b>相关题目：</b>'
                             f'<a href="/problem/{pid_rel}">#{pid_rel} {ptitle}</a>')
                if t["kind"] == "problem":
                    imp = t["improve_item"] if "improve_item" in t.keys() else ""
                    rel_info += (f' · <b>完善事项：</b>'
                                 f'{esc(core.PROBLEM_IMPROVE_LABELS.get(imp or "other", "其它题目相关事项"))}')
                rel_info += "</div>"
            aid_rel = int(t["article_id"] or 0) if "article_id" in t.keys() else 0
            if aid_rel:
                arow = core.get_article(aid_rel)
                if arow:
                    astat = core.article_audit_state(arow)
                    rel_info += (f'<div class="rulebox"><b>相关文章：</b>'
                                 f'<a href="/article/{aid_rel}">#{aid_rel} {esc(arow["title"])}</a>'
                                 f' · 当前状态 {esc(core.AUDIT_LABELS.get(astat, astat))}</div>')
                else:
                    rel_info += ('<div class="rulebox"><b>相关文章：</b>（文章已删除）</div>')
            if cid_rel:
                crow = c.execute("SELECT title,domain,owner_uid FROM contests WHERE id=?", (cid_rel,)).fetchone()
                ctitle = (esc(crow["title"]) if crow and core.can_see_row(user, crow, "contest")
                          else "（比赛不可见或已删除）")
                rel_info += (f'<div class="rulebox"><b>相关比赛：</b>'
                             f'<a href="/contest/{cid_rel}">#{cid_rel} {ctitle}</a></div>')
            admin_box = ""
            if is_admin:
                opts = "".join(f'<option value="{k}" {"selected" if k == st else ""}>{esc(v)}</option>'
                               for k, v in core.TICKET_STATUSES)
                admin_box = f"""<div class="card"><h3>工单管理</h3>
<form method="post" action="/ticket/{tid}/status" class="row" style="align-items:end">
<div><label>状态</label><select name="status">{opts}</select></div>
<div><label>备注（会通知发起人）</label><input name="note" placeholder="可留空"></div>
<div style="flex:0 0 auto"><button class="btn sm" type="submit">保存状态</button></div></form>
<div class="btnline" style="margin-top:10px">"""
                if t["kind"] == "contest" and t["contest_id"]:
                    admin_box += f"""<form class="inline" method="post" action="/ticket/{tid}/make_public" onsubmit="return confirm('将比赛 #{t['contest_id']} 设为公开？')">
<input type="hidden" name="contest_id" value="{t['contest_id']}"><button class="btn blue sm" type="submit">通过：设为公开</button></form>"""
                if t["kind"] == "perm":
                    admin_box += f"""<form class="inline" method="post" action="/ticket/{tid}/approve_perm" onsubmit="return confirm('按申请内容执行权限变更？')">
<button class="btn sm" type="submit">批准：执行权限变更</button></form>"""
                if t["kind"] == "article" and aid_rel:
                    admin_box += f"""<form method="post" action="/ticket/{tid}/article_audit" class="row" style="align-items:end;margin-top:8px">
<div><label>审核意见（驳回时必填，会通知作者）</label><input name="note" placeholder="可留空"></div>
<div style="flex:0 0 auto"><button class="btn sm" type="submit" name="status" value="approved">通过：推荐展示</button>
<button class="btn red sm" type="submit" name="status" value="rejected">驳回</button></div></form>"""
                if t["kind"] == "deactivate" and core.has_perm(user, "user"):
                    admin_box += f"""<form class="inline" method="post" action="/ticket/{tid}/approve_deactivate" onsubmit="return confirm('批准注销并封禁该账号？仅打标记、不删除任何信息，之后可解封。')">
<button class="btn red sm" type="submit">批准：封禁账号</button></form>"""
                if t["uid"] != 1:
                    admin_box += f"""<form class="inline" method="post" action="/admin/mute_user" onsubmit="return confirm('禁言该用户？禁言期间不能发讨论与普通工单。')">
<input type="hidden" name="uid" value="{t['uid']}"><input type="hidden" name="back" value="/ticket/{tid}">
<input type="hidden" name="days" value="7"><button class="btn orange sm" type="submit">禁言 7 天</button></form>"""
                admin_box += f"""<form class="inline" method="post" action="/admin/delete_ticket"
  onsubmit="return confirm('删除工单 #{tid}？工单与其全部回复都会被删除，且不可恢复。')">
<input type="hidden" name="tid" value="{tid}"><input type="hidden" name="back" value="/manage">
<button class="btn red sm" type="submit">删除工单</button></form>"""
                admin_box += "</div></div>"
            body = f"""<div class="tabs"><a class="tab sel" href="/ticket/{tid}">工单 #{tid}</a>
<a class="tab" href="/tickets">返回列表</a></div>
<div class="card"><h1>{esc(t['title'])}</h1>
<p class="meta"><span class="tag">{esc(label)}</span> <span class="tag {'hide' if vis=='隐藏' else ''}">{vis}</span>
 <span class="tstat {core.ticket_status_badge(st)}">{esc(core.ticket_status_label(st))}</span>
 · <a href="/user/{t['uid']}">{self.shown(t)}</a> · {esc(t['created_at'])}</p>
{perm_info}{rel_info}<div class="post-body">{core.md_render(t['content'])}</div></div>
{admin_box}<div class="card"><h2>回复</h2>{replies_html or '<p class="meta">暂无回复</p>'}</div>{reply_box}"""
            conn.close()
            return self.send(200, page(t["title"], body, user, "tickets"))

        # ===================== 题单 =====================
        if path == "/guzhi" or path.startswith("/guzhi?"):
            core.refresh_all_guzhi_async()
            rows = core.guzhi_rank(100)
            trs = ""
            for i, r in enumerate(rows, 1):
                d = core.ensure_guzhi(r["uid"]) or {}
                items = d.get("items") or {}
                lv = core.guzhi_level(int(r["guzhi"] or 0))
                mini = " ".join(
                    f'<span class="gz-legend">{esc(lab[:2])} {int(items.get(k, 0))}</span>'
                    for k, lab, _ in core.GUZHI_ITEMS)
                trs += (f'<tr><td>{i}</td><td><a href="/user/{r["uid"]}">{self.shown(r)}</a></td>'
                        f'<td><b class="{lv["class"]}">{int(r["guzhi"] or 0)}</b> '
                        f'<span class="gz-legend">{esc(lv["name"])}</span></td><td>{mini}</td></tr>')
            body = f"""<h1>用户估值（咕值）榜</h1>
<div class="card"><div class="rulebox">参照洛谷「咕值」：由 <b>基础信用 / 社区贡献 / 比赛情况 / 练习情况 / 获得成就</b>
五项组成，每项 0~100，总分 0~500。用户名颜色按总分划分：
<span class="gz-gray">灰名 0~99</span> · <span class="gz-blue">蓝名 100~119</span> ·
<span class="gz-green">绿名 120~169</span> · <span class="gz-orange">橙名 170~229</span> ·
<span class="gz-red">红名 230~500</span>。正常情况下每周重算一次，打开本页会刷新全站数据；
账号被封禁、被禁言、长期不活跃都会影响对应分项。
被处罚的作弊者固定显示 <span class="name-cheater">棕名</span>，拥有任一管理权限的用户固定显示
<span class="name-admin">紫名</span>，两者优先于估值颜色。</div></div>
<div class="card"><table><tr><th>#</th><th>用户</th><th>估值</th><th>分项</th></tr>
{trs or '<tr><td colspan="4">暂无用户</td></tr>'}</table></div>"""
            conn.close()
            return self.send(200, page("估值榜", body, user, "guzhi"))

        if path == "/lists" or path.startswith("/lists?"):
            scope = self.params().get("scope", "").strip()
            owner = int(scope) if scope.isdigit() else None
            rows = core.list_lists(owner_uid=owner, viewer=user)
            rows, pager = self.paginate(rows, per_page=12)
            passed = core.user_ac_pids(user["uid"]) if user else set()
            cards = ""
            for l in rows:
                items = [i for i in core.list_items(l["id"])
                         if i["title"] and core.can_see_row(user, i, "problem")]
                done = sum(1 for i in items if i["problem_id"] in passed)
                total = len(items)
                pct = int(done * 100 / total) if total else 0
                prog = (f'<div class="prog"><i style="width:{pct}%"></i></div>'
                        f'<div class="prog-txt">已通过 {done}/{total} 题</div>') if user else ""
                dom = (f' <span class="tag hide">隐藏</span>'
                       if l["domain"] == "hidden" and core.has_perm(user, "problem") else "")
                cards += f"""<div class="list-card"><h2><a href="/list/{l['id']}">{esc(l['title'])}</a>{dom}</h2>
<p class="meta">{esc(l['owner_name'])} · {total} 道题 · 更新于 {esc(l['updated_at'])}</p>
<div class="desc">{esc(core.text_excerpt(l['description'], 20))}</div>{prog}</div>"""
            mine = (f'<a class="tab" href="/lists?scope={user["uid"]}">我的题单</a>' if user else "")
            if user:
                mine += '<a class="tab" href="/list/new">+ 新建题单</a>'
            body = f"""<div class="tabs"><a class="tab sel" href="/lists">题单广场</a>{mine}</div>
<div class="warnbox">题单是自由组合的练习清单：可以按专题、难度或自己的学习计划整理题目。登录后会显示每份题单的完成进度。</div>
{cards or '<div class="card">暂无题单，来创建第一份吧。</div>'}{pager}"""
            conn.close()
            return self.send(200, page("题单", body, user, "lists"))

        if path == "/list/new":
            if self.need_login(user):
                conn.close()
                return
            body = f"""<h1>新建题单</h1><div class="card"><form method="post" action="/list/new">
<label>题单标题</label><input name="title" required placeholder="如：基础 DP 二十题">
<label>说明（支持 Markdown）</label><textarea name="description" rows="6" placeholder="这份题单的用途、推荐顺序等" data-md-preview></textarea>
<label>可见性</label><select name="domain">
<option value="public">公开（所有人可见）</option><option value="hidden">隐藏（仅自己与管理员可见）</option></select>
<p class="meta" style="margin-top:6px">创建后可在题单页用题号逐题添加。</p>
<div style="margin-top:14px"><button class="btn" type="submit">创建</button>
<a href="/lists" class="btn grey">取消</a></div></form></div>"""
            conn.close()
            return self.send(200, page("新建题单", body, user, "lists"))

        m = re.fullmatch(r"/list/(\d+)/edit", path)
        if m:
            lid = int(m.group(1))
            l = core.get_list(lid)
            if not l:
                conn.close()
                return self.send(404, page("404", "<div class='card'>题单不存在</div>", user))
            if not user or not (user["uid"] == l["owner_uid"] or core.has_perm(user, "problem")):
                conn.close()
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            q = self.params()
            tab = q.get("tab", "basic")
            if tab not in ("basic", "arrange"):
                tab = "basic"
            flash = ""
            if q.get("msg"):
                flash = f'<div class="flash">{esc(q["msg"])}</div>'
            if q.get("err"):
                flash = f'<div class="err">{esc(q["err"])}</div>'
            sel_pub = "selected" if l["domain"] != "hidden" else ""
            sel_hid = "selected" if l["domain"] == "hidden" else ""
            tab_bar = f"""<div class="tabs">
<a class="tab {'sel' if tab == 'basic' else ''}" href="/list/{lid}/edit?tab=basic">基本信息</a>
<a class="tab {'sel' if tab == 'arrange' else ''}" href="/list/{lid}/edit?tab=arrange">题目编排</a>
<a class="tab" href="/list/{lid}">返回题单</a></div>"""

            if tab == "basic":
                body = tab_bar + flash + f"""<h1>编辑题单 · 基本信息</h1>
<div class="card"><form method="post" action="/list/{lid}/edit">
<input type="hidden" name="tab" value="basic">
<label>题单标题</label><input name="title" value="{esc(l['title'])}" required>
<label>说明（支持 Markdown）</label><textarea name="description" rows="8" data-md-preview>{esc(l['description'] or '')}</textarea>
<label>可见性</label><select name="domain">
<option value="public" {sel_pub}>公开（所有人可见）</option>
<option value="hidden" {sel_hid}>隐藏（仅自己与管理员可见）</option></select>
<div style="margin-top:14px"><button class="btn" type="submit">保存</button>
<a href="/list/{lid}/edit?tab=arrange" class="btn grey">下一步：题目编排 →</a></div></form></div>"""
            else:
                items = [i for i in core.list_items(lid)
                         if i["title"] and core.can_see_row(user, i, "problem")]
                limited = not core.has_perm(user, "problem")
                cap = core.MAX_LIST_ITEMS
                rows_html, rms = "", ""
                order = []
                for idx, i in enumerate(items, 1):
                    pid_i = i["problem_id"]
                    order.append(str(pid_i))
                    rows_html += f"""<div class="arrange-item" draggable="true" data-pid="{pid_i}">
<span class="arrange-grip" title="拖动排序">≡</span>
<span class="arrange-idx">{idx}</span>
<a class="arrange-title" href="/problem/{pid_i}" target="_blank">{pid_i}. {esc(i['title'])}</a>
<span class="arrange-meta">{self.diff_badge(i['difficulty'])}{self.tag_badges(i['tags'])}</span>
<button type="button" class="arrange-mv" title="上移" onclick="ojArrangeMove(this,-1)">↑</button>
<button type="button" class="arrange-mv" title="下移" onclick="ojArrangeMove(this,1)">↓</button>
<button type="submit" class="arrange-x" form="rmf_{pid_i}" title="从题单移除"
 onclick="return confirm('从题单移除题目 #{pid_i}？')">×</button></div>"""
                    rms += (f'<form id="rmf_{pid_i}" method="post" action="/list/{lid}/remove_problem">'
                            f'<input type="hidden" name="problem_id" value="{pid_i}">'
                            f'<input type="hidden" name="tab" value="arrange"></form>')
                order_str = ",".join(order)
                n_now = len(items)
                cap_txt = (f"{n_now}/{cap}" if limited else f"{n_now} 道（管理员不限）")
                hint = (f"拖动行首的「≡」或点「↑ / ↓」调整顺序，最多 {cap} 道题"
                        if limited else "拖动行首的「≡」或点「↑ / ↓」调整顺序")
                body = tab_bar + flash + f"""<h1>编辑题单 · 题目编排</h1>
<div class="card">
<div style="display:flex;gap:12px;align-items:flex-end;flex-wrap:wrap;margin-bottom:12px">
<form method="post" action="/list/{lid}/add_problem"
 style="display:flex;gap:8px;align-items:flex-end;flex-wrap:wrap;flex:1;min-width:300px">
<input type="hidden" name="tab" value="arrange">
<div style="flex:0 0 110px"><label>题号</label><input name="problem_id" required></div>
<div style="flex:1;min-width:160px"><label>备注（选填）</label><input name="note"></div>
<div style="flex:0 0 auto"><button class="btn" type="submit">添加</button></div></form>
<span class="meta">{cap_txt}</span></div>
<form method="post" action="/list/{lid}/reorder" id="arrangeForm">
<input type="hidden" name="order" id="orderInput" value="{order_str}" data-orig="{order_str}">
<input type="hidden" name="tab" value="arrange">
<div class="arrange-list" id="arrangeList">{rows_html or '<div class="arrange-empty meta">题单还是空的，先在上面添加题目。</div>'}</div>
<div class="arrange-foot"><span class="meta">{esc(hint)}</span>
<span class="meta" id="arrangeDirty"></span>
<button class="btn" type="submit" style="margin-left:auto">保存顺序</button></div>
</form>
<div style="display:none">{rms}</div>
</div>"""
            conn.close()
            script = """<script>
(function(){
  var list = document.getElementById('arrangeList');
  if(!list){ return; }
  var orderInput = document.getElementById('orderInput');
  var dirtyEl = document.getElementById('arrangeDirty');
  function rows(){ return Array.prototype.slice.call(list.querySelectorAll('.arrange-item')); }
  function sync(mark){
    if(!orderInput){ return; }
    orderInput.value = rows().map(function(el){ return el.getAttribute('data-pid'); }).join(',');
    rows().forEach(function(el, i){
      var x = el.querySelector('.arrange-idx'); if(x){ x.textContent = i + 1; }
    });
    if(mark && dirtyEl){ dirtyEl.textContent = '顺序已改动，请点右侧「保存顺序」'; }
  }
  var dragEl = null;
  rows().forEach(function(el){
    el.addEventListener('dragstart', function(e){
      dragEl = el; el.classList.add('dragging');
      if(e.dataTransfer){ e.dataTransfer.effectAllowed = 'move'; }
    });
    el.addEventListener('dragend', function(){
      el.classList.remove('dragging'); dragEl = null; sync(true);
    });
    el.addEventListener('dragover', function(e){
      e.preventDefault();
      if(!dragEl || dragEl === el){ return; }
      var b = el.getBoundingClientRect();
      if(e.clientY < b.top + b.height / 2){ list.insertBefore(dragEl, el); }
      else { list.insertBefore(dragEl, el.nextElementSibling); }
    });
  });
  window.ojArrangeMove = function(btn, dir){
    var el = btn.closest('.arrange-item');
    var sib = dir < 0 ? el.previousElementSibling : el.nextElementSibling;
    if(!sib || !sib.classList.contains('arrange-item')){ return; }
    if(dir < 0){ list.insertBefore(el, sib); } else { list.insertBefore(sib, el); }
    sync(true);
  };
  sync(false);
})();
</script>"""
            return self.send(200, page("编辑题单", body, user, "lists", extra_script=script))

        m = re.fullmatch(r"/list/(\d+)", path)
        if m:
            lid = int(m.group(1))
            l = core.get_list(lid)
            if not l or not core.can_see(user, l["domain"], l["owner_uid"], "problem"):
                conn.close()
                return self.send(404, page("404", "<div class='card'>题单不存在</div>", user))
            q = self.params()
            tab = q.get("tab", "desc")
            if tab not in ("desc", "problems"):
                tab = "desc"
            flash = ""
            if q.get("msg"):
                flash = f'<div class="flash">{esc(q["msg"])}</div>'
            if q.get("err"):
                flash = f'<div class="err">{esc(q["err"])}</div>'
            can_edit = bool(user and (user["uid"] == l["owner_uid"] or core.has_perm(user, "problem")))
            items = [i for i in core.list_items(lid)
                     if i["title"] and core.can_see_row(user, i, "problem")]
            passed = core.user_ac_pids(user["uid"]) if user else set()
            tried = (core.user_tried_pids(user["uid"]) - passed) if user else set()
            total = len(items)
            done, first_unsolved = 0, None
            for i in items:
                if i["problem_id"] in passed:
                    done += 1
                elif first_unsolved is None:
                    first_unsolved = i["problem_id"]
            pct = int(done * 100 / total) if total else 0
            dom_badge = self.domain_badge(l["domain"]) if core.has_perm(user, "problem") else ""

            prog = ""
            if user and total:
                prog = (f'<div class="prog" style="margin-top:10px"><i style="width:{pct}%"></i></div>'
                        f'<div class="prog-txt">已通过 {done}/{total} 题</div>')
            tools = ""
            if can_edit:
                tools = f"""<div class="btnline" style="margin-top:12px">
<a class="btn blue sm" href="/list/{lid}/edit?tab=basic">编辑题单</a>
<a class="btn grey sm" href="/list/{lid}/edit?tab=arrange">题目编排</a>
<form class="inline" method="post" action="/list/{lid}/delete"
 onsubmit="return confirm('删除该题单？不会删除题目本身。')">
<button class="btn red sm" type="submit">删除题单</button></form></div>"""
            start_btn = ""
            if user and total:
                go = first_unsolved if first_unsolved is not None else items[0]["problem_id"]
                start_btn = (f'<a class="btn" href="/problem/{go}">{"继续练习" if first_unsolved is not None else "开始练习"}</a>')

            tab_bar = f"""<div class="tabs"><a class="tab" href="/lists">题单广场</a>
<a class="tab {'sel' if tab == 'desc' else ''}" href="/list/{lid}?tab=desc">题单简介</a>
<a class="tab {'sel' if tab == 'problems' else ''}" href="/list/{lid}?tab=problems">题目列表</a></div>"""
            head = f"""<div class="card page-head"><div><h1>{esc(l['title'])} {dom_badge}</h1>
<p class="meta">{total} 道题 · 创建者 {esc(l['owner_name'])} · 更新于 {esc(l['updated_at'])}</p></div>
<div class="head-stats"><div><b>{done if user else total}</b>{'已通过' if user else '题目'}</div>
<div><b>{pct if user else 0}%</b>完成度</div></div></div>"""

            if tab == "desc":
                desc = core.md_render(l["description"] or "") or '<p class="meta">还没有写说明。</p>'
                main = (f'<div class="card"><h2>题单说明</h2><div class="desc md-body">{desc}</div></div>')
                side = f"""<aside class="detail-side"><div class="card"><h3>题单信息</h3><dl class="info-list">
<dt>创建者</dt><dd><a href="/user/{l['owner_uid']}">{esc(l['owner_name'])}</a></dd>
<dt>题目数</dt><dd>{total}</dd><dt>更新时间</dt><dd class="meta">{esc(l['updated_at'])}</dd></dl>
{prog}<div class="side-links" style="margin-top:10px">{start_btn}
<a href="/list/{lid}?tab=problems">查看题目列表 →</a></div>{tools}</div></aside>"""
                body = (tab_bar + flash + head +
                        f'<div class="detail-grid"><div class="detail-main">{main}</div>{side}</div>')
            else:
                trs = ""
                for idx, i in enumerate(items, 1):
                    pid_i = i["problem_id"]
                    if pid_i in passed:
                        mark = '<span class="pv pv-ac nowrap" title="已通过">✓</span>'
                    elif pid_i in tried:
                        mark = '<span class="pv pv-wa nowrap" title="提交过但未通过">✗</span>'
                    else:
                        tt = ' title="未尝试"' if user else ""
                        mark = f'<span class="pv pv-none nowrap"{tt}>–</span>'
                    rm = ""
                    if can_edit:
                        rm = (f'<td class="nowrap"><form class="inline" method="post" '
                              f'action="/list/{lid}/remove_problem" '
                              f'onsubmit="return confirm(\'从题单移除题目 #{i["problem_id"]}？\')">'
                              f'<input type="hidden" name="problem_id" value="{i["problem_id"]}">'
                              f'<input type="hidden" name="tab" value="problems">'
                              f'<button class="btn red sm" type="submit">移除</button></form></td>')
                    trs += (f'<tr><td class="pv-cell">{mark}</td><td>{i["problem_id"]}</td>'
                            f'<td><a href="/problem/{i["problem_id"]}">{esc(i["title"])}</a></td>'
                            f'<td class="nowrap">{self.diff_badge(i["difficulty"])}</td>'
                            f'<td>{self.tag_badges(i["tags"])}</td>'
                            f'<td class="meta">{esc(i["note"] or "")}</td>{rm}</tr>')
                add_box = ""
                if can_edit:
                    n_now = core.count_list_items(lid)
                    limited = not core.has_perm(user, "problem")
                    cap = (f'（{n_now}/{core.MAX_LIST_ITEMS}）' if limited else f'（{n_now} 道，管理员不限）')
                    add_box = f"""<div class="card"><h3>添加题目 {cap}</h3>
<form class="row" method="post" action="/list/{lid}/add_problem" style="align-items:end">
<div><label>题号</label><input name="problem_id" required></div>
<div style="flex:2"><label>备注（选填）</label><input name="note"></div>
<input type="hidden" name="tab" value="problems">
<div style="flex:0 0 auto"><button class="btn" type="submit">加入题单</button></div></form>
<p class="meta" style="margin-top:8px">要调整顺序，去 <a href="/list/{lid}/edit?tab=arrange">题目编排</a>。</p></div>"""
                rm_th = "<th>操作</th>" if can_edit else ""
                colspan = 7 if can_edit else 6
                table = (f'<div class="card"><table><tr><th>状态</th><th>编号</th><th>题目</th>'
                         f'<th>难度</th><th>标签</th><th>备注</th>{rm_th}</tr>'
                         + (trs or f'<tr><td colspan="{colspan}">题单还是空的。</td></tr>')
                         + '</table></div>')
                body = tab_bar + flash + head + f'<div class="detail-main">{table}{add_box}</div>'
            conn.close()
            return self.send(200, page(l["title"], body, user, "lists"))

        # ===================== 账号设置 =====================
        return False
