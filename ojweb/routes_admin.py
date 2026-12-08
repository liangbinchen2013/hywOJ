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
from .dataimport import import_card_html
from .snapshot import snapshot_card_html





class GetAdminRoutesMixin:
    def _get_admin(self, path, user, conn, c):
        if path in ("/create_problem", "/create_contest"):
            if self.need_login(user):
                conn.close()
                return
            is_problem = path.endswith("problem")
            kind = "problem" if is_problem else "contest"
            ok, msg = core.quota_check(user["uid"], kind)
            if is_problem:
                n = c.execute("SELECT COUNT(*) FROM problems WHERE owner_uid=?", (user["uid"],)).fetchone()[0]
                quota = f"已创建 {n}/50 道题目"
                can_admin = core.has_perm(user, "problem")
                dom_field = self.domain_select("public") if can_admin else ""
                provider_field = ""
                if can_admin:
                    provider_opts = "".join(
                        f'<option value="{esc(r["username"])}">{esc(r["username"])}</option>'
                        for r in c.execute("SELECT username FROM users ORDER BY uid"))
                    provider_field = (f'<label>题目提供者（仅管理员可指定，留空则为你自己）</label>'
                                      f'<input name="provider" list="providerList" '
                                      f'placeholder="用户名或 UID，例如 CCF_NOI">'
                                      f'<datalist id="providerList">{provider_opts}</datalist>'
                                      f'<p class="meta" style="margin-top:4px">以指定用户的名义建题，不需要登录该账号；'
                                      f'题目会出现在该用户的「出题人」名下。</p>')
                body = f"""<h1>创建题目</h1><div class="quota">{quota}{' · 管理权限无限制' if can_admin else ''}</div>
<div class="card"><form method="post" action="/create_problem" enctype="multipart/form-data" data-big-upload>
<label>题目标题</label><input name="title" required>
{provider_field}{dom_field}
<div class="row"><div><label>难度</label><select name="difficulty">{"".join(f"<option>{d}</option>" for d in core.DIFFICULTIES)}</select></div>
<div><label>时间限制(ms)</label><input name="time_limit" type="number" value="1000"></div>
<div><label>空间限制(MiB)</label><input name="memory_limit" type="number" value="256"></div></div>
<label>标签（从预设标签库勾选，可在题库页「标签管理」增删）</label>
<div style="background:#f7f9fa;border-radius:6px;padding:12px">{self.tag_checkboxes("")}</div>
<label>计分方式</label><select name="scoring"><option value="average">均分（每题100分平分）</option><option value="custom">自定义（测试数据里指定）</option></select>
<label class="chk"><input type="checkbox" name="allow_solution" value="1" checked> 开放题解通道（允许提交本题题解；题库列表会显示 ✓/✗）</label>
<label>题目背景（可选，展示在题面最上方）</label><textarea name="background" rows="3" data-md-preview></textarea>
<label>题目描述（支持洛谷格式 Markdown 与 $LaTeX$ 公式）</label><textarea name="description" rows="5" data-md-preview></textarea>
<div class="row"><div><label>输入格式</label><textarea name="input_desc" rows="3" data-md-preview></textarea></div>
<div><label>输出格式</label><textarea name="output_desc" rows="3" data-md-preview></textarea></div></div>
<label>数据范围与提示（支持 Markdown 与 LaTeX）</label><textarea name="data_range" rows="3" placeholder="如：$1 \\le n \\le 10^5$" data-md-preview></textarea>
<label>提示（选填）</label><textarea name="hint" rows="2" data-md-preview></textarea>
<label>样例（可添加多组，页面上左右并排展示）</label>
<div id="sampleRows"><div class="sample-row"><div class="sr-head"><b class="sr-title">样例</b>
<button class="btn grey sm" type="button" onclick="delSample(this)">删除</button></div>
<div class="row"><div><label>输入</label><textarea name="sample_in" rows="3"></textarea></div>
<div><label>输出</label><textarea name="sample_out" rows="3"></textarea></div></div></div></div>
<div style="margin-top:6px"><button class="btn blue sm" type="button" onclick="addSample()">+ 添加样例</button></div>
<label>测试数据压缩包（zip，内含 1.in/1.out 等成对文件）</label><input type="file" name="datafile" accept=".zip">
<div class="up-status meta" style="margin-top:6px"></div>
<p class="meta" style="margin-top:6px">数据包上限 {human_size(MAX_UPLOAD_BYTES)}；选中文件即自动分片上传（每片 {CHUNK_SIZE // (1024 * 1024)} MB），公网（经 Cloudflare 隧道）也能传。
{case_limit_text()}。创建后仍可在「测试数据」页继续上传覆盖。默认时限 1s / 256MiB。普通用户：单题所有测试点总时限 ≤ 60s，单个测试点空间 ≤ 1GiB。单位以 1024 为基。</p>
<div style="margin-top:14px"><button class="btn" type="submit">创建题目</button></div></form></div>"""
            else:
                n = c.execute("SELECT COUNT(*) FROM contests WHERE owner_uid=?", (user["uid"],)).fetchone()[0]
                can_admin = core.has_perm(user, "contest")
                dom_field = self.domain_select("public") if can_admin else ""
                quota = f"已创建 {n}/10 场比赛"
                body = f"""<h1>创建比赛</h1><div class="quota">{quota}{' · 管理权限无限制' if can_admin else ''}</div>
<div class="card"><form method="post" action="/create_contest">
<label>比赛名称</label><input name="title" required>
<label>描述（支持 Markdown）</label><textarea name="description" rows="3" placeholder="支持 Markdown：标题、列表、链接、加粗、公式等" data-md-preview></textarea>
<div class="row"><div><label>开始时间</label><input name="start_time" value="{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"></div>
<div><label>结束时间</label><input name="end_time" value="2099-12-31 23:59:59"></div></div>
{dom_field}
{self.rule_select("ioi")}{self.rule_settings_form({})}
<p class="meta">创建后赛题列表为空，可在比赛编辑页用题号逐道添加并设置每题满分。普通用户新建的比赛默认为「隐藏」，确认后可通过「工单 → 申请比赛」申请公开。</p>
<div style="margin-top:14px"><button class="btn" type="submit">创建比赛</button></div></form></div>"""
            conn.close()
            return self.send(200, page("创建" if is_problem else "创建比赛", body, user, "",
                                       extra_script=(SAMPLE_ROWS_JS + CHUNK_UPLOAD_JS) if is_problem else ""))

        if path == "/manage":
            if self.need_login(user):
                conn.close()
                return
            if not core.has_any_perm(user):
                conn.close()
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1><p>仅管理员或获得管理权限的用户可访问</p></div>", user))
            msg = self.params().get("msg", "")
            flash = f'<div class="flash">{esc(msg)}</div>' if msg else ""
            P = {p: core.has_perm(user, p) for p, _, _ in core.PERMISSIONS}
            P["user"] = core.has_perm(user, "user")   # 用户管理已并入工单管理
            is_super = (user["uid"] == 1)
            job = job_snapshot()
            job_html = ""
            if job["task_count"]:
                _open = job["unfinished"]
                job_html = (
                    f'<div class="jobbox"><b>重测队列</b> · 未完成任务 {_open} 个'
                    f' · 队列中 {job["queued"]} 条提交待重测'
                    f'<div class="meta">进度统计、加入新任务、清空队列都在'
                    f'<a href="/manage?tab=judge">评测</a>选项卡。</div></div>')
            prob_rows = ""
            prob_list, prob_pager = self.paginate(
                c.execute("SELECT p.id,p.title,p.owner_uid,p.domain,u.nickname FROM problems p "
                          "LEFT JOIN users u ON p.owner_uid=u.uid ORDER BY p.id").fetchall(), key="ppage")
            for p in prob_list:
                cur_dom = core.normalize_domain(p["domain"])
                nxt = "hidden" if cur_dom == "public" else "public"
                nxt_label = "设为隐藏" if cur_dom == "public" else "设为公开"
                p_ops = ""
                if P["problem"]:
                    p_ops = f"""<form class="inline" method="post" action="/admin/set_domain">
<input type="hidden" name="kind" value="problem"><input type="hidden" name="id" value="{p['id']}">
<input type="hidden" name="domain" value="{nxt}"><button class="btn blue sm" type="submit">{nxt_label}</button></form>"""
                if P["rejudge"]:
                    p_ops += f"""<form class="inline" method="post" action="/admin/rejudge_problem" onsubmit="return confirm('用当前数据重测本题全部提交？')">
<input type="hidden" name="pid" value="{p['id']}"><button class="btn orange sm" type="submit">重测本题</button></form>"""
                if P["problem"]:
                    p_ops += f"""<form class="inline" method="post" action="/admin/delete_problem" onsubmit="return confirm('删除题目 #{p['id']}？该题所有提交也会被删除，不可恢复！')">
<input type="hidden" name="pid" value="{p['id']}"><button class="btn red sm" type="submit">删除</button></form>"""
                prob_rows += f"""<tr><td>{p['id']}</td><td><a href="/problem/{p['id']}">{esc(p['title'])}</a></td>
<td class="meta">{esc(p['nickname'] or p['owner_uid'])}</td><td>{self.domain_badge(cur_dom)}</td>
<td class="btnline">{p_ops}</td></tr>"""
            ct_rows = ""
            ct_list, ct_pager = self.paginate(
                c.execute("SELECT ct.id,ct.title,ct.owner_uid,ct.domain,u.nickname FROM contests ct "
                          "LEFT JOIN users u ON ct.owner_uid=u.uid ORDER BY ct.id").fetchall(), key="cpage")
            for ct in ct_list:
                cur_dom = core.normalize_domain(ct["domain"])
                nxt = "hidden" if cur_dom == "public" else "public"
                nxt_label = "设为隐藏" if cur_dom == "public" else "设为公开"
                ct_ops = ""
                if P["contest"]:
                    ct_ops = f"""<form class="inline" method="post" action="/admin/set_domain">
<input type="hidden" name="kind" value="contest"><input type="hidden" name="id" value="{ct['id']}">
<input type="hidden" name="domain" value="{nxt}"><button class="btn blue sm" type="submit">{nxt_label}</button></form>"""
                if P["rejudge"]:
                    ct_ops += f"""<form class="inline" method="post" action="/admin/rejudge_contest" onsubmit="return confirm('用当前数据重测本赛全部提交？')">
<input type="hidden" name="cid" value="{ct['id']}"><button class="btn orange sm" type="submit">重测本赛</button></form>"""
                if P["contest"]:
                    ct_ops += f"""<form class="inline" method="post" action="/admin/delete_contest" onsubmit="return confirm('删除比赛 #{ct['id']}？相关提交会保留并转为普通提交。')">
<input type="hidden" name="cid" value="{ct['id']}"><button class="btn red sm" type="submit">删除</button></form>"""
                ct_rows += f"""<tr><td>{ct['id']}</td><td><a href="/contest/{ct['id']}">{esc(ct['title'])}</a></td>
<td class="meta">{esc(ct['nickname'] or ct['owner_uid'])}</td><td>{self.domain_badge(cur_dom)}</td>
<td class="btnline">{ct_ops}</td></tr>"""
            user_rows = ""
            user_list, user_pager = self.paginate(
                c.execute("SELECT * FROM users ORDER BY uid").fetchall(), key="upage")
            for u in user_list:
                muted = core.is_muted(dict(u))
                cheater = bool(u["is_cheater"])
                credit = int(u["credit"] if u["credit"] is not None else 100)
                mute_tag = ""
                if muted:
                    until = (u["mute_until"] or "").strip()
                    mute_tag = (f' <span class="tstat t-rejected">禁言{"至 " + esc(until) if until else "（永久）"}</span>')
                cheat_tag = ""
                if cheater:
                    cheat_tag = (f' <span class="cheat-tag">作弊者 · 棕名</span>'
                                 f' <span class="meta">{esc(u["cheat_reason"] or "")}</span>')
                credit_cls = "credit-low" if credit < 100 else "credit-num"
                credit_html = (f'<b class="{credit_cls}">{credit}</b>'
                               f' <span class="meta">/ 100</span>')
                if u["is_banned"]:
                    st = '<span class="banned">已封禁</span>' + ("（申请注销）" if u["self_banned"] else "（管理员封禁）")
                    act = (f'<form class="inline" method="post" action="/admin/unban_user">'
                           f'<input type="hidden" name="uid" value="{u["uid"]}">'
                           f'<button class="btn sm" type="submit">解封</button></form>')
                elif u["is_admin"] or u["uid"] == 1:
                    st, act = "正常", '<span class="meta">不可封禁/禁言/处罚/改名/重置密码</span>'
                else:
                    st = "普通用户" + (" · 有管理权限" if core.has_any_perm(dict(u)) else "")
                    act = ""
                    if P["user"]:
                        act = (f'<form class="inline" method="post" action="/admin/ban_user" '
                               f'onsubmit="return confirm(\'封禁 UID {u["uid"]}？该用户会被立即踢下线且无法登录。\')">'
                               f'<input type="hidden" name="uid" value="{u["uid"]}">'
                               f'<button class="btn red sm" type="submit">封禁</button></form>')
                        if muted:
                            act += (f'<form class="inline" method="post" action="/admin/unmute_user">'
                                    f'<input type="hidden" name="uid" value="{u["uid"]}">'
                                    f'<button class="btn sm" type="submit">解除禁言</button></form>')
                        else:
                            act += (f'<form class="inline" method="post" action="/admin/mute_user">'
                                    f'<input type="hidden" name="uid" value="{u["uid"]}">'
                                    f'<input type="hidden" name="reason" value="">'
                                    f'<select name="days" style="width:auto;display:inline-block;padding:4px 6px">'
                                    f'<option value="1">1 天</option><option value="7" selected>7 天</option>'
                                    f'<option value="30">30 天</option><option value="0">永久</option></select>'
                                    f'<button class="btn orange sm" type="submit" '
                                    f'onclick="var r=prompt(\'禁言原因（可留空）：\',\'\'); if(r===null){{return false;}} '
                                    f'this.form.reason.value=r; return true;">禁言</button></form>')
                    else:
                        act = '<span class="meta">无权限</span>'
                # 处罚（作弊者棕名 + 扣信用分）/ 撤销处罚
                if P["user"] and not (u["is_admin"] or u["uid"] == 1):
                    if cheater:
                        act += (f'<form class="inline" method="post" action="/admin/unpunish_user" '
                                f'onsubmit="return confirm(\'撤销对 UID {u["uid"]} 的处罚？棕名会移除，信用分恢复满分（历史处罚记录保留）。\')">'
                                f'<input type="hidden" name="uid" value="{u["uid"]}">'
                                f'<button class="btn sm" type="submit">撤销处罚</button></form>')
                    else:
                        act += (f'<form class="inline" method="post" action="/admin/punish_user" '
                                f'onsubmit="return confirm(\'处罚 UID {u["uid"]}？会标记为作弊者（棕名）并扣除信用分。\')">'
                                f'<input type="hidden" name="uid" value="{u["uid"]}">'
                                f'<select name="delta" style="width:auto;display:inline-block;padding:4px 6px">'
                                f'<option value="10">扣 10 分</option><option value="20" selected>扣 20 分</option>'
                                f'<option value="50">扣 50 分</option><option value="100">扣至 0</option></select>'
                                f'<input type="hidden" name="reason" value="">'
                                f'<button class="btn red sm" type="submit" '
                                f'onclick="var r=prompt(\'处罚原因（会记录并通知本人）：\',\'\'); if(r===null){{return false;}} '
                                f'this.form.reason.value=r; return true;">处罚</button></form>')
                chk = ('<td><input type="checkbox" form="bulkUsers" name="uids" value="%d"></td>' % u["uid"]
                       if not (u["is_admin"] or u["uid"] == 1) else "<td></td>")
                # 账号维护：改名 / 重置密码（拥有「用户」权限即可，但超级管理员 UID 1 不可动）
                acct = ""
                if P["user"] and u["uid"] != core.ADMIN_UID:
                    # 改名：点按钮弹窗输入新用户名（不占表格宽度），取消则不提交
                    acct += (f'<form class="inline" method="post" action="/admin/rename_user">'
                             f'<input type="hidden" name="uid" value="{u["uid"]}">'
                             f'<input type="hidden" name="username" value="">'
                             f'<button class="btn grey sm" type="submit" '
                             f'data-rename-uid="{u["uid"]}" '
                             f'data-rename-name="{esc(u["username"])}">改名</button></form>')
                    acct += (f'<form class="inline" method="post" action="/admin/reset_password" '
                             f'onsubmit="return confirm(\'为 UID {u["uid"]} 生成 12 位随机新密码？该用户会被强制下线。\')">'
                             f'<input type="hidden" name="uid" value="{u["uid"]}">'
                             f'<input type="hidden" name="length" value="12">'
                             f'<button class="btn orange sm" type="submit">重置密码</button></form>')
                user_rows += f"""<tr>{chk}<td>{u['uid']}</td><td>{self.shown(u)}</td><td>{esc(u['nickname'])}</td>
<td>{st}{mute_tag}{cheat_tag}</td><td>{credit_html}</td><td class="meta">{u['created_at']}</td><td class="btnline">{acct}{act}</td></tr>"""
            rejudge_card = ""
            if P["rejudge"]:
                _rs = core.slot_stats()
                rejudge_card = f"""<div class="card"><h2>重测（单题 / 单场 / 全站）</h2>
<p class="meta">用题目当前测试数据重新评测历史提交。所有重测任务进<b>同一个队列</b>，可以连续提交多个任务（按加入顺序排队）。
重测的优先级低于选手的实时评测：它只占用空闲的核，只要有重测任务在排队就额外多开 1 个核
（系统核数少于 3 时不额外开）。当前并发额度：正常评测 {_rs['base']} 个 / 重测可额外用 {_rs['extra']} 个，
正在跑 normal {_rs['normal']} · 重测 {_rs['rejudge']}。</p>
<div id="jobbox" class="jobbox">{rejudge_box_html()}</div>
<form method="post" action="/admin/rejudge_all" class="row" style="align-items:end;margin-top:12px">
<div><label>范围</label><select name="kind"><option value="problem">按题目编号</option>
<option value="contest">按比赛编号</option><option value="all">全站（后台静默）</option></select></div>
<div><label>编号</label><input name="target" type="number" min="1" placeholder="题目 / 比赛 ID（全站留空）"></div>
<div><label>提交范围</label><select name="only"><option value="">全部提交</option>
<option value="nonac">跳过已通过（AC）</option><option value="ac">只重测已通过（AC）</option></select></div>
<div><label>显示方式</label><select name="silent"><option value="0">逐条标为「评测中」</option>
<option value="1">静默（只在跑完后更新结果）</option></select></div>
<div style="flex:0 0 auto"><button class="btn orange" type="submit"
 onclick="return confirm('把这个重测任务加入队列？')">加入重测队列</button></div>
</form>
<p class="meta" style="margin-top:8px">「全站」重测固定走静默模式：不会把全站提交都刷成「评测中」，后台跑完直接更新结果。
静默模式适合换了默认时限/内存限制之后整体重算。</p>
<form method="post" action="/admin/rejudge_clear" style="margin-top:6px"
 onsubmit="return confirm('取消所有还没开始的重测任务？正在跑的那一条会跑完。')">
<button class="btn grey sm" type="submit">清空未开始的重测任务</button></form>
</div>"""
            prob_card = (f"""<div class="card"><h2>题目管理</h2><table><tr><th>ID</th><th>标题</th><th>出题人</th><th>域</th><th>操作</th></tr>
{prob_rows or '<tr><td colspan="5">暂无题目</td></tr>'}</table>{prob_pager}</div>""" if P["problem"] else "")
            ct_card = (f"""<div class="card"><h2>比赛管理</h2><table><tr><th>ID</th><th>名称</th><th>举办者</th><th>域</th><th>操作</th></tr>
{ct_rows or '<tr><td colspan="5">暂无比赛</td></tr>'}</table>{ct_pager}</div>""" if P["contest"] else "")
            lists_card = ""
            if P["problem"]:
                lrows = ""
                l_list, l_pager = self.paginate(core.list_lists(viewer=user), key="lpage", per_page=30)
                for l_ in l_list:
                    lrows += f"""<tr><td>{l_['id']}</td>
<td><a href="/list/{l_['id']}">{esc(l_['title'])}</a></td>
<td class="meta">{esc(l_['owner_name'] or l_['owner_uid'])}</td><td>{l_['n_items']}</td>
<td>{self.domain_badge(l_['domain'])}</td>
<td><form class="inline" method="post" action="/list/{l_['id']}/delete"
 onsubmit="return confirm('删除题单 #{l_['id']}？只删题单，不删题目本身。')">
<input type="hidden" name="back" value="/manage?tab=problems">
<button class="btn red sm" type="submit">删除</button></form></td></tr>"""
                lists_card = f"""<div class="card"><h2>题单管理</h2>
<p class="meta">全站题单（含隐藏）。可以进题单查看内容，也可以直接删除；删除不会影响题目本身。</p>
<table><tr><th>ID</th><th>标题</th><th>创建者</th><th>题目数</th><th>域</th><th>操作</th></tr>
{lrows or '<tr><td colspan="6">暂无题单</td></tr>'}</table>{l_pager}</div>"""
            user_card = (f"""<div class="card"><h2>用户管理</h2>
<p class="meta">每行可直接「改名」（用户目录会一起改名，历史提交/专栏/讨论署名同步更新）或「重置密码」
（生成随机串并在下一页显示一次，该用户会被强制下线，适合用户忘记密码时使用）。</p>
<form id="bulkUsers" method="post" action="/admin/bulk_user" class="row" style="align-items:end;margin-bottom:10px"
  onsubmit="return confirm('对勾选的用户执行批量操作？「彻底删除」不可恢复。')">
<div><label>批量操作</label><select name="action">
<option value="ban">批量封禁</option><option value="unban">批量解封</option>
{'<option value="delete">彻底删除（含全部内容）</option>' if is_super else ''}</select></div>
<div style="flex:0 0 auto"><button class="btn red" type="submit">执行</button></div>
</form>
<table><tr><th></th><th>UID</th><th>用户名</th><th>昵称</th><th>状态</th><th>信用分</th><th>注册时间</th><th>操作</th></tr>
{user_rows}</table>{user_pager}</div>""" if P["user"] else "")
            discuss_card = ""
            if P["discuss"]:
                drows = ""
                d_list, d_pager = self.paginate(
                    c.execute("SELECT d.*,u.username FROM discussions d LEFT JOIN users u ON d.uid=u.uid "
                              "ORDER BY d.id DESC").fetchall(), key="dpage")
                for d in d_list:
                    label = ("题目 #%d" % d["problem_id"]) if d["board"] == "problem" else ("公告" if d["board"] == "notice" else "学术")
                    drows += f"""<tr><td><input type="checkbox" form="bulkDisc" name="ids" value="{d['id']}"></td>
<td>{d['id']}</td><td>{label}</td><td><a href="/discuss/{d['id']}">{esc(d['title'])}</a></td>
<td class="meta">{esc(d['username'] or d['uid'])}</td><td>
<form class="inline" method="post" action="/discuss/{d['id']}/delete" onsubmit="return confirm('删除该讨论？')">
<button class="btn red sm" type="submit">删除</button></form></td></tr>"""
                discuss_card = f"""<div class="card"><h2>讨论管理</h2>
<form id="bulkDisc" method="post" action="/admin/bulk_delete" class="row" style="align-items:end;margin-bottom:10px"
  onsubmit="return confirm('删除勾选的讨论（含全部回复）？不可恢复。')">
<input type="hidden" name="kind" value="discussion"><input type="hidden" name="back" value="/manage">
<div style="flex:0 0 auto"><button class="btn red" type="submit">批量删除勾选的讨论</button></div></form>
<table><tr><th></th><th>ID</th><th>版块</th><th>标题</th><th>作者</th><th>操作</th></tr>
{drows or '<tr><td colspan="6">暂无讨论</td></tr>'}</table>{d_pager}</div>"""

            ticket_card = ""
            if P["ticket"]:
                trows = ""
                t_list, t_pager = self.paginate(
                    core.list_tickets(uid=user["uid"], is_admin=True), key="tpage", per_page=30)
                for t in t_list:
                    label = core.TICKET_TYPE_LABELS.get(t["kind"], t["kind"])
                    st = t["status"] or "open"
                    rel = (f' <span class="meta">题目 #{t["problem_id"]}</span>' if t["problem_id"]
                           else (f' <span class="meta">比赛 #{t["contest_id"]}</span>' if t["contest_id"] else ""))
                    trows += f"""<tr><td><input type="checkbox" form="bulkTick" name="ids" value="{t['id']}"></td>
<td>{t['id']}</td><td>{esc(label)}</td>
<td><a href="/ticket/{t['id']}">{esc(t['title'])}</a>{rel}</td>
<td class="meta">{esc(t['username'])}</td>
<td><span class="tstat {core.ticket_status_badge(st)}">{esc(core.ticket_status_label(st))}</span></td>
<td>{t['replies']}</td>
<td><form class="inline" method="post" action="/admin/delete_ticket"
  onsubmit="return confirm('删除工单 #{t['id']}？工单与其全部回复都会被删除。')">
<input type="hidden" name="tid" value="{t['id']}"><input type="hidden" name="back" value="/manage">
<button class="btn red sm" type="submit">删除</button></form></td></tr>"""
                ticket_card = f"""<div class="card"><h2>工单管理（含用户管理）</h2>
<p class="meta">处理全部工单、修改工单状态；拥有此权限同时可封禁/解封、禁言/解除禁言；也可以直接删除无意义工单。</p>
<form id="bulkTick" method="post" action="/admin/bulk_delete" class="row" style="align-items:end;margin-bottom:10px"
  onsubmit="return confirm('删除勾选的工单（含回复）？不可恢复。')">
<input type="hidden" name="kind" value="ticket"><input type="hidden" name="back" value="/manage">
<div style="flex:0 0 auto"><button class="btn red" type="submit">批量删除勾选的工单</button></div></form>
<table><tr><th></th><th>ID</th><th>类型</th><th>标题</th><th>发起人</th><th>状态</th><th>回复</th><th>操作</th></tr>
{trows or '<tr><td colspan="8">暂无工单</td></tr>'}</table>{t_pager}</div>"""

            solution_card = ""
            if P["solution"]:
                srows = ""
                pend = core.list_pending_articles()
                for a in pend[:10]:
                    atid = core.article_open_audit_ticket(a["id"])
                    goto = (f'<a href="/ticket/{atid}">去工单 #{atid} 处理</a>' if atid
                            else '<span class="meta">作者还没提交审核工单</span>')
                    srows += (f'<div class="audit-item"><h3><a href="/article/{a["id"]}">{esc(a["title"])}</a></h3>'
                              f'<p class="meta">题目 #{a["problem_id"]} · {self.shown(a)} · {esc(a["created_at"])}</p>'
                              f'<p class="meta">{goto}</p></div>')
                solution_card = f"""<div class="card"><h2>专栏 / 题解审核</h2>
<p class="meta">审核统一走<b>工单</b>：作者在文章页点「申请审核」生成工单，管理员在工单里「通过 / 驳回」，
作者会收到站内通知，不会漏也不会乱。当前待审核 {len(pend)} 篇。</p>
{srows or '<p class="meta">暂无待审核内容</p>'}
<p class="meta" style="margin-top:8px"><a href="/tickets?kind=article">查看全部审核工单 →</a></p></div>"""

            # 权限分配（超级管理员，或持有「分配权限」的人）
            perm_card = ""
            if is_super or P["grant"]:
                prows = ""
                q_list, q_pager = self.paginate(
                    c.execute("SELECT * FROM users ORDER BY uid").fetchall(), key="qpage")
                for u in q_list:
                    if u["uid"] == 1:
                        continue
                    perms = core.get_perms(u["uid"])
                    items = []
                    for k, lbl, _d in core.PERMISSIONS:
                        # 「备份服务器数据」「分配权限」只有超管能动，对其他人置灰
                        locked = (not is_super) and (k in core.SUPER_ONLY_PERMS)
                        if locked:
                            items.append(
                                '<label style="display:inline-block;margin-right:12px;opacity:.5" '
                                'title="仅超级管理员可分配">'
                                f'<input type="checkbox" name="p_{k}" value="1" '
                                f'{"checked" if perms.get(k) else ""} disabled> {esc(lbl)}</label>')
                        else:
                            items.append(
                                '<label style="display:inline-block;margin-right:12px">'
                                f'<input type="checkbox" name="p_{k}" value="1" '
                                f'{"checked" if perms.get(k) else ""}> {esc(lbl)}</label>')
                    checks = "".join(items)
                    prows += f"""<div class="post-item"><b>UID {u['uid']} · {esc(u['username'])}</b>
<form method="post" action="/admin/set_perms" style="margin-top:6px">
<input type="hidden" name="uid" value="{u['uid']}">{checks}
<button class="btn sm" type="submit" style="margin-left:10px">保存权限</button></form></div>"""
                _title = "权限分配（超级管理员）" if is_super else "权限分配（你持有「分配权限」）"
                _hint = ("勾选即授予对应管理权限；超级管理员 UID 1 恒有全部权限，不可修改。"
                         if is_super else
                         "你可以给他人分配上面的常规管理权限；置灰的「备份服务器数据」「分配权限」"
                         "两项只有超级管理员能授予或撤销。")
                perm_card = f"""<div class="card"><h2>{_title}</h2>
<p class="meta">{_hint}</p>
{prows or '<p class="meta">暂无其他用户</p>'}{q_pager}</div>"""

            rating_card = ""
            if P["contest"]:
                rrows = ""
                for r in c.execute(
                    "SELECT contest_id,contest_title,COUNT(*) AS n,MAX(id) AS mid "
                    "FROM rating_history GROUP BY contest_id ORDER BY mid DESC LIMIT 8"
                ).fetchall():
                    rrows += (f'<tr><td>{r["contest_id"]}</td>'
                              f'<td><a href="/contest/{r["contest_id"]}?tab=rank">'
                              f'{esc(r["contest_title"])}</a></td><td>{r["n"]} 人</td></tr>')
                rating_card = (f'<div class="card"><h2>Rating 自动结算</h2>'
                               f'<p class="meta">计入 Rating 的比赛结束后由系统自动结算，无需人工审批；'
                               f'服务重启时也会自动补结算，每场只结算一次。以下为最近已结算的比赛。</p>'
                               + (f'<table><tr><th>ID</th><th>比赛</th><th>结算人数</th></tr>{rrows}</table>'
                                  if rrows else '<p class="meta">暂无结算记录。</p>') + '</div>')

            punish_card = ""
            if P["user"]:
                prs = ""
                for r in c.execute(
                    "SELECT p.*,u.username FROM punishments p LEFT JOIN users u ON p.uid=u.uid "
                    "ORDER BY p.id DESC LIMIT 10").fetchall():
                    act_lbl = "处罚" if r["action"] == "punish" else "撤销处罚"
                    prs += (f'<tr><td>{r["id"]}</td>'
                            f'<td>{self.shown({"uid": r["uid"], "username": r["username"] or ("UID " + str(r["uid"]))})}</td>'
                            f'<td>{act_lbl}</td><td>{r["credit_before"]} → {r["credit_after"]}</td>'
                            f'<td class="meta">{esc(r["reason"] or "")}</td>'
                            f'<td class="meta">{esc(r["created_at"])}</td></tr>')
                punish_card = f"""<div class="card"><h2>处罚记录</h2>
<p class="meta">最近 10 条处罚 / 撤销记录。<b>处罚</b>会把用户标记为作弊者（<span class="name-cheater">棕名</span>）、扣除信用分、基础信用估值归零并发送站内通知；<b>撤销处罚</b>会移除棕名并把信用分恢复满分（历史记录与累计次数保留作审计）。</p>
<table><tr><th>ID</th><th>用户</th><th>操作</th><th>信用分</th><th>原因</th><th>时间</th></tr>
{prs or '<tr><td colspan="6">暂无处罚记录</td></tr>'}</table></div>"""

            si = core.sandbox_info()
            if si.get("enabled"):
                sb_state = ('<span class="rule-badge ok">已启用</span>后端 <code>%s</code>（%s）：编译与运行都在独立 '
                            'namespace 里，看不到 OJ 源码/数据库、无网络、无特权（no_new_privs），'
                            'sudo / setuid 提权全部失效。%s'
                            % (esc(si.get("backend", "")), esc(si.get("bwrap", "")),
                               'seccomp 执行器已启用，拦截一切 fork/clone。'
                               if si.get("runner") else
                               '未编译 seccomp 执行器（toolchain/ojruns），仅靠采样监控进程。'))
            else:
                sb_state = ('<span class="rule-badge danger">未启用</span>当前为 <code>%s</code>，提交代码将直接运行。'
                            'Linux 下请安装 bubblewrap（<code>sudo apt install -y bubblewrap</code>）后重启服务。'
                            % esc(si.get("backend", "")))
            an_rows = ""
            for a in core.sandbox_anomalies(8):
                an_rows += (f'<tr><td class="meta">{esc(str(a.get("ts", "")))}</td>'
                            f'<td>{esc(str(a.get("label", "")))}</td>'
                            f'<td>#{a.get("sid", 0)}</td>'
                            f'<td>{a.get("uid", 0)} · {esc(str(a.get("username", "")))}</td>'
                            f'<td class="meta">{esc(str(a.get("detail", ""))[:90])}</td></tr>')
            an_html = ('<h3>最近沙箱异常</h3>'
                       '<p class="meta">运行中一旦发现提权尝试、评测程序拉起额外进程、容器被终止、'
                       '启动失败或残留进程，都会记到 <code>data/sandbox_anomalies.log</code>'
                       '（含时间/提交号/uid/用户名），该次评测直接判 RE。</p>'
                       + (f'<table><tr><th>时间</th><th>类型</th><th>提交</th><th>用户</th><th>详情</th></tr>'
                          f'{an_rows}</table>' if an_rows else '<p class="meta">暂无异常记录。</p>'))
            judge_card = ""
            if P["rejudge"]:
                running = core.running_judges()
                run_rows = "".join(
                    f'<tr><td>#{sid}</td><td class="meta">{n} 个容器</td><td>'
                    f'<form class="inline" method="post" action="/admin/judge_stop">'
                    f'<input type="hidden" name="sid" value="{sid}">'
                    f'<button class="btn red sm" type="submit">停止</button></form></td></tr>'
                    for sid, n in sorted(running.items()))
                gp = core.judge_globally_paused()
                paused_probs = c.execute(
                    "SELECT id,title FROM problems WHERE COALESCE(judge_paused,0)=1 ORDER BY id").fetchall()
                paused_cts = c.execute(
                    "SELECT id,title FROM contests WHERE COALESCE(judge_paused,0)=1 ORDER BY id").fetchall()
                paused_rows = ""
                for r_ in paused_probs:
                    paused_rows += (f'<tr><td>题目 #{r_["id"]}</td><td>{esc(r_["title"])}</td><td>'
                                    f'<form class="inline" method="post" action="/admin/judge_pause">'
                                    f'<input type="hidden" name="scope" value="problem">'
                                    f'<input type="hidden" name="target" value="{r_["id"]}">'
                                    f'<input type="hidden" name="on" value="0">'
                                    f'<button class="btn sm" type="submit">恢复</button></form></td></tr>')
                for r_ in paused_cts:
                    paused_rows += (f'<tr><td>比赛 #{r_["id"]}</td><td>{esc(r_["title"])}</td><td>'
                                    f'<form class="inline" method="post" action="/admin/judge_pause">'
                                    f'<input type="hidden" name="scope" value="contest">'
                                    f'<input type="hidden" name="target" value="{r_["id"]}">'
                                    f'<input type="hidden" name="on" value="0">'
                                    f'<button class="btn sm" type="submit">恢复</button></form></td></tr>')
                judge_card = f"""<div class="card"><h2>评测控制</h2>
<p class="meta">评测压力大时可以暂停接收新提交（全站 / 单题 / 单场比赛），并强制停掉正在跑的评测。
被停止的提交记为 <span class="st CANCELLED">已中止</span>，不给分、不计入通过。</p>
<div class="rulebox" style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
<b>全站：</b>{'<span class="st CANCELLED">已暂停</span>' if gp else '<span class="st AC">正常</span>'}
<form class="inline" method="post" action="/admin/judge_pause">
<input type="hidden" name="scope" value="global"><input type="hidden" name="on" value="{'0' if gp else '1'}">
<button class="btn sm" type="submit">{'恢复全站评测' if gp else '暂停全站评测'}</button></form>
<span class="meta">｜ 正在评测：{len(running)} 个提交</span>
<form class="inline" method="post" action="/admin/judge_stop"
      onsubmit="return confirm('强制停止所有正在运行的评测？')">
<button class="btn red sm" type="submit">强制停止全部</button></form></div>
<form method="post" action="/admin/judge_pause" class="row" style="align-items:end;margin-top:10px">
<div><label>范围</label><select name="scope"><option value="problem">按题目</option><option value="contest">按比赛</option></select></div>
<div><label>编号</label><input name="target" type="number" min="1" required placeholder="题目 / 比赛 ID"></div>
<div><label>操作</label><select name="on"><option value="1">暂停评测</option><option value="0">恢复评测</option></select></div>
<div style="flex:0 0 auto"><button class="btn sm" type="submit">执行</button></div>
</form>
{f'<table style="margin-top:10px"><tr><th>对象</th><th>名称</th><th>操作</th></tr>{paused_rows}</table>' if paused_rows else '<p class="meta" style="margin-top:8px">当前没有按题/按比赛暂停的对象。</p>'}
{f'<table style="margin-top:10px"><tr><th>正在评测的提交</th><th>容器</th><th>操作</th></tr>{run_rows}</table>' if run_rows else ''}
</div>"""

            sandbox_card = (f'<div class="card"><h2>评测沙箱</h2>'
                            f'<p class="meta">{sb_state}</p>'
                            f'<form method="post" action="/admin/sandbox_test" style="display:inline">'
                            f'<button class="btn sm" type="submit">运行沙箱自检</button></form> '
                            f'<form method="post" action="/admin/sandbox_bench" style="display:inline">'
                            f'<button class="btn sm" type="submit">测量容器启动开销</button></form>'
                            f'{an_html}</div>')

            ip_card = ""
            if is_super:
                bans = core.list_ip_bans()
                ban_rows = "".join(
                    f'<tr><td><code>{esc(b["ip"])}</code></td><td class="meta">{esc(b["reason"])}</td>'
                    f'<td class="meta">{esc(b["created_at"])}</td>'
                    f'<td><form class="inline" method="post" action="/admin/ip_unban">'
                    f'<input type="hidden" name="ip" value="{esc(b["ip"])}">'
                    f'<button class="btn sm" type="submit">解封</button></form></td></tr>' for b in bans)
                ip_rows = ""
                for r_ in core.users_with_ip()[:100]:
                    ip_rows += (f'<tr><td><code>{esc(r_["last_ip"])}</code></td><td>{r_["n"]}</td>'
                                f'<td class="meta">{esc(r_["names"] or "")}</td>'
                                f'<td class="meta">{esc(r_["last_at"] or "")}</td>'
                                f'<td><form class="inline" method="post" action="/admin/ip_ban">'
                                f'<input type="hidden" name="ip" value="{esc(r_["last_ip"])}">'
                                f'<input name="reason" placeholder="原因" style="width:110px;display:inline-block;padding:4px 6px">'
                                f'<button class="btn red sm" type="submit">封禁此 IP</button></form></td></tr>')
                ip_card = f"""<div class="card"><h2>登录 IP / IP 封禁（仅超级管理员）</h2>
<p class="meta">显示每个用户最后一次登录的 IP，并按 IP 聚合账号（方便发现同 IP 小号）。被封禁的 IP 将无法访问本站（含登录、注册与提交）。
IP 来自 Cloudflare 隧道 → nginx 还原的真实地址；用户重新登录后才会刷新记录。</p>
<form method="post" action="/admin/ip_ban" class="row" style="align-items:end;margin-bottom:12px">
<div><label>手动封禁 IP</label><input name="ip" placeholder="如 1.2.3.4" required></div>
<div><label>原因</label><input name="reason" placeholder="可选"></div>
<div style="flex:0 0 auto"><button class="btn red" type="submit">封禁</button></div></form>
<h3>最近登录 IP</h3>
<table><tr><th>IP</th><th>账号数</th><th>账号</th><th>最近登录</th><th>操作</th></tr>
{ip_rows or '<tr><td colspan="5">暂无记录（用户重新登录后才会记录）</td></tr>'}</table>
<h3>已封禁 IP</h3>
<table><tr><th>IP</th><th>原因</th><th>时间</th><th>操作</th></tr>
{ban_rows or '<tr><td colspan="4">暂无</td></tr>'}</table></div>"""

            # ---------- 选项卡（按功能分组，和题目页一样）----------
            tab_sel = (self.params().get("tab") or "").strip()
            st_site = site_stats()
            n_ct = c.execute("SELECT COUNT(*) FROM contests").fetchone()[0]
            n_disc = c.execute("SELECT COUNT(*) FROM discussions").fetchone()[0]
            n_art = c.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
            # 只数真正待处理的 open/processing；'done' 也是已完成，不能算待处理
            tk_ph = ",".join("?" for _ in core.TICKET_OPEN_STATUSES)
            n_tk = c.execute(
                f"SELECT COUNT(*) FROM tickets WHERE COALESCE(status,'open') IN ({tk_ph})",
                core.TICKET_OPEN_STATUSES).fetchone()[0]
            rules = """<div class="warnbox">删除题目会连带删除该题的所有提交记录与文件，且不可恢复；建议先拍快照。封禁（含注销）只打标记并清除该用户会话，<b>不删除任何信息</b>；非管理员看到的署名统一为「封禁用户」，UID 永久保留不复用，可随时解封恢复。
<b>禁言</b>只是禁止其发布讨论与普通工单（仍可提交权限变更工单申请解除，且同时只能有一个处理中的工单），不影响浏览、提交与评测。
<b>处罚</b>用于标记作弊者：用户名全站显示为棕名、扣除信用分（0~100）、咕值中的基础信用项归零，并记录与通知本人；可多次处罚叠加扣分，也可撤销（解除棕名、信用分恢复满分，历史记录保留）。超级管理员与管理员账号不可被处罚。拥有任一管理权限的用户全站署名显示为<span class="name-admin">紫名</span>。</div>"""
            overview = f"""<div class="card"><h2>站点概况</h2>
<div class="head-stats"><div><b>{st_site['users']}</b>用户</div><div><b>{st_site['problems']}</b>题目</div>
<div><b>{n_ct}</b>比赛</div><div><b>{st_site['submissions']}</b>提交</div>
<div><b>{n_disc}</b>讨论</div><div><b>{n_art}</b>专栏</div><div><b>{n_tk}</b>待处理工单</div></div>
<p class="meta">管理功能已按类别拆到上面的选项卡，点标签切换即可；每个操作完成后会自动回到你所在的选项卡。</p></div>{rules}"""

            panels = [("overview", "概览", job_html + overview)]
            if prob_card or lists_card:
                panels.append(("problems", "题目&题单管理", prob_card + lists_card))
            if ct_card or rating_card:
                panels.append(("contests", "比赛", ct_card + rating_card))
            if discuss_card:
                panels.append(("discuss", "讨论", discuss_card))
            if solution_card:
                panels.append(("articles", "专栏", solution_card))
            if ticket_card:
                panels.append(("tickets", f"工单（{n_tk}）" if n_tk else "工单", ticket_card))
            if user_card:
                panels.append(("users", "用户", user_card + punish_card))
            judge_html = rejudge_card + judge_card + (sandbox_card if is_super else "")
            if judge_html.strip():
                panels.append(("judge", "评测", judge_html))
            if perm_card:
                panels.append(("perms", "权限", perm_card))
            if ip_card:
                panels.append(("security", "安全", ip_card))
            if is_super or P["backup"]:     # 备份：持有「备份服务器数据」权限即可
                panels.append(("snapshot", "保存快照", snapshot_card_html(
                    self._qget("job"), self._qget("msg"))))
            if is_super:                    # 数据导入只对超管开放（整站覆写，风险最高）
                panels.append(("import", "数据导入", import_card_html(self._qget("job"))))

            keys = [x[0] for x in panels]
            if tab_sel not in keys:
                tab_sel = keys[0]
            tab_bar = '<div class="tabs">' + "".join(
                f'<a class="tab {"sel" if k == tab_sel else ""}" href="/manage?tab={k}">{lbl}</a>'
                for k, lbl, _ in panels) + "</div>"
            current_html = next(h for k, _, h in panels if k == tab_sel)
            body = f"""<h1>管理面板</h1>{flash}{tab_bar}{current_html}"""
            poll = r"""<script>
function rjEsc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){
  return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
function rjState(t){
  if(t.cancelled && !t.finished){return '已取消';}
  if(t.running){return '运行中';}
  if(t.finished){return '已完成';}
  return '排队中';
}
function rjRender(j){
  var box=document.getElementById('jobbox'); if(!box) return;
  var ts=j.tasks||[];
  if(!ts.length){ box.innerHTML='<p class="meta">当前没有重测任务。</p>'; return; }
  var h='';
  ts.forEach(function(t){
    h+='<div class="rj-task"><b>'+rjEsc(t.label)+'</b> · '+rjState(t)
      +(t.silent?' · <span class="meta">静默</span>':'')
      +'<div class="meta">进度 '+t.done+'/'+t.total+' · 成功 '+t.ok+' · 失败 '+t.failed
      +(t.created_at?' · 加入于 '+rjEsc(t.created_at):'')+'</div>';
    if(t.errors && t.errors.length){
      h+='<div class="meta">'+rjEsc(t.errors.join('；'))+'</div>';
    }
    h+='</div>';
  });
  if(j.queued){ h+='<p class="meta">队列中还有 '+j.queued+' 条提交待重测。</p>'; }
  box.innerHTML=h;
}
setInterval(function(){
  if(!document.getElementById('jobbox')) return;
  fetch('/admin/rejudge_status').then(function(r){return r.json()}).then(rjRender).catch(function(){});
},2000);
/* 所有 POST 表单自动带上当前 tab，操作完还留在本选项卡 */
(function(){
  var tab = new URLSearchParams(location.search).get('tab') || 'overview';
  document.querySelectorAll('form').forEach(function(f){
    if((f.getAttribute('method')||'').toLowerCase() !== 'post'){ return; }
    if(f.querySelector('input[name="tab"]')){ return; }
    var i = document.createElement('input');
    i.type='hidden'; i.name='tab'; i.value=tab;
    f.appendChild(i);
  });
})();
</script>"""
            conn.close()
            return self.send(200, page("管理", body, user, "manage",
                                       extra_script=poll + (CHUNK_UPLOAD_JS if is_super else "")))
        return False
