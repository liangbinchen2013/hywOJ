# -*- coding: utf-8 -*-
"""hywOJ 核心子模块：私信与拉黑。

会话按 uid 大小规范化（user_a < user_b），一对用户唯一一条会话；
只有会话双方可以读取/发送。拉黑为单向关系：A 拉黑 B 后，B 发给 A 的私信
在写库前就被拒绝（不写入、不通知、不出现在任何会话里），已有历史消息保留。
"""

from .common import *

MAX_MESSAGE_LEN = 2000

ERR_BLOCKED_BY_OTHER = "对方已拉黑你，无法发送私信（消息未写入、未送达）"
ERR_BLOCKED_SELF = "你已拉黑对方，请先解除拉黑后再发送私信"


def _uid(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _pair(a, b):
    return (a, b) if a < b else (b, a)


def _block_flags(conn, a, b):
    """返回 (a 拉黑了 b, b 拉黑了 a)，调用方持有 conn。"""
    rows = conn.execute(
        "SELECT uid, blocked_uid FROM user_blocks "
        "WHERE (uid=? AND blocked_uid=?) OR (uid=? AND blocked_uid=?)",
        (a, b, b, a)).fetchall()
    a_to_b = any(r["uid"] == a for r in rows)
    b_to_a = any(r["uid"] == b for r in rows)
    return a_to_b, b_to_a


def is_blocked(uid, target_uid):
    """uid 是否拉黑了 target_uid。"""
    uid, target = _uid(uid), _uid(target_uid)
    if not uid or not target:
        return False
    conn = db()
    try:
        row = conn.execute("SELECT 1 FROM user_blocks WHERE uid=? AND blocked_uid=?",
                           (uid, target)).fetchone()
        return bool(row)
    finally:
        conn.close()


def block_relation(uid, other_uid):
    """返回 (我拉黑了对方, 对方拉黑了我)。"""
    uid, other = _uid(uid), _uid(other_uid)
    if not uid or not other:
        return False, False
    conn = db()
    try:
        return _block_flags(conn, uid, other)
    finally:
        conn.close()


def block_user(uid, target_uid):
    """拉黑指定用户（幂等）。返回 (是否成功, 提示)。"""
    uid, target = _uid(uid), _uid(target_uid)
    if not uid or not target:
        return False, "用户不存在"
    if uid == target:
        return False, "不能拉黑自己"
    conn = db()
    try:
        row = conn.execute("SELECT username FROM users WHERE uid=?", (target,)).fetchone()
        if not row:
            return False, "用户不存在"
        conn.execute("INSERT OR IGNORE INTO user_blocks(uid, blocked_uid) VALUES (?,?)",
                     (uid, target))
        conn.commit()
        return True, "已拉黑 %s；对方无法再向你发送私信，历史消息保留。" % row["username"]
    finally:
        conn.close()


def unblock_user(uid, target_uid):
    """解除拉黑（幂等）。返回 (是否成功, 提示)。"""
    uid, target = _uid(uid), _uid(target_uid)
    if not uid or not target:
        return False, "用户不存在"
    conn = db()
    try:
        conn.execute("DELETE FROM user_blocks WHERE uid=? AND blocked_uid=?", (uid, target))
        conn.commit()
        return True, "已解除拉黑，对方现在可以向你发送私信。"
    finally:
        conn.close()


def list_blocked(uid, limit=200):
    """我拉黑的用户列表（含用户名，供页面展示）。"""
    conn = db()
    try:
        return conn.execute(
            "SELECT b.id, b.blocked_uid AS uid, b.created_at, u.username, u.nickname "
            "FROM user_blocks b JOIN users u ON u.uid=b.blocked_uid "
            "WHERE b.uid=? ORDER BY b.id DESC LIMIT ?", (_uid(uid), int(limit))).fetchall()
    finally:
        conn.close()


def can_send_to(sender_uid, receiver_uid):
    """能否给对方发私信：返回 (是否允许, 拒绝原因)。页面据此预_disable 发送框。"""
    sender, receiver = _uid(sender_uid), _uid(receiver_uid)
    if not sender or not receiver:
        return False, "用户不存在"
    if sender == receiver:
        return False, "不能给自己发送私信"
    conn = db()
    try:
        if not conn.execute("SELECT 1 FROM users WHERE uid=?", (receiver,)).fetchone():
            return False, "用户不存在"
        i_blocked, they_blocked = _block_flags(conn, sender, receiver)
        if they_blocked:
            return False, ERR_BLOCKED_BY_OTHER
        if i_blocked:
            return False, ERR_BLOCKED_SELF
        return True, ""
    finally:
        conn.close()


def conversation_between(uid, other_uid):
    """取一对用户的会话（无会话返回 None）。"""
    uid, other = _uid(uid), _uid(other_uid)
    if not uid or not other:
        return None
    a, b = _pair(uid, other)
    conn = db()
    try:
        return conn.execute("SELECT * FROM private_conversations WHERE user_a=? AND user_b=?",
                            (a, b)).fetchone()
    finally:
        conn.close()


def get_conversation(cid):
    cid = _uid(cid)
    if not cid:
        return None
    conn = db()
    try:
        return conn.execute("SELECT * FROM private_conversations WHERE id=?", (cid,)).fetchone()
    finally:
        conn.close()


def can_access_conversation(uid, conv):
    """会话权限：只有参与双方可访问（管理员也不例外）。"""
    if conv is None:
        return False
    uid = _uid(uid)
    return bool(uid) and uid in (_uid(conv["user_a"]), _uid(conv["user_b"]))


def other_uid(uid, conv):
    """会话中对方的 uid。"""
    uid = _uid(uid)
    return _uid(conv["user_b"]) if _uid(conv["user_a"]) == uid else _uid(conv["user_a"])


def send_private_message(sender_uid, receiver_uid, content):
    """发送私信。返回 (消息 id, 错误提示)；失败时消息 id 为 0。

    拉黑检查与写入放在同一 IMMEDIATE 事务里，避免「检查通过后对方恰好拉黑」
    的竞态；被拒绝时不会创建会话、不会写消息、不会发通知。
    """
    sender, receiver = _uid(sender_uid), _uid(receiver_uid)
    if not sender or not receiver:
        return 0, "用户不存在"
    if sender == receiver:
        return 0, "不能给自己发送私信"
    text = (content or "").strip()
    if not text:
        return 0, "消息内容不能为空"
    if len(text) > MAX_MESSAGE_LEN:
        return 0, "消息不能超过 %d 字" % MAX_MESSAGE_LEN

    conn = db()
    cid, mid = 0, 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM users WHERE uid=?", (receiver,)).fetchone():
            return 0, "用户不存在"
        i_blocked, they_blocked = _block_flags(conn, sender, receiver)
        if they_blocked:
            return 0, ERR_BLOCKED_BY_OTHER
        if i_blocked:
            return 0, ERR_BLOCKED_SELF
        srow = conn.execute("SELECT username FROM users WHERE uid=?", (sender,)).fetchone()
        sname = srow["username"] if srow else ""
        a, b = _pair(sender, receiver)
        conn.execute("INSERT OR IGNORE INTO private_conversations(user_a, user_b) VALUES (?,?)",
                     (a, b))
        conv = conn.execute("SELECT id FROM private_conversations WHERE user_a=? AND user_b=?",
                            (a, b)).fetchone()
        cid = conv["id"]
        cur = conn.execute(
            "INSERT INTO private_messages(conversation_id,sender_uid,receiver_uid,content) "
            "VALUES (?,?,?,?)", (cid, sender, receiver, text))
        mid = cur.lastrowid
        conn.execute("UPDATE private_conversations SET last_message=?, last_sender_uid=?, "
                     "updated_at=datetime('now','localtime') WHERE id=?",
                     (text[:200], sender, cid))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    # 通知只在私信真正落库后发出；被拉黑的路径不会走到这里
    notify(receiver, "message", "%s 给你发来私信" % sname, body=text[:100],
           link="/messages/%d" % cid, actor_uid=sender, actor_name=sname)
    return mid, ""


def list_conversations(uid, limit=100):
    """当前用户的会话列表，含未读数和对方信息。"""
    uid = _uid(uid)
    conn = db()
    try:
        return conn.execute("""
            SELECT cv.id, cv.user_a, cv.user_b, cv.updated_at, cv.last_message,
                   cv.last_sender_uid,
                   CASE WHEN cv.user_a=? THEN cv.user_b ELSE cv.user_a END AS other_uid,
                   u.username AS other_username, u.nickname AS other_nickname,
                   (SELECT COUNT(*) FROM private_messages pm
                     WHERE pm.conversation_id=cv.id AND pm.receiver_uid=? AND pm.is_read=0) AS unread
            FROM private_conversations cv
            JOIN users u ON u.uid = CASE WHEN cv.user_a=? THEN cv.user_b ELSE cv.user_a END
            WHERE cv.user_a=? OR cv.user_b=?
            ORDER BY cv.updated_at DESC, cv.id DESC LIMIT ?
        """, (uid, uid, uid, uid, uid, int(limit))).fetchall()
    finally:
        conn.close()


def list_messages(cid, before=0, limit=100):
    """会话消息：按时间正序返回；before>0 表示取更早的一页。"""
    cid = _uid(cid)
    if not cid:
        return []
    sql = "SELECT * FROM private_messages WHERE conversation_id=?"
    args = [cid]
    if _uid(before):
        sql += " AND id < ?"
        args.append(_uid(before))
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(int(limit))
    conn = db()
    try:
        rows = conn.execute(sql, args).fetchall()
        return list(reversed(rows))
    finally:
        conn.close()


def mark_conversation_read(uid, cid):
    """把会话中发给自己的消息标为已读。"""
    conn = db()
    try:
        cur = conn.execute("UPDATE private_messages SET is_read=1 "
                           "WHERE conversation_id=? AND receiver_uid=? AND is_read=0",
                           (_uid(cid), _uid(uid)))
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def unread_message_count(uid):
    """当前用户未读私信数（导航角标）。"""
    conn = db()
    try:
        return conn.execute("SELECT COUNT(*) FROM private_messages "
                            "WHERE receiver_uid=? AND is_read=0", (_uid(uid),)).fetchone()[0]
    finally:
        conn.close()
