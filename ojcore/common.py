# -*- coding: utf-8 -*-
"""hywOJ 核心子模块：基础层：常量、数据库、权限、通知、可见性与通用工具。

由原 oj_core.py 按功能拆分；对外接口由 oj_core.py 统一再导出，行为不变。
"""

# -*- coding: utf-8 -*-
"""hywOJ 核心模块 v2：用户系统 + 数据库 + 评测引擎 + Markdown 渲染"""
import os, sqlite3, subprocess, tempfile, shutil, time, json, re, hashlib, secrets, zipfile, threading
import concurrent.futures
from pathlib import Path

try:
    import oj_sandbox as _sandbox          # 评测沙箱（编译/运行全部关进容器）
except Exception as _e:                    # 模块缺失时退化为直接运行，至少不影响启动
    _sandbox = None
    print("[warn] oj_sandbox 不可用，评测将在无沙箱下运行:", _e)

BASE = Path(__file__).resolve().parent.parent   # ojcore/ 的上一级才是仓库根
DATA = BASE / "data"
DB_PATH = DATA / "oj.db"
USERS_DIR = DATA / "users"
PROBLEMS_DIR = DATA / "problems"
RUN_DIR = BASE / "run"
SANDBOX_LOG = DATA / "sandbox_anomalies.log"      # 沙箱异常取证日志（JSONL）
if _sandbox is not None:
    _sandbox.set_log_path(SANDBOX_LOG)

# 编译器探测：优先环境变量，其次随包工具链，最后交给系统 PATH。
#   HYWOJ_GPP     C++ 编译器（默认 g++，需支持 __int128，即 64 位目标）
#   HYWOJ_PYTHON  运行提交代码的 Python 解释器（默认当前解释器）
#   HYWOJ_CQQ     ++C(cqq) 编译器（默认 toolchain/++g）
CPP_COMPILER_FALLBACK = "g++"
_CPP_CANDIDATES = [
    os.environ.get("HYWOJ_GPP", ""),
    str(BASE / "toolchain" / "mingw64" / "bin" / "g++.exe"),
    "g++.exe",
    "g++",
]
CPP_COMPILER = next((p for p in _CPP_CANDIDATES if p and (Path(p).exists() or shutil.which(p))),
                    CPP_COMPILER_FALLBACK)
_TOOL_BIN = Path(CPP_COMPILER).parent
if _TOOL_BIN.exists() and str(_TOOL_BIN) not in os.environ.get("PATH", ""):
    os.environ["PATH"] = str(_TOOL_BIN) + os.pathsep + os.environ.get("PATH", "")
import sys as _sys
PY_EXE = os.environ.get("HYWOJ_PYTHON") or _sys.executable or "python3"
CQQ_COMPILER = os.environ.get("HYWOJ_CQQ") or str(
    BASE / "toolchain" / ("++g.exe" if os.name == "nt" else "++g"))

MB = 1024 * 1024
GB = 1024 * MB

# 文本字段长度上限（防止超大内容拖慢列表/备份/渲染）
MAX_TITLE_LEN = 200
MAX_BODY_LEN = 100_000
MAX_ARTICLE_LEN = 500_000

LANGS = {
    "cpp14": {"name": "C++14", "ext": "cpp"},
    "python3": {"name": "Python 3.13", "ext": "py"},
    "plusc": {"name": "++C (cqq)", "ext": "cqq"},
}

# 公开版不预置任何账号：第一个注册的用户（uid=1）即超级管理员
ADMIN_USERNAME = ""
ADMIN_PASSWORD = ""
ADMIN_UID = 1

# 公开分发版（GitHub 上的纯净副本）标志：True 时
#   * 不预置管理员账号（不写死任何口令）
#   * 不生成示例题/示例比赛
#   * 第一个注册的用户拿到 uid=1，并由 register_user 自动设为超级管理员
# 主站保持 False，行为与原来完全一致。
OPEN_SOURCE_BUILD = True


# ---------- 密码 ----------
def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 100000)
    return salt, h.hex()


def verify_password(password, salt, hashed):
    _, h = hash_password(password, salt)
    return secrets.compare_digest(h, hashed)


