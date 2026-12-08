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


# 附件下载的 Content-Type：只用于让浏览器/系统认出文件类型，下载方式固定是 attachment
# （不在标签页里渲染），所以 HTML / SVG 之类不会被当成页面执行。
_ATTACH_CTYPE = {
    ".pdf": "application/pdf", ".zip": "application/zip", ".rar": "application/vnd.rar",
    ".7z": "application/x-7z-compressed", ".tar": "application/x-tar",
    ".gz": "application/gzip", ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8", ".csv": "text/csv; charset=utf-8",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".mp4": "video/mp4", ".mp3": "audio/mpeg", ".json": "application/json",
    ".cpp": "text/plain; charset=utf-8", ".c": "text/plain; charset=utf-8",
    ".py": "text/plain; charset=utf-8", ".h": "text/plain; charset=utf-8",
}


def _attach_ctype(filename):
    ext = os.path.splitext(str(filename or ""))[1].lower()
    return _ATTACH_CTYPE.get(ext, "application/octet-stream")


# 方块里的状态只用短码（洛谷风格），太长的映射成短标签
_CASE_SHORT = {"CANCELLED": "CANCEL", "PENDING": "WAIT"}
# 气泡标题用的中文说明（core.STATUS_LABELS 里 AC/WA 这些本来就是英文，单看不够清楚）
_CASE_DESC = {"AC": "答案正确", "WA": "答案错误", "TLE": "运行超时", "MLE": "内存超限",
              "RE": "运行错误", "CE": "编译错误", "OLE": "输出超限",
              "CANCELLED": "已中止", "SKIP": "未执行", "PENDING": "评测中"}


def _case_mem(n):
    """内存文本：872.00KB / 1.35MB（与洛谷一致）。"""
    try:
        n = int(n or 0)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return ""
    if n < 1024:
        return "%dB" % n
    if n < 1024 * 1024:
        return "%.2fKB" % (n / 1024.0)
    return "%.2fMB" % (n / 1048576.0)


def _case_grid_html(detail):
    """把 detail.results 渲染成方块阵：方块上只有 编号/状态/时间内存，详情全放悬浮气泡。

    以前是每个测试点一个 <h3> 的长列表（有 diff/stderr 时特别长，要一直往下翻），
    现在信息密度和洛谷一致：一眼看完所有测试点，想知道细节把鼠标挪上去。
    """
    results = (detail or {}).get("results") or []
    if not results:
        return ""
    boxes = []
    for r in results:
        st = str(r.get("status") or "")
        idx = r.get("case")
        short = _CASE_SHORT.get(st, st) or "?"
        rt = int(r.get("runtime") or 0)
        mem = _case_mem(r.get("memory"))
        meta = "%dms" % rt + ("/" + mem if mem else "")
        rows = ['<div class="ct-row">得分 <b>%s</b> · 用时 <b>%dms</b>%s</div>'
                % (esc(r.get("score", 0)), rt, (" · 内存 <b>%s</b>" % esc(mem)) if mem else "")]
        lim = []
        if r.get("limit_ms"):
            lim.append("时限 %sms" % int(r["limit_ms"]))
        if r.get("limit_mem"):
            lim.append("空间 %s" % (_case_mem(r["limit_mem"]) or "不限"))
        if lim:
            rows.append('<div class="ct-row">%s</div>' % " · ".join(esc(x) for x in lim))
        if r.get("got") is not None:
            ln, col, exp_s, got_s = _first_diff(r.get("expected", ""), r.get("got", ""))
            rows.append('<div class="ct-row">第 %d 行第 %d 列：期望 <code>%s</code>，实际 '
                        '<code>%s</code></div>' % (ln, col, esc(exp_s), esc(got_s)))
        if r.get("returncode") not in (None, 0):
            rows.append('<div class="ct-row">退出码 %s</div>' % esc(r["returncode"]))
        if r.get("stderr"):
            rows.append('<div class="ct-row">运行时错误：</div><pre>%s</pre>'
                        % esc(str(r["stderr"])[:800]))
        desc = _CASE_DESC.get(st) or core.status_text(st)
        head = "测试点 #%s · %s" % (esc(idx), esc(short))
        if desc and desc != st:
            head += "（%s）" % esc(desc)
        tip = ('<div class="case-tip" role="tooltip"><span class="ct-t">%s</span>%s</div>'
               % (head, "".join(rows)))
        boxes.append('<div class="case-box c-%s" tabindex="0" aria-label="测试点 %s %s">'
                     '<span class="cb-id">#%s</span><span class="cb-st">%s</span>'
                     '<span class="cb-meta">%s</span>%s</div>'
                     % (esc(st), esc(idx), esc(short), esc(idx), esc(short), esc(meta), tip))
    return ('<div class="case-grid">%s</div>'
            '<p class="meta" style="margin:0 0 6px">把鼠标移到方块上看该测试点的用时 / 内存 / '
            '首个差异位置；触屏点一下也能展开。</p>' % "".join(boxes))


