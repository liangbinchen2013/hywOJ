# -*- coding: utf-8 -*-
"""hywOJ 核心子模块：用户与会话：注册登录、禁言、处罚、IP 封禁、批量管理。

由原 oj_core.py 按功能拆分；对外接口由 oj_core.py 统一再导出，行为不变。
"""
import time

from .common import *
from .common import _now_str, _parse_dt
from .contests import ensure_guzhi

# ---------- 用户名 / 密码规则 ----------
# 用户名会参与用户目录名（USERS_DIR/<uid>_<username>），所以只允许不会影响路径的字符：
# 英文字母、数字、下划线、短横线、点。中文与 / \ ? ! : * " < > | 等一律拒绝。
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{2,24}$")
USERNAME_RULE = "用户名只能包含英文字母、数字、下划线、短横线与点，长度 2~24 位，不能含中文或 / \\ ? ! 等特殊字符"
# 密码：6~64 位可打印 ASCII，允许 . - ? ! @ # $ % ^ & * ( ) _ + = 等特殊字符，
# 只禁止空格与中文（避免复制粘贴时带入不可见字符，也避免终端/表单编码问题）
PASSWORD_RE = re.compile(r"^[\x21-\x7e]{6,64}$")
PASSWORD_RULE = "密码长度为 6~64 位，可用英文字母、数字与 . - ? ! @ # $ % 等特殊字符，不能包含空格或中文"


def validate_username(name):
    name = (name or "").strip()
    if not name:
        return None, "用户名不能为空"
    if not USERNAME_RE.fullmatch(name):
        return None, USERNAME_RULE
    return name, ""


def validate_password(password):
    password = password or ""
    if not PASSWORD_RE.fullmatch(password):
        return None, PASSWORD_RULE
    return password, ""


# 管理员改名可以写中文（例如把违规账号改成「违规用户名XXX（UID 12）」），
# 但用户名会进用户目录名，所以仍然挡住会破坏路径/文件名的字符。
ADMIN_USERNAME_BAD = re.compile(r'[\x00-\x1f/\\:*?"<>|]')
ADMIN_USERNAME_RULE = ('用户名 2~32 个字符，可以用中文；不能包含 / \\ : * ? " < > | '
                       '或控制字符，也不能以点结尾')


def validate_admin_username(name):
    """管理员改名专用：允许中文/全角符号等任意字符，只挡住会破坏路径或文件名的字符。"""
    name = (name or "").strip()
    if len(name) < 2:
        return None, "用户名至少 2 个字符"
    if len(name) > 32:
        return None, "用户名不能超过 32 个字符"
    if ADMIN_USERNAME_BAD.search(name):
        return None, ADMIN_USERNAME_RULE
    if name in (".", "..") or name.endswith("."):
        return None, "用户名不能以点结尾"
    return name, ""


def register_user(username, password, nickname=""):
    username, err = validate_username(username)
    if err:
        return None, err
    password, err = validate_password(password)
    if err:
        return None, err
    conn = db()
    if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        conn.close()
        return None, "用户名已存在"
    salt, hashed = hash_password(password)
    cur = conn.execute("INSERT INTO users (username,nickname,salt,password_hash) VALUES (?,?,?,?)",
                       (username, nickname or username, salt, hashed))
    uid = cur.lastrowid
    # uid=1 即超级管理员：公开分发版里由第一个注册的人自动获得
    if uid == ADMIN_UID:
        conn.execute("UPDATE users SET is_admin=1 WHERE uid=?", (uid,))
    conn.execute("INSERT OR IGNORE INTO uid_reserved(uid) VALUES (?)", (uid,))
    conn.commit()
    conn.close()
    create_user_dir(uid, username)
    return uid, ""


def uid_from_identifier(text):
    """从「3」「uid 3」「UID:3」「#3」这类写法里取出 UID；取不出返回 0。

    纯数字用户名优先按用户名匹配（见 check_login），这里只在用户名查不到时兜底。
    """
    s = (text or "").strip()
    if not s:
        return 0
    t = s.lower()
    for pre in ("uid", "u"):
        if t.startswith(pre):
            t = t[len(pre):].lstrip(" :#-")
            break
    if t.startswith("#"):
        t = t[1:]
    if not t.isdigit():
        return 0
    try:
        return int(t)
    except ValueError:
        return 0


