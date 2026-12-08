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





class GetContestRoutesMixin:
    def _get_contest(self, path, user, conn, c):
        if path == "/submit":
            pid = self.params().get("problem_id", "")
            rows = c.execute("SELECT id,title,domain,owner_uid FROM problems ORDER BY id").fetchall()
            opts = "".join(f'<option value="{r["id"]}" {"selected" if str(r["id"])==str(pid) else ""}>{r["id"]}. {esc(r["title"])}</option>'
                           for r in rows if core.can_see_row(user, r, "problem"))
            langs = "".join(f'<option value="{k}">{v["name"]}</option>' for k, v in core.LANGS.items())
            body = f"""<div class="tabs"><a class="tab sel" href="/submit">提交代码</a>
<a class="tab" href="/submissions">我的提交</a></div>
<div class="card" style="max-width:820px"><h1>提交代码</h1>
<form method="post" action="/submit"><div class="row"><div><label>题目</label><select name="problem_id">{opts}</select></div>
<div><label>语言</label><select name="language">{langs}</select></div></div>
<label>代码</label><textarea id="code" name="code" rows="18" placeholder="粘贴代码，或使用半屏 IDE..."></textarea>
<div style="margin-top:14px"><button class="btn" type="submit">提交评测</button></div></form></div>"""
            conn.close()
            cm_head, cm_script = cm_submit_assets()
            return self.send(200, page("提交", body, user, "submit", cm_head, cm_script))

        if path == "/contests":
            q = self.params().get("q", "").strip()
            if q:
                kw = "%" + q + "%"
                rows = c.execute("""SELECT ct.*,u.nickname FROM contests ct JOIN users u ON ct.owner_uid=u.uid
                    WHERE ct.title LIKE ? OR ct.description LIKE ? OR CAST(ct.id AS TEXT) LIKE ?
                    ORDER BY ct.id DESC""", (kw, kw, kw)).fetchall()
            else:
                rows = c.execute("SELECT ct.*,u.nickname FROM contests ct JOIN users u ON ct.owner_uid=u.uid ORDER BY ct.id DESC").fetchall()
            rows = [r for r in rows if core.can_see_row(user, r, "contest")]
            is_admin = core.has_perm(user, "problem")
            rows, pager = self.paginate(rows)
            cards = ""
            for r in rows:
                now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                state = "进行中" if r["start_time"] <= now <= r["end_time"] else ("未开始" if now < r["start_time"] else "已结束")
                dom = self.domain_badge(r["domain"]) if is_admin else ""
                rated_tag = ('<span class="tag" style="background:#fff3e0;color:#b26a00">计入 Rating</span>'
                             if core._rg(r, "rated", 0) else "")
                cards += f"""<div class="card"><h2><a href="/contest/{r['id']}">{esc(r['title'])}</a>{self.rule_badge(r)}{dom}{rated_tag}<span class="tag">{state}</span></h2>
<p class="meta">{esc(r['start_time'])} ~ {esc(r['end_time'])} · 举办者 {self.shown(r, 'nickname', 'owner_uid')}</p>
<div class="desc">{core.md_render(r['description'])}</div></div>"""
            body = f"""<div class="tabs"><a class="tab sel" href="/contests">比赛列表</a>
{('<a class="tab" href="/create_contest">+ 创建比赛</a>' if user else '')}</div>
<div class="card"><form method="get" action="/contests" class="row" style="align-items:end">
<div style="flex:3"><label>搜索（编号 / 名称 / 描述）</label><input name="q" value="{esc(q)}" placeholder="如：练习赛"></div>
<div style="flex:0 0 auto"><button class="btn" type="submit">搜索</button><a href="/contests" class="btn grey">重置</a></div></form></div>
{('<div class="quota">已创建 ' + str(c.execute('SELECT COUNT(*) FROM contests WHERE owner_uid=?',(user['uid'],)).fetchone()[0]) + ' 场比赛 · 无数量限制；普通用户新建比赛默认隐藏，可通过「申请比赛」工单申请公开</div>') if user else ''}
{cards or '<div class="card">暂无比赛</div>'}{pager}"""
            conn.close()
            return self.send(200, page("比赛", body, user, "contests"))

        m = re.fullmatch(r"/contest/(\d+)/edit", path)
        if m:
            cid = int(m.group(1))
            if self.need_login(user):
                conn.close()
                return
            ct = c.execute("SELECT * FROM contests WHERE id=?", (cid,)).fetchone()
            if not ct:
                conn.close()
                return self.send(404, page("404", "<div class='card'>比赛不存在</div>", user))
            if not core.has_perm(user, "contest") and user["uid"] != ct["owner_uid"]:
                conn.close()
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1><p>只能编辑自己创建的比赛</p></div>", user))
            if not self.visible(user, "contest", cid):
                conn.close()
                return self.hidden_404(user, "比赛")
            is_admin = core.has_perm(user, "contest")
            dom_field = self.domain_select(ct["domain"]) if is_admin else ""
            s = core.contest_settings(ct)
            chosen = s["pids"]
            plist, score_rows = "", ""
            for pid in chosen:
                pp = c.execute("SELECT id,title,tags,difficulty,domain,owner_uid FROM problems WHERE id=?", (pid,)).fetchone()
                if not pp or not core.can_see_row(user, pp, "problem"):
                    continue
                remove_btn = (f'<form class="inline" method="post" action="/contest/{cid}/remove_problem" '
                              f'onsubmit="return confirm(\'移除赛题 #{pid}？\')">'
                              f'<input type="hidden" name="problem_id" value="{pid}">'
                              '<button class="btn red sm" type="submit">移除</button></form>')
                full = s["scores"].get(pid, 100)
                plist += f"""<tr><td>{pp['id']}</td><td><a href="/problem/{pp['id']}?contest={cid}">{esc(pp['title'])}</a></td>
<td>{self.tag_badges(pp['tags'])}</td><td>{self.diff_badge(pp['difficulty'])}</td><td>{full}</td><td>{remove_btn}</td></tr>"""
                score_rows += f"""<tr><td>{pid}</td><td>{esc(pp['title'])}</td>
<td style="width:130px"><input name="score_{pid}" type="number" min="0" max="100000" value="{full}"></td></tr>"""
            score_block = ""
            if score_rows:
                score_block = (f'<div data-rules="ioi oi leduo atcoder codeforces ioi_strict">'
                               f'<h3 style="margin-top:18px">每题满分</h3>'
                               f'<p class="meta">工单要求「每道题满分需输入（ICPC 除外）」。'
                               f'评测按百分制折算到这里的满分；留空或不合法按 100 分。</p>'
                               f'<table class="score-table"><tr><th>题号</th><th>题目</th><th>满分</th></tr>'
                               f'{score_rows}</table></div>')
            limit_txt = ("管理权限不限赛题数" if is_admin else
                         f"普通用户最多 {MAX_CONTEST_PROBLEMS} 道（当前 {len(chosen)}/{MAX_CONTEST_PROBLEMS}）")
            body = f"""<h1>编辑比赛 #{cid}</h1>
<div class="card"><form method="post" action="/contest/{cid}/edit">
<label>比赛名称</label><input name="title" value="{esc(ct['title'])}" required>
<label>描述（支持 Markdown）</label><textarea name="description" rows="4" data-md-preview>{esc(ct['description'])}</textarea>
<div class="row"><div><label>开始时间</label><input name="start_time" value="{esc(ct['start_time'])}"></div>
<div><label>结束时间</label><input name="end_time" value="{esc(ct['end_time'])}"></div></div>
{dom_field}
{self.rule_select(s["rule"])}{self.rule_settings_form(ct)}
{score_block}
<div style="margin-top:14px"><button class="btn" type="submit">保存比赛设置</button>
<a class="btn grey" href="/contest/{cid}">返回比赛</a></div></form></div>
<div class="card"><h2>赛题管理</h2><p class="meta">{limit_txt} · 添加时只需输入题号；满分在上方表单中设置</p>
<form method="post" action="/contest/{cid}/add_problem" class="row" style="align-items:end">
<div style="flex:3"><label>添加赛题（题号）</label><input name="problem_id" type="number" min="1" required placeholder="如 4"></div>
<div style="flex:0 0 auto"><button class="btn" type="submit">添加赛题</button></div></form>
<table style="margin-top:12px"><tr><th>编号</th><th>题目</th><th>标签</th><th>难度</th><th>满分</th><th>操作</th></tr>
{plist or '<tr><td colspan="6">暂无赛题</td></tr>'}</table></div>"""
            conn.close()
            return self.send(200, page("编辑比赛", body, user, "contests"))

        m = re.fullmatch(r"/contest/(\d+)/submissions", path)
        if m:
            cid = int(m.group(1))
            if not self.visible(user, "contest", cid):
                conn.close()
                return self.hidden_404(user, "比赛")
            ctrow = c.execute("SELECT * FROM contests WHERE id=?", (cid,)).fetchone()
            raw_rows = c.execute("""SELECT s.*,p.title FROM submissions s LEFT JOIN problems p ON s.problem_id=p.id
                WHERE s.contest_id=? ORDER BY s.id DESC""", (cid,)).fetchall()
            # 封榜后不展示封榜时刻之后的提交；隐藏题目的提交对看不到该题的人也不展示
            mode, _note = core.contest_board_mode(ctrow, user)
            freeze_at = str(core._rg(ctrow, "freeze_time", "") or "") if ctrow is not None else ""
            seen_pid = {}
            rows = []
            for r in raw_rows:
                pid = int(r["problem_id"] or 0)
                if pid not in seen_pid:
                    prow = c.execute("SELECT domain,owner_uid FROM problems WHERE id=?", (pid,)).fetchone()
                    seen_pid[pid] = bool(prow and core.can_see_row(user, prow, "problem"))
                if not seen_pid[pid]:
                    continue
                if mode == "frozen" and freeze_at and str(r["created_at"] or "") > freeze_at:
                    continue
                rows.append(r)
            rows, pager = self.paginate(rows)
            trs = ""
            for r in rows:
                st_html, score_txt = self.score_cell_text(ctrow, r, user, c)
                trs += f"""<tr><td><a href="/result/{r['id']}">#{r['id']}</a></td><td>{self.shown(r)}</td>
<td><a href="/problem/{r['problem_id']}">{esc(r['title'] or r['problem_id'])}</a></td>
<td>{st_html}</td><td>{esc(score_txt)}</td><td class="meta">{r['created_at']}</td>
<td><button class="btn grey sm" type="button" onclick="ojCopyUrl('/result/{r['id']}/code', this)">复制</button></td></tr>"""
            head = (self.rule_box(ctrow, user) +
                    ('<div class="warnbox">该赛制在比赛进行中不公开分数，赛后统一公布。</div>'
                     if ctrow is not None and not core.contest_score_visible(ctrow, user) else ''))
            body = f"""<h1>本赛提交记录</h1>{head}
<div class="card"><a href="/contest/{cid}" class="btn grey">← 返回比赛</a></div>
<div class="card"><table><tr><th>ID</th><th>用户</th><th>题目</th><th>结果</th><th>得分</th><th>时间</th><th>代码</th></tr>
{trs or '<tr><td colspan="7">暂无提交</td></tr>'}</table>{pager}</div>"""
            conn.close()
            return self.send(200, page("本赛记录", body, user, "contests"))

        m = re.fullmatch(r"/contest/(\d+)", path)
        if m:
            cid = int(m.group(1))
            ct = c.execute("SELECT ct.*,u.nickname FROM contests ct JOIN users u ON ct.owner_uid=u.uid WHERE ct.id=?", (cid,)).fetchone()
            if not ct:
                conn.close()
                return self.send(404, page("404", "<div class='card'>比赛不存在</div>", user))
            if not core.can_see_row(user, ct, "contest"):
                conn.close()
                return self.hidden_404(user, "比赛")
            dom_badge = self.domain_badge(ct["domain"]) if core.has_perm(user, "contest") else ""
            can_edit = bool(user and (core.has_perm(user, "contest") or user["uid"] == ct["owner_uid"]))
            can_manage = core.has_perm(user, "contest")
            owner_tools = ""
            if can_edit:
                owner_tools = f"""<div class="btnline" style="margin-top:12px">
<a class="btn blue sm" href="/contest/{cid}/edit">编辑比赛</a>
<a class="btn orange sm" href="/contest/{cid}/submissions">本赛记录</a>
<form class="inline" method="post" action="/contest/{cid}/delete" data-confirm="删除比赛《{esc(ct['title'])}》？该操作不可恢复。">
<button class="btn red sm" type="submit">删除比赛</button></form></div>"""
            cs = core.contest_settings(ct)
            hack_on = bool(cs["hack_enabled"])
            allowed_tabs = ("desc", "problems", "rank", "hack", "vp") if hack_on else ("desc", "problems", "rank", "vp")
            q = self.params()
            tab = q.get("tab", "desc")
            flash = ""
            if q.get("msg"):
                flash = f'<div class="okbox">{esc(q["msg"])}</div>'
            if q.get("err"):
                flash += f'<div class="err">{esc(q["err"])}</div>'
            if tab not in allowed_tabs:
                tab = "desc"
            hack_sel = "sel" if tab == "hack" else ""
            hack_tab = (f'<a class="tab {hack_sel}" '
                        f'href="/contest/{cid}?tab=hack">Hack</a>') if hack_on else ""
            tabs = f"""<div class="tabs">
<a class="tab {'sel' if tab=='desc' else ''}" href="/contest/{cid}?tab=desc">比赛描述</a>
<a class="tab {'sel' if tab=='problems' else ''}" href="/contest/{cid}?tab=problems">题目列表</a>
<a class="tab {'sel' if tab=='rank' else ''}" href="/contest/{cid}?tab=rank">排行榜</a>
<a class="tab {'sel' if tab=='vp' else ''}" href="/contest/{cid}?tab=vp">VP</a>{hack_tab}</div>
{self.rule_box(ct, user)}"""
            if tab == "problems":
                rows_html = ""
                show_full = cs["rule"] != "icpc"
                for pid in cs["pids"]:
                    pp = c.execute("SELECT id,title,tags,difficulty,domain,owner_uid FROM problems WHERE id=?", (pid,)).fetchone()
                    if not pp or not core.can_see_row(user, pp, "problem"):
                        continue
                    remove_btn = ""
                    if can_manage:
                        remove_btn = (f'<form class="inline" method="post" action="/contest/{cid}/remove_problem" '
                                      f'onsubmit="return confirm(\'从比赛中移除题目 #{pid}？\')">'
                                      f'<input type="hidden" name="problem_id" value="{pid}">'
                                      '<input type="hidden" name="back" value="detail">'
                                      '<button class="btn red sm" type="submit">移除</button></form>')
                    full_td = f'<td>{cs["scores"].get(pid, 100)}</td>' if show_full else ""
                    rows_html += f"""<tr><td>{pp['id']}</td><td><a href="/problem/{pp['id']}?contest={cid}">{esc(pp['title'])}</a></td>
<td>{self.tag_badges(pp['tags'])}</td><td>{self.diff_badge(pp['difficulty'])}</td>{full_td}<td>{remove_btn}</td></tr>"""
                op_th = "<th>操作</th>" if can_manage else ""
                full_th = "<th>满分</th>" if show_full else ""
                ncols = 4 + (1 if show_full else 0) + (1 if can_manage else 0)
                empty_row = f'<tr><td colspan="{ncols}">暂无赛题</td></tr>'
                panel = f"""<div class="card"><h2>赛题列表</h2><table>
<tr><th>编号</th><th>题目</th><th>标签</th><th>难度</th>{full_th}{op_th}</tr>{rows_html or empty_row}</table></div>"""
            elif tab == "rank":
                rate_box = ""
                if cs["rated"]:
                    if cs["rating_done"]:
                        rate_box = ('<div class="okbox">本场 Rating 已自动结算完成，'
                                    '参赛者的 Rating 变化已写入个人主页。</div>')
                    else:
                        rate_box = ('<div class="warnbox">本场计入 Rating，比赛结束后系统会'
                                    '自动结算，无需举办者审批或点击。</div>')
                panel = f"""<div class="card"><h2>排行榜</h2>{rate_box}{self._rank_html(c, cid, ct, user)}</div>"""
            elif tab == "vp":
                panel = (self._vp_panel(c, cid, ct, user)
                         + f'<div class="card"><h2>VP 榜单</h2>'
                           f'{self._rank_html(c, cid, ct, user, vp_mode=True)}</div>')
            elif tab == "hack":
                panel = self._hack_panel(c, cid, ct, user)
            else:
                panel = f"""<div class="card"><h2>比赛描述</h2><div class="desc">{core.md_render(ct['description'])}</div></div>"""
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            state = ("进行中" if ct["start_time"] <= now_str <= ct["end_time"] else
                     ("未开始" if now_str < ct["start_time"] else "已结束"))
            n_prob = 0
            for pid in [x.strip() for x in ct["problem_ids"].split(",") if x.strip()]:
                pp = c.execute("SELECT domain FROM problems WHERE id=?", (pid,)).fetchone()
                if pp and core.can_see_row(user, pp, "problem"):
                    n_prob += 1
            n_sub = c.execute("SELECT COUNT(*) FROM submissions WHERE contest_id=?", (cid,)).fetchone()[0]
            top = f"""<div class="card page-head"><div><h1>{esc(ct['title'])} {self.rule_badge(ct)}{dom_badge}</h1>
<p class="meta">{esc(ct['start_time'])} ~ {esc(ct['end_time'])} · {self.shown(ct, 'nickname', 'owner_uid')}</p>{owner_tools}</div>
<div class="head-stats"><div><b>{state}</b>状态</div><div><b>{n_prob}</b>赛题</div><div><b>{n_sub}</b>提交</div></div></div>"""
            hack_link = f'<a href="/contest/{cid}?tab=hack">Hack</a>' if hack_on else ""
            hack_info = '<dt>Hack</dt><dd>' + ('启用' if hack_on else '未启用') + '</dd>'
            rating_info = ('<dt>Rating</dt><dd>' +
                           ('已自动结算' if cs["rating_done"] else
                            ('计入，赛后自动结算' if cs["rated"] else '不计入')) +
                           '</dd>')
            connx = c.connection
            my_vp = core.active_vp(connx, cid, user["uid"]) if user else None
            vp_info = ""
            if my_vp:
                vp_info = f'<div class="vpbox" style="margin-top:12px">VP 进行中，截止 {esc(my_vp["end_at"])}。' \
                          f'<a href="/contest/{cid}?tab=vp">查看 VP 榜单 →</a></div>'
            side = f"""<aside class="detail-side">
<div class="card"><h3>比赛信息</h3><dl class="info-list">
<dt>比赛编号</dt><dd>{cid}</dd><dt>赛制</dt><dd>{esc(core.RULE_LABELS[cs['rule']])}</dd><dt>状态</dt><dd>{state}</dd>
<dt>开始时间</dt><dd class="meta">{esc(ct['start_time'])}</dd>
<dt>结束时间</dt><dd class="meta">{esc(ct['end_time'])}</dd>
<dt>举办者</dt><dd>{self.shown(ct, 'nickname', 'owner_uid')}</dd><dt>赛题数</dt><dd>{n_prob}</dd>
{hack_info}{rating_info}</dl>{vp_info}</div>
<div class="card"><h3>快捷入口</h3><div class="side-links">
<a href="/contest/{cid}?tab=desc">比赛描述</a><a href="/contest/{cid}?tab=problems">题目列表</a>
<a href="/contest/{cid}?tab=rank">排行榜</a><a href="/contest/{cid}?tab=vp">VP 虚拟参赛</a>{hack_link}
<a href="/contest/{cid}/submissions">本赛记录</a></div></div></aside>"""
            body = tabs + flash + top + f'<div class="detail-grid"><div class="detail-main">{panel}</div>{side}</div>'
            conn.close()
            return self.send(200, page(ct["title"], body, user, "contests"))
        return False