# ---------- 数据库 ----------
def init_db():
    from .contests import calc_guzhi  # noqa: E402
    DATA.mkdir(parents=True, exist_ok=True)
    USERS_DIR.mkdir(parents=True, exist_ok=True)
    PROBLEMS_DIR.mkdir(parents=True, exist_ok=True)
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    c = conn.cursor()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        uid INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        nickname TEXT DEFAULT '',
        salt TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        is_admin INTEGER DEFAULT 0,
        is_banned INTEGER DEFAULT 0,
        banned_at TEXT DEFAULT '',
        self_banned INTEGER DEFAULT 0,
        credit INTEGER DEFAULT 100,           -- 信用分（0~100，处罚扣分）
        is_cheater INTEGER DEFAULT 0,        -- 作弊者标记（棕名）
        cheat_reason TEXT DEFAULT '',        -- 最近一次处罚原因
        cheated_at TEXT DEFAULT '',          -- 最近一次处罚时间
        cheat_count INTEGER DEFAULT 0,       -- 累计被处罚次数（撤销不清零）
        created_at TEXT DEFAULT (datetime('now','localtime'))
    );
    CREATE TABLE IF NOT EXISTS punishments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        uid INTEGER NOT NULL,
        by_uid INTEGER DEFAULT 0,
        reason TEXT DEFAULT '',
        credit_before INTEGER DEFAULT 100,
        credit_after INTEGER DEFAULT 100,
        credit_delta INTEGER DEFAULT 0,
        action TEXT DEFAULT 'punish',        -- punish / revoke
        created_at TEXT DEFAULT (datetime('now','localtime'))
    );
    CREATE TABLE IF NOT EXISTS uid_reserved (
        uid INTEGER PRIMARY KEY
    );
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS ip_bans (
        ip TEXT PRIMARY KEY,
        reason TEXT DEFAULT '',
        by_uid INTEGER DEFAULT 0,
        created_at TEXT DEFAULT (datetime('now','localtime'))
    );
    CREATE TABLE IF NOT EXISTS problems (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_uid INTEGER NOT NULL,
        title TEXT NOT NULL,
        description TEXT NOT NULL,
        input_desc TEXT DEFAULT '',
        output_desc TEXT DEFAULT '',
        data_range TEXT DEFAULT '',
        hint TEXT DEFAULT '',
        sample_in TEXT DEFAULT '',
        sample_out TEXT DEFAULT '',
        time_limit INTEGER DEFAULT 1000,
        memory_limit INTEGER DEFAULT 268435456,
        difficulty TEXT DEFAULT '简单',
        tags TEXT DEFAULT '',
        scoring TEXT DEFAULT 'average',
        created_at TEXT DEFAULT (datetime('now','localtime'))
    );
    CREATE TABLE IF NOT EXISTS testcases (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        problem_id INTEGER NOT NULL,
        seq INTEGER NOT NULL,
        input TEXT NOT NULL,
        output TEXT NOT NULL,
        time_limit INTEGER DEFAULT 1000,
        memory_limit INTEGER DEFAULT 268435456,
        score INTEGER DEFAULT 0,
        is_sample INTEGER DEFAULT 0
    );
    -- 题目附件：题面里提到的 PDF / 样例包 / 图片等，文件落在 data/problems/<pid>/attach/
    CREATE TABLE IF NOT EXISTS problem_files (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        problem_id INTEGER NOT NULL,
        filename TEXT NOT NULL,          -- 展示用的原始文件名（已清理）
        stored TEXT NOT NULL,            -- 磁盘上的实际文件名（随机，防重名/防猜）
        size INTEGER DEFAULT 0,
        sha256 TEXT DEFAULT '',
        note TEXT DEFAULT '',            -- 附件说明（可选）
        uploaded_by INTEGER DEFAULT 0,
        downloads INTEGER DEFAULT 0,
        created_at TEXT DEFAULT (datetime('now','localtime'))
    );
    CREATE INDEX IF NOT EXISTS idx_problem_files_pid ON problem_files(problem_id);
    CREATE TABLE IF NOT EXISTS contests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_uid INTEGER NOT NULL,
        title TEXT NOT NULL,
        description TEXT DEFAULT '',
        start_time TEXT NOT NULL,
        end_time TEXT NOT NULL,
        problem_ids TEXT NOT NULL,
        created_at TEXT DEFAULT (datetime('now','localtime')),
        domain TEXT DEFAULT 'public',
        rule TEXT DEFAULT 'ioi',
        problem_scores TEXT DEFAULT '',
        freeze_time TEXT DEFAULT '',
        penalty_min INTEGER DEFAULT 20,
        leduo_decay REAL DEFAULT 0.95,
        leduo_floor REAL DEFAULT 0.7,
        cf_submit_penalty INTEGER DEFAULT 50,
        cf_time_penalty INTEGER DEFAULT 250,
        cf_min_ratio REAL DEFAULT 0.3,
        hack_enabled INTEGER DEFAULT 0,
        hack_success_score INTEGER DEFAULT 100,
        hack_fail_penalty INTEGER DEFAULT 50,
        hack_open INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS submissions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        uid INTEGER NOT NULL,
        username TEXT NOT NULL,
        problem_id INTEGER NOT NULL,
        contest_id INTEGER DEFAULT 0,
        language TEXT NOT NULL,
        status TEXT NOT NULL,
        score INTEGER DEFAULT 0,
        runtime INTEGER DEFAULT 0,
        detail TEXT DEFAULT '',
        created_at TEXT DEFAULT (datetime('now','localtime')),
        hacked INTEGER DEFAULT 0,
        locked INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS hacks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        contest_id INTEGER NOT NULL,
        problem_id INTEGER NOT NULL,
        sid INTEGER NOT NULL,
        hacker_uid INTEGER NOT NULL,
        hacker_name TEXT NOT NULL,
        input_data TEXT NOT NULL,
        verdict TEXT NOT NULL,
        jury_status TEXT DEFAULT '',
        target_status TEXT DEFAULT '',
        delta INTEGER DEFAULT 0,
        created_at TEXT DEFAULT (datetime('now','localtime'))
    );
    CREATE TABLE IF NOT EXISTS sessions (
        token TEXT PRIMARY KEY,
        uid INTEGER NOT NULL,
        created_at TEXT DEFAULT (datetime('now','localtime')),
        expires_at TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS discussions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        uid INTEGER NOT NULL,
        username TEXT NOT NULL,
        board TEXT NOT NULL DEFAULT 'academic',   -- academic 学术版 / problem 题目版
        problem_id INTEGER DEFAULT 0,              -- 题目版必填，学术版为 0
        title TEXT NOT NULL,
        content TEXT NOT NULL,
        created_at TEXT DEFAULT (datetime('now','localtime'))
    );
    CREATE TABLE IF NOT EXISTS discussion_replies (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        post_id INTEGER NOT NULL,
        uid INTEGER NOT NULL,
        username TEXT NOT NULL,
        content TEXT NOT NULL,
        created_at TEXT DEFAULT (datetime('now','localtime'))
    );
    CREATE TABLE IF NOT EXISTS tags (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        color TEXT DEFAULT '#3498db',
        sort_order INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS articles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        uid INTEGER NOT NULL,
        username TEXT NOT NULL,
        category TEXT NOT NULL,
        problem_id INTEGER DEFAULT 0,
        title TEXT NOT NULL,
        content TEXT NOT NULL,
        created_at TEXT DEFAULT (datetime('now','localtime')),
        updated_at TEXT DEFAULT (datetime('now','localtime'))
    );
    CREATE TABLE IF NOT EXISTS tickets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        uid INTEGER NOT NULL,
        username TEXT NOT NULL,
        kind TEXT NOT NULL,
        problem_id INTEGER DEFAULT 0,
        contest_id INTEGER DEFAULT 0,
        title TEXT NOT NULL,
        content TEXT NOT NULL,
        status TEXT DEFAULT 'open',
        created_at TEXT DEFAULT (datetime('now','localtime')),
        updated_at TEXT DEFAULT (datetime('now','localtime'))
    );
    CREATE TABLE IF NOT EXISTS ticket_replies (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ticket_id INTEGER NOT NULL,
        uid INTEGER NOT NULL,
        username TEXT NOT NULL,
        is_admin INTEGER DEFAULT 0,
        content TEXT NOT NULL,
        created_at TEXT DEFAULT (datetime('now','localtime'))
    );
    CREATE TABLE IF NOT EXISTS notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        uid INTEGER NOT NULL,                 -- 接收者
        kind TEXT NOT NULL DEFAULT 'system',  -- mention/discussion/ticket/solution/system
        title TEXT NOT NULL,
        body TEXT DEFAULT '',
        link TEXT DEFAULT '',
        actor_uid INTEGER DEFAULT 0,
        actor_name TEXT DEFAULT '',
        is_read INTEGER DEFAULT 0,
        created_at TEXT DEFAULT (datetime('now','localtime'))
    );
    CREATE INDEX IF NOT EXISTS idx_notif_uid ON notifications(uid, id);
    CREATE TABLE IF NOT EXISTS problem_lists (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_uid INTEGER NOT NULL,
        owner_name TEXT NOT NULL,
        title TEXT NOT NULL,
        description TEXT DEFAULT '',
        domain TEXT DEFAULT 'public',
        created_at TEXT DEFAULT (datetime('now','localtime')),
        updated_at TEXT DEFAULT (datetime('now','localtime'))
    );
    CREATE TABLE IF NOT EXISTS problem_list_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        list_id INTEGER NOT NULL,
        problem_id INTEGER NOT NULL,
        note TEXT DEFAULT '',
        sort_order INTEGER DEFAULT 0,
        UNIQUE(list_id, problem_id)
    );
    CREATE TABLE IF NOT EXISTS vp_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        contest_id INTEGER NOT NULL,
        uid INTEGER NOT NULL,
        username TEXT NOT NULL,
        start_at TEXT NOT NULL,
        end_at TEXT NOT NULL,
        status TEXT DEFAULT 'running',
        created_at TEXT DEFAULT (datetime('now','localtime'))
    );
    CREATE INDEX IF NOT EXISTS idx_vp_contest ON vp_sessions(contest_id, uid);
    CREATE TABLE IF NOT EXISTS rating_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        uid INTEGER NOT NULL,
        username TEXT NOT NULL,
        contest_id INTEGER NOT NULL,
        contest_title TEXT DEFAULT '',
        rank INTEGER DEFAULT 0,
        old_rating INTEGER DEFAULT 1500,
        new_rating INTEGER DEFAULT 1500,
        delta INTEGER DEFAULT 0,
        created_at TEXT DEFAULT (datetime('now','localtime'))
    );
    -- 私信：会话两人按 uid 大小规范化存储（user_a < user_b），一对用户仅一条会话
    CREATE TABLE IF NOT EXISTS private_conversations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_a INTEGER NOT NULL,
        user_b INTEGER NOT NULL,
        created_at TEXT DEFAULT (datetime('now','localtime')),
        updated_at TEXT DEFAULT (datetime('now','localtime')),
        last_message TEXT DEFAULT '',
        last_sender_uid INTEGER DEFAULT 0,
        UNIQUE(user_a, user_b)
    );
    CREATE INDEX IF NOT EXISTS idx_pm_conv_users ON private_conversations(user_a, user_b);
    CREATE TABLE IF NOT EXISTS private_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        conversation_id INTEGER NOT NULL,
        sender_uid INTEGER NOT NULL,
        receiver_uid INTEGER NOT NULL,
        content TEXT NOT NULL,
        is_read INTEGER DEFAULT 0,
        created_at TEXT DEFAULT (datetime('now','localtime'))
    );
    CREATE INDEX IF NOT EXISTS idx_pm_msg_conv ON private_messages(conversation_id, id);
    CREATE INDEX IF NOT EXISTS idx_pm_msg_unread ON private_messages(receiver_uid, is_read);
    -- 拉黑：uid 拉黑 blocked_uid；被拉黑者无法向 uid 发私信，历史记录不删除
    CREATE TABLE IF NOT EXISTS user_blocks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        uid INTEGER NOT NULL,
        blocked_uid INTEGER NOT NULL,
        created_at TEXT DEFAULT (datetime('now','localtime')),
        UNIQUE(uid, blocked_uid)
    );
    CREATE INDEX IF NOT EXISTS idx_block_uid ON user_blocks(uid, id);
    """)
    # 迁移：给已存在的表补列
    pcols = [r[1] for r in c.execute("PRAGMA table_info(problems)").fetchall()]
    for col, ddl in [("data_range", "TEXT DEFAULT ''"), ("hint", "TEXT DEFAULT ''"),
                     ("domain", "TEXT DEFAULT 'public'")]:
        if col not in pcols:
            c.execute(f"ALTER TABLE problems ADD COLUMN {col} {ddl}")
    ccols = [r[1] for r in c.execute("PRAGMA table_info(contests)").fetchall()]
    _contest_extra = [
        ("domain", "TEXT DEFAULT 'public'"),
        ("rule", "TEXT DEFAULT 'ioi'"),                 # 赛制
        ("problem_scores", "TEXT DEFAULT ''"),          # 每题满分，与 problem_ids 对齐
        ("freeze_time", "TEXT DEFAULT ''"),             # 封榜时刻（空=不封榜）
        ("penalty_min", "INTEGER DEFAULT 20"),          # ICPC/AtCoder 每次错误提交罚时(分钟)
        ("leduo_decay", "REAL DEFAULT 0.95"),           # 乐多每次提交衰减比例
        ("leduo_floor", "REAL DEFAULT 0.7"),            # 乐多最低分比例
        ("cf_submit_penalty", "INTEGER DEFAULT 50"),    # CF 每次错误提交扣分
        ("cf_time_penalty", "INTEGER DEFAULT 250"),     # CF 时间罚分分母(满分/N 每分钟)
        ("cf_min_ratio", "REAL DEFAULT 0.3"),           # CF 最低分比例
        ("hack_enabled", "INTEGER DEFAULT 0"),          # 是否启用 Hack
        ("hack_success_score", "INTEGER DEFAULT 100"),  # Hack 成功加分
        ("hack_fail_penalty", "INTEGER DEFAULT 50"),    # Hack 失误罚分
        ("hack_open", "INTEGER DEFAULT 0"),             # 管理员手动开放 Hack 阶段
        ("rated", "INTEGER DEFAULT 0"),                 # 是否计入 Rating
        ("rating_done", "INTEGER DEFAULT 0"),           # Rating 是否已结算
    ]
    for col, ddl in _contest_extra:
        if col not in ccols:
            c.execute(f"ALTER TABLE contests ADD COLUMN {col} {ddl}")
    scols = [r[1] for r in c.execute("PRAGMA table_info(submissions)").fetchall()]
    for col, ddl in (("hacked", "INTEGER DEFAULT 0"), ("locked", "INTEGER DEFAULT 0"),
                     ("vp", "INTEGER DEFAULT 0")):
        if col not in scols:
            c.execute(f"ALTER TABLE submissions ADD COLUMN {col} {ddl}")
    ucols = [r[1] for r in c.execute("PRAGMA table_info(users)").fetchall()]
    for col, ddl in [("is_banned", "INTEGER DEFAULT 0"), ("banned_at", "TEXT DEFAULT ''"),
                     ("self_banned", "INTEGER DEFAULT 0"), ("home_text", "TEXT DEFAULT ''"),
                     ("perm_problem", "INTEGER DEFAULT 0"), ("perm_contest", "INTEGER DEFAULT 0"),
                     ("perm_discuss", "INTEGER DEFAULT 0"), ("perm_user", "INTEGER DEFAULT 0"),
                     ("perm_submit", "INTEGER DEFAULT 0"),
                     ("perm_ticket", "INTEGER DEFAULT 0"),      # 工单管理（含用户管理）
                     ("perm_solution", "INTEGER DEFAULT 0"),    # 题解审核
                     ("perm_rejudge", "INTEGER DEFAULT 0"),     # 重测管理（原 perm_submit）
                     ("perm_backup", "INTEGER DEFAULT 0"),      # 备份服务器数据（快照导出）
                     ("perm_grant", "INTEGER DEFAULT 0"),       # 分配权限（不可二次分配 backup/grant）
                     ("is_muted", "INTEGER DEFAULT 0"),         # 禁言
                     ("muted_at", "TEXT DEFAULT ''"),
                     ("mute_until", "TEXT DEFAULT ''"),         # 空=永久禁言
                     ("mute_reason", "TEXT DEFAULT ''"),
                     ("rating", "INTEGER DEFAULT 1500"),        # Rating（初始 1500）
                     ("rating_max", "INTEGER DEFAULT 1500"),    # 历史最高 Rating
                     ("guzhi", "INTEGER DEFAULT 0"),            # 用户估值（咕值）总分
                     ("guzhi_detail", "TEXT DEFAULT ''"),       # 五项明细 JSON
                     ("guzhi_updated", "TEXT DEFAULT ''"),      # 最近一次重算时间
                     ("credit", "INTEGER DEFAULT 100"),         # 信用分（0~100）
                     ("is_cheater", "INTEGER DEFAULT 0"),       # 作弊者（棕名）
                     ("cheat_reason", "TEXT DEFAULT ''"),
                     ("cheated_at", "TEXT DEFAULT ''"),
                     ("cheat_count", "INTEGER DEFAULT 0"),
                     ("last_ip", "TEXT DEFAULT ''"),            # 最后一次登录 IP（仅超管可见）
                     ("last_login_at", "TEXT DEFAULT ''"),      # 最后一次登录时间
                     ("last_ua", "TEXT DEFAULT ''"),            # 最后一次登录 UA（排障用）
                     ("username_changed_at", "TEXT DEFAULT ''")]:  # 上次「自助改名」时间（30 天冷却）
        if col not in ucols:
            c.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")
    c.execute("UPDATE users SET credit=100 WHERE credit IS NULL")
    acols = [r[1] for r in c.execute("PRAGMA table_info(articles)").fetchall()]
    for col, ddl in (("views", "INTEGER DEFAULT 0"),
                     ("audit_status", "TEXT DEFAULT ''"),      # pending/approved/rejected（仅题解）
                     ("audit_uid", "INTEGER DEFAULT 0"),
                     ("audit_note", "TEXT DEFAULT ''"),
                     ("audited_at", "TEXT DEFAULT ''")):
        if col not in acols:
            c.execute(f"ALTER TABLE articles ADD COLUMN {col} {ddl}")
    tkcols = [r[1] for r in c.execute("PRAGMA table_info(tickets)").fetchall()]
    for col, ddl in (("perm_target", "TEXT DEFAULT ''"),      # 权限变更工单：目标权限
                     ("perm_action", "TEXT DEFAULT ''"),      # grant / revoke
                     ("improve_item", "TEXT DEFAULT ''"),     # 题目完善工单：完善事项类别
                     ("article_id", "INTEGER DEFAULT 0"),     # 专栏/题解审核工单：文章号
                     ("mute_days", "INTEGER DEFAULT 0")):     # 自请禁言工单：禁言天数（0=永久）
        if col not in tkcols:
            c.execute(f"ALTER TABLE tickets ADD COLUMN {col} {ddl}")
    # 题目「题解通道」开关：是否允许该题提交题解（历史题目默认开）
    pcols = [r[1] for r in c.execute("PRAGMA table_info(problems)").fetchall()]
    if "allow_solution" not in pcols:
        c.execute("ALTER TABLE problems ADD COLUMN allow_solution INTEGER DEFAULT 1")
    if "judge_paused" not in pcols:
        c.execute("ALTER TABLE problems ADD COLUMN judge_paused INTEGER DEFAULT 0")
    ccols2 = [r[1] for r in c.execute("PRAGMA table_info(contests)").fetchall()]
    if "judge_paused" not in ccols2:
        c.execute("ALTER TABLE contests ADD COLUMN judge_paused INTEGER DEFAULT 0")
    # 专栏域（公开/隐藏）
    if "domain" not in acols:
        c.execute("ALTER TABLE articles ADD COLUMN domain TEXT DEFAULT 'public'")
    # 会话过期：旧库没有 expires_at 列，补上。升级前的旧会话没有过期时间，
    # 这里按「从今天起 30 天」补齐，而不是立刻作废——否则一次升级会把所有在线用户
    # （包括刚刚被管理员改过名的账号）全部踢下线。之后新会话统一由 create_session 写死 30 天。
    scols = [r[1] for r in c.execute("PRAGMA table_info(sessions)").fetchall()]
    if "expires_at" not in scols:
        c.execute("ALTER TABLE sessions ADD COLUMN expires_at TEXT DEFAULT ''")
    c.execute("UPDATE sessions SET expires_at=datetime('now','localtime','+30 days') "
              "WHERE COALESCE(expires_at,'')=''")
    # 旧专栏文章一次性视为「已通过审核」，避免改版后原有内容从专栏区消失
    audit_marker = DATA / ".articles_audit_migrated"
    if not audit_marker.exists():
        c.execute("UPDATE articles SET audit_status='approved' WHERE audit_status IS NULL OR audit_status=''")
        try:
            audit_marker.write_text("1", encoding="utf-8")
        except OSError:
            pass
    # 题解审核状态：仅首次升级时把历史题解视为已通过；之后新题解默认 pending，
    # 不能再把空状态持续洗成 approved（否则作者编辑一次就能绕过审核）。
    sol_marker = DATA / ".solutions_audit_migrated"
    if not sol_marker.exists():
        c.execute("UPDATE articles SET audit_status='approved' WHERE category='solution' "
                  "AND (audit_status IS NULL OR audit_status='')")
        try:
            sol_marker.write_text("1", encoding="utf-8")
        except OSError:
            pass
    c.execute("UPDATE tickets SET status='open' WHERE status IS NULL OR status=''")
    # 「用户管理」权限并入「工单管理」：旧 perm_user 用户自动获得 perm_ticket
    c.execute("UPDATE users SET perm_ticket=1 WHERE perm_user=1 AND perm_ticket=0")
    # 「提交管理」独立成「重测管理」：旧的 perm_submit 授权平移到 perm_rejudge
    c.execute("UPDATE users SET perm_rejudge=1 WHERE perm_submit=1 AND perm_rejudge=0")
    # 旧难度值迁移到洛谷八档（一次性，之后管理员可自由调整）
    diff_marker = DATA / ".diff_migrated"
    if not diff_marker.exists():
        _old_diff = {"简单": "入门", "中等": "普及", "困难": "提高+/省选-"}
        for old, new in _old_diff.items():
            c.execute("UPDATE problems SET difficulty=? WHERE difficulty=?", (new, old))
        # 用户指定的当前题库定级：1/2/3 入门红，4 提高青，5 普及-橙
        for pid, d in ((1, "入门"), (2, "入门"), (3, "入门"), (4, "提高"), (5, "普及-")):
            c.execute("UPDATE problems SET difficulty=? WHERE id=?", (d, pid))
        diff_marker.write_text("done", encoding="utf-8")
    # 旧数据补齐域默认值
    c.execute("UPDATE problems SET domain='public' WHERE domain IS NULL OR domain=''")
    c.execute("UPDATE contests SET domain='public' WHERE domain IS NULL OR domain=''")
    c.execute("UPDATE contests SET rule='ioi' WHERE rule IS NULL OR rule=''")
    # 所有已分配过的 uid 永久占位，封号/注销后不回收
    c.execute("INSERT OR IGNORE INTO uid_reserved(uid) SELECT uid FROM users")
    # 预设标签库：首次写入常用标签，之后由题库页的管理入口自由增删
    tag_marker = DATA / ".tags_seeded"
    if not tag_marker.exists():
        default_tags = (("动态规划", "#8e24aa"), ("贪心", "#fb8c00"), ("数学", "#1e88e5"),
                        ("字符串", "#43a047"), ("搜索", "#00acc1"), ("图论", "#e53935"),
                        ("模拟", "#546e7a"), ("O2优化", "#ef6c00"), ("数据结构", "#3949ab"),
                        ("数论", "#6a1b9a"))
        for i, (name, color) in enumerate(default_tags):
            c.execute("INSERT OR IGNORE INTO tags (name,color,sort_order) VALUES (?,?,?)",
                      (name, color, i))
        tag_marker.write_text("done", encoding="utf-8")
    # 用户估值（咕值）首次上线：为尚无记录的用户生成初始值，之后按周重算
    conn.row_factory = sqlite3.Row      # calc_guzhi 按列名取值，需 Row 而非 tuple
    for _r in c.execute("SELECT uid FROM users WHERE COALESCE(guzhi_updated,'')='' ").fetchall():
        try:
            calc_guzhi(_r[0], conn=c.connection, save=True)
        except Exception:
            pass                        # 单个账号失败不影响其余账号
    conn.commit()
    # 公开分发版不预置管理员：留空 uid=1，让第一个注册的人成为超级管理员
    if not OPEN_SOURCE_BUILD and c.execute(
            "SELECT COUNT(*) FROM users WHERE uid=?", (ADMIN_UID,)).fetchone()[0] == 0:
        salt, hashed = hash_password(ADMIN_PASSWORD)
        c.execute("INSERT INTO users (uid,username,nickname,salt,password_hash,is_admin) VALUES (?,?,?,?,?,1)",
                  (ADMIN_UID, ADMIN_USERNAME, ADMIN_USERNAME, salt, hashed))
    # 历史默认昵称「管理员」统一改为用户名，避免出题人/举办者等处显示「管理员」与用户名重复
    c.execute("UPDATE users SET nickname=username WHERE uid=? "
              "AND (nickname='管理员' OR nickname IS NULL OR nickname='')", (ADMIN_UID,))
    conn.commit()
    conn.close()
    align_sequences()
    create_all_user_dirs()


def align_sequences():
    """保证 AUTOINCREMENT 计数不低于各表实际最大 ID。

    SQLite 的 sqlite_sequence 在 DELETE 后本来就不会回退；之前这里会在启动时把它
    **下调**到 MAX(id)，导致删除最大编号后重启会复用旧 ID，历史链接/引用可能指向
    新对象。现在只向上补齐、绝不下调（编号宁可跳号，也不复用）。
    """
    conn = sqlite3.connect(str(DB_PATH))
    c = conn.cursor()
    for table, col in (("users", "uid"), ("problems", "id"), ("testcases", "id"),
                       ("contests", "id"), ("submissions", "id")):
        try:
            mx = c.execute(f"SELECT COALESCE(MAX({col}),0) FROM {table}").fetchone()[0]
            if table == "users":
                # 封号/注销的 uid 永久占位，即使行被删也不回收
                rv = c.execute("SELECT COALESCE(MAX(uid),0) FROM uid_reserved").fetchone()[0]
                mx = max(mx, rv)
            c.execute("UPDATE sqlite_sequence SET seq=? WHERE name=? AND seq<?", (mx, table, mx))
        except sqlite3.Error:
            pass
    conn.commit()
    conn.close()


def db():
    conn = sqlite3.connect(str(DB_PATH), timeout=15)
    conn.row_factory = sqlite3.Row
    # 读多写少的站点：WAL + NORMAL 已经足够安全（崩溃最多丢最后一个事务，
    # 而每次请求都是单事务提交），换来的是不再每次 commit 都 fsync。
    try:
        c = conn.cursor()
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute("PRAGMA cache_size=-8192")      # 8MB 页缓存（默认只有 2MB）
        c.execute("PRAGMA mmap_size=268435456")   # 256MB 内存映射，省掉 read() 拷贝
        c.execute("PRAGMA temp_store=MEMORY")     # 排序/临时表放内存
    except sqlite3.Error:
        pass
    return conn


def create_user_dir(uid, username):
    d = USERS_DIR / f"{uid}_{username}"
    (d / "submissions").mkdir(parents=True, exist_ok=True)
    info = d / "info.json"
    if not info.exists():
        conn = db()
        u = conn.execute("SELECT * FROM users WHERE uid=?", (uid,)).fetchone()
        conn.close()
        if u:
            info.write_text(json.dumps({
                "uid": uid, "username": username, "nickname": u["nickname"],
                "is_admin": bool(u["is_admin"]), "created_at": u["created_at"],
            }, ensure_ascii=False, indent=2), encoding="utf-8")
    return d


def create_all_user_dirs():
    conn = db()
    for u in conn.execute("SELECT uid,username FROM users").fetchall():
        create_user_dir(u["uid"], u["username"])
    conn.close()


# ---------- 域（公开 / 隐藏）----------
# 域只存在索引表中，题面文件保持不动。取值用字符串，方便以后扩展更多域。
DOMAINS = ("public", "hidden")
DOMAIN_LABELS = {"public": "公开", "hidden": "隐藏"}


def normalize_domain(v):
    v = (v or "").strip().lower()
    return v if v in DOMAINS else "public"


def get_problem_domain(pid):
    conn = db()
    r = conn.execute("SELECT domain FROM problems WHERE id=?", (pid,)).fetchone()
    conn.close()
    return normalize_domain(r["domain"] if r else "public")


def get_contest_domain(cid):
    conn = db()
    r = conn.execute("SELECT domain FROM contests WHERE id=?", (cid,)).fetchone()
    conn.close()
    return normalize_domain(r["domain"] if r else "public")


def set_problem_domain(pid, domain):
    d = normalize_domain(domain)
    conn = db()
    conn.execute("UPDATE problems SET domain=? WHERE id=?", (d, pid))
    conn.commit()
    conn.close()
    return d


def problem_allow_solution(pid):
    """该题是否开放「题解通道」（允许提交题解）。"""
    conn = db()
    row = conn.execute("SELECT allow_solution FROM problems WHERE id=?", (pid,)).fetchone()
    conn.close()
    if not row:
        return False
    return bool(row["allow_solution"] if row["allow_solution"] is not None else 1)


# ---------- 站点设置 / 评测开关 ----------
def get_setting(key, default=""):
    conn = db()
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    conn.close()
    return (row["value"] if row and row["value"] is not None else default)


def set_setting(key, value):
    conn = db()
    conn.execute("INSERT INTO settings (key,value) VALUES (?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
    conn.commit()
    conn.close()
    return str(value)

FRIEND_LINKS = (
    {"name": "如形の小站", "url": "https://www.rusin7.com"},
    {"name": "如形の笔记", "url": "https://note.rusin7.com"},
)

def judge_globally_paused():
    return str(get_setting("judge_paused", "0")) == "1"


def set_judge_global_paused(on):
    set_setting("judge_paused", "1" if on else "0")
    return bool(on)


def problem_judge_paused(pid):
    conn = db()
    row = conn.execute("SELECT judge_paused FROM problems WHERE id=?", (pid,)).fetchone()
    conn.close()
    return bool(row and row["judge_paused"])


def contest_judge_paused(cid):
    if not cid:
        return False
    conn = db()
    row = conn.execute("SELECT judge_paused FROM contests WHERE id=?", (cid,)).fetchone()
    conn.close()
    return bool(row and row["judge_paused"])


def set_problem_judge_paused(pid, on):
    conn = db()
    conn.execute("UPDATE problems SET judge_paused=? WHERE id=?", (1 if on else 0, pid))
    conn.commit()
    conn.close()


def set_contest_judge_paused(cid, on):
    conn = db()
    conn.execute("UPDATE contests SET judge_paused=? WHERE id=?", (1 if on else 0, cid))
    conn.commit()
    conn.close()


def judge_block_reason(problem_id, contest_id=0):
    """提交前的评测开关检查：返回中文原因（空串表示可以提交）。"""
    if judge_globally_paused():
        return "站点已暂停评测（管理员操作），请稍后再提交。"
    if problem_judge_paused(problem_id):
        return "这道题的评测已被管理员暂停，请稍后再提交。"
    if contest_id and contest_judge_paused(contest_id):
        return "该比赛的评测已被管理员暂停，请稍后再提交。"
    return ""


def set_problem_allow_solution(pid, on):
    conn = db()
    conn.execute("UPDATE problems SET allow_solution=? WHERE id=?", (1 if on else 0, pid))
    conn.commit()
    conn.close()
    return bool(on)


def set_contest_domain(cid, domain):
    d = normalize_domain(domain)
    conn = db()
    conn.execute("UPDATE contests SET domain=? WHERE id=?", (d, cid))
    conn.commit()
    conn.close()
    return d


def can_see(user, domain, owner_uid=None, perm=None):
    """域可见性。

    公开域人人可见；隐藏域对以下人可见：
      - 超级管理员 / 拥有对应管理权限的人（perm="problem"/"contest"）
      - 该项的作者本人（owner_uid 与用户一致）
    其余人（含匿名）一律看不到。
    """
    if normalize_domain(domain) == "public":
        return True
    if not user:
        return False
    try:
        if int(user.get("uid") or 0) == 1 or user.get("is_admin"):
            return True
    except (TypeError, ValueError):
        pass
    if perm and has_perm(user, perm):
        return True
    if owner_uid is not None:
        try:
            if int(owner_uid) == int(user.get("uid") or 0):
                return True
        except (TypeError, ValueError):
            pass
    return False


def can_see_row(user, row, perm=None):
    """按一行记录（含 domain / owner_uid 列）判断可见性。"""
    if row is None:
        return False
    try:
        dom = row["domain"]
    except (KeyError, IndexError, TypeError):
        dom = "public"
    own = None
    for key in ("owner_uid", "uid"):
        try:
            own = row[key]
            break
        except (KeyError, IndexError, TypeError):
            continue
    return can_see(user, dom, own, perm)


# ---------- 可迁移 / 跨平台运行配置 ----------
# 上面的常量是宿主机 Windows 下的默认值。这里在模块加载时按当前平台覆盖，
# 于是同一份代码在 Windows 宿主机和 Linux 虚拟机里都能直接跑，无需改源码。
# 三个路径都可用环境变量强制指定，搬迁后微调不用动文件：
#   HYWOJ_GPP     C++ 编译器
#   HYWOJ_PYTHON  运行提交代码的 Python 解释器
#   HYWOJ_CQQ     ++C 编译器
def _apply_portable_config():
    import os as _os, sys as _sys, shutil as _shutil, platform as _platform
    global CPP_COMPILER, PY_EXE, CQQ_COMPILER

    here = Path(__file__).resolve().parent
    env, win = _os.environ, _os.name == "nt"

    if env.get("HYWOJ_GPP"):
        CPP_COMPILER = env["HYWOJ_GPP"]
    if env.get("HYWOJ_PYTHON"):
        PY_EXE = env["HYWOJ_PYTHON"]
    if env.get("HYWOJ_CQQ"):
        CQQ_COMPILER = env["HYWOJ_CQQ"]

    tool = here / "toolchain"
    # 无论哪个平台：原默认解释器路径在别的机器上不存在时，回退到当前 Python
    if not env.get("HYWOJ_PYTHON") and not Path(PY_EXE).exists():
        PY_EXE = _sys.executable

    if win:
        # Windows：优先用随包携带的 ++C 编译器与工具链，
        # 没有时再依赖系统 PATH。
        local_cqq = tool / "++g.exe"
        if local_cqq.exists() and not env.get("HYWOJ_CQQ"):
            CQQ_COMPILER = str(local_cqq)
        local_gpp = tool / "mingw64" / "bin" / "g++.exe"
        if local_gpp.exists() and not env.get("HYWOJ_GPP"):
            CPP_COMPILER = str(local_gpp)
        if tool.exists():
            env["PATH"] = (str(tool) + _os.pathsep + str(tool / "mingw64" / "bin")
                           + _os.pathsep + env.get("PATH", ""))
    else:
        # Linux 虚拟机：系统 g++ 自带 64 位 __int128，无需搬 Windows 工具链
        if not env.get("HYWOJ_GPP"):
            CPP_COMPILER = _shutil.which("g++") or "g++"
        if not env.get("HYWOJ_PYTHON"):
            PY_EXE = _sys.executable or "python3"
        local_cqq = tool / "++g"
        if not env.get("HYWOJ_CQQ"):
            CQQ_COMPILER = str(local_cqq) if local_cqq.exists() else (_shutil.which("++g") or "++g")
        # 让 ++g 内部调用的 gcc、以及编译产物能找到依赖
        if tool.exists():
            env["PATH"] = str(tool) + _os.pathsep + env.get("PATH", "")

    return {"platform": _platform.system(), "cpp": CPP_COMPILER,
            "python": PY_EXE, "plusc": CQQ_COMPILER}


PORTABLE_CONFIG = _apply_portable_config()

# 让沙箱挂载站内工具链目录（++C 编译器 / 随包 MinGW），否则容器里 execvp 找不到 ++g。
# 只允许挂「项目内、且不在 /usr /lib 等系统目录里」的目录：系统目录沙箱本来就只读可见，
# 重复挂载会干扰编译器的自带搜索路径（实测会导致 g++ 找不到 cc1plus）。
# 绝不允许把项目根、data/ 挂进去。
if _sandbox is not None and os.name == "posix":
    _SYS_ROOTS = ("/usr", "/lib", "/lib64", "/bin", "/sbin", "/etc", "/opt", "/var", "/proc", "/sys")
    for _c in (CQQ_COMPILER, CPP_COMPILER):
        try:
            _p = Path(_c)
            if not _p.is_absolute() or not _p.exists():
                continue
            _d = str(_p.parent.resolve())
            if _d == str(BASE) or _d.startswith(str(BASE) + os.sep) and "toolchain" not in _d.split(os.sep):
                continue                      # 项目根 / data / run 之类，一律不挂
            if any(_d == r or _d.startswith(r + "/") for r in _SYS_ROOTS):
                continue                      # 系统目录已只读可见
            _sandbox.add_ro(_d)
        except Exception:
            pass


# ---------- 细粒度管理权限 ----------
# uid=1 固定为超级管理员，拥有全部权限；其他用户按 perm_* 列授权
PERMISSIONS = (
    ("problem", "题目管理", "以管理员身份操作题目：超限建题、修改/删除他人题目、设域、测试数据"),
    ("contest", "比赛管理", "以管理员身份操作比赛：修改/删除他人比赛、设域"),
    ("discuss", "讨论管理", "以管理员身份管理讨论区：删除他人帖、发布站务公告"),
    ("ticket", "工单&用户管理", "处理全部工单、设定工单状态；同时拥有用户管理权：封禁/解封、禁言/解除禁言"),
    ("solution", "题解审核", "审核专栏中的题解：通过后对其他用户可见，驳回并填写理由"),
    ("rejudge", "重测管理", "重测单条/批量/全站提交，并可以暂停或强制停止评测"),
    ("backup", "备份服务器数据", "生成并下载全站数据快照（只读导出；数据导入仍然只有超级管理员能做）"),
    ("grant", "分配权限", "给其他用户分配管理权限；但不能授予或撤销「备份服务器数据」「分配权限」这两项本身"),
)

# 只能由超级管理员（uid=1）分配的权限项：拥有 grant 的人不能把它们二次分配给任何人，
# 也不能从别人身上撤掉（否则等于绕过超管）。
SUPER_ONLY_PERMS = ("backup", "grant")


def has_perm(user, perm):
    """判断用户是否拥有某项管理权限。超级管理员（uid=1）恒有全部权限。

    兼容旧数据：
    - 历史上独立的「用户管理」权限（perm_user）已并入工单管理，
      perm_ticket 与残留的 perm_user 任一为真都视为拥有用户管理权；
    - 「重测管理」原先挂在「提交管理」（perm_submit）上，现在独立成 perm_rejudge，
      旧 perm_submit 用户继续有效。
    """
    if not user:
        return False
    if user.get("is_admin") or user.get("uid") == 1:
        return True
    if perm == "user":
        return bool(user.get("perm_ticket") or user.get("perm_user"))
    if perm == "rejudge":
        return bool(user.get("perm_rejudge") or user.get("perm_submit"))
    return bool(user.get("perm_" + perm))


def has_any_perm(user):
    return any(has_perm(user, p) for p, _, _ in PERMISSIONS)


def get_perms(uid):
    conn = db()
    u = conn.execute("SELECT * FROM users WHERE uid=?", (uid,)).fetchone()
    conn.close()
    if not u:
        return {}
    d = {p: bool(u["perm_" + p]) for p, _, _ in PERMISSIONS}
    d["user"] = bool(u["perm_ticket"] or u["perm_user"])
    d["rejudge"] = bool(u["perm_rejudge"] or u["perm_submit"])
    return d


def set_perms(uid, perm_dict, actor_uid=1):
    """仅更新合法权限项；超级管理员不可被撤销。

    actor_uid 是「谁在改」：只有超级管理员（uid=1）能动 SUPER_ONLY_PERMS
    （备份 / 分配权限），其他有 grant 权限的人改动会被静默忽略（保留原值）。
    """
    if uid == 1:
        return
    conn = db()
    cur = {}

    def _cur(p):
        if p not in cur:
            row = conn.execute(f"SELECT perm_{p} AS v FROM users WHERE uid=?", (uid,)).fetchone()
            cur[p] = bool(row["v"]) if row else False
        return cur[p]

    is_super = int(actor_uid or 0) == 1
    for p, _, _ in PERMISSIONS:
        if p not in perm_dict:
            continue
        val = bool(perm_dict[p])
        if p in SUPER_ONLY_PERMS and not is_super:
            val = _cur(p)          # 非超管：既不能授予也不能撤销，保持原状
        conn.execute(f"UPDATE users SET perm_{p}=? WHERE uid=?", (1 if val else 0, uid))
    # 旧列同步：勾选工单管理即代表拥有用户管理权
    if "ticket" in perm_dict:
        conn.execute("UPDATE users SET perm_user=? WHERE uid=?", (1 if perm_dict["ticket"] else 0, uid))
    # 旧列同步：「提交管理」已改名「重测管理」，perm_submit 保留只为兼容
    if "rejudge" in perm_dict:
        conn.execute("UPDATE users SET perm_submit=? WHERE uid=?", (1 if perm_dict["rejudge"] else 0, uid))
    conn.commit()
    conn.close()


# ---------- 通知 ----------
_MENTION_RE = re.compile(r"@([A-Za-z0-9_\-\u4e00-\u9fa5]{2,24})")


def notify(uid, kind, title, body="", link="", actor_uid=0, actor_name=""):
    """给某个用户写入一条站内通知（不给自己发）。"""
    try:
        uid = int(uid or 0)
    except (TypeError, ValueError):
        return 0
    if uid <= 0 or (actor_uid and int(actor_uid) == uid):
        return 0
    conn = db()
    cur = conn.execute("""INSERT INTO notifications (uid,kind,title,body,link,actor_uid,actor_name)
        VALUES (?,?,?,?,?,?,?)""",
                       (uid, kind, (title or "")[:200], (body or "")[:1000],
                        link or "", int(actor_uid or 0), (actor_name or "")[:64]))
    conn.commit()
    conn.close()
    return cur.lastrowid


def extract_mentions(text):
    """从正文里解析 @用户名，返回真实存在的用户名列表（去重、保持顺序）。"""
    names, seen = [], set()
    for m in _MENTION_RE.finditer(text or ""):
        n = m.group(1)
        if n in seen:
            continue
        seen.add(n)
        names.append(n)
    if not names:
        return []
    conn = db()
    rows = conn.execute("SELECT username FROM users WHERE username IN (%s)"
                        % ",".join("?" * len(names)), names).fetchall()
    conn.close()
    exists = {r["username"] for r in rows}
    return [n for n in names if n in exists]


def user_uids(usernames):
    if not usernames:
        return []
    conn = db()
    rows = conn.execute("SELECT uid,username FROM users WHERE username IN (%s)"
                        % ",".join("?" * len(usernames)), list(usernames)).fetchall()
    conn.close()
    return [(r["uid"], r["username"]) for r in rows]


def notify_mentions(text, title, link, actor_uid=0, actor_name="", extra=()):
    """把正文中的 @用户 通知一遍；extra 为额外要通知的 uid 列表（如帖子作者）。"""
    sent = set()
    for uid, name in user_uids(extract_mentions(text)):
        if notify(uid, "mention", title, body=f"{actor_name} 在内容中提到了你", link=link,
                  actor_uid=actor_uid, actor_name=actor_name):
            sent.add(uid)
    for uid in extra:
        if uid and uid not in sent:
            notify(uid, "mention", title, body=f"{actor_name} 提到了你", link=link,
                   actor_uid=actor_uid, actor_name=actor_name)


def list_notifications(uid, limit=100, unread_only=False):
    conn = db()
    sql = "SELECT * FROM notifications WHERE uid=?"
    if unread_only:
        sql += " AND is_read=0"
    rows = conn.execute(sql + " ORDER BY id DESC LIMIT ?", (uid, limit)).fetchall()
    conn.close()
    return rows


def unread_count(uid):
    if not uid:
        return 0
    conn = db()
    n = conn.execute("SELECT COUNT(*) FROM notifications WHERE uid=? AND is_read=0", (uid,)).fetchone()[0]
    conn.close()
    return n


def mark_notifications_read(uid, nid=None):
    conn = db()
    if nid:
        conn.execute("UPDATE notifications SET is_read=1 WHERE uid=? AND id=?", (uid, int(nid)))
    else:
        conn.execute("UPDATE notifications SET is_read=1 WHERE uid=?", (uid,))
    conn.commit()
    conn.close()
    return True


def get_notification(nid):
    conn = db()
    row = conn.execute("SELECT * FROM notifications WHERE id=?", (nid,)).fetchone()
    conn.close()
    return row


# ---------- 难度体系（洛谷八档）----------
# 顺序即由易到难；CSS 类名 diff-0 .. diff-8 由 oj_server.py 对应配色
DIFFICULTIES = ("入门", "普及-", "普及", "普及+/提高-", "提高",
                "提高+/省选-", "省选/NOI-", "NOI/IOI/CTS", "IOI+")
DIFF_COLORS = ("#e53935", "#fb8c00", "#fdd835", "#43a047", "#00acc1",
               "#1e88e5", "#8e24aa", "#212121", "#212121")


def normalize_difficulty(v):
    v = (v or "").strip()
    return v if v in DIFFICULTIES else "入门"


def diff_index(v):
    v = normalize_difficulty(v)
    return DIFFICULTIES.index(v)


def diff_color(v):
    return DIFF_COLORS[diff_index(v)]


def _decode_console(data):
    """解码外部程序（编译器 / 提交程序）的输出。

    Windows 下 ++g.exe 等中文程序的报错是 GBK(cp936) 字节，
    旧代码一律按 UTF-8 解码，中文就全变成 U+FFFD 乱码。
    优先严格 UTF-8，失败回退 GBK，最后才做有损替换。
    """
    if isinstance(data, str):
        return data
    if not data:
        return ""
    for enc in ("utf-8", "gbk"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("utf-8", errors="replace")
_TFMT = "%Y-%m-%d %H:%M:%S"

try:
    from datetime import datetime as _datetime
except ImportError:  # pragma: no cover
    _datetime = None
import math as _math

def _rg(row, key, default=None):
    """安全读取 sqlite3.Row / dict 字段（列不存在时返回默认值）。"""
    try:
        val = row[key]
    except (KeyError, IndexError, TypeError, AttributeError):
        return default
    return default if val is None else val


def _now_str():
    return time.strftime(_TFMT, time.localtime())


def _parse_dt(s):
    s = str(s or "").strip()
    if not s:
        return None
    for fmt in (_TFMT, "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"):
        try:
            return _datetime.strptime(s, fmt)
        except (ValueError, TypeError):
            pass
    return None
def _norm_text(s):
    """统一换行并压缩多余空行（浏览器 textarea 常产生 \\r\\r\\n）"""
    if not s:
        return ""
    s = str(s).replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"\n{3,}", "\n\n", s)
CREDIT_MAX = 100        # 信用分满分


def _uval(u, key, default=0):
    """兼容旧库缺列的 sqlite3.Row 取值。"""
    try:
        v = u[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if v is None else v




# ===================== 进程资源限制自检（部署后「服务器炸掉」的元凶） =====================
def check_process_limits():
    """检查继承来的 rlimit，并尽量解除会误杀常驻服务的限制。

    最典型的事故：systemd 单元里写了 `LimitCPU=120`。它设的是 RLIMIT_CPU——
    「本进程累计消耗的 CPU 秒数」，而不是「单次任务限时」。常驻服务跑两三分钟就会
    累积到 120 秒，然后被内核 SIGXCPU 直接杀掉；`Restart=always` 让服务 3 秒后
    重启、再跑两分钟再死，循环往复，从外面看就是「机器被这个服务拖死了」。
    `LimitAS` 同理会把 g++ / bubblewrap 的虚拟地址空间限掉，稍大的题直接编译失败。

    这里不改评测行为，只在启动时：
      1) 软限制低于硬限制时把软限制提到硬限制（合法，且无需 root）；
      2) 仍然有限（硬限制也有限）就返回警告，由调用方打印醒目提示。
    返回 [(资源名, 软, 硬, 说明), ...]；空列表表示没有隐患。
    """
    warns = []
    try:
        import resource
    except ImportError:            # Windows 没有 resource 模块
        return warns
    checks = []
    for name in ("RLIMIT_CPU", "RLIMIT_AS", "RLIMIT_NPROC", "RLIMIT_FSIZE", "RLIMIT_NOFILE"):
        idx = getattr(resource, name, None)
        if idx is not None:
            checks.append((name, idx))
    inf = getattr(resource, "RLIM_INFINITY", -1)
    for name, idx in checks:
        try:
            soft, hard = resource.getrlimit(idx)
        except (OSError, ValueError):
            continue
        if soft == inf and hard == inf:
            continue
        # 软限制可以先自己提到硬限制，能救一点是一点
        if hard == inf and soft != inf:
            try:
                resource.setrlimit(idx, (inf, inf))
                soft, hard = inf, inf
                continue
            except (OSError, ValueError):
                pass
        if name == "RLIMIT_NOFILE":
            continue              # 文件句柄上限有限是正常且必要的
        if name == "RLIMIT_FSIZE" and hard != inf and hard > (1 << 30):
            continue
        warns.append((name,
                      "无限" if soft == inf else str(soft),
                      "无限" if hard == inf else str(hard),
                      _limit_hint(name)))
    return warns


def _limit_hint(name):
    if name == "RLIMIT_CPU":
        return ("累计 CPU 秒数上限：常驻服务几分钟就会被 SIGXCPU 杀掉并反复重启。"
                "请删掉 systemd 单元里的 LimitCPU=（或在 shell 里 ulimit -t unlimited）。")
    if name == "RLIMIT_AS":
        return ("虚拟内存上限：g++ 与 bubblewrap 会拿不到地址空间，编译/评测随机失败。"
                "请删掉 LimitAS= / LimitDATA=（或 ulimit -v unlimited）。")
    if name == "RLIMIT_NPROC":
        return ("进程/线程数上限：评测并发时会 fork 失败（Can't fork）。"
                "请把 LimitNPROC= 提到 4096 以上或直接删掉。")
    if name == "RLIMIT_FSIZE":
        return "单文件大小上限：测试数据写入会被截断，请删掉 LimitFSIZE=。"
    return "资源限制过小，可能影响服务稳定性。"