def check_login(username, password):
    """用户名或 UID + 密码登录。先按用户名精确匹配，查不到再当成 UID。"""
    ident = (username or "").strip()
    conn = db()
    u = conn.execute("SELECT * FROM users WHERE username=?", (ident,)).fetchone()
    if not u:
        uid = uid_from_identifier(ident)
        if uid:
            u = conn.execute("SELECT * FROM users WHERE uid=?", (uid,)).fetchone()
    conn.close()
    if u and verify_password(password, u["salt"], u["password_hash"]):
        if u["is_banned"]:
            return None  # 封号用户不能登录
        return dict(u)
    return None


def get_user(uid):
    conn = db()
    u = conn.execute("SELECT uid,username,nickname,is_admin,is_banned,banned_at,self_banned,home_text,"
                     "perm_problem,perm_contest,perm_discuss,perm_user,perm_submit,perm_ticket,perm_solution,"
                     "perm_rejudge,perm_backup,perm_grant,"
                     "is_muted,muted_at,mute_until,mute_reason,rating,rating_max,"
                     "credit,is_cheater,cheat_reason,cheated_at,cheat_count,created_at "
                     "FROM users WHERE uid=?", (uid,)).fetchone()
    conn.close()
    return dict(u) if u else None


def create_session(uid):
    token = secrets.token_urlsafe(32)
    conn = db()
    conn.execute("INSERT INTO sessions (token,uid,expires_at) "
                 "VALUES (?,?,datetime('now','localtime','+30 days'))", (token, uid))
    conn.commit()
    conn.close()
    return token


def get_session(token):
    if not token:
        return None
    conn = db()
    r = conn.execute("""SELECT u.uid,u.username,u.nickname,u.is_admin,u.perm_problem,u.perm_contest,
        u.perm_discuss,u.perm_user,u.perm_submit,u.perm_ticket,u.perm_solution,u.perm_rejudge,
        u.perm_backup,u.perm_grant,
        u.is_muted,u.muted_at,u.mute_until,u.mute_reason,u.rating,u.rating_max FROM sessions s
        JOIN users u ON s.uid=u.uid WHERE s.token=? AND u.is_banned=0
        AND s.expires_at >= datetime('now','localtime')""", (token,)).fetchone()
    conn.close()
    return dict(r) if r else None


def delete_session(token):
    conn = db()
    conn.execute("DELETE FROM sessions WHERE token=?", (token,))
    conn.commit()
    conn.close()


# ---------- 配额 ----------
def quota_check(uid, kind):
    conn = db()
    u = conn.execute("SELECT * FROM users WHERE uid=?", (uid,)).fetchone()
    if not u:
        conn.close()
        return False, "用户不存在"
    if has_perm(dict(u), kind):
        conn.close()
        return True, "管理权限无限制"
    if kind == "problem":
        n = conn.execute("SELECT COUNT(*) FROM problems WHERE owner_uid=?", (uid,)).fetchone()[0]
        conn.close()
        return (n < 50, f"普通用户最多创建 50 道题目（当前 {n} 道）")
    if kind == "contest":
        conn.close()
        return True, "创建比赛数量不限制"
    conn.close()
    return False, "未知类型"


# ---------- 封禁署名显示 ----------
# 封禁（含注销）只是打标记，绝不删除用户及其文章/讨论/提交等任何信息；
# 非管理员在站内任何署名位置都只看到「封禁用户」，管理员仍看真实用户名，解封后自动恢复。
BANNED_DISPLAY_NAME = "封禁用户"
_BANNED_CACHE = {"ts": 0.0, "uids": frozenset()}


def invalidate_banned_cache():
    _BANNED_CACHE["ts"] = 0.0


def banned_uid_set():
    """当前所有被封禁的 uid 集合，带短缓存，避免列表页逐行查库。"""
    import time
    now = time.time()
    if now - _BANNED_CACHE["ts"] < 5:
        return _BANNED_CACHE["uids"]
    conn = db()
    uids = frozenset(r[0] for r in conn.execute("SELECT uid FROM users WHERE is_banned=1"))
    conn.close()
    _BANNED_CACHE["ts"] = now
    _BANNED_CACHE["uids"] = uids
    return uids


