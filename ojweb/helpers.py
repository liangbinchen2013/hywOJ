# -*- coding: utf-8 -*-
"""hywOJ Web 子模块：页面片段与可见性辅助方法。

由原 oj_server.py 按页面资产 / 路由 / 上传 / 基础 Handler 拆分，行为不变。
"""

import os, sys, json, html, urllib.parse, re, time, threading, secrets, shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import datetime

import oj_core as core

from .state import *
from .assets import *



class HelperMixin:
    # ---------- 域（仅管理员可见）----------
    def domain_select(self, cur="public"):
        """域设置下拉。只在管理员界面调用，普通用户界面不出现任何域相关内容。"""
        cur = core.normalize_domain(cur)
        opts = "".join(
            f'<option value="{d}" {"selected" if d == cur else ""}>{core.DOMAIN_LABELS[d]}</option>'
            for d in core.DOMAINS)
        return f'<label>域</label><select name="domain">{opts}</select>'

    def domain_badge(self, domain):
        """域标记，仅管理员界面调用。"""
        d = core.normalize_domain(domain)
        cls = "hide" if d == "hidden" else ""
        return f'<span class="tag {cls}">{core.DOMAIN_LABELS[d]}</span>'

    # ---------- 比赛赛制 ----------
    def rule_badge(self, ct):
        r = core.normalize_rule(core._rg(ct, "rule", core.DEFAULT_RULE))
        return f'<span class="rule-badge">赛制 {esc(core.RULE_LABELS[r])}</span>'

    def rule_select(self, cur="ioi"):
        cur = core.normalize_rule(cur)
        opts = "".join(
            f'<option value="{k}" {"selected" if k == cur else ""}>{esc(label)}</option>'
            for k, label, _ in core.CONTEST_RULES)
        return (f'<label>赛制</label><select name="rule" id="ruleSel">{opts}</select>'
                f'<div class="meta" id="ruleDesc" style="margin-top:6px"></div>')

    def rule_settings_form(self, ct):
        """赛制参数输入区（不含 card 外壳）。data-rules 控制按赛制显隐。"""
        s = core.contest_settings(ct)
        v = s  # 简写

        def field(rules, label, name, value, hint="", typ="number", extra=""):
            return (f'<div class="field" data-rules="{rules}"><label>{label}</label>'
                    f'<input name="{name}" type="{typ}" value="{esc(value)}" {extra}>'
                    f'<span class="hint">{hint}</span></div>')

        parts = [
            field("icpc", "封榜时刻", "freeze_time", v["freeze_time"],
                  "格式 2026-12-01 15:00:00；留空表示不封榜。封榜后普通用户榜单冻结，赛后解冻。", "text",
                  'placeholder="留空不封榜"'),
            field("icpc atcoder", "错误提交罚时（分钟）", "penalty_min", v["penalty_min"],
                  "ICPC 每次错误提交加罚时（默认 20）；AtCoder 常设为 5。CE 不计罚时。", "number", 'min="0"'),
            field("leduo", "每次提交衰减比例", "leduo_decay", v["leduo_decay"],
                  "乐多：得分 × 该比例^提交次数，默认 0.95。", "number", 'step="0.01" min="0.01" max="1"'),
            field("leduo", "最低分比例", "leduo_floor", v["leduo_floor"],
                  "衰减到该比例后封底，默认 0.7（工单里的 0.7）。", "number", 'step="0.01" min="0" max="1"'),
            field("codeforces", "每次错误提交扣分", "cf_submit_penalty", v["cf_submit_penalty"],
                  "Codeforces 提交罚分，默认 50。", "number", 'min="0"'),
            field("codeforces", "时间罚分分母 N", "cf_time_penalty", v["cf_time_penalty"],
                  "每分钟扣「该题满分 / N」，默认 N=250。", "number", 'min="1"'),
            field("codeforces", "最低分比例", "cf_min_ratio", v["cf_min_ratio"],
                  "分值下降的保底比例，默认 0.3（工单里的 0.3）。", "number", 'step="0.01" min="0" max="1"'),
            field("all", "Hack 成功加分", "hack_success_score", v["hack_success_score"],
                  "Hack 成功时给发起者的加分，默认 100。", "number", 'min="0"'),
            field("all", "Hack 失误罚分", "hack_fail_penalty", v["hack_fail_penalty"],
                  "Hack 失败时扣发起者的分，默认 50（工单要求可输入）。", "number", 'min="0"'),
        ]
        checked = "checked" if v["hack_enabled"] else ""
        chk = (f'<div class="chkline" data-rules="all"><input type="checkbox" id="hackEnabled" '
               f'name="hack_enabled" value="1" {checked}>'
               f'<label for="hackEnabled" style="margin:0">启用 Hack（参照 Codeforces）</label></div>'
               f'<span class="hint" data-rules="all" style="display:block;margin-bottom:8px">'
               f'比赛结束、提交锁定后，参赛者可查看他人已通过的提交并发起 Hack；'
               f'管理员也可在 Hack 页手动提前开放。成功加分、失误罚分，被 Hack 成功的提交作废。</span>')
        rated_checked = "checked" if v["rated"] else ""
        rated_chk = (f'<div class="chkline" data-rules="all"><input type="checkbox" id="ratedChk" '
                     f'name="rated" value="1" {rated_checked}>'
                     f'<label for="ratedChk" style="margin:0">计入 Rating（比赛结束后自动结算）</label></div>'
                     f'<span class="hint" data-rules="all" style="display:block;margin-bottom:8px">'
                     f'比赛结束后系统自动按 Elo 结算，无需举办者审批或点击；结果写入个人主页的 Rating 曲线，每场只结算一次。</span>')
        desc_json = json.dumps(core.RULE_DESC, ensure_ascii=False)
        script = f"""<script>
(function(){{
  var sel=document.getElementById('ruleSel'), desc=document.getElementById('ruleDesc');
  var D={desc_json};
  function apply(){{
    var r=sel?sel.value:'ioi';
    if(desc) desc.textContent=D[r]||'';
    document.querySelectorAll('[data-rules]').forEach(function(el){{
      var list=(el.getAttribute('data-rules')||'').split(/\\s+/);
      el.style.display=(list.indexOf('all')>=0||list.indexOf(r)>=0)?'':'none';
    }});
  }}
  if(sel) sel.addEventListener('change',apply);
  apply();
}})();
</script>"""
        return (f'<h3 style="margin-top:18px">赛制参数</h3>'
                f'<p class="meta">仅对当前选中的赛制生效；未涉及的参数会保存但不会计分。</p>'
                f'<div class="settings-grid">{"".join(parts)}</div>{chk}{rated_chk}{script}')

    def rule_box(self, ct, user=None):
        """比赛详情页的赛制说明条（隐藏题不参与满分统计，避免泄露题号/分值）。"""
        s = core.contest_settings(ct)
        r = s["rule"]
        extras = []
        if r == "icpc":
            extras.append(f"每次错误提交罚时 {s['penalty_min']} 分钟")
            extras.append("已设置封榜 " + s["freeze_time"] if s["freeze_time"] else "未封榜")
        elif r == "atcoder":
            extras.append(f"每次错误提交罚时 {s['penalty_min']} 分钟")
        elif r == "leduo":
            extras.append(f"衰减 {s['leduo_decay']} / 下限 {s['leduo_floor']}")
        elif r == "codeforces":
            extras.append(f"提交罚分 {s['cf_submit_penalty']} · 时间罚分 满分/{s['cf_time_penalty']} 每分钟 · 保底 {s['cf_min_ratio']}")
        if s["hack_enabled"]:
            extras.append(f"启用 Hack（成功 +{s['hack_success_score']} / 失误 -{s['hack_fail_penalty']}）")
        totals = ""
        if r != "icpc" and s["scores"]:
            conn = core.db()
            parts = []
            for pid, full in s["scores"].items():
                row = conn.execute("SELECT domain,owner_uid FROM problems WHERE id=?",
                                   (int(pid),)).fetchone()
                if row and core.can_see_row(user, row, "problem"):
                    parts.append(f"{pid} 题 {full} 分")
            conn.close()
            totals = ", ".join(parts)
        if totals:
            extras.append("满分：" + totals)
        more = (" · " + " · ".join(extras)) if extras else ""
        return (f'<div class="rulebox"><b>赛制：{esc(core.RULE_LABELS[r])}</b> · '
                f'{esc(core.RULE_DESC[r])}{esc(more)}</div>')

    def st_badge(self, status):
        """状态徽章：CANCELLED 之类显示中文。"""
        st = status or ""
        return f'<span class="st {st}">{esc(core.status_text(st))}</span>'

    def score_cell_text(self, ct, s_row, user, c=None):
        """按赛制脱敏后的 (状态 HTML, 得分文本)。用于结果页与记录列表。"""
        cid = int(s_row["contest_id"] or 0)
        if not cid:
            return (self.st_badge(s_row["status"]), str(s_row["score"]))
        ctrow = ct
        if ctrow is None and c is not None:
            ctrow = c.execute("SELECT * FROM contests WHERE id=?", (cid,)).fetchone()
        if ctrow is None:
            return (self.st_badge(s_row["status"]), str(s_row["score"]))
        stt = core.contest_settings(ctrow)
        if not core.contest_score_visible(ctrow, user):
            return '<span class="st PENDING">已评测</span>', "—"
        if stt["rule"] == "icpc":
            label = "通过" if s_row["status"] == "AC" else "未通过"
            cls = "AC" if s_row["status"] == "AC" else "WA"
            return f'<span class="st {cls}">{label}</span>', "—"
        full = stt["scores"].get(str(s_row["problem_id"]), 100)
        try:
            val = core._sub_effective(s_row, full)
        except Exception:
            val = s_row["score"]
        return (self.st_badge(s_row["status"]), str(val))

    def hidden_404(self, user, what="内容"):
        """隐藏域内容对非管理员统一回 404，不泄露存在性。"""
        return self.send(404, page("404", f"<div class='card'>{what}不存在</div>", user))

    def diff_badge(self, name):
        """洛谷八档难度标签。"""
        d = core.normalize_difficulty(name)
        return f'<span class="tag diff diff-{core.diff_index(d)}">{esc(d)}</span>'

    def rating_badge(self, rating, show_title=True):
        """Rating 徽章（未参加过计分比赛时显示「未定级」）。"""
        try:
            r = int(rating or 1500)
        except (TypeError, ValueError):
            r = 1500
        color = core.rating_color(r)
        title = core.rating_title(r)
        tip = f' <span class="meta">{title}</span>' if show_title else ""
        return (f'<span class="rating-badge" style="background:{color}">{r}</span>{tip}')

    def tag_badges(self, value, empty="无"):
        """把标签串渲染成彩色 badge，颜色取自预设标签库（实例内缓存）。"""
        names = core.split_tags(value)
        if not names:
            return f'<span class="meta">{empty}</span>'
        colors = getattr(self, "_tag_colors", None)
        if colors is None:
            colors = {t["name"]: t["color"] for t in core.list_tags()}
            self._tag_colors = colors
        return "".join(f'<span class="tag-chip" style="background:{colors.get(n, "#78909c")}">{esc(n)}</span>'
                       for n in names)

    def tag_checkboxes(self, selected=""):
        """题目表单里的预设标签多选区，按颜色分组。"""
        chosen = set(core.split_tags(selected))
        tags = core.list_tags()
        if not tags:
            return '<span class="meta">暂无预设标签，请先在题库页「标签管理」添加</span>'
        groups = {}
        for t in tags:
            groups.setdefault(t["color"], []).append(t)
        parts = []
        for color, items in groups.items():
            boxes = "".join(
                f'<label class="tagopt"><input type="checkbox" name="tags" value="{esc(t["name"])}" '
                f'{"checked" if t["name"] in chosen else ""}>'
                f'<span class="tag-chip" style="background:{color}">{esc(t["name"])}</span></label>'
                for t in items)
            parts.append(f'<div class="tag-group-row"><span class="color-dot" style="background:{color}"></span>'
                         f'<div class="tag-group-items">{boxes}</div></div>')
        return "".join(parts)

    # ---------- 分页 ----------
    def paginate(self, rows, key="page", per_page=PAGE_SIZE, base=None):
        """把已过滤好的列表按 ?page=N 切片，返回 (当前页数据, 分页条 HTML)。
        key 可自定义，便于同一页面内多张表各翻各的页，互不干扰。"""
        params = {k: v for k, v in self.params().items() if v != ""}
        base = base or urllib.parse.urlparse(self.path).path
        total = len(rows)
        pages = max(1, (total + per_page - 1) // per_page)
        try:
            page = max(1, int(params.get(key, "1")))
        except (TypeError, ValueError):
            page = 1
        page = min(page, pages)
        cur = rows[(page - 1) * per_page: page * per_page]

        def link(n):
            q = dict(params)
            if n == 1:
                q.pop(key, None)
            else:
                q[key] = str(n)
            qs = urllib.parse.urlencode(q)
            return base + ("?" + qs if qs else "")

        info = f'<span class="info">共 {total} 条 · 每页 {per_page} · 第 {page}/{pages} 页</span>'
        if pages <= 1:
            return cur, f'<div class="pager">{info}</div>'
        nums = sorted({1, pages, *range(max(1, page - 2), min(pages, page + 2) + 1)})
        parts = [info]
        parts.append(f'<a class="pg" href="{link(page-1)}">« 上一页</a>' if page > 1
                     else '<span class="pg off">« 上一页</span>')
        prev = 0
        for n in nums:
            if n - prev > 1:
                parts.append('<span class="pg off">…</span>')
            parts.append(f'<span class="pg cur">{n}</span>' if n == page
                         else f'<a class="pg" href="{link(n)}">{n}</a>')
            prev = n
        parts.append(f'<a class="pg" href="{link(page+1)}">下一页 »</a>' if page < pages
                     else '<span class="pg off">下一页 »</span>')
        return cur, '<div class="pager">' + "".join(parts) + "</div>"

    def view_meta(self, c, pid, meta):
        """题目展示元数据以数据库为准。洛谷难度迁移只改了索引表 problems，
        题面 meta.json 仍是旧值，直接读会被 normalize_difficulty 兜底成「入门」。"""
        m = dict(meta)
        row = c.execute("SELECT title,difficulty,tags FROM problems WHERE id=?", (pid,)).fetchone()
        if row:
            for k in ("title", "difficulty", "tags"):
                if row[k] is not None:
                    m[k] = row[k]
        return m

    def visible(self, user, kind, ident):
        """按域判断当前用户能否看到该题目/比赛。

        隐藏域对「作者本人」与「有对应管理权限的人（题管/赛管）」同样可见，
        不再只有超级管理员能看。
        """
        try:
            ident = int(ident or 0)
        except (TypeError, ValueError):
            return False
        conn = core.db()
        if kind == "problem":
            row = conn.execute("SELECT domain,owner_uid FROM problems WHERE id=?", (ident,)).fetchone()
            perm = "problem"
        else:
            row = conn.execute("SELECT domain,owner_uid FROM contests WHERE id=?", (ident,)).fetchone()
            perm = "contest"
        conn.close()
        if not row:
            return False
        return core.can_see(user, row["domain"], row["owner_uid"], perm)

    def see(self, user, row, perm=None):
        """列表里按行判断可见性（行需含 domain 与 owner_uid）。"""
        return core.can_see_row(user, row, perm)

    def visible_posts(self, user, posts, c):
        """过滤讨论列表里绑定隐藏题的帖子，避免标题/题号泄漏。"""
        cache, out = {}, []
        for p in posts:
            if p["board"] != "problem":
                out.append(p)
                continue
            pid = int(p["problem_id"] or 0)
            if not pid:
                out.append(p)
                continue
            if pid not in cache:
                row = c.execute("SELECT domain,owner_uid FROM problems WHERE id=?",
                                (pid,)).fetchone()
                cache[pid] = bool(row and core.can_see_row(user, row, "problem"))
            if cache[pid]:
                out.append(p)
        return out

    def _token(self):
        for part in self.headers.get("Cookie", "").split(";"):
            if part.strip().startswith("oj_token="):
                return part.strip().split("=", 1)[1]
        return ""

    def _contest_running(self, c, pid):
        """题目是否处于进行中的比赛：返回 (bool, contest_id)"""
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for ct in c.execute("SELECT id,start_time,end_time,problem_ids FROM contests").fetchall():
            if str(pid) in [x.strip() for x in ct["problem_ids"].split(",")]:
                if ct["start_time"] <= now <= ct["end_time"]:
                    return True, ct["id"]
        return False, 0

    def _rank_html(self, c, cid, ct=None, user=None, vp_mode=False):
        """按赛制渲染排行榜：IOI/OI/乐多/AtCoder/CF/IOI严格 的分数榜，
        ICPC 的「过题数 + 罚时」榜，含封榜、Hack 加减分与题目满分折算。"""
        conn = c.connection
        if ct is None:
            ct = conn.execute("SELECT * FROM contests WHERE id=?", (cid,)).fetchone()
        if ct is None:
            return "<p class='meta'>比赛不存在</p>"
        st = core.contest_standings(conn, ct, user, vp_mode=vp_mode)
        tips = ""
        if vp_mode:
            tips = ("<div class='vpbox'>VP（虚拟参赛）成绩单独统计：以你开始 VP 的时刻作为比赛开始，"
                    "时长与正式比赛相同；<b>不计入正式排行榜</b>，也不能参与 Hack。</div>")
        if st["hidden"]:
            return (f"<div class='warnbox'>{esc(st['note'])}。"
                    f"本赛制在比赛进行中不公开排行榜，赛后统一展示；管理权限可随时查看。</div>")
        if st["frozen"]:
            tips += f"<div class='warnbox'>{esc(st['note'])}。封榜后的提交暂不显示，比赛结束后自动解冻。</div>"
        if not st["rows"]:
            return tips + ("<p class='meta'>暂无 VP 记录</p>" if vp_mode
                           else "<p class='meta'>暂无成绩记录</p>")
        rule, pids, letters, scores = st["rule"], st["pids"], st["letters"], st["scores"]
        icpc = rule == "icpc"
        show_penalty = rule in ("icpc", "atcoder", "codeforces")
        show_hack = st["hack_enabled"] and not vp_mode
        rdeltas = {}
        if not vp_mode and st["settings"].get("rated") and st["settings"].get("rating_done"):
            rdeltas = core.contest_rating_deltas(conn, cid)
        show_rating = bool(rdeltas)
        heads = ["<th>名次</th>", '<th style="text-align:left">选手</th>']
        heads.append("<th>过题</th>" if icpc else "<th>总分</th>")
        if show_penalty:
            heads.append("<th>罚时</th>")
        for pid in pids:
            sub = (f' <span class="meta">#{pid} · {scores[pid]}分</span>' if not icpc
                   else f' <span class="meta">#{pid}</span>')
            heads.append(f"<th>{letters[pid]}{sub}</th>")
        if show_hack:
            heads.append("<th>Hack</th>")
        if show_rating:
            heads.append("<th>Rating</th>")
        trs = ""
        for r in st["rows"]:
            me = " class='me'" if user and r["uid"] == user["uid"] else ""
            tds = [f'<td class="rank">{r["rank"]}</td>',
                   f'<td class="who">{self.shown({"uid": r["uid"], "username": r["username"]})}</td>',
                   f'<td><b>{r["solved"] if icpc else r["total"]}</b></td>']
            if show_penalty:
                tds.append(f'<td>{r["penalty"]}</td>')
            for pid in pids:
                cell = r["cells"].get(pid, {})
                cls = cell.get("cls", "cell-none")
                txt = esc(cell.get("text", "—"))
                if cell.get("pending"):
                    cls, txt = "cell-pending", txt + " ?"
                tds.append(f'<td class="{cls}">{txt}</td>')
            if show_hack:
                h = r["hack"]
                htxt = ("+" + str(h)) if h > 0 else (str(h) if h < 0 else "—")
                hcls = "hack-ok" if h > 0 else "hack-fail" if h < 0 else ""
                tds.append(f'<td class="{hcls}">{htxt}</td>')
            if show_rating:
                d = rdeltas.get(r["uid"])
                if d:
                    cls = "rt-up" if d["delta"] > 0 else ("rt-down" if d["delta"] < 0 else "meta")
                    txt = ("+" + str(d["delta"])) if d["delta"] > 0 else str(d["delta"])
                    tds.append(f'<td class="{cls}">{txt}</td>')
                else:
                    tds.append('<td class="meta">—</td>')
            trs += f"<tr{me}>{''.join(tds)}</tr>"
        return (tips + f'<div class="board-wrap"><table class="board">'
                f'<tr>{"".join(heads)}</tr>{trs}</table></div>'
                f'<p class="meta" style="margin-top:10px">'
                f'{esc(core.RULE_DESC[rule])}'
                f'{" · 同分并列" if rule not in ("icpc", "atcoder", "codeforces") else ""}'
                f'</p>')

    def _vp_panel(self, c, cid, ct, user):
        """VP（虚拟参赛）：比赛结束后以「现在」为起点重打一场，单独统计。"""
        conn = c.connection
        phase = core.contest_phase(ct)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        mins = core.contest_duration_minutes(ct)
        n_vp = conn.execute("SELECT COUNT(*) FROM vp_sessions WHERE contest_id=?", (cid,)).fetchone()[0]
        parts = ['<div class="card"><h2>VP 虚拟参赛</h2>',
                 f'<div class="rulebox">比赛结束后可以开始 VP：从点击开始的那一刻重新计时 {mins} 分钟，'
                 f'这段时间内的提交会单独记入 VP 榜单，<b>不影响正式成绩</b>，也不会被 Hack。'
                 f'每场每人一次，可随时「重置 VP」清空本次 VP 的提交重新开始。'
                 f'当前已有 {n_vp} 人次参与 VP。</div>']
        if not user:
            parts.append('<div class="warnbox">登录后即可开始 VP。</div></div>')
            return "".join(parts)
        act = core.active_vp(conn, cid, user["uid"])
        last = core.get_vp(conn, cid, user["uid"])
        if act:
            left = core._minutes_between(now, act["end_at"])
            parts.append(
                f'<div class="vpbox"><b>VP 进行中</b> · 开始于 {esc(act["start_at"])} · '
                f'剩余约 {left} 分钟（截止 {esc(act["end_at"])}）。'
                f'<br><a href="/contest/{cid}?tab=problems">前往题目列表 →</a></div>'
                f'<div class="btnline">'
                f'<form class="inline" method="post" action="/contest/{cid}/vp">'
                f'<input type="hidden" name="action" value="stop">'
                f'<button class="btn grey sm" type="submit">提前结束 VP</button></form>'
                f'<form class="inline" method="post" action="/contest/{cid}/vp" '
                f'onsubmit="return confirm(\'重置会删除本次 VP 产生的提交记录，确定吗？\')">'
                f'<input type="hidden" name="action" value="reset">'
                f'<button class="btn orange sm" type="submit">重置 VP</button></form></div>')
        elif last:
            parts.append(
                f'<div class="warnbox">你已完成本场 VP：{esc(last["start_at"])} ~ {esc(last["end_at"])}，'
                f'成绩见下方 VP 榜单。如需重打，可重置（会清空本次 VP 的提交）。</div>'
                f'<form method="post" action="/contest/{cid}/vp" '
                f'onsubmit="return confirm(\'重置会删除本次 VP 产生的提交记录，确定吗？\')">'
                f'<input type="hidden" name="action" value="reset">'
                f'<button class="btn orange sm" type="submit">重置并重新开始 VP</button></form>')
        elif phase != "ended":
            parts.append(f'<div class="warnbox">比赛尚未结束（当前：{phase}），结束后才能开始 VP。</div>')
        else:
            parts.append(
                f'<form method="post" action="/contest/{cid}/vp">'
                f'<input type="hidden" name="action" value="start">'
                f'<button class="btn" type="submit">开始 VP（{mins} 分钟）</button></form>')
        parts.append('</div>')
        return "".join(parts)

    def _hack_panel(self, c, cid, ct, user):
        conn = c.connection
        s = core.contest_settings(ct)
        ok, why = core.contest_hack_available(ct, user)
        can_manage = core.has_perm(user, "contest")
        parts = []
        parts.append(
            f'<div class="rulebox"><b>Hack 规则（参照 Codeforces）</b><br>'
            f'选手可在结果页「锁定」自己的通过提交（锁题后该题不能再提交）；'
            f'比赛结束或管理员开放 Hack 阶段后，全部通过提交自动锁定。'
            f'只有已锁定的提交可被 Hack：查看其代码并提供一组输入，'
            f'系统用该题另一条已通过的提交作为标准答案：'
            f'若目标代码在该输入上运行出错或输出不符 → <span class="hack-ok">Hack 成功</span>，'
            f'发起者 +{s["hack_success_score"]} 分、目标提交作废；'
            f'若输出正确 → <span class="hack-fail">Hack 失败</span>，'
            f'发起者 -{s["hack_fail_penalty"]} 分。不能 Hack 自己的提交，'
            f'同一人对同一提交只能 Hack 一次，输入不超过 4KB。</div>')
        if can_manage:
            state = "已开放" if s["hack_open"] else "未开放"
            parts.append(
                f'<div class="card"><h3>Hack 阶段（管理）</h3>'
                f'<p class="meta">当前：{state}。开放后无需等待比赛结束即可 Hack。</p>'
                f'<form class="inline" method="post" action="/contest/{cid}/hack_open">'
                f'<input type="hidden" name="value" value="{0 if s["hack_open"] else 1}">'
                f'<button class="btn blue sm" type="submit">'
                f'{"关闭" if s["hack_open"] else "开放"} Hack 阶段</button></form></div>')
        if not user:
            parts.append('<div class="warnbox">请先登录后再发起 Hack。</div>')
        elif not ok:
            parts.append(f'<div class="warnbox">{esc(why)}</div>')

        targets = core.contest_hack_targets(conn, ct)
        rows = ""
        for t in targets:
            mine = bool(user and t["uid"] == user["uid"])
            badge = (' <span class="meta">（我的提交 · 已锁定）</span>' if mine else
                     ' <span class="meta">已锁定</span>')
            rows += (f'<div class="hack-item"><h3>提交 #{t["id"]} · 题目 #{t["problem_id"]} · '
                     f'{self.shown({"uid": t["uid"], "username": t["username"]})}{badge}</h3>'
                     f'<p class="meta">{esc(t["created_at"])} · '
                     f'<a href="/result/{t["id"]}">查看代码 →</a></p>'
                     + ('' if mine or not (user and ok) else
                        f'<form method="post" action="/contest/{cid}/hack" style="margin-top:8px">'
                        f'<input type="hidden" name="sid" value="{t["id"]}">'
                        f'<label>Hack 输入（stdin）</label>'
                        f'<textarea class="hack-input" name="input_data" rows="3" '
                        f'placeholder="输入一组能让该代码出错的数据"></textarea>'
                        f'<div style="margin-top:8px"><button class="btn red sm" type="submit">'
                        f'发起 Hack</button></div></form>') + '</div>')
        empty_targets = '<p class="meta">暂无可被 Hack 的提交</p>'
        parts.append('<div class="card"><h2>可 Hack 的提交（本赛已通过且未作废）</h2>'
                     + (rows or empty_targets) + '</div>')

        hacks = core.list_hacks(conn, cid)
        hrows = ""
        for h in hacks:
            cls = {"success": "hack-ok", "fail": "hack-fail"}.get(h["verdict"], "hack-invalid")
            label = {"success": "成功", "fail": "失败", "invalid": "无效"}.get(h["verdict"], h["verdict"])
            dtxt = (("+" + str(h["delta"])) if h["delta"] > 0 else str(h["delta"]))
            hrows += (f'<tr><td>#{h["id"]}</td><td>{esc(h["hacker_name"])}</td>'
                      f'<td><a href="/result/{h["sid"]}">#{h["sid"]}</a></td>'
                      f'<td>题目 #{h["problem_id"]}</td><td class="{cls}">{label}</td>'
                      f'<td>{esc(dtxt)}</td><td class="meta">{esc(h["created_at"])}</td></tr>')
        parts.append('<div class="card"><h2>Hack 记录</h2><div class="board-wrap"><table>'
                     '<tr><th>ID</th><th>发起者</th><th>目标提交</th><th>题目</th>'
                     '<th>结果</th><th>分数</th><th>时间</th></tr>'
                     + (hrows or '<tr><td colspan="7">暂无 Hack 记录</td></tr>')
                     + '</table></div></div>')
        return "".join(parts)

