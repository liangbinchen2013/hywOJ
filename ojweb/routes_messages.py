# -*- coding: utf-8 -*-
"""hywOJ Web 子模块：私信与拉黑的页面和交互。

GET：/messages（会话列表）、/messages/new（发起会话）、/messages/<id>（消息记录）、
     /blocks（黑名单）
POST：/messages/new、/messages/<id>/send、/blocks/block、/blocks/unblock
"""

import re, urllib.parse

import oj_core as core

from .state import *
from .assets import *


class GetMessageRoutesMixin:
    def _pm_flash(self):
        q = self.params()
        msg, err = q.get("msg", ""), q.get("err", "")
        if msg:
            return '<div class="flash">%s</div>' % esc(msg)
        if err:
            return '<div class="err">%s</div>' % esc(err)
        return ""

    def _pm_tabs(self, sel):
        return ('<div class="tabs">'
                '<a class="tab %s" href="/messages">会话列表</a>'
                '<a class="tab %s" href="/blocks">黑名单</a></div>'
                % ("sel" if sel == "messages" else "", "sel" if sel == "blocks" else ""))

    def _block_action(self, uid, blocked):
        """用户主页/黑名单里的拉黑或解除拉黑按钮。"""
        if blocked:
            return ('<form class="inline" method="post" action="/blocks/unblock">'
                    '<input type="hidden" name="uid" value="%d">'
                    '<button class="btn grey sm" type="submit">解除拉黑</button></form>' % uid)
        return ('<form class="inline" method="post" action="/blocks/block" '
                'data-confirm="确定拉黑该用户吗？对方将无法再给你发送私信。">'
                '<input type="hidden" name="uid" value="%d">'
                '<button class="btn sm" type="submit">拉黑用户</button></form>' % uid)

    def _blocks_body(self, user):
        rows = core.list_blocked(user["uid"])
        items = ""
        for r in rows:
            items += ('<div class="post-item"><div style="flex:1">'
                      '<b>%s</b><div class="meta">UID %d · 拉黑于 %s</div></div>%s</div>'
                      % (self.shown(r), r["uid"], esc(r["created_at"]),
                         self._block_action(r["uid"], True)))
        body = (self._pm_tabs("blocks") + self._pm_flash()
                + '<div class="card"><h2>黑名单</h2>'
                '<p class="meta">被拉黑的用户无法向你发送私信：消息会被直接拒绝，不写入、不送达、'
                '不出现在会话中；你与对方已有的消息记录仍会保留。</p>'
                '<form class="inline" method="post" action="/blocks/block" style="margin-bottom:12px">'
                '<label style="margin:0 8px 0 0">按 UID 拉黑 <input name="uid" type="number" min="1" '
                'required placeholder="用户 UID" style="width:120px"></label>'
                '<button class="btn sm" type="submit">拉黑</button></form>'
                + (items or '<p class="meta">黑名单为空。</p>') + '</div>')
        return body

    def _get_messages(self, path, user, conn, c):
        """处理私信相关 GET；返回 True 表示请求已响应。"""
        if path not in ("/messages", "/messages/new", "/blocks") \
                and not re.fullmatch(r"/messages/\d+", path):
            return False
        if self.need_login(user):
            conn.close()
            return True
        uid = user["uid"]

        if path == "/blocks":
            conn.close()
            return self.send(200, page("黑名单", self._blocks_body(user), user, "messages"))

        if path == "/messages":
            rows = core.list_conversations(uid)
            items = ""
            for r in rows:
                other = {"uid": r["other_uid"], "username": r["other_username"]}
                unread = ('<span class="tag">%d 条未读</span>' % r["unread"]) if r["unread"] else ""
                prefix = "我：" if r["last_sender_uid"] == uid else ""
                preview = esc((prefix + (r["last_message"] or ""))[:120])
                items += ('<a class="post-item" href="/messages/%d" style="display:block">'
                          '<div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">'
                          '<b>%s</b>%s<span class="meta" style="margin-left:auto">%s</span></div>'
                          '<div class="meta">%s</div></a>'
                          % (r["id"], self.shown(other), unread, esc(r["updated_at"]), preview))
            body = (self._pm_tabs("messages") + self._pm_flash()
                    + '<div class="card" style="padding:0">'
                    + (items or '<div style="padding:24px" class="meta">还没有会话。'
                       '打开对方的主页点击「发私信」，或按 UID 发起会话。</div>')
                    + '</div>'
                    '<form class="inline" method="get" action="/messages/new" style="margin-top:12px">'
                    '<label style="margin:0 8px 0 0">按 UID 发起会话 '
                    '<input name="uid" type="number" min="1" required style="width:120px"></label>'
                    '<button class="btn sm" type="submit">发起</button></form>')
            conn.close()
            return self.send(200, page("私信", body, user, "messages"))

        if path == "/messages/new":
            q = self.params()
            raw = (q.get("uid", "") or "").strip()
            if not re.fullmatch(r"\d+", raw):
                conn.close()
                return self.send(400, page("参数错误", '<div class="card"><h1>用户 UID 无效</h1>'
                                            '<a class="btn grey" href="/messages">返回</a></div>', user))
            target = core.get_user(int(raw))
            if not target:
                conn.close()
                return self.send(404, page("404", '<div class="card">用户不存在</div>', user))
            tid = target["uid"]
            allowed, why = core.can_send_to(uid, tid)
            conv = core.conversation_between(uid, tid)
            old_link = ('<p><a href="/messages/%d">查看已有会话 →</a></p>' % conv["id"]) if conv else ""
            if not allowed:
                body = (self._pm_flash() + '<div class="card"><h2>给 %s 发私信</h2>'
                        '<div class="err">%s</div>%s'
                        '<p><a class="btn grey" href="/user/%d">返回对方主页</a> '
                        '<a class="btn grey" href="/messages">会话列表</a></p></div>'
                        % (self.shown(target), esc(why), old_link, tid))
            else:
                body = (self._pm_flash() + '<div class="card"><h2>给 %s 发私信</h2>'
                        '<form method="post" action="/messages/new">'
                        '<input type="hidden" name="uid" value="%d">'
                        '<label>私信内容（最多 %d 字）</label>'
                        '<textarea name="content" rows="5" maxlength="%d" required '
                        'placeholder="输入私信内容"></textarea>'
                        '<div class="btnline" style="margin-top:10px">'
                        '<button class="btn" type="submit">发送私信</button>'
                        '<a class="btn grey sm" href="/messages">会话列表</a></div></form>%s</div>'
                        % (self.shown(target), tid, core.MAX_MESSAGE_LEN,
                           core.MAX_MESSAGE_LEN, old_link))
            conn.close()
            return self.send(200, page("发私信", body, user, "messages"))

        # /messages/<cid>
        cid = int(path.rsplit("/", 1)[1])
        conv = core.get_conversation(cid)
        if not conv or not core.can_access_conversation(uid, conv):
            conn.close()
            return self.send(404, page("404", '<div class="card">会话不存在或你无权访问</div>', user))
        other_id = core.other_uid(uid, conv)
        other = core.get_user(other_id) or {"uid": other_id, "username": ""}
        i_blocked, they_blocked = core.block_relation(uid, other_id)
        q = self.params()
        before = q.get("before", "")
        limit = 50
        msgs = core.list_messages(cid, before=before, limit=limit)
        core.mark_conversation_read(uid, cid)

        items = ""
        for pm in msgs:
            mine = pm["sender_uid"] == uid
            sender = other if not mine else user
            align = "margin-left:auto" if mine else ""
            items += ('<div style="display:flex;margin:10px 0">'
                      '<div class="card" style="padding:10px 14px;max-width:82%%;%s">'
                      '<div class="meta">%s · %s</div>'
                      '<div style="white-space:pre-wrap;overflow-wrap:anywhere">%s</div>'
                      '</div></div>'
                      % (align, self.shown(sender), esc(pm["created_at"]), esc(pm["content"])))
        older = ('<p><a class="btn grey sm" href="/messages/%d?before=%d">加载更早的消息 →</a></p>'
                 % (cid, msgs[0]["id"])) if len(msgs) == limit and msgs else ""

        block_notice = ""
        if they_blocked:
            block_notice = ('<div class="err">%s。你仍可查看下面的历史消息，但无法再发送新消息。</div>'
                            % esc(core.ERR_BLOCKED_BY_OTHER))
        elif i_blocked:
            block_notice = ('<div class="err">你已拉黑对方，无法发送私信（%s）。</div>'
                            % esc(core.ERR_BLOCKED_SELF))
        if block_notice:
            send_box = block_notice
            if i_blocked:
                send_box += ('<form class="inline" method="post" action="/blocks/unblock">'
                             '<input type="hidden" name="uid" value="%d">'
                             '<button class="btn sm" type="submit">解除拉黑</button></form>' % other_id)
        else:
            send_box = ('<form method="post" action="/messages/%d/send">'
                        '<label>回复 %s（最多 %d 字）</label>'
                        '<textarea name="content" rows="3" maxlength="%d" required '
                        'placeholder="输入私信内容"></textarea>'
                        '<div class="btnline" style="margin-top:10px">'
                        '<button class="btn" type="submit">发送私信</button>'
                        '<a class="btn grey sm" href="/messages">返回会话列表</a></div></form>'
                        % (cid, self.shown(other), core.MAX_MESSAGE_LEN, core.MAX_MESSAGE_LEN))

        peer_link = '<a href="/user/%d">%s</a>' % (other_id, self.shown(other))
        body = (self._pm_flash()
                + '<div class="card"><h2>与 %s 的私信</h2>'
                '<p class="meta">UID %d · 共展示 %d 条</p>'
                '<div id="pm-list">%s</div>%s</div>'
                '<div class="card"><h3>%s</h3>%s</div>'
                % (peer_link, other_id, len(msgs), items or
                   '<p class="meta">还没有消息。</p>', older,
                   "发送私信" if not block_notice else "无法发送", send_box))
        extra = "" if before else ('<script>var el=document.getElementById("pm-list");'
                                   'if(el){window.scrollTo(0,el.getBoundingClientRect().bottom'
                                   '+window.scrollY-80);}</script>')
        conn.close()
        return self.send(200, page("私信会话", body, user, "messages", extra_script=extra))


