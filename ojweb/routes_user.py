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





class GetUserRoutesMixin:
    def _get_user(self, path, user, conn, c):
        if path == "/settings":
            if self.need_login(user):
                conn.close()
                return
            msg = self.params().get("msg", "")
            err = self.params().get("err", "")
            flash = (f'<div class="flash">{esc(msg)}</div>' if msg else
                     (f'<div class="err">{esc(err)}</div>' if err else ""))
            can_rename, need_days, last_change = core.rename_cooldown(user["uid"])
            if user["uid"] == core.ADMIN_UID:
                rename_box = '<p class="meta" style="margin:0">超级管理员账号不可改名。</p>'
            elif can_rename:
                rename_box = """<form method="post" action="/settings/username">
<label>新用户名</label><input name="username" required pattern="[A-Za-z0-9_.\\-]{2,24}" maxlength="24"
  title="2~24 位，只能包含英文字母、数字、下划线、短横线、点">
<p class="meta" style="margin:-4px 0 10px">2~24 位，只能含英文字母、数字、下划线、短横线、点；改名后 <b>30 天内不能再改</b>，昵称与历史署名会一起更新。</p>
<label>当前密码</label><input type="password" name="password" required autocomplete="current-password">
<div style="margin-top:12px"><button class="btn" type="submit">修改用户名</button></div></form>"""
            else:
                day = last_change[:10] if last_change else "最近"
                rename_box = (f'<p class="err">你在 {esc(day)} 改过一次用户名，还需 <b>{need_days}</b> 天才能再次修改。</p>'
                              '<p class="meta">如确有需要，可联系管理员强制改名：管理员不受 30 天限制，且不会让你退出登录。</p>')
            body = f"""<h1>账号设置</h1>{flash}
<div class="detail-grid"><div class="detail-main">
<div class="card"><h2>修改昵称</h2>
<form method="post" action="/settings/profile">
<label>昵称（留空则显示用户名）</label><input name="nickname" value="{esc(user.get('nickname') or '')}" maxlength="24">
<div style="margin-top:12px"><button class="btn" type="submit">保存昵称</button></div></form></div>
<div class="card"><h2>修改用户名</h2>
<p class="meta" style="margin-top:0">当前用户名：<b>{esc(user['username'])}</b>（UID {user['uid']}）</p>{rename_box}</div>
<div class="card"><h2>修改密码</h2>
<form method="post" action="/settings/password">
<label>当前密码</label><input type="password" name="old_password" required autocomplete="current-password">
<label>新密码（6~64 位，可用字母数字与 . - ? ! 等特殊字符）</label><input type="password" name="new_password" required autocomplete="new-password">
<label>确认新密码</label><input type="password" name="confirm_password" required autocomplete="new-password">
<p class="meta" style="margin-top:6px">修改成功后，其它设备上的登录状态会全部失效，当前浏览器保持登录。</p>
<div style="margin-top:12px"><button class="btn" type="submit">修改密码</button></div></form></div>
</div><aside class="detail-side"><div class="card"><h3>账号信息</h3><dl class="info-list">
<dt>用户名</dt><dd>{esc(user['username'])}</dd><dt>UID</dt><dd>{user['uid']}</dd>
<dt>Rating</dt><dd>{self.rating_badge(user.get('rating'))}</dd></dl>
<div class="side-links"><a href="/user/{user['uid']}">我的主页</a>
<a href="/messages">我的私信</a><a href="/blocks">黑名单</a>
<a href="/notifications">通知中心</a></div></div></aside></div>"""
            conn.close()
            return self.send(200, page("账号设置", body, user, ""))

        m = re.fullmatch(r"/user/(\d+)", path)
        if m:
            uid = int(m.group(1))
            u = core.get_user(uid)
            if not u:
                conn.close()
                return self.send(404, page("404", "<div class='card'>用户不存在</div>", user))
            q = self.params()
            tab = q.get("tab", "home")
            mine = c.execute("SELECT COUNT(*) FROM submissions WHERE uid=?", (uid,)).fetchone()[0]
            ac = c.execute("SELECT COUNT(*) FROM submissions WHERE uid=? AND status='AC'", (uid,)).fetchone()[0]
            np = c.execute("SELECT COUNT(*) FROM problems WHERE owner_uid=?", (uid,)).fetchone()[0]
            nc = c.execute("SELECT COUNT(*) FROM contests WHERE owner_uid=?", (uid,)).fetchone()[0]
            banned_txt = ""
            if u.get("is_banned"):
                banned_txt = ("<p class='banned'>该账号已封禁，站内署名对普通用户显示为「封禁用户」。</p>"
                              "<p class='meta'>注销/封禁不会删除任何信息：文章、讨论、提交记录、个人主页均完整保留，"
                              "UID 永久保留不复用；管理员可随时解封，解封后署名自动恢复。</p>")
            is_self = bool(user and user["uid"] == uid)
            can_see_private = bool(is_self or core.has_perm(user, "user"))
            tabs = f"""<div class="tabs">
<a class="tab {'sel' if tab not in ('practice','articles','rating','guzhi') else ''}" href="/user/{uid}?tab=home">主页</a>
<a class="tab {'sel' if tab=='practice' else ''}" href="/user/{uid}?tab=practice">练习</a>
<a class="tab {'sel' if tab=='articles' else ''}" href="/user/{uid}?tab=articles">专栏</a>
<a class="tab {'sel' if tab=='rating' else ''}" href="/user/{uid}?tab=rating">Rating</a>
<a class="tab {'sel' if tab=='guzhi' else ''}" href="/user/{uid}?tab=guzhi">估值</a></div>"""
            history = core.list_rating_history(uid, 100)
            gz = core.ensure_guzhi(uid) or {"total": 0, "items": {},
                                            "level": core.guzhi_level(0), "updated_at": ""}
            credit = int(u.get("credit") if u.get("credit") is not None else 100)
            credit_cls = "credit-low" if credit < 100 else "credit-num"
            cheater = bool(u.get("is_cheater"))
            cheat_txt = ""
            if cheater:
                cheat_txt = (f'<p><span class="cheat-tag">作弊者 · 棕名</span> '
                             f'该账号因违规被处罚，信用分降至 <b class="credit-low">{credit}</b>/100，'
                             f'咕值中的基础信用项归零。原因：{esc(u.get("cheat_reason") or "未填写")}'
                             f' · {esc(u.get("cheated_at") or "")}。如有异议可通过工单申诉。</p>')
            pm_actions = ""
            if user and not is_self:
                pm_actions = ('<div class="btnline" style="margin-top:10px">'
                              f'<a class="btn blue sm" href="/messages/new?uid={uid}">发私信</a>'
                              f'{self._block_action(uid, core.is_blocked(user["uid"], uid))}</div>')
            header = f"""<div class="card"><h1>UID {u['uid']} · {self.shown(u)}</h1>
<p class="meta">注册于 {u['created_at']} · Rating {self.rating_badge(u.get('rating'))}
（最高 {u.get('rating_max') or 1500}） · 信用分 <b class="{credit_cls}">{credit}</b>/100 · 估值
<b class="{gz['level']['class']}">{gz['total']} · {gz['level']['name']}</b></p>
{banned_txt}{cheat_txt}<p>提交 {mine} 次 · AC {ac} 次 · 出题 {np} 道 · 办赛 {nc} 场 · 计分比赛 {len(history)} 场 · <a href="/submissions?uid={uid}">查看提交 →</a></p>{pm_actions}</div>"""
            if tab == "practice":
                from datetime import date, timedelta
                daily, passed = core.practice_stats(uid, 180)
                cells = ""
                start = date.today() - timedelta(days=179)
                for i in range(180):
                    d = start + timedelta(days=i)
                    n = daily.get(d.isoformat(), 0)
                    lvl = 0 if n == 0 else (1 if n == 1 else (2 if n <= 3 else (3 if n <= 6 else 4)))
                    cells += f'<div class="heat-cell heat-{lvl}" title="{d.isoformat()} · {n} 题"></div>'
                legend = '<span class="meta">少</span>' + "".join(
                    f'<span class="heat-cell heat-{i}" style="display:inline-block"></span>' for i in range(5)) + '<span class="meta">多</span>'
                heat = f"""<div class="card"><h2>近 180 天练习热力图</h2>
<div class="heat-grid">{cells}</div><div style="margin-top:6px">{legend}</div>
<p class="meta">共 {sum(daily.values())} 次通过（按天统计，公开）</p></div>"""
                passed_html = ""
                if can_see_private:
                    blocks = ""
                    for d in core.DIFFICULTIES:
                        items = passed.get(d, [])
                        if not items:
                            continue
                        links = " ".join(f'<a href="/problem/{p[0]}">{p[0]}</a>' for p in items)
                        blocks += f"<p>{self.diff_badge(d)} <b>{len(items)}</b> 题：{links}</p>"
                    passed_html = f"""<div class="card"><h2>已通过题目</h2>
{blocks or '<p class="meta">暂无通过记录</p>'}</div>"""
                body = tabs + header + heat + passed_html
            elif tab == "articles":
                arts = [a for a in core.list_articles(uid=uid, limit=50) if core.article_can_view(a, user)]
                arts_html = ""
                for a in arts:
                    label = core.ARTICLE_CATEGORY_LABELS.get(a["category"], a["category"])
                    arts_html += f"""<div class="post-item"><span class="tag">{esc(label)}</span>
<a class="post-title" href="/article/{a['id']}">{esc(a['title'])}</a>
<div class="meta">{esc(a['created_at'])}</div></div>"""
                body = tabs + header + f"""<div class="card"><h2>{self.shown(u)} 的专栏文章</h2>
{arts_html or '<p class="meta">暂无文章</p>'}
{('<div style="margin-top:12px"><a href="/articles/new" class="btn blue sm">+ 写文章</a></div>' if is_self else '')}</div>"""
            elif tab == "guzhi":
                gz_bars = ""
                for k, lab, desc in core.GUZHI_ITEMS:
                    v = int((gz.get("items") or {}).get(k, 0))
                    gz_bars += (f'<div class="gz-item"><div class="lab"><span><b>{esc(lab)}</b> '
                                f'<span class="gz-legend">{esc(desc)}</span></span>'
                                f'<span><b>{v}</b> / 100</span></div>'
                                f'<div class="gz-bar"><i style="width:{v}%"></i></div></div>')
                lv = gz["level"]
                body = tabs + header + f"""<div class="card"><h2>用户估值（咕值）</h2>
<div class="gz-total {lv['class']}">{gz['total']} <span class="gz-legend">/ 500 · {esc(lv['name'])}</span></div>
<p class="meta">用户名颜色由总分决定：<span class="gz-gray">灰名 0~99</span> ·
<span class="gz-blue">蓝名 100~119</span> · <span class="gz-green">绿名 120~169</span> ·
<span class="gz-orange">橙名 170~229</span> · <span class="gz-red">红名 230~500</span>；
被处罚的作弊者固定为 <span class="name-cheater">棕名</span>，拥有任一管理权限的用户固定为
<span class="name-admin">紫名</span>（优先于估值颜色）。
最近更新：{esc(gz.get('updated_at') or '—')}（正常情况下每周重算一次，访问本页或估值榜会自动刷新）。
<a href="/guzhi">查看全站估值榜 →</a></p></div>
<div class="card"><h3>分项明细</h3>{gz_bars}</div>"""
            elif tab == "rating":
                if history:
                    seq = [history[-1]["old_rating"]] + [h["new_rating"] for h in reversed(history)]
                    lo, hi = min(seq), max(seq)
                    span = max(1, hi - lo)
                    bars = "".join(
                        f'<i style="height:{max(8, int((v - lo) * 100 / span))}%" title="{v}"></i>'
                        for v in seq)
                    hrows = ""
                    for h in history:
                        cls = "rt-up" if h["delta"] > 0 else ("rt-down" if h["delta"] < 0 else "meta")
                        dtxt = ("+" + str(h["delta"])) if h["delta"] > 0 else str(h["delta"])
                        hrows += (f'<tr><td><a href="/contest/{h["contest_id"]}">{esc(h["contest_title"])}</a></td>'
                                  f'<td>#{h["rank"]}</td><td>{h["old_rating"]} → <b>{h["new_rating"]}</b></td>'
                                  f'<td class="{cls}">{dtxt}</td><td class="meta">{esc(h["created_at"])}</td></tr>')
                    body = tabs + header + f"""<div class="card"><h2>Rating 变化</h2>
<div class="rating-spark">{bars}</div>
<p class="meta">共 {len(history)} 场计分比赛 · 当前 {u.get('rating') or 1500} · 最高 {u.get('rating_max') or 1500}</p></div>
<div class="card"><table><tr><th>比赛</th><th>名次</th><th>Rating</th><th>变化</th><th>时间</th></tr>{hrows}</table></div>"""
                else:
                    body = tabs + header + ('<div class="card"><h2>Rating</h2>'
                                            '<p class="meta">还没有参加过计分比赛，参加一场计入 Rating 的比赛后就会出现在这里。</p></div>')
            else:
                text = (u.get("home_text") or "").strip() or f"{core.display_name(u['uid'], u['username'], user)} 到此一游"
                edit = ""
                if is_self and not u.get("is_banned"):
                    edit = f"""<div class="card"><h3>编辑主页</h3><form method="post" action="/user/{uid}/home">
<label>主页内容（支持 Markdown）</label>
<textarea name="home_text" rows="6" placeholder="支持 Markdown：标题、列表、链接、加粗、公式等" data-md-preview>{esc(text)}</textarea>
<div style="margin-top:10px"><button class="btn" type="submit">保存</button></div></form></div>"""
                body = tabs + header + f"""<div class="card"><div class="post-body">{core.md_render(text)}</div></div>{edit}"""
            if is_self and not user.get("is_admin") and not u.get("is_banned"):
                body += """<div class="card"><h2>账号管理 · 申请注销</h2>
<div class="warnbox">注销需要提交工单，由管理员处理，提交后不会立即生效。注销只是封禁账号，<b>不会删除任何信息</b>：文章、讨论、提交记录、个人主页等全部保留，其他用户看到的署名统一变为「封禁用户」，UID 永久保留不复用。注销并非永久，管理员可随时解封恢复。</div>
<form method="post" action="/user/deactivate" onsubmit="return confirm('确定提交注销申请工单吗？')" style="max-width:520px">
<label>输入你的用户名以确认</label><input name="confirm_name" required placeholder="再次输入用户名">
<label>注销说明（选填，支持 Markdown）</label><textarea name="reason" rows="4" placeholder="可以说明注销原因，或留空" data-md-preview></textarea>
<div style="margin-top:12px"><button class="btn red" type="submit">提交注销申请工单</button></div></form></div>"""
            conn.close()
            return self.send(200, page("用户主页", body, user, ""))
        return False