def can_view_real_name(viewer):
    """管理员（含任意管理权限）可看到被封禁用户的真实用户名。"""
    return has_any_perm(viewer)


def display_name(uid, name, viewer=None):
    """统一署名显示：被封禁用户对非管理员一律显示「封禁用户」。

    只影响渲染，不改动任何存储；解封后所有历史署名立即恢复真实用户名。
    """
    if uid is not None and uid in banned_uid_set() and not can_view_real_name(viewer):
        return BANNED_DISPLAY_NAME
    return name if name is not None else ""


# ---------- 登录 IP 记录 / IP 封禁（仅超管可用）----------
_IP_BAN_CACHE = {"ts": 0.0, "ips": frozenset()}


def record_login(uid, ip, ua=""):
    """记录最后一次登录 IP（用于超管排查与 IP 封禁）。"""
    if not uid:
        return
    ip = (ip or "").strip()[:64]
    ua = (ua or "").strip()[:200]
    conn = db()
    conn.execute("UPDATE users SET last_ip=?,last_login_at=datetime('now','localtime'),last_ua=? "
                 "WHERE uid=?", (ip, ua, int(uid)))
    conn.commit()
    conn.close()


def invalidate_ip_ban_cache():
    _IP_BAN_CACHE["ts"] = 0.0


def ip_banned(ip):
    """该 IP 是否被封禁（10 秒缓存）。"""
    import time
    ip = (ip or "").strip()
    if not ip:
        return False
    now = time.time()
    if now - _IP_BAN_CACHE["ts"] >= 10:
        conn = db()
        ips = frozenset(r[0] for r in conn.execute("SELECT ip FROM ip_bans"))
        conn.close()
        _IP_BAN_CACHE["ts"] = now
        _IP_BAN_CACHE["ips"] = ips
    return ip in _IP_BAN_CACHE["ips"]


def ban_ip(ip, reason="", by_uid=0):
    ip = (ip or "").strip()[:64]
    if not ip:
        return False, "IP 不能为空"
    conn = db()
    conn.execute("INSERT OR REPLACE INTO ip_bans (ip,reason,by_uid,created_at) VALUES (?,?,?,datetime('now','localtime'))",
                 (ip, (reason or "")[:200], int(by_uid or 0)))
    conn.commit()
    conn.close()
    invalidate_ip_ban_cache()
    return True, f"已封禁 IP {ip}"


def unban_ip(ip):
    ip = (ip or "").strip()
    conn = db()
    conn.execute("DELETE FROM ip_bans WHERE ip=?", (ip,))
    conn.commit()
    conn.close()
    invalidate_ip_ban_cache()
    return True, f"已解封 IP {ip}"


def list_ip_bans():
    conn = db()
    rows = conn.execute("""SELECT b.ip,b.reason,b.created_at,b.by_uid,
        (SELECT COUNT(*) FROM users u WHERE u.last_ip=b.ip) AS users
        FROM ip_bans b ORDER BY b.created_at DESC""").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def users_with_ip():
    """按最后登录 IP 聚合用户，方便超管发现同 IP 小号。"""
    conn = db()
    rows = conn.execute("""SELECT last_ip,COUNT(*) AS n,GROUP_CONCAT(username,' / ') AS names,
        MAX(last_login_at) AS last_at FROM users
        WHERE COALESCE(last_ip,'')<>'' GROUP BY last_ip ORDER BY n DESC,last_at DESC""").fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ---------- 批量封禁 / 彻底删除用户 ----------
def bulk_ban(uids, by_uid=None):
    ok, fail = 0, []
    for uid in uids:
        try:
            uid = int(uid)
        except (TypeError, ValueError):
            continue
        good, msg = ban_user(uid, by_uid=by_uid)
        if good:
            ok += 1
        else:
            fail.append(f"UID {uid}: {msg}")
    return ok, fail