class GetProblemRoutesMixin:
    def _attach_card_html(self, pid, files, editable=False):
        """题目附件卡片：题面页只读展示，编辑页额外带删除按钮与上传表单。"""
        rows = ""
        for f in files:
            note = esc(f.get("note") or "") or "—"
            act = f'<a class="btn grey sm" href="/problem/{pid}/attach/{f["id"]}">下载</a>'
            if editable:
                act += (f' <form class="inline" method="post" action="/problem/{pid}/attach/{f["id"]}/delete" '
                        f"onsubmit=\"return confirm('删除附件“{esc(f['filename'])}”？')\">"
                        f'<button class="btn orange sm" type="submit">删除</button></form>')
            rows += (f'<tr><td><a href="/problem/{pid}/attach/{f["id"]}">{esc(f["filename"])}</a></td>'
                     f'<td class="meta">{core.human_size(f.get("size"))}</td>'
                     f'<td class="meta">{note}</td>'
                     f'<td class="meta">{f.get("downloads") or 0} 次</td>'
                     f'<td style="white-space:nowrap">{act}</td></tr>')
        head = "题目附件（上传 / 删除）" if editable else "题目附件"
        if editable:
            tip = ("单个不超过 %s%s；选中文件即自动分片上传，"
                   "上传后立刻出现在题面页的「附件」卡片里。"
                   % (human_size(core.ATTACH_MAX_BYTES) if core.ATTACH_MAX_BYTES else "不限大小",
                      ("，最多 %d 个" % core.ATTACH_MAX_COUNT) if core.ATTACH_MAX_COUNT else "",
                      )
                   + ("，本题附件总量不限。" if not core.ATTACH_MAX_TOTAL
                      else "，总量不超过 %s。" % human_size(core.ATTACH_MAX_TOTAL)))
        else:
            tip = "附件只提供下载，不会在页面里渲染。"
        table = (('<table><tr><th>文件</th><th>大小</th><th>说明</th><th>下载量</th><th>操作</th></tr>'
                  + rows + '</table>') if files else '<p class="meta">暂无附件。</p>')
        upload = ""
        if editable:
            upload = f"""
<form method="post" action="/problem/{pid}/attach/upload" enctype="multipart/form-data"
      data-big-upload style="margin-top:12px;border-top:1px dashed #d8e0ea;padding-top:12px">
<div class="row"><div><label>选择文件</label><input type="file" name="attfile" required></div>
<div><label>说明（可选，显示在附件列表里）</label>
<input name="note" maxlength="200" placeholder="如：大样例包 / 题面 PDF / 图片"></div></div>
<div style="margin-top:10px"><button class="btn blue sm" type="submit">上传附件</button>
<span class="meta up-status">大文件会自动分片上传</span></div></form>"""
        return f'<div class="card"><h3>{head}</h3><p class="meta">{tip}</p>{table}{upload}</div>'

    def _get_problem(self, path, user, conn, c):
        if path == "/problems":
            q = self.params().get("q", "").strip()
            df = self.params().get("difficulty", "").strip()
            tag = self.params().get("tag", "").strip()
            conds, vals = [], []
            if q:
                conds.append("(p.title LIKE ? OR p.tags LIKE ? OR CAST(p.id AS TEXT) LIKE ?)")
                kw = "%" + q + "%"
                vals += [kw, kw, kw]
            if df in core.DIFFICULTIES:
                conds.append("p.difficulty=?"); vals.append(df)
            if tag:
                conds.append("p.tags LIKE ?"); vals.append("%" + tag + "%")
            where = (" WHERE " + " AND ".join(conds)) if conds else ""
            rows = [r for r in c.execute("SELECT p.*,u.nickname FROM problems p JOIN users u ON p.owner_uid=u.uid"
                                          + where + " ORDER BY p.id", vals).fetchall()
                    if core.can_see_row(user, r, "problem")]
            is_admin = core.has_perm(user, "problem")
            # 当前用户的通过情况：AC 过的题打勾、提交过但没 AC 打叉、没提交过打横杠
            status_map = {}
            if user:
                for s in c.execute("""SELECT problem_id,
                        MAX(CASE WHEN status='AC' THEN 1 ELSE 0 END) AS ac,
                        COUNT(*) AS n
                        FROM submissions WHERE uid=? GROUP BY problem_id""", (user["uid"],)).fetchall():
                    status_map[s["problem_id"]] = "ac" if s["ac"] else "wa"
            rows, pager = self.paginate(rows)
            trs = ""
            for r in rows:
                dom_col = f"<td>{self.domain_badge(r['domain'])}</td>" if is_admin else ""
                st = status_map.get(r["id"])
                mark = {"ac": '<span class="pv pv-ac" title="已通过">✓</span>',
                        "wa": '<span class="pv pv-wa" title="提交过但未通过">✗</span>'}.get(
                            st, '<span class="pv pv-none" title="没有提交记录">–</span>')
                allow_sol = r["allow_solution"] if "allow_solution" in r.keys() else 1
                sol_mark = ('<span class="pv pv-ac" title="已开放题解通道">✓</span>' if allow_sol
                            else '<span class="pv pv-wa" title="未开放题解通道，不能提交题解">✗</span>')
                trs += f"""<tr><td class="pv-cell">{mark}</td><td>{r['id']}</td>
<td><a href="/problem/{r['id']}">{esc(r['title'])}</a></td>
<td>{self.diff_badge(r['difficulty'])}</td><td>{self.tag_badges(r['tags'])}</td>
<td class="meta">{self.shown(r, 'nickname', 'owner_uid')}</td>{dom_col}
<td class="pv-cell">{sol_mark}</td></tr>"""
            dom_th = "<th>域</th>" if is_admin else ""
            colspan = 8 if is_admin else 7
            diff_opts = '<option value="">全部难度</option>' + "".join(
                f'<option value="{d}" {"selected" if d==df else ""}>{d}</option>' for d in core.DIFFICULTIES)
            tag_opts = '<option value="">全部标签</option>' + "".join(
                f'<option value="{esc(t["name"])}" {"selected" if t["name"]==tag else ""}>{esc(t["name"])}</option>'
                for t in core.list_tags())
            body = f"""<h1>题库</h1>
<div class="tabs"><a class="tab sel" href="/problems">题目列表</a>
{('<a class="tab" href="/create_problem">+ 创建题目</a>' if user else '')}
{('<a class="tab" href="/tags">标签管理</a>' if core.has_perm(user, "problem") else '')}</div>
<div class="card"><form method="get" action="/problems" class="row" style="align-items:end">
<div style="flex:2"><label>搜索（编号 / 标题 / 标签）</label><input name="q" value="{esc(q)}" placeholder="如：斐波那契"></div>
<div><label>难度</label><select name="difficulty">{diff_opts}</select></div>
<div><label>标签</label><select name="tag">{tag_opts}</select></div>
<div style="flex:0 0 auto"><button class="btn" type="submit">搜索</button><a href="/problems" class="btn grey">重置</a></div></form></div>
<div class="card"><table><tr><th>通过</th><th>编号</th><th>题目</th><th>难度</th><th>标签</th><th>出题人</th>{dom_th}<th>题解通道</th></tr>
{trs or f'<tr><td colspan="{colspan}">暂无题目</td></tr>'}</table>{pager}</div>"""
            conn.close()
            return self.send(200, page("题库", body, user, "problems"))

        if path == "/tags":
            if not core.has_perm(user, "problem"):
                conn.close()
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1><p>仅题目管理员可管理标签</p></div>", user))
            groups = {}
            for t in core.list_tags():
                used = c.execute("SELECT COUNT(*) FROM problems WHERE tags LIKE ?",
                                 ("%" + t["name"] + "%",)).fetchone()[0]
                groups.setdefault(t["color"], []).append((t, used))
            sections = ""
            for color, items in groups.items():
                chips = ""
                for t, used in items:
                    chips += (f'<div class="tag-item">'
                              f'<span class="tag-chip" style="background:{color}">{esc(t["name"])}</span>'
                              f'<span class="meta">{used} 道题</span>'
                              f'<form class="inline" method="post" action="/tags/delete" '
                              f'data-confirm="删除标签「{esc(t["name"])}」？已有题目上的文字标记会保留。">'
                              f'<input type="hidden" name="id" value="{t["id"]}">'
                              '<button class="btn red sm" type="submit">删除</button></form></div>')
                sections += (f'<div class="color-group"><div class="color-group-head">'
                             f'<span class="color-dot" style="background:{color}"></span>'
                             f'<span class="meta">{color} · {len(items)} 个标签</span></div>'
                             f'<div class="color-group-body">{chips}</div></div>')
            palette = ("#e53935", "#fb8c00", "#fdd835", "#43a047", "#00acc1",
                       "#1e88e5", "#8e24aa", "#546e7a", "#3949ab", "#6a1b9a")
            swatches = "".join(
                f'<label class="color-opt"><input type="radio" name="color" value="{col}" '
                f'{"checked" if i == 0 else ""}><span class="color-dot" style="background:{col}"></span></label>'
                for i, col in enumerate(palette))
            body = f"""<div class="tabs"><a class="tab" href="/problems">题目列表</a><a class="tab sel" href="/tags">标签管理</a></div>
<div class="card"><h2>预设标签库</h2>
<p class="meta">按颜色分组展示。创建/编辑题目时从这里勾选标签，避免分隔符不统一；删除标签不会改动已有题目的文字标记。</p>
<div class="color-groups">{sections or '<p class="meta">暂无标签</p>'}</div></div>
<div class="card"><h3>新增标签</h3><form method="post" action="/tags/add" class="row" style="align-items:end">
<div style="flex:3"><label>标签名</label><input name="name" maxlength="20" required placeholder="如：动态规划"></div>
<div style="flex:2"><label>颜色（点色块选择）</label><div class="color-picker">{swatches}</div></div>
<div style="flex:1"><label>预览</label><div class="tag-preview" id="tagPreview" style="background:{palette[0]}">标签预览</div></div>
<div style="flex:0 0 auto"><button class="btn" type="submit">添加</button></div></form></div>"""
            script = """<script>
document.querySelectorAll('input[name="color"]').forEach(function(r){
  r.addEventListener('change', function(){
    var p=document.getElementById('tagPreview'); if(p) p.style.background=r.value;
  });
});
</script>"""
            conn.close()
            return self.send(200, page("标签管理", body, user, "problems", extra_script=script))

        m = re.fullmatch(r"/problem/(\d+)/src", path)
        if m:
            pid = int(m.group(1))
            conn.close()
            if not self.visible(user, "problem", pid):
                return self.send(404, "not found", "text/plain; charset=utf-8")
            # 复制出去的是「按段重排后」的题面：题目背景恒在最前。直接吐 statement.md
            # 会让老数据（背景写在文件末尾的历史格式）复制出错误顺序。
            text = core.statement_markdown_of(pid)
            if text is None:
                return self.send(404, "not found", "text/plain; charset=utf-8")
            return self.send(200, text, "text/plain; charset=utf-8")

        m = re.fullmatch(r"/problem/(\d+)/attach/(\d+)", path)
        if m:
            pid, fid = int(m.group(1)), int(m.group(2))
            conn.close()
            if not self.visible(user, "problem", pid):
                # 隐藏题目的附件同样不泄露存在性
                return self.send(404, "not found", "text/plain; charset=utf-8")
            row = core.get_problem_file(pid, fid)
            if not row:
                return self.send(404, page("404", "<div class='card'>附件不存在或已被删除</div>", user))
            fpath = core.problem_attach_path(pid, row)
            if not fpath or not fpath.is_file():
                return self.send(404, page("404", "<div class='card'>附件文件已丢失，请联系出题人重新上传</div>", user))
            core.bump_attach_download(fid)
            return self.send_file(fpath, row["filename"], _attach_ctype(row["filename"]))

        if re.fullmatch(r"/problem/\d+", path):
            pid = int(path.split("/")[-1])
            filedata = core.read_problem_files(pid, skip_big=core.DATA_INLINE_LIMIT)
            if not filedata:
                conn.close()
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            dom = core.get_problem_domain(pid)
            if not self.visible(user, "problem", pid):
                conn.close()
                return self.hidden_404(user, "题目")
            dom_badge = self.domain_badge(dom) if core.has_perm(user, "problem") else ""
            meta, st, cfg, cases = filedata
            meta = self.view_meta(c, pid, meta)
            q = self.params()
            tab = q.get("tab", "")
            contest_id = int(q.get("contest", 0) or 0)
            ctrow = c.execute("SELECT start_time,end_time FROM contests WHERE id=?", (contest_id,)).fetchone() if contest_id else None
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            in_contest = bool(ctrow and ctrow["start_time"] <= now <= ctrow["end_time"])
            sol_blocked, sol_reason = core.contest_solution_block(conn, pid, user, contest_id)
            sol_q = f"?contest={contest_id}" if contest_id else ""
            # 出题人昵称从数据库取
            urow = c.execute("""SELECT u.nickname,p.owner_uid FROM problems p JOIN users u ON p.owner_uid=u.uid
                WHERE p.id=?""", (pid,)).fetchone()
            owner_uid = urow["owner_uid"] if urow else meta.get("owner_uid")
            nickname = self.shown(urow, 'nickname', 'owner_uid') if urow else "?"
            n_tests = sum(1 for x in cases if not x[5])
            samples = [x for x in cases if x[5]]
            title = meta.get("title", f"题目 {pid}")
            tl = cfg.get("time_limit", 1000)
            ml = cfg.get("memory_limit", 256 * core.MB)
            cq = f"&contest={contest_id}" if contest_id else ""
            paused_msg = core.judge_block_reason(pid, contest_id)
            paused_box = (f'<div class="warnbox"><b>评测已暂停：</b>{esc(paused_msg)}</div>'
                          if paused_msg else "")
            # tab 栏：题目 / 提交（核心），其余次要
            tabs = f"""<div class="tabs"><a class="tab {'sel' if tab!='submit' else ''}" href="/problem/{pid}?tab=problem{cq}">题目</a>
<a class="tab {'sel' if tab=='submit' else ''}" href="/problem/{pid}?tab=submit{cq}">提交</a>
<a class="tab" href="/ide/{pid}{('?contest='+str(contest_id)) if contest_id else ''}">半屏 IDE</a>
{(f'<a class="tab" href="/problem/{pid}/solutions{sol_q}">查看题解</a>' if not sol_blocked else '<span class="tab" style="opacity:.45;cursor:not-allowed" title="比赛期间不可查看题解">查看题解（赛后开放）</span>')}
<a class="tab" href="/problem/{pid}/submissions">本题记录</a>
{('<a class="tab" href="/problem/'+str(pid)+'/edit">编辑</a>' if core.has_perm(user, 'problem') or (user and user['uid']==meta.get('owner_uid')) else '')}</div>"""
            if tab == "submit":
                langs = "".join(f'<option value="{k}">{v["name"]}</option>' for k, v in core.LANGS.items())
                submit_body = f"""<div class="card" style="max-width:820px"><h2>提交代码 · {pid}. {esc(title)}</h2>
{paused_box}
<form method="post" action="/submit">
<input type="hidden" name="problem_id" value="{pid}">
<input type="hidden" name="contest_id" value="{contest_id}">
<label>语言</label><select name="language">{langs}</select>
<label>代码</label><textarea id="code" name="code" rows="18" placeholder="粘贴代码，或使用半屏 IDE..."></textarea>
<div style="margin-top:14px"><button class="btn" type="submit" {'disabled' if paused_msg else ''}>{'评测已暂停' if paused_msg else '提交评测'}</button></div></form></div>"""
                conn.close()
                cm_head, cm_script = cm_submit_assets()
                return self.send(200, page("提交", tabs + submit_body, user, "problems", cm_head, cm_script))
            sample = ""
            for i, s in enumerate(samples, 1):
                lbl = f"样例 {i}" if len(samples) > 1 else "样例"
                sample += (f'<div class="sample-pair">'
                           f'<div class="sp-col"><div class="sp-label">{lbl} · 输入</div>'
                           f'<pre class="sp-in">{esc(s[0])}</pre></div>'
                           f'<div class="sp-col"><div class="sp-label">{lbl} · 输出</div>'
                           f'<pre>{esc(s[1])}</pre></div></div>')
            dr = st.get("data_range", "")
            sub_stat = c.execute("SELECT COUNT(*) n, SUM(CASE WHEN status='AC' THEN 1 ELSE 0 END) ac "
                                 "FROM submissions WHERE problem_id=?", (pid,)).fetchone()
            n_sub, n_ac = (sub_stat["n"] or 0), (sub_stat["ac"] or 0)
            main_cards = ""
            if st.get("background"):
                main_cards += (f'<div class="card"><h3>题目背景</h3>'
                               f'<div class="desc md-body">{core.md_render(st.get("background", ""))}</div></div>')
            for heading, key in (("题目描述", "description"), ("输入格式", "input_desc"), ("输出格式", "output_desc")):
                if st.get(key):
                    main_cards += (f'<div class="card"><h3>{heading}</h3>'
                                   f'<div class="desc md-body">{core.md_render(st.get(key, ""))}</div></div>')
            if samples:
                main_cards += f'<div class="card"><h3>样例</h3>{sample}</div>'
            if dr:
                main_cards += f'<div class="card"><h3>数据范围</h3><div class="desc">{core.md_render(dr)}</div></div>'
            attach_files = core.list_problem_files(pid)
            if attach_files:
                main_cards += self._attach_card_html(pid, attach_files, editable=False)
            if not main_cards:
                main_cards = '<div class="card"><p class="meta">题目暂无描述</p></div>'
            stats = f"""<div class="head-stats"><div><b>{n_sub}</b>提交</div><div><b>{n_ac}</b>通过</div>
<div><b>{tl}ms</b>时间限制</div><div><b>{ml//(1024*1024)}MiB</b>内存限制</div></div>"""
            # 题目难度投票已下线；「估值」现指用户估值（咕值），见 /guzhi 与个人主页
            my_lists = core.list_lists(owner_uid=user["uid"], viewer=user) if user else []
            list_box = ""
            if my_lists:
                lopts = "".join(f'<option value="{l["id"]}">{esc(l["title"])}</option>' for l in my_lists[:30])
                list_box = (f'<div class="card"><h3>加入题单</h3>'
                            f'<form method="post" action="/problem/{pid}/add_to_list">'
                            f'<div style="display:flex;gap:6px"><select name="list_id">{lopts}</select>'
                            f'<button class="btn sm" type="submit">加入</button></div></form></div>')
            side = f"""<aside class="detail-side">
<div class="card"><h3>题目信息</h3><dl class="info-list">
<dt>题目编号</dt><dd>{pid}</dd><dt>出题人</dt><dd>{nickname}</dd>
<dt>难度</dt><dd>{self.diff_badge(meta.get('difficulty'))}</dd>
<dt>通过率</dt><dd>{(round(n_ac * 100.0 / n_sub, 1) if n_sub else 0)}%</dd></dl>
<div class="side-links"><a href="/problem/{pid}?tab=submit{cq}">提交代码</a>
<a href="/problem/{pid}/submissions">本题记录</a>
<a href="/ide/{pid}{('?contest=' + str(contest_id)) if contest_id else ''}">半屏 IDE</a>
{(f'<a href="/problem/{pid}/solutions{sol_q}">查看题解</a>' if not sol_blocked else '<span class="meta">题解赛后开放</span>')}
<button class="btn grey sm" type="button" onclick="ojCopyUrl('/problem/{pid}/src', this)" style="margin-top:6px">复制 Markdown 源码</button></div></div>
<div class="card"><h3>标签</h3>{self.tag_badges(meta.get('tags', ''))}</div>
{list_box}
<div class="card"><h3>相关讨论</h3><p class="meta">题目版讨论，欢迎提问交流；题面、数据或 SPJ 需要完善可提交工单。</p>
<div class="side-links"><a href="/discuss?board=problem&problem_id={pid}">查看讨论 →</a>
<a href="/tickets/new?kind=problem&problem_id={pid}">提交题目完善工单 →</a></div></div>
</aside>"""
            sol_notice = (f'<div class="warnbox">{esc(sol_reason)}</div>' if sol_blocked else '')
            body = tabs + sol_notice + f"""<div class="card page-head"><div class="card-head" style="margin:0">
<h1 style="margin:0">{pid}. {esc(title)} {dom_badge}</h1>
<button class="btn grey sm" type="button" onclick="ojCopyUrl('/problem/{pid}/src', this)">复制 Markdown</button></div>{stats}</div>
<div class="detail-grid"><div class="detail-main">{main_cards}</div>{side}</div>"""
            conn.close()
            return self.send(200, page(title, body, user, "problems"))

        if re.fullmatch(r"/problem/\d+/edit", path):
            pid = int(path.split("/")[2])
            filedata = core.read_problem_files(pid, skip_big=core.DATA_INLINE_LIMIT)
            if not filedata:
                conn.close()
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            meta, st, cfg, cases = filedata
            meta = self.view_meta(c, pid, meta)
            dom = core.get_problem_domain(pid)
            if not self.visible(user, "problem", pid):
                conn.close()
                return self.hidden_404(user, "题目")
            is_admin = core.has_perm(user, "problem")
            dom_field = self.domain_select(dom) if is_admin else ""
            owner = meta.get("owner_uid", 0)
            if not user or (not core.has_perm(user, "problem") and user["uid"] != owner):
                conn.close()
                return self.send(403, page("403", "<div class='card'>只有出题人或管理员可以编辑</div>", user))
            sample_case = next((x for x in cases if x[5]), ("", ""))
            allow_sol = core.problem_allow_solution(pid)
            diff_opts = "".join(f'<option value="{d}" {"selected" if d==meta.get("difficulty") else ""}>{d}</option>'
                                for d in core.DIFFICULTIES)
            sample_rows = "".join(
                f'<div class="sample-row"><div class="sr-head"><b class="sr-title">样例</b>'
                f'<button class="btn grey sm" type="button" onclick="delSample(this)">删除</button></div>'
                f'<div class="row"><div><label>输入</label><textarea name="sample_in" rows="3">{esc(s[0])}</textarea></div>'
                f'<div><label>输出</label><textarea name="sample_out" rows="3">{esc(s[1])}</textarea></div></div></div>'
                for s in ([x for x in cases if x[5]] or [sample_case]))
            _msg = (self.params().get("msg") or "").strip()
            flash = f'<div class="flash">{esc(_msg)}</div>' if _msg else ""
            body = f"""<div class="tabs"><a class="tab" href="/problem/{pid}">题目</a>
<a class="tab sel" href="/problem/{pid}/edit">编辑题面</a>
<a class="tab" href="/problem/{pid}/data">测试数据</a></div>{flash}
<h1>编辑题目 #{pid}</h1>
<div class="card"><form method="post" action="/problem/{pid}/edit">
<label>标题</label><input name="title" value="{esc(meta.get('title',''))}" required>
{dom_field}
<div class="row"><div><label>难度</label><select name="difficulty">{diff_opts}</select></div>
<div><label>时限(ms)</label><input name="time_limit" type="number" value="{cfg.get('time_limit',1000)}"></div>
<div><label>空间(MiB)</label><input name="memory_limit" type="number" value="{cfg.get('memory_limit',256*core.MB)//(1024*1024)}"></div></div>
<p class="meta" style="margin:-4px 0 12px">改这里的时限 / 空间会自动同步到所有「仍跟随题目设置」的测试点；
在「测试数据」页单独调过、数值与旧默认值不同的测试点保持原样。</p>
<label>标签（从预设标签库勾选，避免分隔符不统一）</label>
<div style="background:#f7f9fa;border-radius:6px;padding:12px">{self.tag_checkboxes(meta.get('tags',''))}</div>
<label class="chk"><input type="checkbox" name="allow_solution" value="1" {'checked' if allow_sol else ''}> 开放题解通道（允许提交本题题解；题库列表会显示 ✓/✗）</label>
<label>题目背景（可选，展示在题面最上方）</label><textarea name="background" rows="3" data-md-preview>{esc(st.get('background',''))}</textarea>
<label>题目描述（洛谷格式 Markdown）</label><textarea name="description" rows="10" data-md-preview>{esc(st.get('description',''))}</textarea>
<div class="row"><div><label>输入格式</label><textarea name="input_desc" rows="3" data-md-preview>{esc(st.get('input_desc',''))}</textarea></div>
<div><label>输出格式</label><textarea name="output_desc" rows="3" data-md-preview>{esc(st.get('output_desc',''))}</textarea></div></div>
<label>数据范围</label><textarea name="data_range" rows="3" data-md-preview>{esc(st.get('data_range',''))}</textarea>
<label>样例（可添加多组，页面上左右并排展示）</label>
<div id="sampleRows">{sample_rows}</div>
<div style="margin-top:6px"><button class="btn blue sm" type="button" onclick="addSample()">+ 添加样例</button></div>
<div style="margin-top:14px"><button class="btn" type="submit">保存修改</button>
<a href="/problem/{pid}" class="btn grey">取消</a></div></form></div>
{self._attach_card_html(pid, core.list_problem_files(pid), editable=True)}
<div class="card"><h3>提示</h3><p class="meta">题面支持洛谷格式：# 标题、$$跨行公式$$、::::info[标题]{{open}} 折叠框、::cute-table 表格、代码块（<code>```python</code> / <code>```cpp</code> / <code>```cqq</code> 按 IDE 风格高亮）等。测试数据文件在 data/problems/{pid}/data/ 目录，可直接编辑；也可以到「测试数据」页上传 zip 批量覆盖。</p></div>"""
            conn.close()
            return self.send(200, page("编辑题目", body, user, "problems", extra_script=SAMPLE_ROWS_JS))

        if re.fullmatch(r"/problem/\d+/data", path):
            pid = int(path.split("/")[2])
            # 注意：这里绝不能把整题测试数据读进内存（一个几十 MB 的测试点
            # 会把页面拼成超大字符串，直接把服务撑死）。用轻量视图：小文件给全文，大文件只给预览。
            view = core.read_problem_view(pid)
            if not view:
                conn.close()
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            if not self.visible(user, "problem", pid):
                conn.close()
                return self.hidden_404(user, "题目")
            meta, cfg, items = view["meta"], view["config"], view["cases"]
            if not user or (not core.has_perm(user, "problem") and user["uid"] != meta.get("owner_uid", 0)):
                conn.close()
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            cards = ""
            n_sample = n_test = n_big = 0
            total_sample = sum(1 for x in items if x["is_sample"])
            for idx, it in enumerate(items):
                if it["is_sample"]:
                    n_sample += 1
                    kind = f"样例 {n_sample}" if total_sample > 1 else "样例"
                else:
                    n_test += 1
                    kind = f"测试点 {n_test}"
                del_btn = ""
                if it["is_sample"]:
                    del_btn = (f'<form class="inline" method="post" action="/problem/{pid}/data/{idx}/delete" '
                               f'onsubmit="return confirm(\'删除这个样例？\')" style="margin-left:8px">'
                               f'<button class="btn red sm" type="submit">删除样例</button></form>')
                fields = ""
                for key, label in (("input", "输入 (.in)"), ("output", "输出 (.out)")):
                    if it[key + "_big"]:
                        n_big += 1
                        fields += (f'<label>{label}</label>'
                                   f'<div class="big-note">文件 {filesize(it[key + "_size"])}（超过 '
                                   f'{core.DATA_PAGE_INLINE_LIMIT // 1024} KB），页面只显示开头 '
                                   f'{core.DATA_PREVIEW_BYTES // 1024} KB 预览（保存下面的时限/空间/分值'
                                   f'不会改动文件内容）。</div>'
                                   f'<pre class="data-preview">{esc(it[key + "_preview"])}</pre>')
                    else:
                        fields += f'<label>{label}</label><textarea name="{key}" rows="4">{esc(it[key])}</textarea>'
                cards += f"""<div class="card"><h3>{kind}{del_btn}</h3>
<form method="post" action="/problem/{pid}/data/{idx}">
{fields}
<div class="row"><div><label>时限(ms)</label><input name="time_limit" type="number" value="{it['time_limit']}"></div>
<div><label>空间(MiB)</label><input name="memory_limit" type="number" value="{int(it['memory_limit']) // (1024 * 1024)}"></div>
<div><label>分值</label><input name="score" type="number" value="{it['score']}"></div></div>
<div style="margin-top:10px"><button class="btn" type="submit">保存</button></div></form></div>"""
            big_hint = ""
            if n_big:
                big_hint = (f'<div class="big-note" style="margin-bottom:12px">本题有 {n_big} 个测试文件超过 '
                            f'{core.DATA_PAGE_INLINE_LIMIT // 1024} KB，页面只显示开头 '
                            f'{core.DATA_PREVIEW_BYTES // 1024} KB 预览、也不会把它们读进内存。'
                            f'要改这些文件请用下面的「上传 zip 覆盖」，或直接改服务器 '
                            f'data/problems/{pid}/data/ 里的文件。</div>')
            msg = self.params().get("msg", "")
            flash = f'<div class="flash">{esc(msg)}</div>' if msg else ""
            body = f"""<div class="tabs"><a class="tab" href="/problem/{pid}">题目</a>
<a class="tab" href="/problem/{pid}/edit">编辑题面</a>
<a class="tab sel" href="/problem/{pid}/data">测试数据</a></div>
<h1>管理测试数据 · #{pid} {esc(meta.get('title',''))}</h1>
{flash}{big_hint}
<p class="meta">文件位置：data/problems/{pid}/data/ · 样例排在最前，其余为正式测试点 · 当前 {total_sample} 组样例 / {n_test} 个测试点</p>
<div class="card"><h3>上传 zip 覆盖测试数据</h3>
<form method="post" action="/problem/{pid}/data/upload" enctype="multipart/form-data"
      data-big-upload data-confirm="上传后将覆盖当前所有正式测试点（样例保留），确定继续？">
<label>测试数据压缩包（zip，内含 1.in/1.out、2.in/2.out… 成对文件，也支持 .ans）</label>
<input type="file" name="datafile" accept=".zip" required>
<div class="up-status meta" style="margin-top:6px"></div>
<p class="meta" style="margin-top:6px">数据包上限 {human_size(MAX_UPLOAD_BYTES)}；选中文件即自动分片上传（每片 {CHUNK_SIZE // (1024 * 1024)} MB），公网（经 Cloudflare）也能传。
{case_limit_text()}。
会删除现有全部正式测试点并替换为压缩包里的数据；样例不受影响（可在下方单独维护）。</p>
<div style="margin-top:10px"><button class="btn blue" type="submit">上传并覆盖</button></div></form></div>
{cards}
<div class="card"><h3>添加样例</h3>
<form method="post" action="/problem/{pid}/data/add_sample">
<div class="row"><div><label>样例输入</label><textarea name="input" rows="3"></textarea></div>
<div><label>样例输出</label><textarea name="output" rows="3"></textarea></div></div>
<div style="margin-top:10px"><button class="btn" type="submit">+ 添加样例</button></div></form></div>
<div class="card"><h3>添加测试点</h3>
<form method="post" action="/problem/{pid}/data/add">
<label>输入</label><textarea name="input" rows="3"></textarea>
<label>输出</label><textarea name="output" rows="3"></textarea>
<div style="margin-top:10px"><button class="btn blue" type="submit">+ 添加</button></div></form></div>"""
            conn.close()
            return self.send(200, page("测试数据", body, user, "problems", extra_script=CHUNK_UPLOAD_JS))

        if path.startswith("/ide/"):
            pid = int(path.split("/")[-1].split("?")[0])
            ide_cid = int(self.params().get("contest", 0) or 0)
            icq = f"?contest={ide_cid}" if ide_cid else ""
            icq2 = f"&contest={ide_cid}" if ide_cid else ""
            filedata = core.read_problem_files(pid, skip_big=core.DATA_INLINE_LIMIT)
            if not filedata:
                conn.close()
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            if not self.visible(user, "problem", pid):
                conn.close()
                return self.hidden_404(user, "题目")
            meta, st, cfg, tcases = filedata
            meta = self.view_meta(c, pid, meta)
            samples = [x for x in tcases if x[5]]
            s_in = (samples[0][0] or "") if samples else ""
            sample_html = ""
            for i, x in enumerate(samples, 1):
                slabel = f"样例 {i}" if len(samples) > 1 else "样例"
                sample_html += (f'<div class="sample-pair">'
                                f'<div class="sp-col"><div class="sp-label">{slabel} · 输入</div>'
                                f'<pre class="sp-in">{esc(x[0])}</pre></div>'
                                f'<div class="sp-col"><div class="sp-label">{slabel} · 输出</div>'
                                f'<pre>{esc(x[1])}</pre></div></div>')
            secs = ""
            if st.get("background"):
                secs += (f'<h3>题目背景</h3>'
                         f'<div class="desc md-body">{core.md_render(st.get("background", ""))}</div>')
            for heading, key in (("题目描述", "description"), ("输入格式", "input_desc"),
                                 ("输出格式", "output_desc")):
                if st.get(key):
                    secs += (f'<h3>{heading}</h3>'
                             f'<div class="desc md-body">{core.md_render(st.get(key, ""))}</div>')
            if sample_html:
                secs += f'<h3>样例</h3>{sample_html}'
            if st.get("data_range"):
                secs += (f'<h3>数据范围</h3>'
                         f'<div class="desc md-body">{core.md_render(st["data_range"])}</div>')
            if st.get("hint"):
                secs += (f'<h3>提示</h3>'
                         f'<div class="desc md-body">{core.md_render(st["hint"])}</div>')
            if not secs:
                secs = '<p class="meta">题目暂无描述</p>'
            tl = cfg.get("time_limit", 1000)
            ml = cfg.get("memory_limit", 256 * core.MB)
            info = (f'<p class="meta" style="margin:4px 0 12px">{self.diff_badge(meta.get("difficulty"))} '
                    f'{self.tag_badges(meta.get("tags", ""), empty="")} '
                    f'· 时间限制 {tl} ms · 内存限制 {ml // (1024 * 1024)} MiB</p>')
            opts = "".join(f'<option value="{k}">{v["name"]}</option>' for k, v in core.LANGS.items())
            body = f"""<div class="tabs"><a class="tab" href="/problem/{pid}{icq}">题目</a>
<a class="tab" href="/problem/{pid}?tab=submit{icq2}">提交</a><a class="tab sel" href="/ide/{pid}{icq}">半屏 IDE</a></div>
<div class="ide-split">
<div class="ide-left"><h2>{pid}. {esc(meta.get('title', ''))}
<a href="#ideTest" class="meta" style="float:right;font-size:12px;font-weight:400">↓ 快捷自测</a></h2>
{info}{secs}
<hr style="border:0;border-top:1px solid #eceff1;margin:18px 0">
<div id="ideTest"><h3>快捷自测</h3><label>输入数据</label><textarea id="testInput" rows="5">{esc(s_in)}</textarea>
<button class="btn blue" id="runBtn" style="margin-top:8px">运行自测</button>
<pre id="runOutput" style="margin-top:8px">点击"运行自测"查看输出（不写入提交记录）</pre></div></div>
<div class="ide-right"><div class="row"><div><label>语言</label><select id="lang">{opts}</select></div>
<div style="display:flex;align-items:end"><button class="btn" id="submitBtn" style="width:100%">提交评测</button></div></div>
<label>代码</label><textarea id="code"></textarea>
<input type="hidden" id="pid" value="{pid}">
<input type="hidden" id="contestId" value="{ide_cid}"></div></div>"""
            head, script = cm_page_assets("""<script>
var editor = ojCMInit(document.getElementById('code'), {mode:'text/x-c++src'});
var langSel = document.getElementById('lang');
if(langSel && editor){
  editor.ojSetLang(langSel.value);
  langSel.addEventListener('change', function(){ editor.ojSetLang(langSel.value); });
}
function getCode(){ return editor ? editor.getValue() : document.getElementById('code').value; }
document.getElementById('runBtn').onclick=function(){
  var data=new URLSearchParams({code:getCode(),lang:document.getElementById('lang').value,
    input:document.getElementById('testInput').value});
  fetch('/api/run',{method:'POST',body:data}).then(r=>r.json()).then(j=>{
    document.getElementById('runOutput').textContent=j.output||('错误: '+(j.error||''));
  });
};
document.getElementById('submitBtn').onclick=function(btn){
  /* 用真实表单提交：成功后浏览器会跟随服务器 303 跳到 /result/<sid>（对应提交记录），
     失败（提交过快/无数据/评测暂停）也会直接显示原因，不会静默留在 IDE。 */
  var f=document.createElement('form');
  f.method='post'; f.action='/submit';
  function hid(n,v){ var i=document.createElement('input'); i.type='hidden'; i.name=n; i.value=v; f.appendChild(i); }
  var lang=document.getElementById('lang').value;
  hid('code',getCode()); hid('lang',lang); hid('language',lang);
  hid('problem_id',document.getElementById('pid').value);
  hid('contest_id',document.getElementById('contestId').value);
  document.body.appendChild(f);
  this.disabled=true; this.textContent='提交中…';
  f.submit();
};
</script>""")
            conn.close()
            return self.send(200, page("IDE", body, user, "", head, script,
                                       rail=False, body_class="ide-page"))

        m = re.fullmatch(r"/problem/(\d+)/solutions", path)
        if m:
            pid = int(m.group(1))
            if not self.visible(user, "problem", pid):
                conn.close()
                return self.hidden_404(user, "题目")
            sq = self.params()
            sol_cid = int(sq.get("contest", 0) or 0)
            blocked, reason = core.contest_solution_block(conn, pid, user, sol_cid)
            if blocked:
                back = f"/problem/{pid}" + (f"?contest={sol_cid}" if sol_cid else "")
                conn.close()
                return self.send(200, page("题解暂不可用",
                    f"<h1>题解暂不可用</h1><div class='warnbox'>{esc(reason)}</div>"
                    f"<div class='card'><a href='{back}'>返回题目</a>"
                    f" · <a href='/contest/{sol_cid}'>返回比赛</a></div>", user, "problems"))
            allow_sol = core.problem_allow_solution(pid)
            rows = core.list_solutions(pid, viewer=user)
            total = len(rows)
            rows, pager = self.paginate(rows, per_page=20)
            items = ""
            for a in rows:
                stat = core.article_audit_state(a)
                badge = ""
                if stat != "approved":
                    badge = (f'<span class="tstat {core.ticket_status_badge("closed")}">'
                             f'{esc(core.AUDIT_LABELS.get(stat, stat))}·尚未推荐展示</span> ')
                items += f"""<div class="card"><h2><a href="/article/{a['id']}">{esc(a['title'])}</a></h2>
<p class="meta">{badge}<a href="/user/{a['uid']}">{self.shown(a)}</a> · {a['views']} 次浏览 · {esc(a['created_at'])}</p>
<div class="desc">{core.md_render(a['content'][:400])}</div></div>"""
            body = f"""<div class="tabs"><a class="tab" href="/problem/{pid}">题目</a>
<a class="tab sel" href="/problem/{pid}/solutions">查看题解</a>
<a class="tab" href="/problem/{pid}/submissions">本题记录</a>
{(f'<a class="tab" href="/articles/new?problem_id={pid}">+ 写题解</a>' if (user and allow_sol) else
  ('<span class="tab" style="opacity:.45;cursor:not-allowed" title="该题未开放题解通道">题解通道已关闭</span>' if user else ''))}</div>
<div class="card"><h1>题目 #{pid} 的题解</h1><p class="meta">按人气排序，共 {total} 篇。
题解发布后默认不展示，作者点「申请审核」提交工单、管理员通过后才会出现在这里。</p></div>
{items or '<div class="card">暂无题解，欢迎来写第一篇。</div>'}{pager}"""
            conn.close()
            return self.send(200, page("查看题解", body, user, "problems"))

        if path == "/submissions":
            q = self.params()
            uid = q.get("uid", "").strip()
            prob = q.get("problem_id", "").strip()
            status = q.get("status", "").strip()
            conds, vals = [], []
            if uid:
                conds.append("s.uid=?"); vals.append(uid)
            if prob:
                conds.append("s.problem_id=?"); vals.append(prob)
            if status:
                conds.append("s.status=?"); vals.append(status)
            where = (" WHERE " + " AND ".join(conds)) if conds else ""
            rows = [r for r in c.execute(f"""SELECT s.*,p.title,p.domain,p.owner_uid AS owner_uid FROM submissions s LEFT JOIN problems p ON s.problem_id=p.id
                {where} ORDER BY s.id DESC""", vals).fetchall()
                if core.can_see_row(user, r, "problem")]
            rows, pager = self.paginate(rows)
            trs = ""
            for r in rows:
                st = r["status"]
                st_html, score_txt = self.score_cell_text(None, r, user, c)
                trs += f"""<tr><td>{r['id']}</td><td><a href="/result/{r['id']}">#{r['id']}</a></td>
<td>{self.shown(r)} <span class="meta">UID {r['uid']}</span></td>
<td><a href="/submissions?problem_id={r['problem_id']}">{esc(r['title'] or r['problem_id'])}</a></td>
<td>{esc(core.LANGS.get(r['language'],{}).get('name',r['language']))}</td>
<td><a href="/submissions?status={st}">{st_html}</a></td><td>{esc(score_txt)}</td><td>{r['runtime']}ms</td>
<td class="meta">{r['created_at']}</td>
<td><button class="btn grey sm" type="button" onclick="ojCopyUrl('/result/{r['id']}/code', this)">复制</button></td></tr>"""
            st_opts = "".join(f'<option value="{s}" {"selected" if s==status else ""}>{s or "全部"}</option>'
                              for s in ["", "AC", "WA", "TLE", "OLE", "MLE", "CE", "RE", "PENDING"])
            body = f"""<h1>提交记录</h1>
<div class="card"><form method="get" action="/submissions" class="row" style="align-items:end">
<div><label>UID</label><input name="uid" value="{esc(uid)}" placeholder="用户 UID"></div>
<div><label>题目编号</label><input name="problem_id" value="{esc(prob)}" placeholder="如 1"></div>
<div><label>结果</label><select name="status">{st_opts}</select></div>
<div style="flex:0 0 auto"><button class="btn" type="submit">搜索</button>
<a href="/submissions" class="btn grey">重置</a></div></form></div>
<div class="card"><table>
<tr><th>ID</th><th>结果</th><th>用户</th><th>题目</th><th>语言</th><th>状态</th><th>得分</th><th>耗时</th><th>时间</th><th>代码</th></tr>
{trs or '<tr><td colspan="10">暂无提交</td></tr>'}</table>{pager}</div>"""
            conn.close()
            return self.send(200, page("提交记录", body, user, "submissions"))

        if path.startswith("/problem/") and path.endswith("/submissions"):
            pid = int(path.split("/")[2])
            if not self.visible(user, "problem", pid):
                conn.close()
                return self.hidden_404(user, "题目")
            rows = c.execute("""SELECT s.*,p.title FROM submissions s LEFT JOIN problems p ON s.problem_id=p.id
                WHERE s.problem_id=? ORDER BY s.id DESC""", (pid,)).fetchall()
            rows, pager = self.paginate(rows)
            trs = ""
            for r in rows:
                st_html, score_txt = self.score_cell_text(None, r, user, c)
                trs += f"""<tr><td><a href="/result/{r['id']}">#{r['id']}</a></td><td>{self.shown(r)}</td>
<td>{st_html}</td><td>{esc(score_txt)}</td><td class="meta">{r['created_at']}</td>
<td><button class="btn grey sm" type="button" onclick="ojCopyUrl('/result/{r['id']}/code', this)">复制</button></td></tr>"""
            body = f"""<h1>本题提交记录</h1>
<div class="card"><a href="/submissions?problem_id={pid}" class="btn blue">在全部记录中筛选本题 →</a></div>
<div class="card"><table>
<tr><th>ID</th><th>用户</th><th>状态</th><th>得分</th><th>时间</th><th>代码</th></tr>{trs or '<tr><td colspan="6">暂无提交</td></tr>'}</table>{pager}</div>"""
            conn.close()
            return self.send(200, page("本题记录", body, user, "problems"))

        m = re.fullmatch(r"/result/(\d+)/code", path)
        if m:
            sid = int(m.group(1))
            s = c.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
            if not s or not self.visible(user, "problem", s["problem_id"]):
                conn.close()
                return self.send(404, "not found", "text/plain; charset=utf-8")
            cid = int(core._rg(s, "contest_id", 0) or 0)
            # OI / IOI 严格赛制：比赛进行中只有本人与管理员能看源码（结果页本来就隐藏详情）
            if cid and (not user or (int(user["uid"]) != int(s["uid"])
                                     and not core.has_perm(user, "contest"))):
                ct = c.execute("SELECT * FROM contests WHERE id=?", (cid,)).fetchone()
                if (ct and core.contest_phase(ct) != "ended"
                        and core.contest_settings(ct)["rule"] in ("oi", "ioi_strict")):
                    conn.close()
                    return self.send(403, "比赛期间不能查看他人代码，赛后开放",
                                     "text/plain; charset=utf-8")
            conn.close()
            text = core.read_submission_code(s) or ""
            return self.send(200, text, "text/plain; charset=utf-8")

        if path.startswith("/result/"):
            sid = int(path.split("/")[-1])
            s = c.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
            if not s:
                conn.close()
                return self.send(404, page("404", "<div class='card'>记录不存在</div>", user))
            if not self.visible(user, "problem", s["problem_id"]):
                conn.close()
                return self.hidden_404(user, "记录")
            st = s["status"]
            ctrow = None
            if s["contest_id"]:
                ctrow = c.execute("SELECT * FROM contests WHERE id=?", (s["contest_id"],)).fetchone()
            if ctrow is not None:
                st_html, score_txt = self.score_cell_text(ctrow, s, user, c)
                cs = core.contest_settings(ctrow)
                hide_detail = (not core.contest_score_visible(ctrow, user)) or cs["rule"] == "icpc"
            else:
                st_html, score_txt = self.st_badge(st), str(s["score"])
                hide_detail = False
            if hide_detail:
                detail_html = ('<div class="warnbox">该赛制在比赛进行中不公开分数与测试点详情，'
                               '赛后统一公布。</div>' if ctrow is not None and
                               not core.contest_score_visible(ctrow, user) else '')
            else:
                try:
                    detail = json.loads(s["detail"]) if s["detail"].startswith("{") else {"text": s["detail"]}
                except Exception:
                    detail = {"text": s["detail"]}
                detail_html = _case_grid_html(detail)
                if detail.get("text"):
                    detail_html += f"<pre>{esc(detail['text'])}</pre>"
            # 从用户文件夹读取代码
            code_text = ""
            ud = core.USERS_DIR / f"{s['uid']}_{s['username']}" / "submissions" / str(sid)
            if ud.exists():
                for f in ud.glob("code.*"):
                    code_text = f.read_text(encoding="utf-8", errors="replace")
                    break
            rejudge_btn = ""
            if core.has_perm(user, "rejudge"):
                rejudge_btn = f"""<form class="inline" method="post" action="/admin/rejudge_one"
                onsubmit="return confirm('用当前题目数据重测这条提交？')">
<input type="hidden" name="sid" value="{s['id']}">
<button class="btn orange sm" type="submit">重测此提交</button></form>"""
            lock_btn = ""
            if (ctrow is not None and core.contest_settings(ctrow)["hack_enabled"]
                    and s["status"] == "AC" and user and not int(s["vp"] or 0)
                    and (user["uid"] == s["uid"] or core.has_perm(user, "contest"))):
                if int(s["locked"] or 0):
                    lock_btn = '<span class="rule-badge">已锁题 · 可被 Hack</span>'
                else:
                    lock_btn = ('<form class="inline" method="post" action="/result/'
                                + str(s["id"]) + '/lock">'
                                '<button class="btn blue sm" type="submit" onclick="return confirm(\''
                                '锁定后本题在本赛不能再提交，且开放给他人 Hack。确定？'
                                '\')">锁定此提交（锁题）</button></form>')
            hacked_note = ('<span class="tag hard">已被 Hack 成功 · 成绩作废</span>'
                           if int(s["hacked"] or 0) else '')
            contest_note = (f' · 比赛 <a href="/contest/{s["contest_id"]}?tab=rank">'
                            f'#{s["contest_id"]}</a>' if s["contest_id"] else '')
            if int(s["vp"] or 0):
                contest_note += ' <span class="vp-tag">VP</span> <span class="meta">（虚拟参赛，不计入正式成绩）</span>'
            body = f"""<h1>评测结果 #{s['id']} {rejudge_btn}{lock_btn}</h1>
<div class="card"><h2>{st_html} · 得分 {esc(score_txt)} · 耗时 {s['runtime']}ms {hacked_note}</h2>
<p class="meta">{self.shown(s)} · {s['created_at']} · 题目 <a href="/problem/{s['problem_id']}">#{s['problem_id']}</a>{contest_note}</p>{detail_html}</div>
<div class="card"><div class="card-head"><h3>提交的代码</h3>
<button class="btn grey sm" type="button" onclick="ojCopyUrl('/result/{s['id']}/code', this)">复制代码</button></div>
<pre class="code-view">{esc(code_text)}</pre></div>"""
            conn.close()
            return self.send(200, page("评测结果", body, user, "submissions",
                                       extra_script=CASE_TIP_JS))
        return False