class PostMessageRoutesMixin:
    def _pm_error(self, err, user, back, status=None):
        blocked = err in (core.ERR_BLOCKED_BY_OTHER, core.ERR_BLOCKED_SELF)
        status = status or (403 if blocked else 400)
        body = ('<div class="card"><h1>私信未发送</h1><div class="err">%s</div>'
                '<p><a class="btn grey" href="%s">返回</a></p></div>'
                % (esc(err), esc(back)))
        return self.send(status, page("私信未发送", body, user, "messages"))

    def _post_messages(self, path, user):
        """处理私信相关 POST；返回 True 表示请求已响应。"""
        if path not in ("/messages/new", "/blocks/block", "/blocks/unblock") \
                and not re.fullmatch(r"/messages/\d+/send", path):
            return False
        if self.need_login(user):
            return True
        uid = user["uid"]

        if path == "/messages/new":
            p = self.params()
            raw = (p.get("uid", "") or "").strip()
            if not re.fullmatch(r"\d+", raw):
                return self._pm_error("用户 UID 无效", user, "/messages")
            target = core.get_user(int(raw))
            if not target:
                return self._pm_error("用户不存在", user, "/messages")
            mid, err = core.send_private_message(uid, target["uid"], p.get("content", ""))
            if err:
                return self._pm_error(err, user, "/messages/new?uid=%d" % target["uid"])
            conv = core.conversation_between(uid, target["uid"])
            return self.send(303, "", headers=[
                ("Location", "/messages/%d?msg=%s" % (conv["id"],
                                                      urllib.parse.quote("私信已发送")))])

        m = re.fullmatch(r"/messages/(\d+)/send", path)
        if m:
            cid = int(m.group(1))
            conv = core.get_conversation(cid)
            if not conv or not core.can_access_conversation(uid, conv):
                return self.send(404, page("404", '<div class="card">会话不存在或你无权访问</div>',
                                           user, "messages"))
            p = self.params()
            mid, err = core.send_private_message(uid, core.other_uid(uid, conv),
                                                 p.get("content", ""))
            if err:
                return self._pm_error(err, user, "/messages/%d" % cid)
            return self.send(303, "", headers=[
                ("Location", "/messages/%d?msg=%s" % (cid,
                                                      urllib.parse.quote("私信已发送")))])

        # /blocks/block、/blocks/unblock
        p = self.params()
        raw = (p.get("uid", "") or "").strip()
        if not re.fullmatch(r"\d+", raw):
            return self.send(400, page("参数错误", '<div class="card">用户 UID 无效</div>',
                                       user, "messages"))
        if path == "/blocks/block":
            ok, err = core.block_user(uid, int(raw))
        else:
            ok, err = core.unblock_user(uid, int(raw))
        key = "msg" if ok else "err"
        return self.send(303, "", headers=[
            ("Location", "/blocks?%s=%s" % (key, urllib.parse.quote(err)))])