def admin_rename_user(uid, new_username, loose=True):
    """管理员改名：改 users.username、所有反规范化列，并把用户目录一起改名。

    用户目录名是 `<uid>_<username>`，里面有提交代码，所以必须和数据库同步改；
    先改目录（失败就什么都不动），再改库（失败把目录改回去）。
    loose=True（默认）时允许中文等任意字符（仅挡住路径/文件名危险字符）。
    """
    uid = int(uid or 0)
    if uid == ADMIN_UID:
        return False, "超级管理员账号不可改名"
    new_username, err = (validate_admin_username(new_username) if loose
                         else validate_username(new_username))
    if err:
        return False, err
    conn = db()
    u = conn.execute("SELECT uid,username FROM users WHERE uid=?", (uid,)).fetchone()
    if not u:
        conn.close()
        return False, "用户不存在"
    old = u["username"]
    if old == new_username:
        conn.close()
        return False, "新用户名与当前一致，没有改动"
    if conn.execute("SELECT 1 FROM users WHERE username=? AND uid<>?",
                    (new_username, uid)).fetchone():
        conn.close()
        return False, "用户名已被占用"
    conn.close()

    old_dir = USERS_DIR / f"{uid}_{old}"
    new_dir = USERS_DIR / f"{uid}_{new_username}"
    renamed = False
    if old_dir.exists():
        if new_dir.exists():
            return False, f"目标目录已存在：{new_dir.name}（请先在服务器上处理）"
        try:
            old_dir.rename(new_dir)
            renamed = True
        except OSError as e:
            return False, f"用户目录改名失败：{e}"

    conn = db()
    try:
        conn.execute("UPDATE users SET username=? WHERE uid=?", (new_username, uid))
        # 昵称如果还是「默认跟随用户名」（空或恰好等于旧名），一起改；用户自己起的昵称不动
        conn.execute("UPDATE users SET nickname=? WHERE uid=? AND (nickname='' OR nickname=?)",
                     (new_username, uid, old))
        # 所有反规范化的「uid + 名字」列：submissions/discussions/articles/tickets 用 (uid, username)，
        # hacks 用 (hacker_uid, hacker_name)，problem_lists 用 (owner_uid, owner_name)，
        # notifications 用 (actor_uid, actor_name)。
        pairs = (("uid", "username"), ("hacker_uid", "hacker_name"),
                 ("owner_uid", "owner_name"), ("actor_uid", "actor_name"))
        for (tbl,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            if tbl.startswith("sqlite_"):
                continue
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
            for uid_col, name_col in pairs:
                if uid_col in cols and name_col in cols:
                    conn.execute(f"UPDATE {tbl} SET {name_col}=? WHERE {uid_col}=?",
                                 (new_username, uid))
        conn.commit()
    except Exception as e:
        conn.rollback()
        conn.close()
        if renamed:
            try:
                new_dir.rename(old_dir)
            except OSError:
                pass
        return False, f"改名失败：{e}"
    conn.close()
    # 用户目录里的 info.json 也顺手更新一下用户名
    try:
        info = new_dir / "info.json"
        if info.exists():
            meta = json.loads(info.read_text(encoding="utf-8"))
            meta["username"] = new_username
            info.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    invalidate_banned_cache()
    return True, f"已把 {old} 改名为 {new_username}"


def admin_reset_password(uid, length=12):
    """管理员重置密码：生成随机串并返回（只显示这一次），同时踢掉该用户所有登录态。"""
    uid = int(uid or 0)
    if uid == ADMIN_UID:
        return False, "", "超级管理员账号不可重置密码，请在「设置」中自行修改"
    try:
        n = int(length or 12)
    except (TypeError, ValueError):
        n = 12
    n = max(8, min(32, n))
    conn = db()
    u = conn.execute("SELECT uid,username,is_admin FROM users WHERE uid=?", (uid,)).fetchone()
    if not u:
        conn.close()
        return False, "", "用户不存在"
    alphabet = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 去掉了 l/1/I/O/0，便于转述
    pwd = "".join(secrets.choice(alphabet) for _ in range(n))
    salt, hashed = hash_password(pwd)
    conn.execute("UPDATE users SET salt=?,password_hash=? WHERE uid=?", (salt, hashed, uid))
    conn.execute("DELETE FROM sessions WHERE uid=?", (uid,))
    conn.commit()
    conn.close()
    return True, pwd, u["username"]


def purge_user(uid):
    """彻底删除一个用户及其全部内容（专栏、讨论、回复、提交、工单、题单…）。

    该用户创建的**题目/比赛不删除**（避免连带删掉别人的提交与测试数据），
    统一移交给超级管理员（uid=1）。
    """
    uid = int(uid or 0)
    conn = db()
    u = conn.execute("SELECT uid,username FROM users WHERE uid=?", (uid,)).fetchone()
    if not u:
        conn.close()
        return False, "用户不存在"
    if uid == ADMIN_UID:
        conn.close()
        return False, "不能删除超级管理员"
    uname = u["username"]
    sids = [r[0] for r in conn.execute("SELECT id FROM submissions WHERE uid=?", (uid,))]
    pids = [r[0] for r in conn.execute("SELECT id FROM discussions WHERE uid=?", (uid,))]
    aids = [r[0] for r in conn.execute("SELECT id FROM articles WHERE uid=?", (uid,))]
    tids = [r[0] for r in conn.execute("SELECT id FROM tickets WHERE uid=?", (uid,))]
    lids = [r[0] for r in conn.execute("SELECT id FROM problem_lists WHERE owner_uid=?", (uid,))]
    np = conn.execute("UPDATE problems SET owner_uid=? WHERE owner_uid=?", (ADMIN_UID, uid)).rowcount
    nc = conn.execute("UPDATE contests SET owner_uid=? WHERE owner_uid=?", (ADMIN_UID, uid)).rowcount
    for pid in pids:
        conn.execute("DELETE FROM discussion_replies WHERE post_id=?", (pid,))
    conn.execute("DELETE FROM discussion_replies WHERE uid=?", (uid,))
    conn.execute("DELETE FROM discussions WHERE uid=?", (uid,))
    for aid in aids:
        conn.execute("DELETE FROM tickets WHERE article_id=?", (aid,))
        conn.execute("DELETE FROM ticket_replies WHERE ticket_id IN "
                     "(SELECT id FROM tickets WHERE article_id=?)", (aid,))
    conn.execute("DELETE FROM articles WHERE uid=?", (uid,))
    for tid in tids:
        conn.execute("DELETE FROM ticket_replies WHERE ticket_id=?", (tid,))
    conn.execute("DELETE FROM ticket_replies WHERE uid=?", (uid,))
    conn.execute("DELETE FROM tickets WHERE uid=?", (uid,))
    conn.execute("DELETE FROM submissions WHERE uid=?", (uid,))
    conn.execute("DELETE FROM hacks WHERE hacker_uid=?", (uid,))
    conn.execute("DELETE FROM notifications WHERE uid=? OR actor_uid=?", (uid, uid))
    conn.execute("DELETE FROM punishments WHERE uid=? OR by_uid=?", (uid, uid))
    conn.execute("DELETE FROM vp_sessions WHERE uid=?", (uid,))
    conn.execute("DELETE FROM rating_history WHERE uid=?", (uid,))
    # 私信与拉黑：会话及消息随账号删除，对方的历史会话不再残留悬空引用
    cids = [r[0] for r in conn.execute(
        "SELECT id FROM private_conversations WHERE user_a=? OR user_b=?", (uid, uid))]
    for cid in cids:
        conn.execute("DELETE FROM private_messages WHERE conversation_id=?", (cid,))
    conn.execute("DELETE FROM private_conversations WHERE user_a=? OR user_b=?", (uid, uid))
    conn.execute("DELETE FROM user_blocks WHERE uid=? OR blocked_uid=?", (uid, uid))
    for lid in lids:
        conn.execute("DELETE FROM problem_list_items WHERE list_id=?", (lid,))
    conn.execute("DELETE FROM problem_lists WHERE owner_uid=?", (uid,))
    conn.execute("DELETE FROM sessions WHERE uid=?", (uid,))
    conn.execute("DELETE FROM uid_reserved WHERE uid=?", (uid,))
    conn.execute("DELETE FROM users WHERE uid=?", (uid,))
    conn.commit()
    conn.close()
    shutil.rmtree(USERS_DIR / f"{uid}_{uname}", ignore_errors=True)
    invalidate_banned_cache()
    for s in sids:
        shutil.rmtree(USERS_DIR / f"{uid}_{uname}" / "submissions" / str(s), ignore_errors=True)
    return True, (f"已删除 {uname}（UID {uid}）：提交 {len(sids)}、讨论 {len(pids)}、"
                  f"专栏 {len(aids)}、工单 {len(tids)}；题目 {np} 道 / 比赛 {nc} 场已移交超管")


# ---------- 禁言 ----------
def is_muted(user):
    """当前是否处于禁言状态（到期自动失效）。"""
    if not user or not user.get("is_muted"):
        return False
    until = (user.get("mute_until") or "").strip()
    if not until:
        return True  # 永久
    return _now_str() <= until


def mute_left_text(user):
    """禁言剩余时间文案。"""
    until = (user.get("mute_until") or "").strip()
    if not until:
        return "永久"
    return "至 " + until


def mute_user(uid, days=0, reason="", by_uid=0):
    """禁言用户。days<=0 表示永久。"""
    if uid == 1:
        return False, "超级管理员不可禁言"
    conn = db()
    row = conn.execute("SELECT is_admin FROM users WHERE uid=?", (uid,)).fetchone()
    if not row:
        conn.close()
        return False, "用户不存在"
    if row["is_admin"]:
        conn.close()
        return False, "管理员不可禁言"
    until = ""
    if days and days > 0:
        import datetime as _dt
        until = (_dt.datetime.now() + _dt.timedelta(days=int(days))).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("UPDATE users SET is_muted=1, muted_at=datetime('now','localtime'), mute_until=?, "
                 "mute_reason=? WHERE uid=?", (until, (reason or "").strip()[:200], uid))
    conn.commit()
    conn.close()
    notify(uid, "system", "你已被禁言",
           link="/ticket/new?kind=perm",
           body=(f"原因：{(reason or '未填写')}；期限：{'永久' if not until else until}。"
                 f"禁言期间无法发布讨论与工单，只能提交权限变更工单申请解除。"))
    return True, "已禁言"


def unmute_user(uid, by_uid=0):
    conn = db()
    conn.execute("UPDATE users SET is_muted=0, mute_until='', mute_reason='' WHERE uid=?", (uid,))
    conn.commit()
    conn.close()
    notify(uid, "system", "你的禁言已解除", body="现在可以正常发布讨论与工单了。")
    return True, "已解除禁言"


# ---------- 处罚：作弊者（棕名）与信用分 ----------
CREDIT_MAX = 100        # 信用分满分


def _uval(u, key, default=0):
    """兼容旧库缺列的 sqlite3.Row 取值。"""
    try:
        v = u[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if v is None else v


def credit_of(uid):
    """返回 (信用分, 是否作弊者)。"""
    conn = db()
    r = conn.execute("SELECT credit,is_cheater FROM users WHERE uid=?", (uid,)).fetchone()
    conn.close()
    if not r:
        return CREDIT_MAX, False
    return int(_uval(r, "credit", CREDIT_MAX)), bool(_uval(r, "is_cheater", 0))


def list_punishments(uid, limit=20):
    conn = db()
    rows = conn.execute("SELECT * FROM punishments WHERE uid=? ORDER BY id DESC LIMIT ?",
                        (uid, int(limit))).fetchall()
    conn.close()
    return rows


def punish_user(uid, reason="", credit_delta=20, by_uid=0, by_name=""):
    """管理员处罚：标记作弊者（棕名）+ 扣信用分 + 写处罚记录 + 通知 + 重算咕值。

    可重复处罚（叠加扣分），超级管理员与管理员账号不可被处罚。
    """
    if uid == 1:
        return False, "超级管理员不可处罚"
    try:
        delta = int(credit_delta)
    except (TypeError, ValueError):
        delta = 20
    delta = max(1, min(CREDIT_MAX, delta))
    reason = (reason or "").strip()[:200]
    conn = db()
    u = conn.execute("SELECT * FROM users WHERE uid=?", (uid,)).fetchone()
    if not u:
        conn.close()
        return False, "用户不存在"
    if u["is_admin"]:
        conn.close()
        return False, "管理员账号不可处罚"
    before = int(_uval(u, "credit", CREDIT_MAX))
    after = max(0, before - delta)
    actual = before - after
    was = bool(_uval(u, "is_cheater", 0))
    n = int(_uval(u, "cheat_count", 0)) + 1
    conn.execute("UPDATE users SET credit=?,is_cheater=1,cheat_reason=?,"
                 "cheated_at=datetime('now','localtime'),cheat_count=? WHERE uid=?",
                 (after, reason or "未填写原因", n, uid))
    conn.execute("INSERT INTO punishments (uid,by_uid,reason,credit_before,credit_after,"
                 "credit_delta,action,created_at) VALUES (?,?,?,?,?,?,'punish',datetime('now','localtime'))",
                 (uid, int(by_uid or 0), reason, before, after, actual))
    conn.commit()
    conn.close()
    # 先提交再重算 / 通知：避免另开连接撞上 SQLite 写锁
    try:
        ensure_guzhi(uid, force=True)
    except Exception:
        pass
    notify(uid, "system", "你已被处罚（作弊者标记）", link="/user/%d" % uid,
           body=(f"信用分 {before} → {after}（扣除 {actual}）；原因：{reason or '未填写'}。"
                 f"你的用户名显示为棕名（作弊者），基础信用估值同步归零；如有异议可通过工单申诉。"),
           actor_uid=by_uid, actor_name=by_name)
    tail = "（追加处罚）" if was else ""
    return True, f"已处罚：信用分 {before} → {after}，用户名变为棕名{tail}"


def unpunish_user(uid, by_uid=0, by_name=""):
    """撤销处罚：清除棕名，信用分恢复满分（历史处罚记录与累计次数保留作审计）。"""
    conn = db()
    u = conn.execute("SELECT * FROM users WHERE uid=?", (uid,)).fetchone()
    if not u:
        conn.close()
        return False, "用户不存在"
    if not _uval(u, "is_cheater", 0):
        conn.close()
        return False, "该用户当前未被处罚"
    before = int(_uval(u, "credit", CREDIT_MAX))
    after = CREDIT_MAX
    back = after - before
    conn.execute("UPDATE users SET credit=?,is_cheater=0,cheat_reason='',cheated_at='' WHERE uid=?",
                 (after, uid))
    conn.execute("INSERT INTO punishments (uid,by_uid,reason,credit_before,credit_after,"
                 "credit_delta,action,created_at) VALUES (?,?,'撤销处罚，恢复信用分',?,?,?,'revoke',"
                 "datetime('now','localtime'))",
                 (uid, int(by_uid or 0), before, after, back))
    conn.commit()
    conn.close()
    try:
        ensure_guzhi(uid, force=True)
    except Exception:
        pass
    notify(uid, "system", "你的处罚已撤销", link="/user/%d" % uid,
           body=f"作弊者标记已移除，信用分 {before} → {after}（回补 {back}），基础信用估值同步恢复。",
           actor_uid=by_uid, actor_name=by_name)
    return True, f"已撤销处罚：信用分 {before} → {after}，棕名已移除"


# ---------- 用户主页文本 ----------
def set_home_text(uid, text):
    conn = db()
    conn.execute("UPDATE users SET home_text=? WHERE uid=?", ((text or "").strip()[:2000], uid))
    conn.commit()
    conn.close()


# ---------- 账号：修改密码 / 昵称 ----------
def change_password(uid, old_password, new_password):
    if len(new_password or "") < 6:
        return False, "新密码至少 6 位"
    new_password, err = validate_password(new_password)
    if err:
        return False, err
    if new_password == old_password:
        return False, "新密码不能与旧密码相同"
    conn = db()
    u = conn.execute("SELECT salt,password_hash FROM users WHERE uid=?", (uid,)).fetchone()
    if not u:
        conn.close()
        return False, "用户不存在"
    if not verify_password(old_password or "", u["salt"], u["password_hash"]):
        conn.close()
        return False, "原密码错误"
    salt, hashed = hash_password(new_password)
    conn.execute("UPDATE users SET salt=?,password_hash=? WHERE uid=?", (salt, hashed, uid))
    # 改密后其它设备的登录态全部失效（保留当前会话由调用方重新写入）
    conn.execute("DELETE FROM sessions WHERE uid=?", (uid,))
    conn.commit()
    conn.close()
    return True, ""


def set_nickname(uid, nickname):
    nickname = (nickname or "").strip()
    if len(nickname) > 24:
        return False, "昵称不能超过 24 个字符"
    conn = db()
    conn.execute("UPDATE users SET nickname=? WHERE uid=?", (nickname or "", uid))
    conn.commit()
    conn.close()
    return True, ""


# ---------- 自助改名（30 天冷却；管理员改名不受限制）----------
USERNAME_COOLDOWN_DAYS = 30


def rename_cooldown(uid):
    """返回 (现在能否自助改名, 还需等待的天数, 上次自助改名时间)。

    只统计「用户自己改名」，管理员强制改名不会写入这个时间戳。
    """
    conn = db()
    r = conn.execute("SELECT username_changed_at FROM users WHERE uid=?", (int(uid or 0),)).fetchone()
    conn.close()
    if not r:
        return False, 0, ""
    last = (r["username_changed_at"] or "").strip()
    if not last:
        return True, 0, ""
    dt = _parse_dt(last)
    if dt is None:
        return True, 0, last
    left = USERNAME_COOLDOWN_DAYS * 86400 - (time.time() - dt.timestamp())
    if left <= 0:
        return True, 0, last
    return False, max(1, (int(left) + 86399) // 86400), last


def rename_self(uid, new_username, password):
    """用户自己改用户名：校验密码 + 30 天冷却，成功后记录时间戳。

    账号目录与所有署名会一起改（复用 admin_rename_user），登录态不受影响。
    """
    uid = int(uid or 0)
    if uid == ADMIN_UID:
        return False, "超级管理员账号不可改名"
    conn = db()
    u = conn.execute("SELECT uid,username,salt,password_hash FROM users WHERE uid=?", (uid,)).fetchone()
    conn.close()
    if not u:
        return False, "用户不存在"
    if not verify_password(password or "", u["salt"], u["password_hash"]):
        return False, "当前密码不正确"
    can, days, last = rename_cooldown(uid)
    if not can:
        day = last[:10] if last else "最近"
        return False, f"你在 {day} 改过一次用户名，{days} 天后才能再次修改（管理员强制改名不受此限制）"
    ok, msg = admin_rename_user(uid, new_username, loose=False)
    if not ok:
        return False, msg
    conn = db()
    conn.execute("UPDATE users SET username_changed_at=? WHERE uid=?", (_now_str(), uid))
    conn.commit()
    conn.close()
    return True, msg


# ---------- 管理：封号 / 删除 / 重测 ----------
def ban_user(uid, by_uid=None, self_ban=False):
    """封号（不删除任何数据）。管理员账号不可封；自主注销只能作用于自己。返回 (ok, msg)"""
    conn = db()
    u = conn.execute("SELECT * FROM users WHERE uid=?", (uid,)).fetchone()
    if not u:
        conn.close()
        return False, "用户不存在"
    if u["is_admin"]:
        conn.close()
        return False, "管理员账号不可封禁"
    if self_ban and by_uid != uid:
        conn.close()
        return False, "只能注销自己的账号"
    if u["is_banned"]:
        conn.close()
        return False, "该账号已被封禁"
    conn.execute("UPDATE users SET is_banned=1,banned_at=datetime('now','localtime'),self_banned=? WHERE uid=?",
                 (1 if self_ban else 0, uid))
    conn.execute("INSERT OR IGNORE INTO uid_reserved(uid) VALUES (?)", (uid,))
    conn.execute("DELETE FROM sessions WHERE uid=?", (uid,))  # 立即踢下线
    conn.commit()
    conn.close()
    invalidate_banned_cache()
    return True, ""


def unban_user(uid):
    """解封：注销/自主注销同样可解封（注销不等于永久注销，数据一直保留）。"""
    conn = db()
    u = conn.execute("SELECT uid FROM users WHERE uid=?", (uid,)).fetchone()
    if not u:
        conn.close()
        return False, "用户不存在"
    conn.execute("UPDATE users SET is_banned=0,banned_at='',self_banned=0 WHERE uid=?", (uid,))
    conn.commit()
    conn.close()
    invalidate_banned_cache()
    return True, ""


