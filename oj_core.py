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

BASE = Path(__file__).resolve().parent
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
        created_at TEXT DEFAULT (datetime('now','localtime'))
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
    # 旧专栏文章一次性视为「已通过审核」，避免改版后原有内容从专栏区消失
    audit_marker = DATA / ".articles_audit_migrated"
    if not audit_marker.exists():
        c.execute("UPDATE articles SET audit_status='approved' WHERE audit_status IS NULL OR audit_status=''")
        try:
            audit_marker.write_text("1", encoding="utf-8")
        except OSError:
            pass
    # 题解审核状态：历史题解一律视为已通过，避免上线后旧题解被隐藏
    c.execute("UPDATE articles SET audit_status='approved' WHERE category='solution' "
              "AND (audit_status IS NULL OR audit_status='')")
    c.execute("UPDATE tickets SET status='open' WHERE status IS NULL OR status=''")
    # 「用户管理」权限并入「工单管理」：旧 perm_user 用户自动获得 perm_ticket
    c.execute("UPDATE users SET perm_ticket=1 WHERE perm_user=1 AND perm_ticket=0")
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
    """把 AUTOINCREMENT 计数对齐到各表实际最大 ID。

    SQLite 的 sqlite_sequence 在 DELETE 后不会回退，导致清空测试数据后
    新题目/新提交编号继续往上跳（例如 1,2,3 之后直接变成 9）。
    每次启动时把残留计数下调到 MAX(id)，编号就始终连续。
    只在残留值大于实际最大值时调整，不影响正常递增。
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
            c.execute("UPDATE sqlite_sequence SET seq=? WHERE name=? AND seq>?", (mx, table, mx))
        except sqlite3.Error:
            pass
    conn.commit()
    conn.close()


def db():
    conn = sqlite3.connect(str(DB_PATH), timeout=15)
    conn.row_factory = sqlite3.Row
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
                     "is_muted,muted_at,mute_until,mute_reason,rating,rating_max,"
                     "credit,is_cheater,cheat_reason,cheated_at,cheat_count,created_at "
                     "FROM users WHERE uid=?", (uid,)).fetchone()
    conn.close()
    return dict(u) if u else None


def create_session(uid):
    token = secrets.token_urlsafe(32)
    conn = db()
    conn.execute("INSERT INTO sessions (token,uid) VALUES (?,?)", (token, uid))
    conn.commit()
    conn.close()
    return token


def get_session(token):
    if not token:
        return None
    conn = db()
    r = conn.execute("""SELECT u.uid,u.username,u.nickname,u.is_admin,u.perm_problem,u.perm_contest,
        u.perm_discuss,u.perm_user,u.perm_submit,u.perm_ticket,u.perm_solution,
        u.is_muted,u.muted_at,u.mute_until,u.mute_reason,u.rating,u.rating_max FROM sessions s
        JOIN users u ON s.uid=u.uid WHERE s.token=? AND u.is_banned=0""", (token,)).fetchone()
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


# ---------- zip 测试点解析 ----------
class _ZipTooLarge(Exception):
    """zip 解压体积超限（zip 炸弹防护）。"""


def _read_zip_member(zf, info, max_file, budget):
    """分块读取一个 zip 成员，同时限制单文件大小与总解压量。

    zipfile 的 file_size 来自中央目录，可被恶意伪造；这里按实际读出的字节
    逐块扣预算，读到一半超限就中止，避免把虚拟机内存打满。
    """
    buf = bytearray()
    name = Path(info.filename).name
    with zf.open(info) as f:
        while True:
            chunk = f.read(1 << 18)
            if not chunk:
                break
            if len(buf) + len(chunk) > max_file:
                raise _ZipTooLarge(f"单个文件超过 {max_file // MB} MB：{name}")
            if len(chunk) > budget[0]:
                raise _ZipTooLarge(f"解压后总大小超过 {budget[1] // MB} MB，请拆分测试数据")
            buf += chunk
            budget[0] -= len(chunk)
    return bytes(buf)


def parse_zip(data_bytes, max_total_ms=60000, max_single_mem=GB, is_admin=False):
    """解析 zip 测试数据 → (cases, error)
    cases: [(input, output, time_limit, memory_limit, score), ...]
    支持 1.in/1.out, *.in/*.ans，按编号排序
    """
    max_file = 512 * MB        # 单个 .in/.out 上限
    max_total = 1024 * MB      # 解压后总量上限（测试点内容最终都要进内存供评测）
    max_count = 2000           # 文件数量上限
    tmpdir = Path(tempfile.mkdtemp(prefix="zip_", dir=str(RUN_DIR)))
    try:
        zpath = tmpdir / "data.zip"
        zpath.write_bytes(data_bytes)
        with zipfile.ZipFile(zpath) as zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            if len(infos) > max_count:
                return None, f"压缩包里文件过多（{len(infos)} 个，上限 {max_count}）"
            budget = [max_total, max_total]
            ins, outs = {}, {}
            for info in infos:
                base = Path(info.filename).name
                m = re.search(r"(\d+)", base)
                if not m:
                    continue
                idx = int(m.group(1))
                low = base.lower()
                if low.endswith(".in") or low.endswith(".input"):
                    ins[idx] = _decode_console(_read_zip_member(zf, info, max_file, budget))
                elif low.endswith(".out") or low.endswith(".ans") or low.endswith(".output"):
                    outs[idx] = _decode_console(_read_zip_member(zf, info, max_file, budget))
        if not ins:
            return None, "压缩包中没有找到 .in / .input 测试数据文件"
        cases = []
        for idx in sorted(ins.keys()):
            if idx not in outs:
                return None, f"测试点 {idx} 缺少对应的 .out / .ans 输出文件"
            cases.append([ins[idx], outs[idx], 1000, 256 * MB, 0])
        if not is_admin:
            if sum(c[2] for c in cases) > max_total_ms:
                return None, f"所有测试点总时限超过 {max_total_ms // 1000}s 上限"
            if any(c[3] > max_single_mem for c in cases):
                return None, f"单个测试点空间限制超过 1GB 上限"
        return cases, ""
    except zipfile.BadZipFile:
        return None, "不是有效的 zip 压缩包"
    except _ZipTooLarge as e:
        return None, str(e)
    except Exception as e:
        return None, f"解析失败：{e}"
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def import_zip_cases(pid, data_bytes, time_limit=1000, memory_limit=None, scoring="average",
                     is_admin=False):
    """把 zip 里的正式测试点【流式】写进题目目录（样例保留），不把数据读进内存。

    几十个 20MB 的测试点展开后是 1GB 级别，parse_zip 会全塞进内存（曾把服务打挂），
    这里边解压边落盘，内存占用只跟单个文件有关。

    返回 (测试点数量, 错误信息)
    """
    d = problem_dir(pid)
    p, cfg = _load_case_cfg(pid)
    if cfg is None:
        return 0, "题目测试点配置损坏"
    pdir = d / "data"
    pdir.mkdir(parents=True, exist_ok=True)
    nsample = sum(1 for t in cfg if t.get("is_sample"))
    max_file, max_total, max_count = 512 * MB, 2048 * MB, 4000
    tmpdir = Path(tempfile.mkdtemp(prefix="zipi_", dir=str(RUN_DIR)))
    try:
        zpath = tmpdir / "data.zip"
        zpath.write_bytes(data_bytes)
        del data_bytes
        with zipfile.ZipFile(zpath) as zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            if len(infos) > max_count:
                return 0, f"压缩包里文件过多（{len(infos)} 个，上限 {max_count}）"
            groups = {}
            for info in infos:
                base = Path(info.filename).name
                m = re.search(r"(\d+)", base)
                if not m:
                    continue
                idx = int(m.group(1))
                low = base.lower()
                if low.endswith(".in") or low.endswith(".input"):
                    groups.setdefault(idx, {})["in"] = info
                elif low.endswith(".out") or low.endswith(".ans") or low.endswith(".output"):
                    groups.setdefault(idx, {})["out"] = info
            if not groups:
                return 0, "压缩包中没有找到 .in / .input 测试数据文件"
            order = sorted(groups)
            for i in order:
                if "in" not in groups[i] or "out" not in groups[i]:
                    return 0, f"测试点 {i} 缺少成对的 .in / .out（或 .ans）"
            outdir = tmpdir / "cases"
            outdir.mkdir()
            total = 0
            for k, i in enumerate(order):
                for ext in ("in", "out"):
                    info = groups[i][ext]
                    written = 0
                    with zf.open(info) as src, open(outdir / f"{k}.{ext}", "wb") as dst:
                        while True:
                            chunk = src.read(1 << 20)
                            if not chunk:
                                break
                            written += len(chunk)
                            total += len(chunk)
                            if written > max_file:
                                return 0, f"单个文件超过 {max_file // MB} MB：{info.filename}"
                            if total > max_total:
                                return 0, f"解压后总量超过 {max_total // MB} MB，请拆分测试数据"
                            dst.write(chunk)
            n = len(order)
            if not is_admin and n * int(time_limit) > 60000:
                return 0, f"{n} 个测试点 × {time_limit}ms 超过 60s 总时限上限"
        # 就位：先删旧正式点，再搬新文件（同分区 rename，毫秒级）
        for f in list(pdir.iterdir()):
            mm = re.fullmatch(r"(\d+)\.(in|out)", f.name)
            if mm and int(mm.group(1)) >= nsample:
                f.unlink()
        for k in range(n):
            for ext in ("in", "out"):
                os.replace(outdir / f"{k}.{ext}", pdir / f"{nsample + k}.{ext}")
        ml = int(memory_limit or 256 * MB)
        if scoring == "custom":
            base = 100 // n
            rem = 100 - base * n
            scores = [base + (rem if i == n - 1 else 0) for i in range(n)]
        else:
            scores = [0] * n
        samples = [dict(t) for t in cfg if t.get("is_sample")][:nsample]
        new_cfg = samples + [{"seq": nsample + i, "time_limit": int(time_limit),
                              "memory_limit": ml, "score": scores[i], "is_sample": 0}
                             for i in range(n)]
        _save_case_cfg(p, new_cfg)
        _cleanup_case_files(d, nsample + n)
        return n, ""
    except zipfile.BadZipFile:
        return 0, "不是有效的 zip 压缩包"
    except Exception as e:
        return 0, f"解析失败：{e}"
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------- 评测 ----------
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


class JudgeResult:
    def __init__(self, status, score=0, runtime=0, detail=""):
        self.status, self.score, self.runtime, self.detail = status, score, runtime, detail

    def to_dict(self):
        return {"status": self.status, "score": self.score, "runtime": self.runtime, "detail": self.detail}


def _norm(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.strip().split("\n")).strip()


SB_ERR_PREFIX = "沙箱异常："


class _RunFallback:
    """无沙箱环境（Windows 开发机）下模拟 RunResult 的最小对象。"""

    def __init__(self, cp):
        self.returncode = cp.returncode
        self.stdout = cp.stdout or b""
        self.stderr = cp.stderr or b""
        self.anomalies = []
        self.elapsed = 0.0
        self.extra = {}
        self.truncated = False


# 全局并发闸门：同时最多跑「核数一半」个容器。
# 单份提交内部已经按测试点并行，多份提交同时进来时靠它兜住，避免把 VM 拖垮
# （并发过高会撞 RLIMIT_NPROC / 内存，表现为 bwrap 报 Resource temporarily unavailable）。
_SB_SLOTS = threading.BoundedSemaphore(max(1, min(16, (os.cpu_count() or 2) // 2)))


def _sb_run(cmd, *, workdir, stdin_data=b"", timeout=10.0, mem_bytes=0,
            writable=False, cpu_seconds=15, job=None, phase="run", monitor=True):
    """统一执行入口：编译与运行都走沙箱。

    沙箱可用（Linux + bubblewrap）时，命令在独立 namespace 里跑，看不到 OJ 数据、
    没有网络、没有特权；沙箱不可用（Windows 开发机 / 未安装 bwrap）时退化为
    原来的裸 subprocess，行为与旧版本一致，避免开发环境跑不起来。
    返回对象带 `.anomalies`（沙箱异常列表），命中即应判 RE。
    """
    with _SB_SLOTS:          # 排队时间不算进运行时间（见 r.elapsed）
        if _sandbox is not None:
            return _sandbox.run(cmd, workdir=workdir, stdin_data=stdin_data, timeout=timeout,
                                mem_bytes=mem_bytes, writable=writable, cpu_seconds=cpu_seconds,
                                job=job, phase=phase, monitor=monitor)
        t0 = time.time()
        r = subprocess.run(cmd, input=stdin_data if stdin_data else None,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout, cwd=str(workdir),
                           preexec_fn=_limits_preexec(mem_bytes))
        out = _RunFallback(r)
        out.elapsed = time.time() - t0
        return out


def sandbox_info():
    """评测沙箱状态（管理面板展示用）。"""
    if _sandbox is None:
        return {"enabled": False, "backend": "模块缺失", "bwrap": ""}
    return dict(_sandbox.info())


def sandbox_selftest():
    """跑一次沙箱自检：能否编译/运行，且看不到宿主 OJ 数据。"""
    if _sandbox is None:
        return {"ok": False, "err": "沙箱模块缺失", "enabled": False, "backend": "缺失"}
    guard = [str(DB_PATH), str(PROBLEMS_DIR), str(USERS_DIR),
             str(BASE / "oj_server.py"), str(BASE / "oj_core.py")]
    return _sandbox.selftest(forbidden=guard)


def sandbox_anomalies(limit=20):
    """最近的沙箱异常记录（管理面板展示用）。"""
    if _sandbox is None:
        return []
    return _sandbox.read_anomalies(limit=limit)


def sandbox_bench(rounds=10):
    """测量容器启动开销，用于确认「每题重建沙箱」的成本。"""
    if _sandbox is None:
        return {"rounds": 0, "avg_ms": 0, "min_ms": 0, "max_ms": 0}
    return _sandbox.bench(rounds=rounds)


def _sandbox_session_end(job, workdir):
    """整题评测结束后收尾：清理残留进程并确认沙箱可继续使用。"""
    if _sandbox is None or not getattr(_sandbox, "ENABLED", False):
        return {"ms": 0, "killed": [], "anomalies": []}
    try:
        return _sandbox.session_end(job, workdir)
    except Exception as e:
        return {"ms": 0, "killed": [], "anomalies": [
            _sandbox.log_anomaly("reset_failed", job, "reset", str(e))]}


def _sandbox_reject(anomalies):
    """把沙箱异常转成 RE 结果（detail 为纯文本，结果页直接展示）。"""
    labels = []
    for a in anomalies:
        lb = (a or {}).get("label") or (a or {}).get("kind") or "未知异常"
        if lb not in labels:
            labels.append(lb)
    text = (SB_ERR_PREFIX + "、".join(labels) +
            "。本次评测已判为 RE，异常已记录到 data/sandbox_anomalies.log，"
            "请联系管理员复核（非你的代码问题）。")
    return JudgeResult("RE", 0, 0, text)


_SIG_NOTES = {
    4: "非法指令（SIGILL）",
    6: "进程中止（SIGABRT，常见于 std::bad_alloc / assert 失败）",
    8: "算术异常（SIGFPE，如除以 0）",
    9: "进程被强制终止（SIGKILL）",
    11: "段错误（SIGSEGV，常见于数组越界 / 空指针 / 递归爆栈）",
    25: "写入文件超过大小限制（SIGXFSZ）",
}


def _rc_note(rc):
    """把退出码翻译成选手能看懂的一句话（RE 时展示）。"""
    try:
        rc = int(rc)
    except (TypeError, ValueError):
        return ""
    sig = -rc if rc < 0 else (rc - 128 if rc > 128 else 0)
    if sig and sig in _SIG_NOTES:
        return "程序异常终止：" + _SIG_NOTES[sig]
    if sig:
        return "程序被信号 %d 终止" % sig
    if rc:
        return "程序以非零退出码 %d 结束" % rc
    return ""


def _mle_text(peak=0, limit=0):
    """MLE 的展示文案。"""
    text = "内存超限（MLE）"
    if limit:
        text += "：题目内存限制 %d MB" % int(limit / MB)
    if peak:
        text += "，实际峰值约 %d MB" % int(peak / MB)
    return text + "。请检查数组/容器是否开得过大、递归是否过深、是否读入了超大数据。"


def compile_code(lang, code, workdir, job=None):
    if lang == "python3":
        src = workdir / "main.py"
        src.write_text(code, encoding="utf-8")
        return True, "", [PY_EXE, str(src)]
    if lang == "cpp14":
        src, exe = workdir / "main.cpp", workdir / "main.exe"
        src.write_text(code, encoding="utf-8")
        cmd = [CPP_COMPILER, "-std=c++14", "-O2", "-o", str(exe), str(src)]
    elif lang == "plusc":
        src, exe = workdir / "main.cqq", workdir / "main.exe"
        src.write_text(code, encoding="utf-8")
        cmd = [CQQ_COMPILER, "-DONLINE_JUDGE=hywoi", "-O2", "-w", "-o", str(exe), str(src)]
    else:
        return False, "未知语言", []
    try:
        # 编译也在沙箱里做：只挂题目工作目录（可写）+ 只读系统路径，无网络、无特权
        r = _sb_run(cmd, workdir=workdir, timeout=30, writable=True, cpu_seconds=30,
                    job=job, phase="compile", monitor=False)
        if getattr(r, "anomalies", None):
            return False, SB_ERR_PREFIX + "、".join(
                a.get("label", a.get("kind", "")) for a in r.anomalies), []
        if r.returncode != 0:
            return False, _decode_console(r.stderr + r.stdout)[:2000], []
        if not exe.exists():
            return False, "编译未生成可执行文件", []
        return True, "", [str(exe)]
    except subprocess.TimeoutExpired:
        return False, "编译超时", []
    except FileNotFoundError:
        return False, "编译器不存在，请检查配置", []
    except Exception as e:
        return False, str(e), []


def _limits_preexec(mem_bytes):
    """Linux 下给评测子进程加资源硬限制，防止恶意提交耗尽 VM 资源。"""
    if os.name != "posix":
        return None
    import resource

    def set_limits():
        mem = max(64 * MB, min(int(mem_bytes or 0) or (256 * MB), 4 * GB))
        try:
            resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
        except (ValueError, OSError):
            pass
        try:
            resource.setrlimit(resource.RLIMIT_CPU, (10, 11))
        except (ValueError, OSError):
            pass
        try:
            resource.setrlimit(resource.RLIMIT_NPROC, (64, 64))
        except (ValueError, OSError):
            pass
        try:
            resource.setrlimit(resource.RLIMIT_FSIZE, (16 * MB, 16 * MB))
        except (ValueError, OSError):
            pass
    return set_limits


# ---------- 强制停止评测 ----------
_JUDGE_CANCEL = set()
_JUDGE_CANCEL_LOCK = threading.Lock()

STATUS_LABELS = {"AC": "AC", "WA": "WA", "TLE": "TLE", "OLE": "OLE", "MLE": "MLE",
                 "CE": "CE", "RE": "RE", "PENDING": "评测中", "CANCELLED": "已中止",
                 "PAUSED": "已暂停"}


def status_text(st):
    return STATUS_LABELS.get(st or "", st or "")


def cancel_judge(sid):
    """中止某个提交的评测：标记 + 杀掉它正在跑的容器，返回杀掉的进程组数。"""
    sid = int(sid or 0)
    if sid <= 0:
        return 0
    with _JUDGE_CANCEL_LOCK:
        _JUDGE_CANCEL.add(sid)
    return _sandbox.kill_jobs(sid) if _sandbox is not None else 0


def cancel_all_judges():
    """中止所有正在跑的评测（先标记全部活跃提交，再杀全部容器）。"""
    active = _sandbox.active_jobs() if _sandbox is not None else {}
    with _JUDGE_CANCEL_LOCK:
        _JUDGE_CANCEL.update(int(k) for k in active)
    return _sandbox.kill_jobs(None) if _sandbox is not None else 0


def judge_cancelled(sid):
    with _JUDGE_CANCEL_LOCK:
        return int(sid or 0) in _JUDGE_CANCEL


def clear_judge_cancel(sid):
    with _JUDGE_CANCEL_LOCK:
        _JUDGE_CANCEL.discard(int(sid or 0))


def running_judges():
    if _sandbox is None:
        return {}
    return _sandbox.active_jobs()


def fail_stale_pending():
    """服务启动时把上次停机时卡在「评测中」的提交标记为已中止。

    评测是同步跑的，进程一重启这些记录就永远不会再更新，界面上会一直转圈。
    """
    conn = db()
    n = conn.execute("SELECT COUNT(*) FROM submissions WHERE status='PENDING'").fetchone()[0]
    if n:
        conn.execute("UPDATE submissions SET status='CANCELLED', detail=? WHERE status='PENDING'",
                     ("评测进程随服务重启中断（不是代码问题），请重新提交。",))
        conn.commit()
    conn.close()
    return n


# ===================== 数据快照导入（整体覆写 data/） =====================
# 管理面板「数据导入」用：上传一份 .zip 快照（data/oj.db + data/problems/ + data/users/，
# 即「导出数据」得到的同款包），解压并校验通过后，整个 data/ 目录被直接换掉——
# 数据库、题目数据、用户目录一次到位，旧数据整体移到 data_backup_<时间> 备份。
# 导入期间 IMPORT_FLAG 置位，服务端会临时挡掉其它请求，避免读到半套数据。
IMPORT_FLAG = threading.Event()
IMPORT_MAX_UNZIP = int(os.environ.get("HYWOJ_IMPORT_MAX_GB", "20") or 20) * GB   # 解压后总量上限
IMPORT_MAX_FILES = int(os.environ.get("HYWOJ_IMPORT_MAX_FILES", "300000") or 300000)
IMPORT_REQUIRED_TABLES = ("users", "problems", "submissions")
IMPORT_KEEP_BACKUPS = 1          # 保留几份旧的 data_backup_*（0 = 不保留）


def _import_relname(name):
    """zip 成员名 → 规范化相对路径；绝对路径 / 盘符 / 上跳 / NUL 一律拒绝（返回 None）。"""
    raw = (name or "").replace("\\", "/")
    if not raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        return None
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." or "\x00" in p for p in parts):
        return None
    return "/".join(parts)


def _import_members(infos):
    """挑出快照包里的数据文件，返回 [(zipinfo, 相对 data/ 的路径)]。

    兼容两种打包习惯：包里带 data/ 前缀（本项目的导出包），或直接把
    oj.db / problems / users 放在压缩包根目录。
    """
    rels = []
    for info in infos:
        rel = _import_relname(info.filename)
        if rel:
            rels.append((info, rel))
    prefix = None
    for _, rel in rels:
        if rel == "oj.db":
            prefix = ""
            break
        if rel.endswith("/oj.db"):
            prefix = rel[: -len("oj.db")]
            break
    if prefix is None:
        raise ValueError("压缩包里没有 oj.db，不像是本站导出的数据快照包")
    members, skipped = [], []
    for info, rel in rels:
        if prefix:
            if not rel.startswith(prefix):
                continue                      # 前缀外的内容（如 README、外层目录名）忽略
            rel = rel[len(prefix):]
        if not rel:
            continue
        top = rel.split("/")[0]
        if rel.count("/") <= 1 and (top in ("run", "static", "__pycache__") or top.endswith(".py")):
            skipped.append(rel)               # 代码/评测临时目录不属于数据
            continue
        members.append((info, rel))
    return members, skipped


def _validate_snapshot_db(db_file):
    """校验包内数据库：完整性 + 关键表是否齐全。返回各表行数。"""
    conn = sqlite3.connect(str(db_file))
    try:
        try:
            row = conn.execute("PRAGMA quick_check").fetchone()
        except sqlite3.DatabaseError as e:
            raise ValueError(f"包内 oj.db 无法读取：{e}")
        if not row or str(row[0]).lower() != "ok":
            raise ValueError(f"包内 oj.db 完整性校验失败：{row[0] if row else '无返回'}")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = [t for t in IMPORT_REQUIRED_TABLES if t not in tables]
        if missing:
            raise ValueError("包内 oj.db 缺少关键表：" + "、".join(missing))
        counts = {}
        for t in ("users", "problems", "submissions", "problem_lists", "tickets",
                  "discussions", "articles", "contests"):
            if t in tables:
                try:
                    counts[t] = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                except sqlite3.DatabaseError:
                    counts[t] = -1
        return counts
    finally:
        conn.close()


def _reset_caches_after_import():
    """换库之后把进程内的短缓存清掉，否则封禁/咕值等还按旧库算。"""
    global _GUZHI_REFRESH_TS
    _BANNED_CACHE.update({"ts": 0.0, "uids": frozenset()})
    _IP_BAN_CACHE.update({"ts": 0.0, "ips": frozenset()})
    _GUZHI_REFRESH_TS = 0
    fail_stale_pending()          # 快照里若有「评测中」的提交，这次导入后永远不会再跑


def import_data_package(zip_path, progress=None):
    """用快照 zip 整体覆写 data/。成功返回统计 dict，失败抛 ValueError 且不动现有数据。

    progress(pct, text) 可选，用于管理面板显示进度。整个过程中只会出现两种状态：
    旧数据完好，或者新数据完好；中途失败会回滚到旧目录。
    """
    def say(pct, text):
        if progress:
            try:
                progress(int(pct), str(text))
            except Exception:
                pass

    zpath = Path(zip_path)
    if not zpath.exists() or zpath.stat().st_size <= 0:
        raise ValueError("没有收到有效的压缩包")
    ts = time.strftime("%Y%m%d_%H%M%S")
    staging_root = BASE / (".import_" + ts)
    staging = staging_root / "data"
    backup = BASE / ("data_backup_" + ts)
    say(2, "读取压缩包…")
    try:
        zf = zipfile.ZipFile(zpath)
    except zipfile.BadZipFile:
        raise ValueError("压缩包已损坏或不是 zip 格式（请上传导出的 .zip 原件）")
    try:
        members, skipped = _import_members(zf.infolist())
        if not members:
            raise ValueError("压缩包里没有任何数据文件")
        total = sum(i.file_size for i, _ in members)
        if total > IMPORT_MAX_UNZIP:
            raise ValueError(f"解压后约 {total / GB:.2f} GB，超过上限 {IMPORT_MAX_UNZIP / GB:.0f} GB")
        if len(members) > IMPORT_MAX_FILES:
            raise ValueError(f"文件数 {len(members)} 超过上限 {IMPORT_MAX_FILES}")
        say(4, f"解压 {len(members)} 个文件（{total / 1048576:.0f} MB）…")
        staging.mkdir(parents=True, exist_ok=True)
        got = 0
        for idx, (info, rel) in enumerate(members, 1):
            target = staging / rel
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
            got += info.file_size
            if idx == len(members) or idx % 25 == 0:
                say(4 + 66 * (got / total if total else 1), f"解压中 {idx}/{len(members)}")
    except Exception:
        shutil.rmtree(staging_root, ignore_errors=True)
        raise
    finally:
        zf.close()

    try:
        say(72, "校验包内数据库…")
        db_file = staging / "oj.db"
        if not db_file.is_file():
            raise ValueError("压缩包里缺少 oj.db")
        counts = _validate_snapshot_db(db_file)
        if not (staging / "problems").exists():
            raise ValueError("压缩包里缺少 problems/ 目录（题目与测试数据）")
        say(80, "替换现有数据…")
        moved = False
        if DATA.exists():
            try:
                os.replace(str(DATA), str(backup))
            except OSError as e:
                raise ValueError(f"旧数据无法移走（可能有进程占用）：{e}")
            moved = True
        try:
            os.replace(str(staging), str(DATA))
        except OSError as e:
            if moved:
                try:
                    os.replace(str(backup), str(DATA))   # 回滚，保持旧数据可用
                except OSError:
                    pass
            raise ValueError(f"新数据替换失败，已回滚：{e}")
        say(92, "清理缓存…")
        try:                # 数据已经换好，缓存清理失败不该把这次导入报成失败
            _reset_caches_after_import()
        except Exception as e:
            print("[warn] 导入后清理缓存失败:", e)
        try:                                   # 只保留最近 N 份备份
            olds = sorted([p for p in BASE.glob("data_backup_*") if p.is_dir()])
            for old in olds[: max(0, len(olds) - IMPORT_KEEP_BACKUPS)]:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            pass
        shutil.rmtree(staging_root, ignore_errors=True)
        try:
            zip_mb = zpath.stat().st_size / 1048576
        except OSError:
            zip_mb = 0
        say(100, "导入完成")
        return {"counts": counts, "files": len(members), "skipped": skipped,
                "unzip_mb": total / 1048576, "zip_mb": zip_mb,
                "backup": str(backup) if moved else ""}
    except Exception:
        shutil.rmtree(staging_root, ignore_errors=True)
        raise


def judge_workers():
    """并行评测的 worker 数：默认取系统核数的一半（至少 1、最多 8）。

    单位是**测试点**而不是整份提交：同一份代码的不同测试点会被分到不同 worker，
    各自在独立的沙箱容器里跑，互不影响。可用 HYWOJ_JUDGE_WORKERS 覆盖。
    """
    env = os.environ.get("HYWOJ_JUDGE_WORKERS", "").strip()
    if env.isdigit() and int(env) > 0:
        return max(1, min(32, int(env)))
    try:
        n = os.cpu_count() or 2
    except Exception:
        n = 2
    return max(1, min(8, n // 2))


def judge(code, lang, cases, scoring="average", job=None):
    """评测一份代码。

    job 用于沙箱异常取证：{"sid": 提交号, "uid": 用户 id, "username": 用户名}。
    沙箱出任何问题（提权尝试、多进程、容器被终止、启动失败、残留进程）都直接判 RE，
    异常写进 data/sandbox_anomalies.log。
    """
    job = dict(job or {})
    job["lang"] = job.get("lang") or lang
    _sid = int(job.get("sid") or 0)
    if _sid and judge_cancelled(_sid):
        clear_judge_cancel(_sid)
        return JudgeResult("CANCELLED", 0, 0, "本次评测已被管理员中止。")
    # 代码安全检查：命中禁止项直接 CE，不编译不运行
    safe, reason = check_code_safety(code, lang)
    if not safe:
        return JudgeResult("CE", 0, 0, reason)
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix="judge_", dir=str(RUN_DIR)))
    try:
        ok, msg, run_cmd = compile_code(lang, code, workdir, job=job)
        if not ok:
            # 编译信息里不暴露服务器绝对路径
            # 编译期间被管理员强制停止：编译进程是被我们杀的，不能误判成 CE
            if _sid and judge_cancelled(_sid):
                return JudgeResult("CANCELLED", 0, 0, "本次评测已被管理员中止。")
            msg = str(msg).replace(str(workdir) + os.sep, "").replace(str(workdir), "")
            if msg.startswith(SB_ERR_PREFIX):
                return JudgeResult("RE", 0, 0, msg)   # 沙箱本身出问题 → RE，不是选手的锅
            return JudgeResult("CE", 0, 0, msg)
        if _sid and judge_cancelled(_sid):
            return JudgeResult("CANCELLED", 0, 0, "本次评测已被管理员中止。")
        total_score, max_score, total_runtime = 0, 0, 0
        workers = min(judge_workers(), max(1, len(cases)))
        cancel = threading.Event()
        stop = {}
        stop_lock = threading.Lock()

        def _abort(res):
            """沙箱异常 / OLE：记录首个结论并让还没开始的测试点直接跳过。"""
            with stop_lock:
                stop.setdefault("result", res)
            cancel.set()

        def _load(v):
            """用例内容可能是字符串、bytes 或文件路径（大测试数据惰性读盘）。"""
            if isinstance(v, bytes):
                return v.decode("utf-8", "replace")
            if isinstance(v, str):
                return v
            try:
                return Path(v).read_text(encoding="utf-8", errors="replace")
            except OSError:
                return ""

        def run_one(idx, case):
            """跑单个测试点：每次都是**全新容器**，容器退出即等价于沙箱重启。"""
            if cancel.is_set() or (_sid and judge_cancelled(_sid)):
                return {"case": idx, "status": "SKIP", "score": 0, "runtime": 0}
            stdin_data = _load(case[0])
            expected = _load(case[1])
            tl = int(case[2]) if len(case) > 2 and case[2] else 1000
            mem = int(case[3]) if len(case) > 3 and case[3] else 256 * MB
            sc = int(case[4]) if len(case) > 4 and case[4] else 0
            # 墙钟上限放宽到 1.5 倍 + 0.5s：并行评测时容器启动与 CPU 抢占会让 wall time
            # 被拉长，真正的 TLE 判定交给 CPU 时间，这里只兜住死循环。
            wall_limit = max(0.5, tl / 1000.0 * 1.5 + 0.5)
            start = time.time()
            try:
                r = _sb_run(run_cmd, workdir=workdir, stdin_data=stdin_data.encode("utf-8"),
                            timeout=wall_limit, mem_bytes=mem,
                            cpu_seconds=int(wall_limit) + 2, job=job, phase="run")
                if _sid and judge_cancelled(_sid):
                    # 被管理员强制停止：容器是被我们杀的，不当作沙箱异常
                    _abort(JudgeResult("CANCELLED", 0, 0, "本次评测已被管理员中止。"))
                    return {"case": idx, "status": "CANCELLED", "score": 0, "runtime": 0}
                if getattr(r, "anomalies", None):
                    _abort(_sandbox_reject(r.anomalies))       # 沙箱异常 → 整份判 RE
                    return {"case": idx, "status": "RE", "score": 0, "runtime": 0}
                if getattr(r, "truncated", False):
                    # 只看 stdout：超过 128MB 判 OLE（不是 RE），stderr 不计
                    _abort(JudgeResult("OLE", 0, 0,
                                       "输出超过 128MB 上限（stdout），判为 OLE。"
                                       "请检查是否有死循环输出或调试打印。"))
                    return {"case": idx, "status": "OLE", "score": 0, "runtime": 0}
                # 运行时间用**CPU 时间**（utime+stime）：并行评测抢 CPU 只会拉长 wall time，
                # 不该因此把正确程序判 TLE。CPU 时间采不到（极短程序）时退回墙钟。
                cpu_ms = int(getattr(r, "cpu_ms", 0) or 0)
                wall_ms = int(float(getattr(r, "elapsed", 0) or 0) * 1000)
                elapsed = cpu_ms if cpu_ms >= 5 else (wall_ms or int((time.time() - start) * 1000))
                mem_peak = int(getattr(r, "memory_peak", 0) or 0)
                if getattr(r, "memory_exceeded", False) or (
                        r.returncode != 0 and mem_peak and mem_peak >= mem * 0.85):
                    # 内存超限：看门狗已杀掉进程，或退出异常且峰值内存逼近限制
                    _abort(JudgeResult("MLE", 0, 0, _mle_text(mem_peak, mem)))
                    return {"case": idx, "status": "MLE", "score": 0, "runtime": elapsed,
                            "memory": mem_peak}
                if cpu_ms and cpu_ms > tl:
                    return {"case": idx, "status": "TLE", "score": 0, "runtime": cpu_ms}
                if r.returncode != 0:
                    err_txt = _decode_console(r.stderr or b"").strip()[:800]
                    note = _rc_note(r.returncode)
                    if note:
                        err_txt = (err_txt + "\n" + note).strip() if err_txt else note
                    return {"case": idx, "status": "RE", "score": 0, "runtime": elapsed,
                            "returncode": r.returncode, "stderr": err_txt}
                out = _decode_console(r.stdout)
                if _norm(out) == _norm(expected):
                    return {"case": idx, "status": "AC", "score": sc, "runtime": elapsed}
                return {"case": idx, "status": "WA", "score": 0, "runtime": elapsed,
                        "got": out[:300], "expected": expected[:300]}
            except subprocess.TimeoutExpired as e:
                if _sid and judge_cancelled(_sid):
                    _abort(JudgeResult("CANCELLED", 0, 0, "本次评测已被管理员中止。"))
                    return {"case": idx, "status": "CANCELLED", "score": 0, "runtime": 0}
                if getattr(e, "memory_exceeded", False):
                    _abort(JudgeResult("MLE", 0, 0,
                                       _mle_text(getattr(e, "memory_peak", 0), mem)))
                    return {"case": idx, "status": "MLE", "score": 0, "runtime": tl}
                if getattr(e, "anomalies", None):
                    _abort(_sandbox_reject(e.anomalies))
                cpu_ms = int(getattr(e, "cpu_ms", 0) or 0)
                return {"case": idx, "status": "TLE", "score": 0, "runtime": cpu_ms or tl}
            except Exception as e:
                return {"case": idx, "status": "RE", "score": 0, "runtime": 0, "error": str(e)}

        if workers <= 1 or len(cases) <= 1:
            results = [run_one(i, c) for i, c in enumerate(cases, 1)]
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers,
                                                       thread_name_prefix="judge") as ex:
                futs = [ex.submit(run_one, i, c) for i, c in enumerate(cases, 1)]
                results = [f.result() for f in futs]
        if stop.get("result") is not None:
            # 沙箱出问题 / 被中止时仍走一次收尾，把残留清掉再返回
            _sandbox_session_end(job, workdir)
            return stop["result"]
        # 整题评完：重启式收尾（清理残留 + 核验），免得影响下一份提交
        rep = _sandbox_session_end(job, workdir)
        if rep.get("anomalies"):
            return _sandbox_reject(rep["anomalies"])
        results = [x for x in results if x.get("status") != "SKIP"] or results
        total_runtime = max([int(x.get("runtime") or 0) for x in results] or [0])
        max_score = sum(int(x.get("score") or 0) for x in results)
        total_score = sum(int(x["score"]) for x in results if x["status"] == "AC")
        # 总状态取第一个非 AC 的测试点（按测试点顺序，保证结果稳定可复现）
        if any(x["status"] != "AC" for x in results):
            status = next(x for x in results if x["status"] != "AC")["status"]
        else:
            status = "AC"
        if scoring == "average" and max_score == 0:
            passed = sum(1 for x in results if x["status"] == "AC")
            total_score = int(100 * passed / len(results)) if results else 0
            max_score = 100
        detail = json.dumps({"results": results, "max_score": max_score}, ensure_ascii=False)
        return JudgeResult(status, total_score, total_runtime, detail)
    finally:
        if _sid:
            clear_judge_cancel(_sid)
        shutil.rmtree(workdir, ignore_errors=True)


# ---------- Markdown 渲染（洛谷风格）----------
def _esc(s):
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _safe_url(u):
    """只允许 http/https/mailto/相对链接，挡掉 javascript: / data: 之类的 XSS 载体。"""
    u = (u or "").strip()
    probe = re.sub(r"[\s\x00-\x1f]", "", u).lower()
    if probe.startswith(("javascript:", "vbscript:", "data:", "file:")):
        return "#"
    return u


def _link_html(text, url):
    return ('<a href="%s" rel="nofollow noopener" target="_blank">%s</a>'
            % (_safe_url(url), text))


# Markdown 内联图片：允许 http/https/相对路径，以及栅格图的 base64 data URI。
# 不允许 svg+xml（可内嵌脚本）、javascript/data 非图片等 XSS 载体；单张上限按 data URI 字符数算。
MAX_MD_IMAGE_CHARS = 2_000_000
_MD_IMG_DATA_RE = re.compile(
    r"^data:image/(?:png|jpe?g|gif|webp);base64,([A-Za-z0-9+/=]+)$", re.I)


def _safe_img_url(u):
    """给 Markdown 图片用的 URL 白名单；不安全就返回空串。"""
    u = (u or "").strip()
    probe = re.sub(r"[\s\x00-\x1f]", "", u).lower()
    if probe.startswith(("javascript:", "vbscript:", "file:")):
        return ""
    if probe.startswith("data:"):
        m = _MD_IMG_DATA_RE.match(re.sub(r"\s", "", u))
        if not m or len(m.group(1)) > MAX_MD_IMAGE_CHARS:
            return ""
        return u
    safe = _safe_url(u)
    return "" if safe == "#" and u != "#" else safe


def _img_html(alt, url):
    u = (url or "").strip()
    if u.lower().startswith("data:image/") and len(u) > MAX_MD_IMAGE_CHARS:
        return '<span class="md-img-blocked">[图片过大，已省略]</span>'
    src = _safe_img_url(u)
    if not src:
        return '<span class="md-img-blocked">[图片已屏蔽]</span>'
    return ('<img class="md-img" src="%s" alt="%s" loading="lazy">'
            % (src, alt))


def _inline_md(s):
    """行内格式：先整体 HTML 转义（公式也不例外），再做 Markdown 替换。

    实现上用「占位符」把行内代码与公式先藏起来，再处理加粗/斜体/链接，最后还原：
      * 公式里的 `<` `&` 不会变成标签（防 XSS）；
      * `**$x^2$**`、`**$$\\frac{a}{b}$$**`、`` `$x$` `` 这些嵌套都不会被拆坏。
    """
    p = _esc(s)
    slots = []

    def _stash(html):
        slots.append(html)
        return "\x00%d\x00" % (len(slots) - 1)

    # 1) 行内代码先占位：里面不解析 Markdown，也不解析公式
    p = re.sub(r"`([^`\n]+)`", lambda m: _stash("<code>%s</code>" % m.group(1)), p)
    # 2) 公式占位：$$...$$ 必须优先于 $...$，否则会只吃掉中间一半、两侧留下孤立的 $
    p = re.sub(r"\$\$(.+?)\$\$",
               lambda m: _stash('<span class="math-inline math-display">$$%s$$</span>' % m.group(1)), p)
    p = re.sub(r"\$([^$\n]+?)\$",
               lambda m: _stash('<span class="math-inline">$%s$</span>' % m.group(1)), p)
    # 3) 普通 Markdown
    p = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", p)
    p = re.sub(r"~~(.+?)~~", r"<del>\1</del>", p)
    p = re.sub(r"(?<![\w*])\*([^*\n]+?)\*(?![\w*])", r"<em>\1</em>", p)
    # 图片必须在链接之前处理：![alt](url) 否则会被拆成「!」+ 普通链接
    p = re.sub(r"!\[([^\]\n]*)\]\(([^)\s]+)\)",
               lambda m: _stash(_img_html(m.group(1), m.group(2))), p)
    p = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)",
               lambda m: _link_html(m.group(1), m.group(2)), p)
    # 4) 还原占位符
    for _ in range(3):        # 允许公式里再套行内代码之类的一层套一层
        p = re.sub(r"\x00(\d+)\x00", lambda m: slots[int(m.group(1))], p)
    return p


def _norm_text(s):
    """统一换行并压缩多余空行（浏览器 textarea 常产生 \\r\\r\\n）"""
    if not s:
        return ""
    s = str(s).replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"\n{3,}", "\n\n", s)


# ---------- cqq / C 系代码块高亮（复刻半屏 IDE 的 material-darker 配色）----------
# 在 Markdown 里写 ```cqq / ```cpp 等，渲染为带行号、语言标签和复制按钮的高亮代码框，
# 配色与 token 分类对齐站内 CodeMirror(material-darker) 主题。
CODE_LANGS = {
    "cqq": "++C (cqq)", "plusc": "++C (cqq)", "++c": "++C (cqq)",
    "cpp": "C++", "cpp14": "C++14", "c++": "C++", "cc": "C++",
    "c": "C", "h": "C/C++ Header", "hpp": "C++ Header",
    "python": "Python", "python3": "Python 3", "py": "Python",
    "py3": "Python 3", "python2": "Python 2",
}

# 有专用词法高亮器的语言族
PY_LANGS = {"python", "python3", "py", "py3", "python2"}
C_LANGS = set(CODE_LANGS) - PY_LANGS
# 纯文本类标注不走 IDE 风格代码框（样例输出、说明文字等保持普通 <pre>）
PLAIN_CODE_LANGS = {"text", "txt", "plain", "plaintext", "output", "console",
                    "none", "md", "markdown"}

_C_KW = set("""alignas alignof and and_eq asm auto bitand bitor break case catch
class compl concept const consteval constexpr constinit const_cast continue co_await
co_return co_yield decltype default delete do dynamic_cast else enum explicit export
extern for friend goto if inline mutable namespace new noexcept not not_eq operator
or or_eq private protected public register reinterpret_cast requires return static
static_assert static_cast struct switch template this thread_local throw try typedef
typeid typename union using virtual volatile while xor xor_eq""".split())

_C_TYPE = set("""bool char char8_t char16_t char32_t double float int long short signed
unsigned void wchar_t size_t ptrdiff_t nullptr_t string wstring string_view vector
array deque list queue stack map set unordered_map unordered_set pair tuple bitset
optional variant function shared_ptr unique_ptr weak_ptr complex initializer_list""".split())

_C_ATOM = {"true", "false", "nullptr", "NULL", "EOF", "INF", "NAN"}
_C_BUILTIN = set("""std cin cout cerr clog endl printf scanf sprintf fprintf puts gets
fgets fopen fclose malloc free memset memcpy strlen strcmp strcpy ios tie max min abs
swap sort lower_bound upper_bound sqrt pow floor ceil exit assert clock rand srand""".split())


def _hl_span(cls, text):
    if not text:
        return ""
    e = _esc(text)
    return f'<span class="{cls}">{e}</span>' if cls else e


def _hl_c_line(line, in_block):
    """高亮一行 C 系代码，返回 (html, 是否仍在块注释中)。"""
    out = []
    pos, n = 0, len(line)
    if in_block:
        end = line.find("*/")
        if end == -1:
            return _hl_span("cm-comment", line), True
        out.append(_hl_span("cm-comment", line[:end + 2]))
        pos = end + 2
    # 行首预处理指令整行 meta 色（放在注释续行处理之后）
    if not line[:pos].strip():
        m0 = re.match(r"^([ \t]*)(#[^\n]*)$", line[pos:])
        if m0:
            out.append(_esc(m0.group(1)))
            out.append(_hl_span("cm-meta", m0.group(2)))
            return "".join(out), False
    while pos < n:
        c = line[pos]
        rest = line[pos:]
        if rest.startswith("/*"):
            end = line.find("*/", pos + 2)
            if end == -1:
                out.append(_hl_span("cm-comment", line[pos:]))
                return "".join(out), True
            out.append(_hl_span("cm-comment", line[pos:end + 2]))
            pos = end + 2
            continue
        if rest.startswith("//"):
            out.append(_hl_span("cm-comment", line[pos:]))
            pos = n
            continue
        if c in ('"', "'"):
            q, j = c, pos + 1
            while j < n:
                if line[j] == "\\":
                    j += 2
                    continue
                if line[j] == q:
                    j += 1
                    break
                j += 1
            out.append(_hl_span("cm-string", line[pos:j]))
            pos = j
            continue
        if c.isdigit():
            mm = re.match(r"0[xX][0-9a-fA-F]+[uUlL]*|\d+\.?\d*(?:[eE][+-]?\d+)?[uUlLfF]*", rest)
            if mm:
                out.append(_hl_span("cm-number", mm.group(0)))
                pos += len(mm.group(0))
                continue
        mm = re.match(r"[A-Za-z_]\w*", rest)
        if mm:
            w = mm.group(0)
            after = line[pos + len(w):]
            if w in _C_KW:
                cls = "cm-keyword"
            elif w in _C_ATOM:
                cls = "cm-atom"
            elif w in _C_TYPE:
                cls = "cm-type"
            elif w in _C_BUILTIN:
                cls = "cm-builtin"
            elif re.match(r"\s*\(", after):
                cls = "cm-def"
            else:
                cls = ""
            out.append(_hl_span(cls, w))
            pos += len(w)
            continue
        if c in "+-*/%=!<>&|^~?:":
            out.append(_hl_span("cm-operator", c))
            pos += 1
            continue
        out.append(_esc(c))
        pos += 1
    return "".join(out), False


# ---------- Python 词法高亮（同样复用 material-darker token 配色）----------
_PY_KW = set("""and as assert async await break class continue def del elif else except
finally for from global if import in is lambda nonlocal not or pass raise return try
while with yield match case""".split())

_PY_ATOM = {"True", "False", "None", "self", "cls", "NotImplemented", "Ellipsis"}

_PY_BUILTIN = set("""print input len range int str float list dict set tuple bool bytes
bytearray complex frozenset sum max min abs sorted map filter enumerate zip open type
isinstance issubclass super round any all chr ord pow divmod reversed slice format repr
hash id iter next vars dir getattr setattr hasattr delattr callable bin hex oct
staticmethod classmethod property object memoryview breakpoint eval exec compile
globals locals help ascii __import__""".split())

_PY_MODULE = set("""sys os math re itertools collections functools heapq bisect random
string datetime time json numpy pandas typing argparse pathlib decimal fractions
statistics operator copy io queue threading subprocess pickle csv hashlib""".split())

_PY_STR_RE = re.compile(r"(?i)(?:[rubf]{1,2})?(\"\"\"|'''|\"|')")
_PY_NUM_RE = re.compile(
    r"0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|"
    r"(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d[\d_]*)?[jJ]?")
_PY_ID_RE = re.compile(r"[A-Za-z_]\w*")
_PY_DEC_RE = re.compile(r"@[A-Za-z_][\w.]*")


def _hl_py_line(line, triple):
    """高亮一行 Python 代码，返回 (html, 三引号字符串状态)。"""
    out = []
    pos, n = 0, len(line)
    # 续行三引号字符串（docstring / 多行字符串）
    if triple:
        end = line.find(triple)
        if end == -1:
            return _hl_span("cm-string", line), triple
        out.append(_hl_span("cm-string", line[:end + 3]))
        pos = end + 3
    while pos < n:
        c = line[pos]
        rest = line[pos:]
        if c == "#":
            out.append(_hl_span("cm-comment", line[pos:]))
            pos = n
            continue
        if c == "@":
            m = _PY_DEC_RE.match(rest)
            if m:
                out.append(_hl_span("cm-meta", m.group(0)))
                pos += len(m.group(0))
                continue
        m = _PY_STR_RE.match(rest)
        if m:
            q = m.group(1)
            j = pos + m.end()
            if len(q) == 3:
                end = line.find(q, j)
                if end == -1:
                    out.append(_hl_span("cm-string", line[pos:]))
                    return "".join(out), q
                out.append(_hl_span("cm-string", line[pos:end + 3]))
                pos = end + 3
                continue
            while j < n:
                if line[j] == "\\":
                    j += 2
                    continue
                if line[j] == q:
                    j += 1
                    break
                j += 1
            out.append(_hl_span("cm-string", line[pos:j]))
            pos = j
            continue
        if c.isdigit() or (c == "." and pos + 1 < n and line[pos + 1].isdigit()):
            m = _PY_NUM_RE.match(rest)
            if m:
                out.append(_hl_span("cm-number", m.group(0)))
                pos += len(m.group(0))
                continue
        m = _PY_ID_RE.match(rest)
        if m:
            w = m.group(0)
            after = line[pos + len(w):]
            if w in _PY_KW:
                cls = "cm-keyword"
            elif w in _PY_ATOM:
                cls = "cm-atom"
            elif w in _PY_BUILTIN:
                cls = "cm-builtin"
            elif w in _PY_MODULE:
                cls = "cm-type"
            elif re.match(r"\s*\(", after):
                cls = "cm-def"
            else:
                cls = ""
            out.append(_hl_span(cls, w))
            pos += len(w)
            continue
        if c in "+-*/%=!<>&|^~?:":
            out.append(_hl_span("cm-operator", c))
            pos += 1
            continue
        out.append(_esc(c))
        pos += 1
    return "".join(out), None


def code_block_html(lang, raw):
    """把带语言标注的代码块渲染成 IDE 风格高亮代码框（行号 + 语言标签 + 复制）。

    C 系与 Python 走各自的词法高亮器；其它语言同款外观但只做 HTML 转义。
    """
    label = CODE_LANGS.get(lang, lang.upper())
    if lang in PY_LANGS:
        hl, state = _hl_py_line, None
    elif lang in C_LANGS:
        hl, state = _hl_c_line, False
    else:
        hl, state = None, None
    rows = []
    for idx, ln in enumerate(raw.split("\n"), 1):
        if hl is None:
            seg, state = _esc(ln), None
        else:
            seg, state = hl(ln, state)
        rows.append(f'<div class="cqq-line"><span class="cqq-ln">{idx}</span>'
                    f'<span class="cqq-src">{seg}</span></div>')
    return (f'<div class="cqq-block"><div class="cqq-bar">'
            f'<span class="cqq-dots"><i></i><i></i><i></i></span>'
            f'<span class="cqq-lang">{_esc(label)}</span>'
            f'<button type="button" class="cqq-copy" onclick="cqqCopy(this)">复制</button>'
            f'</div><div class="cqq-code">{"".join(rows)}</div>'
            f'<textarea class="cqq-raw" hidden>{_esc(raw)}</textarea></div>')


def text_excerpt(text, limit=20):
    """卡片摘要：去掉 Markdown 标记（尤其是图片/链接），压成一行短文本。"""
    s = _norm_text(text or "")
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "[图]", s)          # 图片不要露出 base64
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)           # 链接只留文字
    s = re.sub(r"[`*_~>#]", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:limit] + ("…" if len(s) > limit else "")


def md_render(text):
    """洛谷风格 Markdown 渲染
    支持：#标题、$$跨行块公式、::::info[标题]{open}折叠框、::cute-table、
    表格、列表、代码块、分隔线、行内公式
    """
    if not text:
        return ""
    text = _norm_text(text)
    lines = text.split("\n")
    out = []
    i = 0
    n = len(lines)

    def flush_para(para):
        if para:
            out.append("<p>" + "<br>".join(_inline_md(x.strip()) for x in para if x.strip()) + "</p>")

    while i < n:
        line = lines[i]
        stripped = line.strip()

        # 代码块 ``` 或 ```lang（cqq / cpp 等按 IDE 风格高亮）
        if stripped.startswith("```"):
            info = stripped[3:].strip().lower()
            buf = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            raw = "\n".join(buf)
            if info and info not in PLAIN_CODE_LANGS:
                out.append(code_block_html(info, raw))
            else:
                out.append("<pre><code>" + _esc(raw) + "</code></pre>")
            i += 1
            continue

        # info 折叠框 ::::info[标题]{open} ... ::::
        m = re.match(r"^:{4}info\[([^\]]*)\]\{open\}\s*$", stripped)
        if m:
            title = m.group(1)
            buf = []
            i += 1
            while i < n and not lines[i].strip().startswith("::::"):
                buf.append(lines[i])
                i += 1
            out.append('<details open class="lg-info"><summary>' + _inline_md(title) + '</summary>'
                       + md_render("\n".join(buf)) + '</details>')
            i += 1
            continue

        # 跨行块公式 $$ ... $$（含单独成行的 $$）
        if stripped.startswith("$$"):
            if stripped == "$$":
                buf = []
                i += 1
                while i < n and lines[i].strip() != "$$":
                    buf.append(lines[i])
                    i += 1
                formula = "\n".join(buf)
                i += 1
            else:
                formula = stripped.strip("$")
                i += 1
            out.append('<div class="math-block">$$' + _esc(formula) + '$$</div>')
            continue

        # 可爱表格容器 ::cute-table{tuack} ... ::（大括号里的参数只作样式后缀，可为空）
        m = re.match(r"^::cute-table(?:\{([^}]*)\})?\s*$", stripped)
        if m:
            variant = re.sub(r"[^A-Za-z0-9_-]+", "", (m.group(1) or ""))
            start = i + 1
            j = start
            while j < n and not re.fullmatch(r"::+\s*", lines[j].strip()):
                j += 1
            if j < n:
                buf = lines[start:j]
                i = j + 1
            else:
                # 忘了写收尾 ::：只吃紧随其后的那张表（含中间夹的空行），不吞后面正文
                k = start
                while k < n:
                    cur = lines[k].strip()
                    if cur.startswith("|"):
                        k += 1
                        continue
                    if cur == "":
                        t = k + 1
                        while t < n and lines[t].strip() == "":
                            t += 1
                        if t < n and lines[t].strip().startswith("|"):
                            k = t
                            continue
                    break
                buf = lines[start:k]
                i = k
            cls = "cute-table" + (" cute-" + variant if variant else "")
            out.append(f'<div class="{cls}">{md_render(chr(10).join(buf))}</div>')
            continue

        # 分隔线 ----------- 或 ---
        if re.fullmatch(r"-{3,}", stripped):
            out.append("<hr>")
            i += 1
            continue

        # 标题
        m = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if m:
            lv = len(m.group(1))
            out.append(f"<h{lv}>{_inline_md(m.group(2))}</h{lv}>")
            i += 1
            continue

        # 列表（连续 - 或 * 行合并成一个 ul；中间只隔空行的也合并）
        if re.match(r"^[-*]\s+", stripped):
            items = []
            while i < n:
                cur = lines[i].strip()
                if re.match(r"^[-*]\s+", cur):
                    items.append("<li>" + _inline_md(re.sub(r"^[-*]\s+", "", cur)) + "</li>")
                    i += 1
                elif cur == "":
                    # 向前看：空行后如果还是列表项，跳过空行继续合并
                    j = i + 1
                    while j < n and lines[j].strip() == "":
                        j += 1
                    if j < n and re.match(r"^[-*]\s+", lines[j].strip()):
                        i = j
                    else:
                        break
                else:
                    break
            out.append("<ul>" + "".join(items) + "</ul>")
            continue

        # 表格（连续 | 行；允许行间夹空行，避免每行被拆成独立的小表格）
        if stripped.startswith("|"):
            rows = []
            while i < n:
                cur = lines[i].strip()
                if cur.startswith("|"):
                    rows.append(cur)
                    i += 1
                elif cur == "":
                    # 向前看：空行后仍是表格行就合并进同一张表，否则把空行留给主循环
                    j = i + 1
                    while j < n and lines[j].strip() == "":
                        j += 1
                    if j < n and lines[j].strip().startswith("|"):
                        i = j
                    else:
                        break
                else:
                    break
            # 去掉 Markdown 对齐分隔行 |:--:|---:|
            body_rows = [r for r in rows if not (set(r) <= set("|-: "))]
            trows = []
            for k, r in enumerate(body_rows):
                cells = [c.strip() for c in r.strip("|").split("|")]
                tag = "th" if k == 0 else "td"
                trows.append("<tr>" + "".join(f"<{tag}>{_inline_md(c)}</{tag}>" for c in cells) + "</tr>")
            out.append('<table class="md-table">' + "".join(trows) + "</table>")
            continue

        # 空行：段落分隔
        if stripped == "":
            i += 1
            continue

        # 普通文本：连续非空行合并为一段
        para = []
        while i < n and lines[i].strip() and not self_is_block(lines[i].strip()):
            para.append(lines[i])
            i += 1
        flush_para(para)

    return "".join(out)


def self_is_block(s):
    """判断某行是否属于独立块（用于段落合并时提前断开）"""
    return (s.startswith("```") or s.startswith("$$") or s.startswith("::::")
            or s.startswith("::cute-table") or bool(re.fullmatch(r"-{3,}", s))
            or bool(re.match(r"^#{1,6}\s+", s)) or bool(re.match(r"^[-*]\s+", s))
            or s.startswith("|"))


# ---------- 示例数据 ----------
def seed_demo():
    # 只在新库初始化一次；用户主动删光题目后重启不应复活示例题
    marker = DATA / ".seeded"
    if marker.exists():
        return
    if OPEN_SOURCE_BUILD:
        # 公开分发版不塞任何示例数据，保持全空
        try:
            marker.write_text("seeded", encoding="utf-8")
        except OSError:
            pass
        return
    conn = db()
    c = conn.cursor()
    admin = c.execute("SELECT uid FROM users WHERE uid=?", (ADMIN_UID,)).fetchone()[0]
    if c.execute("SELECT COUNT(*) FROM problems").fetchone()[0] > 0:
        conn.close()
        try:
            marker.write_text("seeded", encoding="utf-8")
        except OSError:
            pass
        return
    problems = [
        ("A+B 问题", "读入两个整数 a 和 b，输出它们的和。",
         "一行，两个整数 a 和 b。", "一行，a+b 的值。", "1 2", "3"),
        ("求最大值", "读入 n 个整数，输出其中的最大值。",
         "第一行整数 n，第二行 n 个整数。", "一行，最大值。", "5\n3 8 2 9 1", "9"),
        ("斐波那契数列", "读入整数 n，输出斐波那契数列第 n 项（F1=1, F2=1）。",
         "一行，整数 n (1<=n<=30)。", "一行，Fn。", "10", "55"),
    ]
    for title, desc, inp, outp, sin, sout in problems:
        c.execute("""INSERT INTO problems (owner_uid,title,description,input_desc,output_desc,sample_in,sample_out)
            VALUES (?,?,?,?,?,?,?)""", (admin, title, desc, inp, outp, sin, sout))
        pid = c.lastrowid
        c.execute("INSERT INTO testcases (problem_id,seq,input,output,is_sample) VALUES (?,?,?,?,1)",
                  (pid, 1, sin, sout))
        extra = []
        if pid == 1:
            extra = [("5 7", "12"), ("0 0", "0"), ("100 200", "300"), ("-5 3", "-2")]
        elif pid == 2:
            extra = [("3\n1 2 3", "3"), ("4\n-1 -5 -2 -3", "-1"), ("1\n42", "42")]
        elif pid == 3:
            extra = [("1", "1"), ("5", "5"), ("20", "6765"), ("30", "832040")]
        seq = 2
        for i, o in extra:
            c.execute("INSERT INTO testcases (problem_id,seq,input,output) VALUES (?,?,?,?)", (pid, seq, i, o))
            seq += 1
    c.execute("""INSERT INTO contests (owner_uid,title,description,start_time,end_time,problem_ids)
        VALUES (?,?,?,?,?,?)""", (admin, "示例练习赛", "三道入门题，随便练手。",
                 "2020-01-01 00:00:00", "2099-12-31 23:59:59", "1,2,3"))
    conn.commit()
    conn.close()
    try:
        marker.write_text("seeded", encoding="utf-8")
    except OSError:
        pass


def save_submission_files(uid, username, sid, code, lang, result):
    d = create_user_dir(uid, username) / "submissions" / str(sid)
    d.mkdir(parents=True, exist_ok=True)
    ext = LANGS.get(lang, {}).get("ext", "txt")
    (d / f"code.{ext}").write_text(code, encoding="utf-8")
    (d / "result.json").write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")


# ---------- 题目文件夹存储 ----------
def problem_dir(pid):
    return PROBLEMS_DIR / str(pid)


def order_cases(cases):
    """样例统一排在前面。

    评测只取非样例（get_cases_for_judge 过滤 is_sample），所以顺序不影响判分；
    但把样例排在前面，data/0.in、1.in… 与界面上的「样例 1/2」更好对应。
    """
    cases = list(cases)
    samples = [c for c in cases if len(c) > 5 and c[5]]
    tests = [c for c in cases if not (len(c) > 5 and c[5])]
    return samples + tests


def _cleanup_case_files(d, keep):
    """删除超出当前测试点数量的旧数据文件（覆盖上传 zip 后不留残留）。"""
    data = d / "data"
    if not data.is_dir():
        return
    for f in data.iterdir():
        m = re.fullmatch(r"(\d+)\.(in|out)", f.name)
        if m and int(m.group(1)) >= keep:
            try:
                f.unlink()
            except OSError:
                pass


def split_scores(cases, total=100):
    """自定义计分：把总分平摊到各测试点（余数给最后一个），避免每点 0 分导致永远 0 分。"""
    n = len(cases)
    if n <= 0:
        return cases
    base = total // n
    out = []
    for i, c in enumerate(cases):
        sc = base + (total - base * n if i == n - 1 else 0)
        out.append((c[0], c[1], c[2] if len(c) > 2 else 1000,
                    c[3] if len(c) > 3 else 256 * MB, sc,
                    c[5] if len(c) > 5 else 0))
    return out


def write_problem_files(pid, meta, statement, config, cases):
    """把一道题完整写到独立文件夹
    meta: dict(标题/难度/标签/出题人/创建时间)
    statement: dict(description,input_desc,output_desc,data_range,hint)
    config: dict(time_limit,memory_limit,scoring)
    cases: [(input,output,time_limit,memory_limit,score,is_sample), ...]
    """
    statement = {k: _norm_text(v) for k, v in statement.items()}
    cases = order_cases(cases)
    d = problem_dir(pid)
    (d / "data").mkdir(parents=True, exist_ok=True)
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "config.json").write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    # statement.md 用分隔标记存各段
    st = f"""# 题目描述
{statement.get('description','')}

## 输入格式
{statement.get('input_desc','')}

## 输出格式
{statement.get('output_desc','')}

## 数据范围
{statement.get('data_range','')}
"""
    if statement.get("background"):
        st += f"""
## 题目背景
{statement.get('background','')}
"""
    (d / "statement.md").write_text(st, encoding="utf-8")
    # 测试点：第 0 号为样例，其余为正式数据
    for i, c in enumerate(cases):
        inp, outp = c[0], c[1]
        (d / "data" / f"{i}.in").write_text(inp, encoding="utf-8")
        (d / "data" / f"{i}.out").write_text(outp, encoding="utf-8")
    # 评测配置单独存每个测试点的限制与分值
    tc_cfg = [{"seq": i, "time_limit": c[2] if len(c) > 2 else 1000,
               "memory_limit": c[3] if len(c) > 3 else 256 * MB,
               "score": c[4] if len(c) > 4 else 0,
               "is_sample": c[5] if len(c) > 5 else 0} for i, c in enumerate(cases)]
    (d / "testcases.json").write_text(json.dumps(tc_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    _cleanup_case_files(d, len(cases))


# 展示类页面单个测试文件最多内联这么多字节；超过只给体积 + 开头预览，
# 避免一个几 MB 的测试包就把页面拼成巨大字符串（曾导致 MemoryError / 进程被 OOM 杀掉）
DATA_INLINE_LIMIT = 256 * 1024
# 「测试数据」管理页：超过 1KB 就只给预览（且只预览开头 1KB），避免大文件把页面撑慢
DATA_PAGE_INLINE_LIMIT = 1024
DATA_PREVIEW_BYTES = 1024


def _parse_statement(st_text):
    parts = re.split(r"\n## (题目背景|输入格式|输出格式|数据范围)\n", st_text, maxsplit=4)
    statement = {"description": parts[0].replace("# 题目描述\n", "", 1).strip()}
    for i in range(1, len(parts) - 1, 2):
        key = {"题目背景": "background", "输入格式": "input_desc", "输出格式": "output_desc",
               "数据范围": "data_range"}.get(parts[i], parts[i])
        statement[key] = parts[i + 1].strip()
    for k in ("background", "input_desc", "output_desc", "data_range", "hint"):
        statement.setdefault(k, "")
    return statement


def read_problem_text(pid):
    """只读题面/配置（不碰测试数据），返回 (meta, statement, config)；不存在返回 None。"""
    d = problem_dir(pid)
    if not (d / "meta.json").exists():
        return None
    try:
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        config = json.loads((d / "config.json").read_text(encoding="utf-8"))
        statement = _parse_statement((d / "statement.md").read_text(encoding="utf-8"))
        return meta, statement, config
    except Exception:
        return None


def _load_case_cfg(pid):
    """读 testcases.json 的条目列表（只含元信息，不含数据）。"""
    p = problem_dir(pid) / "testcases.json"
    if not p.exists():
        return p, []
    try:
        return p, json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return p, None


def _save_case_cfg(p, cfg):
    for i, t in enumerate(cfg):
        t["seq"] = i
    p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def read_case_text(pid, seq, ext, max_bytes=None):
    """读一个测试文件，返回 (文本, 字节数)。

    max_bytes 不为 None 且文件更大时，文本返回 None（不读进内存），只给体积。
    """
    p = problem_dir(pid) / "data" / f"{seq}.{ext}"
    if not p.exists():
        return "", 0
    try:
        size = p.stat().st_size
    except OSError:
        return "", 0
    if max_bytes is not None and size > max_bytes:
        return None, size
    try:
        return p.read_text(encoding="utf-8", errors="replace"), size
    except OSError:
        return "", size


def read_case_head(pid, seq, ext, limit=DATA_PREVIEW_BYTES):
    """只读文件开头一小段（大文件预览用）。"""
    p = problem_dir(pid) / "data" / f"{seq}.{ext}"
    try:
        with p.open("rb") as f:
            return f.read(limit).decode("utf-8", errors="replace")
    except OSError:
        return ""


def read_problem_files(pid, skip_big=None):
    """从文件夹读取题目，返回 (meta, statement, config, cases)；不存在返回 None

    skip_big: 传入字节上限时，超限的测试文件不读入内存（内容为 None）。
              只展示题面的页面务必传它，否则大测试包会吃光内存。
    """
    got = read_problem_text(pid)
    if not got:
        return None
    meta, statement, config = got
    try:
        _, tc_cfg = _load_case_cfg(pid)
        cases = []
        for t in (tc_cfg or []):
            seq = int(t.get("seq", 0))
            inp, _ = read_case_text(pid, seq, "in", skip_big)
            outp, _ = read_case_text(pid, seq, "out", skip_big)
            cases.append((inp, outp, t.get("time_limit", 1000), t.get("memory_limit", 256 * MB),
                          t.get("score", 0), t.get("is_sample", 0)))
        return meta, statement, config, cases
    except Exception:
        return None


def read_problem_view(pid, inline_limit=DATA_PAGE_INLINE_LIMIT, preview_bytes=DATA_PREVIEW_BYTES):
    """测试数据管理页专用：小文件给全文，大文件只给体积与开头预览。"""
    got = read_problem_text(pid)
    if not got:
        return None
    meta, _, config = got
    _, tc_cfg = _load_case_cfg(pid)
    cases = []
    for t in (tc_cfg or []):
        seq = int(t.get("seq", 0))
        item = {"seq": seq, "is_sample": int(t.get("is_sample", 0) or 0),
                "time_limit": t.get("time_limit", 1000),
                "memory_limit": t.get("memory_limit", 256 * MB),
                "score": t.get("score", 0)}
        for ext, key in (("in", "input"), ("out", "output")):
            text, size = read_case_text(pid, seq, ext, inline_limit)
            item[key + "_size"] = size
            if text is None:
                item[key] = ""
                item[key + "_preview"] = read_case_head(pid, seq, ext, preview_bytes)
                item[key + "_big"] = True
            else:
                item[key] = text
                item[key + "_preview"] = ""
                item[key + "_big"] = False
        cases.append(item)
    return {"meta": meta, "config": config, "cases": cases}


def update_case(pid, seq, input_text=None, output_text=None,
                time_limit=None, memory_limit=None, score=None, is_sample=None):
    """只改写一个测试点，其它文件一律不动（大文件不会被页面里的预览覆盖）。"""
    p, cfg = _load_case_cfg(pid)
    if not cfg or not (0 <= seq < len(cfg)):
        return False
    d = problem_dir(pid) / "data"
    d.mkdir(parents=True, exist_ok=True)
    if input_text is not None:
        (d / f"{seq}.in").write_text(input_text, encoding="utf-8")
    if output_text is not None:
        (d / f"{seq}.out").write_text(output_text, encoding="utf-8")
    t = cfg[seq]
    if time_limit is not None:
        t["time_limit"] = int(time_limit)
    if memory_limit is not None:
        t["memory_limit"] = int(memory_limit)
    if score is not None:
        t["score"] = int(score)
    if is_sample is not None:
        t["is_sample"] = int(is_sample)
    _save_case_cfg(p, cfg)
    return True


def insert_case(pid, pos, input_text, output_text, is_sample=0,
                time_limit=1000, memory_limit=None, score=0):
    """在 pos 处插入测试点：按序号改名腾位，不读文件内容。"""
    p, cfg = _load_case_cfg(pid)
    if cfg is None:
        return False
    d = problem_dir(pid) / "data"
    d.mkdir(parents=True, exist_ok=True)
    pos = max(0, min(int(pos), len(cfg)))
    for i in range(len(cfg) - 1, pos - 1, -1):
        for ext in ("in", "out"):
            src, dst = d / f"{i}.{ext}", d / f"{i + 1}.{ext}"
            if src.exists():
                os.replace(src, dst)
            elif dst.exists():
                dst.unlink()
    (d / f"{pos}.in").write_text(input_text, encoding="utf-8")
    (d / f"{pos}.out").write_text(output_text, encoding="utf-8")
    cfg.insert(pos, {"seq": pos, "time_limit": int(time_limit or 1000),
                     "memory_limit": int(memory_limit or 256 * MB),
                     "score": int(score or 0), "is_sample": int(is_sample or 0)})
    _save_case_cfg(p, cfg)
    return True


def delete_case(pid, seq, only_sample=True):
    """删除一个测试点（默认只允许删样例），后续文件依次前移，不读内容。"""
    p, cfg = _load_case_cfg(pid)
    if not cfg or not (0 <= seq < len(cfg)):
        return False
    if only_sample and not cfg[seq].get("is_sample"):
        return False
    d = problem_dir(pid) / "data"
    for i in range(seq, len(cfg) - 1):
        for ext in ("in", "out"):
            src, dst = d / f"{i + 1}.{ext}", d / f"{i}.{ext}"
            if src.exists():
                os.replace(src, dst)
            elif dst.exists():
                dst.unlink()
    for ext in ("in", "out"):
        f = d / f"{len(cfg) - 1}.{ext}"
        if f.exists():
            f.unlink()
    del cfg[seq]
    _save_case_cfg(p, cfg)
    return True


def sample_count(pid):
    _, cfg = _load_case_cfg(pid)
    return sum(1 for t in (cfg or []) if t.get("is_sample"))


def replace_samples(pid, samples, time_limit=1000, memory_limit=None):
    """整份替换样例；正式测试点只改名不动内容。samples: [(in, out), ...]"""
    p, cfg = _load_case_cfg(pid)
    if cfg is None:
        return False
    d = problem_dir(pid) / "data"
    d.mkdir(parents=True, exist_ok=True)
    n_old = sum(1 for t in cfg if t.get("is_sample"))
    tests = [t for t in cfg if not t.get("is_sample")]
    n = len(samples)
    if n != n_old:
        for k in range(len(tests) - 1, -1, -1):
            src_i, dst_i = n_old + k, n + k
            if src_i == dst_i:
                continue
            for ext in ("in", "out"):
                src, dst = d / f"{src_i}.{ext}", d / f"{dst_i}.{ext}"
                if src.exists():
                    os.replace(src, dst)
        _cleanup_case_files(problem_dir(pid), n + len(tests))
    ml = int(memory_limit or 256 * MB)
    for i, c in enumerate(samples):
        (d / f"{i}.in").write_text(c[0], encoding="utf-8")
        (d / f"{i}.out").write_text(c[1], encoding="utf-8")
    new_cfg = ([{"seq": i, "time_limit": int(time_limit or 1000), "memory_limit": ml,
                 "score": 0, "is_sample": 1} for i in range(n)] + [dict(t) for t in tests])
    _save_case_cfg(p, new_cfg)
    return True


def get_cases_for_judge(pid, lazy=False):
    """读取正式测试点（跳过样例）供评测用。

    lazy=True 时返回 (in_path, out_path, tl, mem, score)，judge 会在用到时逐个读盘，
    内存里同时只有一份数据——几十个 20MB 的大测试点也不会把服务撑爆。
    """
    if lazy:
        d = problem_dir(pid)
        _, cfg = _load_case_cfg(pid)
        out = []
        for t in (cfg or []):
            if t.get("is_sample"):
                continue
            seq = int(t.get("seq", 0))
            ip, op = d / "data" / f"{seq}.in", d / "data" / f"{seq}.out"
            if not (ip.exists() and op.exists()):
                continue
            out.append((ip, op, t.get("time_limit", 1000),
                        t.get("memory_limit", 256 * MB), t.get("score", 0)))
        return out
    data = read_problem_files(pid)
    if not data:
        return []
    _, _, _, cases = data
    return [(c[0], c[1], c[2], c[3], c[4]) for c in cases if not c[5]]


def update_problem(pid, meta=None, statement=None, config=None, cases=None):
    """在线修改题目：只更新传入的部分，其余保留；同步数据库索引字段"""
    d = problem_dir(pid)
    if not d.exists():
        return False
    got = read_problem_text(pid)         # 只读题面，不加载测试数据（大文件题目）
    if not got:
        return False
    cur_meta, cur_st, cur_cfg = got
    prev_tl = int(cur_cfg.get("time_limit", 1000) or 1000)
    prev_ml = int(cur_cfg.get("memory_limit", 256 * MB) or 256 * MB)
    if meta:
        cur_meta.update(meta)
    if statement:
        cur_st.update(statement)
    if config:
        cur_cfg.update(config)
    new_tl = int(cur_cfg.get("time_limit", prev_tl) or prev_tl)
    new_ml = int(cur_cfg.get("memory_limit", prev_ml) or prev_ml)
    if cases is not None:
        cur_cases = order_cases(cases)
    cur_st = {k: _norm_text(v) for k, v in cur_st.items()}
    (d / "meta.json").write_text(json.dumps(cur_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "config.json").write_text(json.dumps(cur_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    st = f"""# 题目描述
{cur_st.get('description','')}

## 输入格式
{cur_st.get('input_desc','')}

## 输出格式
{cur_st.get('output_desc','')}

## 数据范围
{cur_st.get('data_range','')}
"""
    if cur_st.get("background"):
        st += f"""
## 题目背景
{cur_st.get('background','')}
"""
    (d / "statement.md").write_text(st, encoding="utf-8")
    # 题面页改了时限 / 空间：把「仍跟随题目设置」的测试点一起改掉
    # （单独在数据页调过、值不等于旧默认值的测试点保持不动）
    if cases is None and (new_tl != prev_tl or new_ml != prev_ml):
        p, tc = _load_case_cfg(pid)
        if tc:
            hit = 0
            for t in tc:
                if t.get("is_sample"):
                    continue
                if new_tl != prev_tl and int(t.get("time_limit", prev_tl) or prev_tl) == prev_tl:
                    t["time_limit"] = new_tl
                    hit += 1
                if new_ml != prev_ml and int(t.get("memory_limit", prev_ml) or prev_ml) == prev_ml:
                    t["memory_limit"] = new_ml
                    hit += 1
            if hit:
                # 直接写回，不用 _save_case_cfg：它会按列表下标重排 seq，
                # 万一 testcases.json 里有空洞就会和 data/N.in 对不上
                p.write_text(json.dumps(tc, ensure_ascii=False, indent=2), encoding="utf-8")
    if cases is not None:
        tc_cfg = [{"seq": i, "time_limit": c[2] if len(c) > 2 else 1000,
                   "memory_limit": c[3] if len(c) > 3 else 256 * MB,
                   "score": c[4] if len(c) > 4 else 0,
                   "is_sample": c[5] if len(c) > 5 else 0} for i, c in enumerate(cur_cases)]
        (d / "testcases.json").write_text(json.dumps(tc_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        for i, c in enumerate(cur_cases):
            (d / "data" / f"{i}.in").write_text(c[0], encoding="utf-8")
            (d / "data" / f"{i}.out").write_text(c[1], encoding="utf-8")
        _cleanup_case_files(d, len(cur_cases))
    # 同步数据库索引
    conn = db()
    conn.execute("""UPDATE problems SET title=?,description=?,difficulty=?,tags=?,time_limit=?,memory_limit=?,scoring=?
        WHERE id=?""",
        (cur_meta.get("title", ""), cur_st.get("description", ""), cur_meta.get("difficulty", "简单"),
         cur_meta.get("tags", ""), cur_cfg.get("time_limit", 1000), cur_cfg.get("memory_limit", 256 * MB),
         cur_cfg.get("scoring", "average"), pid))
    conn.commit()
    conn.close()
    return True


def update_contest(cid, fields):
    conn = db()
    allowed = ["title", "description", "start_time", "end_time", "problem_ids",
               "rule", "problem_scores", "freeze_time", "penalty_min",
               "leduo_decay", "leduo_floor", "cf_submit_penalty", "cf_time_penalty",
               "cf_min_ratio", "hack_enabled", "hack_success_score",
               "hack_fail_penalty", "hack_open", "rated"]
    sets = ",".join(f"{k}=?" for k in allowed if k in fields)
    vals = [fields[k] for k in allowed if k in fields]
    if sets:
        vals.append(cid)
        conn.execute(f"UPDATE contests SET {sets} WHERE id=?", vals)
        conn.commit()
    conn.close()
    return True


# ---------- 预设标签库 ----------
def list_tags():
    """返回全部预设标签 [{id,name,color}, ...]，按添加顺序。"""
    conn = db()
    rows = conn.execute("SELECT id,name,color FROM tags ORDER BY sort_order,id").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def add_tag(name, color=""):
    name = (name or "").strip()[:20]
    if not name:
        return False, "标签名不能为空"
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color or ""):
        color = "#3498db"
    conn = db()
    try:
        conn.execute("INSERT INTO tags (name,color) VALUES (?,?)", (name, color))
        conn.commit()
    except Exception as e:
        conn.close()
        if "UNIQUE" in str(e):
            return False, "标签已存在"
        return False, str(e)
    conn.close()
    return True, ""


def delete_tag(tag_id):
    conn = db()
    conn.execute("DELETE FROM tags WHERE id=?", (tag_id,))
    conn.commit()
    conn.close()
    return True


def normalize_tag_string(value):
    """把任意分隔符的标签串统一成逗号分隔（去重、去空），兼容历史数据。

    只按逗号 / 顿号 / 分号 / 换行 / 制表符 / 连续两个以上空格分隔，
    **单个空格保留在标签内部**（例如「图论 最短路」是一个标签，不会被拆成两个）。
    """
    if not value:
        return ""
    parts = re.split(r"[,，、;；\n\r\t]+|\s{2,}", str(value))
    seen, out = set(), []
    for p in parts:
        p = p.strip()[:20]
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return ",".join(out)


def split_tags(value):
    """拆成标签名列表。"""
    s = normalize_tag_string(value)
    return s.split(",") if s else []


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


def delete_problem(pid):
    """删除题目：数据库记录 + 文件夹 + 该题所有提交，并从比赛中移除该题"""
    conn = db()
    p = conn.execute("SELECT id,title,owner_uid FROM problems WHERE id=?", (pid,)).fetchone()
    if not p:
        conn.close()
        return False, "题目不存在"
    subs = conn.execute("SELECT id,uid,username FROM submissions WHERE problem_id=?", (pid,)).fetchall()
    conn.execute("DELETE FROM testcases WHERE problem_id=?", (pid,))
    conn.execute("DELETE FROM problems WHERE id=?", (pid,))
    conn.execute("DELETE FROM submissions WHERE problem_id=?", (pid,))
    for ct in conn.execute("SELECT id,problem_ids FROM contests").fetchall():
        ids = [x.strip() for x in ct["problem_ids"].split(",")
               if x.strip() and x.strip() != str(pid)]
        conn.execute("UPDATE contests SET problem_ids=? WHERE id=?", (",".join(ids), ct["id"]))
    conn.commit()
    conn.close()
    # 删除是不可恢复的，留一份审计记录：谁在什么时候删了什么题
    try:
        import datetime as _dt
        with open(DATA / "deleted_problems.log", "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                "pid": pid, "title": p["title"], "owner_uid": p["owner_uid"],
                                "submissions": len(subs)}, ensure_ascii=False) + "\n")
    except OSError:
        pass
    shutil.rmtree(problem_dir(pid), ignore_errors=True)
    for s in subs:
        shutil.rmtree(USERS_DIR / f"{s['uid']}_{s['username']}" / "submissions" / str(s["id"]),
                      ignore_errors=True)
    return True, f"已删除题目及其 {len(subs)} 条提交"


def delete_contest(cid):
    """删除比赛；相关提交保留但转为普通提交（contest_id=0）"""
    conn = db()
    ct = conn.execute("SELECT id FROM contests WHERE id=?", (cid,)).fetchone()
    if not ct:
        conn.close()
        return False, "比赛不存在"
    conn.execute("DELETE FROM contests WHERE id=?", (cid,))
    conn.execute("UPDATE submissions SET contest_id=0 WHERE contest_id=?", (cid,))
    conn.commit()
    conn.close()
    return True, "已删除比赛，相关提交已转为普通提交"


def read_submission_code(s):
    """从用户文件夹读取提交源代码"""
    ud = USERS_DIR / f"{s['uid']}_{s['username']}" / "submissions" / str(s["id"])
    if not ud.exists():
        return None
    for f in sorted(ud.glob("code.*")):
        return f.read_text(encoding="utf-8", errors="replace")
    return None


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


# ---------- 全站 ID 前移（紧凑化）----------
_RN_SHIFT = 1000000


def _rn_has(conn, table):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                             (table,)).fetchone())


def _rn_map(conn, table, col):
    if not _rn_has(conn, table):
        return {}
    rows = [r[0] for r in conn.execute(f"SELECT {col} FROM {table} ORDER BY {col}")]
    return {old: i + 1 for i, old in enumerate(rows)}


def _rn_apply(conn, table, col, mp):
    """把 table.col 里的旧 id 按映射改成新 id。

    先把整列挪到偏移区（+_RN_SHIFT）再落到新值，避免主键 / UNIQUE 在中间态冲突。
    """
    conn.execute(f"UPDATE {table} SET {col}={col}+?", (_RN_SHIFT,))
    for old, new in mp.items():
        conn.execute(f"UPDATE {table} SET {col}=? WHERE {col}=?", (new, old + _RN_SHIFT))


def _rn_children(conn, table, col, mp):
    """外键列：先清掉指向已删除记录的孤儿值，再两段式（整体偏移 → 落到新值）。

    不清孤儿会有隐患：旧 id 9 指向已删除的题目，压紧后新 id 9 属于另一道题，
    这条孤儿记录就会「指错人」。
    """
    if not _rn_has(conn, table):
        return
    if mp:
        known = ", ".join(str(int(k)) for k in mp)
        conn.execute(f"UPDATE {table} SET {col}=0 WHERE {col}<>0 AND {col} NOT IN ({known})")
    for old in mp:
        conn.execute(f"UPDATE {table} SET {col}={col}+? WHERE {col}=?", (_RN_SHIFT, old))
    for old, new in mp.items():
        conn.execute(f"UPDATE {table} SET {col}=? WHERE {col}=?", (new, old + _RN_SHIFT))


def renumber_all():
    """把所有自增 ID 压紧成 1..N（删过东西之后不留空洞），并同步修正所有引用。

    覆盖：users/problems/contests/submissions/discussions/articles/tickets/
    notifications/punishments/tags/problem_lists 及其外键、比赛题号串、磁盘目录。
    返回每个实体的重命名条数。
    """
    init_db()          # 确保老库补齐所有表/列
    conn = db()
    summary = {}

    # 1) 用户
    umap = _rn_map(conn, "users", "uid")
    conn.execute("UPDATE users SET uid=uid+?", (_RN_SHIFT,))
    for old, new in umap.items():
        conn.execute("UPDATE users SET uid=? WHERE uid=?", (new, old + _RN_SHIFT))
    for tbl, col in (("problems", "owner_uid"), ("contests", "owner_uid"),
                     ("submissions", "uid"), ("hacks", "hacker_uid"), ("sessions", "uid"),
                     ("discussions", "uid"), ("discussion_replies", "uid"),
                     ("articles", "uid"), ("tickets", "uid"), ("ticket_replies", "uid"),
                     ("notifications", "uid"), ("notifications", "actor_uid"),
                     ("punishments", "uid"), ("punishments", "by_uid"),
                     ("problem_lists", "owner_uid"), ("vp_sessions", "uid"),
                     ("rating_history", "uid")):
        _rn_children(conn, tbl, col, umap)
    # uid_reserved 是「已用过的 uid」登记表，可能含已删除用户的 uid（主键，不能当普通外键改）
    conn.execute("DELETE FROM uid_reserved")
    conn.executemany("INSERT OR IGNORE INTO uid_reserved(uid) VALUES (?)",
                     [(u,) for u in umap.values()])
    summary["users"] = len(umap)

    # 2) 题目（比赛里的 problem_ids 串单独处理）
    pmap = _rn_map(conn, "problems", "id")
    conn.execute("UPDATE problems SET id=id+?", (_RN_SHIFT,))
    for old, new in pmap.items():
        conn.execute("UPDATE problems SET id=? WHERE id=?", (new, old + _RN_SHIFT))
    for tbl, col in (("testcases", "problem_id"), ("submissions", "problem_id"),
                     ("articles", "problem_id"), ("discussions", "problem_id"),
                     ("tickets", "problem_id"), ("problem_list_items", "problem_id"),
                     ("hacks", "problem_id")):
        _rn_children(conn, tbl, col, pmap)
    for ct in conn.execute("SELECT id,problem_ids FROM contests").fetchall():
        ids = [x.strip() for x in str(ct["problem_ids"] or "").split(",") if x.strip()]
        new_ids = [str(pmap.get(int(x), 0)) for x in ids if x.isdigit() and int(x) in pmap]
        conn.execute("UPDATE contests SET problem_ids=? WHERE id=?", (",".join(new_ids), ct["id"]))
    summary["problems"] = len(pmap)

    # 3) 比赛
    cmap = _rn_map(conn, "contests", "id")
    conn.execute("UPDATE contests SET id=id+?", (_RN_SHIFT,))
    for old, new in cmap.items():
        conn.execute("UPDATE contests SET id=? WHERE id=?", (new, old + _RN_SHIFT))
    for tbl, col in (("submissions", "contest_id"), ("hacks", "contest_id"),
                     ("vp_sessions", "contest_id"), ("rating_history", "contest_id")):
        _rn_children(conn, tbl, col, cmap)
    summary["contests"] = len(cmap)

    # 4) 提交（连带磁盘目录）
    smap = _rn_map(conn, "submissions", "id")
    conn.execute("UPDATE submissions SET id=id+?", (_RN_SHIFT,))
    for old, new in smap.items():
        conn.execute("UPDATE submissions SET id=? WHERE id=?", (new, old + _RN_SHIFT))
    _rn_children(conn, "hacks", "sid", smap)
    summary["submissions"] = len(smap)

    # 5) 讨论 / 专栏 / 工单
    dmap = _rn_map(conn, "discussions", "id")
    conn.execute("UPDATE discussions SET id=id+?", (_RN_SHIFT,))
    for old, new in dmap.items():
        conn.execute("UPDATE discussions SET id=? WHERE id=?", (new, old + _RN_SHIFT))
    _rn_children(conn, "discussion_replies", "post_id", dmap)
    summary["discussions"] = len(dmap)

    amap = _rn_map(conn, "articles", "id")
    conn.execute("UPDATE articles SET id=id+?", (_RN_SHIFT,))
    for old, new in amap.items():
        conn.execute("UPDATE articles SET id=? WHERE id=?", (new, old + _RN_SHIFT))
    _rn_children(conn, "tickets", "article_id", amap)
    summary["articles"] = len(amap)

    tmap = _rn_map(conn, "tickets", "id")
    conn.execute("UPDATE tickets SET id=id+?", (_RN_SHIFT,))
    for old, new in tmap.items():
        conn.execute("UPDATE tickets SET id=? WHERE id=?", (new, old + _RN_SHIFT))
    _rn_children(conn, "ticket_replies", "ticket_id", tmap)
    summary["tickets"] = len(tmap)

    # 6) 通知 / 处罚 / 标签 / 题单（没有外部引用，直接压紧）
    for tbl in ("notifications", "punishments", "tags", "problem_lists"):
        mp = _rn_map(conn, tbl, "id")
        if not mp:
            continue
        conn.execute(f"UPDATE {tbl} SET id=id+?", (_RN_SHIFT,))
        for old, new in mp.items():
            conn.execute(f"UPDATE {tbl} SET id=? WHERE id=?", (new, old + _RN_SHIFT))
        summary[tbl] = len(mp)
    lmap = summary.get("problem_lists", 0)
    if lmap:
        pass

    # 7) 自增序列重置到当前最大值
    for tbl in ("users", "problems", "contests", "submissions", "discussions",
                "discussion_replies", "articles", "tickets", "ticket_replies",
                "notifications", "punishments", "tags", "problem_lists",
                "problem_list_items", "vp_sessions", "rating_history", "hacks"):
        try:
            mx = conn.execute(f"SELECT COALESCE(MAX(id),0) FROM {tbl}").fetchone()[0]
            conn.execute("UPDATE sqlite_sequence SET seq=? WHERE name=?", (mx, tbl))
        except sqlite3.Error:
            pass
    conn.commit()
    conn.close()

    # 8) 磁盘目录改名：全部先挪到临时名，再落到目标名，避免新旧目录互相占用
    def _two_phase(pairs):
        staged = []
        for src, dst in pairs:
            if not src.is_dir() or src == dst:
                continue
            tmp = src.parent / (".rn_tmp_" + src.name)
            try:
                if tmp.exists():
                    shutil.rmtree(tmp, ignore_errors=True)
                src.rename(tmp)
                staged.append((tmp, dst))
            except OSError:
                continue
        for tmp, dst in staged:
            try:
                if dst.exists():
                    shutil.rmtree(dst, ignore_errors=True)
                tmp.rename(dst)
            except OSError:
                pass

    # 用户目录
    upairs = []
    for old, new in umap.items():
        if old == new:
            continue
        for d in USERS_DIR.glob(f"{old}_*"):
            if d.is_dir():
                upairs.append((d, USERS_DIR / f"{new}_{d.name.split('_', 1)[1]}"))
    _two_phase(upairs)
    # 题目目录
    ppairs = [(problem_dir(old), problem_dir(new)) for old, new in pmap.items() if old != new]
    _two_phase(ppairs)
    # 提交目录（位于用户目录下的 submissions/<sid>）
    spairs = []
    for old, new in smap.items():
        if old == new:
            continue
        for d in USERS_DIR.glob("*/submissions/%d" % old):
            spairs.append((d, d.parent / str(new)))
    _two_phase(spairs)
    return summary



def mark_submissions_pending(sids):
    """重测前把提交标成「评测中」，避免继续显示上一次的结果。"""
    ids = [int(x) for x in sids if str(x).strip().isdigit()]
    if not ids:
        return 0
    conn = db()
    conn.executemany("UPDATE submissions SET status='PENDING' WHERE id=?", [(i,) for i in ids])
    conn.commit()
    n = conn.total_changes
    conn.close()
    return n


def rejudge_one(sid):
    """用题目当前数据重测一条提交，返回 (ok, status, msg)"""
    conn = db()
    s = conn.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
    conn.close()
    if not s:
        return False, "", "提交记录不存在"
    mark_submissions_pending([sid])
    code = read_submission_code(s)
    if code is None:
        return False, "", "源代码文件缺失"
    got = read_problem_text(s["problem_id"])
    if not got:
        return False, "", "题目数据不存在"
    cfg = got[2]
    cases = get_cases_for_judge(s["problem_id"], lazy=True)
    result = judge(code, s["language"], cases, cfg.get("scoring", "average"),
                   job={"sid": sid, "uid": s["uid"], "username": s["username"]})
    conn = db()
    conn.execute("UPDATE submissions SET status=?,score=?,runtime=?,detail=? WHERE id=?",
                 (result.status, result.score, result.runtime, result.detail, sid))
    conn.commit()
    conn.close()
    save_submission_files(s["uid"], s["username"], sid, code, s["language"], result)
    return True, result.status, ""


def list_rejudge_targets(kind, target):
    """列出需要重测的提交 id；kind=problem/contest"""
    conn = db()
    if kind == "problem":
        rows = conn.execute("SELECT id FROM submissions WHERE problem_id=? ORDER BY id", (target,)).fetchall()
    elif kind == "contest":
        rows = conn.execute("SELECT id FROM submissions WHERE contest_id=? ORDER BY id", (target,)).fetchall()
    else:
        rows = []
    conn.close()
    return [r["id"] for r in rows]


def migrate_problems_to_files():
    """把数据库中现有题目导出为独立文件夹（幂等，文件夹已存在则跳过）"""
    conn = db()
    migrated = 0
    for p in conn.execute("SELECT * FROM problems").fetchall():
        if problem_dir(p["id"]).exists():
            continue
        d = problem_dir(p["id"])
        (d / "data").mkdir(parents=True, exist_ok=True)
        meta = {"id": p["id"], "title": p["title"], "difficulty": p["difficulty"],
                "tags": p["tags"], "owner_uid": p["owner_uid"], "created_at": p["created_at"]}
        statement = {"description": p["description"], "input_desc": p["input_desc"],
                     "output_desc": p["output_desc"],
                     "data_range": p["data_range"] if "data_range" in p.keys() else "",
                     "hint": p["hint"] if "hint" in p.keys() else ""}
        config = {"time_limit": p["time_limit"], "memory_limit": p["memory_limit"], "scoring": p["scoring"]}
        tcs = conn.execute("SELECT * FROM testcases WHERE problem_id=? ORDER BY seq", (p["id"],)).fetchall()
        cases = []
        for i, t in enumerate(tcs):
            cases.append((t["input"], t["output"], t["time_limit"], t["memory_limit"], t["score"], t["is_sample"]))
        write_problem_files(p["id"], meta, statement, config, cases)
        migrated += 1
    conn.close()
    return migrated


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
    ("submit", "提交管理", "以管理员身份管理提交：重测单条/批量提交"),
)


def has_perm(user, perm):
    """判断用户是否拥有某项管理权限。超级管理员（uid=1）恒有全部权限。

    兼容旧数据：历史上独立的「用户管理」权限（perm_user）已并入工单管理，
    perm_ticket 与残留的 perm_user 任一为真都视为拥有用户管理权。
    """
    if not user:
        return False
    if user.get("is_admin") or user.get("uid") == 1:
        return True
    if perm == "user":
        return bool(user.get("perm_ticket") or user.get("perm_user"))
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
    return d


def set_perms(uid, perm_dict):
    """仅更新合法权限项；超级管理员不可被撤销。"""
    if uid == 1:
        return
    conn = db()
    for p, _, _ in PERMISSIONS:
        if p in perm_dict:
            conn.execute(f"UPDATE users SET perm_{p}=? WHERE uid=?", (1 if perm_dict[p] else 0, uid))
    # 旧列同步：勾选工单管理即代表拥有用户管理权
    if "ticket" in perm_dict:
        conn.execute("UPDATE users SET perm_user=? WHERE uid=?", (1 if perm_dict["ticket"] else 0, uid))
    conn.commit()
    conn.close()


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


# ---------- 提交代码安全检查 ----------
# 命中即判 CE：禁止 system / 内联汇编 / 并行化 / 进程与动态加载等危害评测机或影响公平性的写法
_UNSAFE_PATTERNS = {
    "cpp14": [
        (r"\bsystem\s*\(", "调用 system()"),
        (r"\bpopen\s*\(", "调用 popen()"),
        (r"\bexec[lv]?[pe]*\s*\(", "调用 exec 系列函数"),
        (r"\bfork\s*\(", "调用 fork()"),
        (r"\bposix_spawn\s*\(", "调用 posix_spawn()"),
        (r"\b(?:WinExec|CreateProcess)\s*\(", "创建外部进程"),
        (r"__asm|__asm__|\basm\s*(?:\(|volatile)", "内联汇编"),
        (r"#\s*pragma\s+omp|<\s*omp\.h\s*>|-fopenmp", "并行化（OpenMP）"),
        (r"<\s*thread\s*>|std::thread|std::async|std::future|pthread_|\bthread_local\b", "多线程并行"),
        (r"<\s*windows\.h\s*>|<\s*process\.h\s*>|<\s*unistd\.h\s*>", "系统进程头文件"),
        (r"\bdlopen\s*\(|\bLoadLibrary\s*\(", "动态加载库"),
        # 沙箱加固：禁止网络 / 文件系统 / 内核接口（防止读写判题数据或与宿主机服务通信）
        (r"<\s*(?:sys/socket|netinet/[\w./+-]+|arpa/inet|netdb|sys/un|dlfcn|sys/ptrace|"
         r"sys/mount|sys/reboot|sys/klog|sys/stat|fcntl|dirent|fstream|filesystem|"
         r"linux/[\w./+-]+|systemd/[\w./+-]+|dbus/[\w./+-]+)\.?h?\s*>", "系统/网络/文件头文件"),
        (r"\b(?:socket|connect|bind|listen|accept|sendto|recvfrom|getsockname|setsockopt)\s*\(",
         "网络/套接字调用"),
        (r"\b(?:ptrace|mount|umount|reboot|klogctl|unshare|setns|syscall|setuid|setgid|"
         r"chmod|chown|truncate)\s*\(", "系统调用"),
        (r"\b(?:fopen|freopen|open64|creat|unlink|rename)\s*\(|\b(?:if|of)stream\b",
         "文件读写"),
        (r"\bremove\s*\(\s*\"", "删除文件"),
        (r"\b(?:open|openat|creat|mkdir|rmdir|symlink|link|clone|kill)\s*\(", "系统/文件调用"),
    ],
    "plusc": [
        (r"\bsystem\s*\(", "调用 system()"),
        (r"\bpopen\s*\(", "调用 popen()"),
        (r"\bfork\s*\(", "调用 fork()"),
        (r"__asm|__asm__|\basm\s*(?:\(|volatile)", "内联汇编"),
        (r"#\s*pragma\s+omp|<\s*omp\.h\s*>", "并行化（OpenMP）"),
        (r"pthread_|std::thread|<\s*thread\s*>", "多线程并行"),
        (r"\bdlopen\s*\(", "动态加载库"),
        (r"<\s*(?:sys/socket|netinet/[\w./+-]+|arpa/inet|netdb|sys/un|dlfcn|sys/ptrace|"
         r"sys/mount|sys/reboot|sys/klog|sys/stat|fcntl|dirent|fstream|filesystem|"
         r"linux/[\w./+-]+|systemd/[\w./+-]+|dbus/[\w./+-]+)\.?h?\s*>", "系统/网络/文件头文件"),
        (r"\b(?:socket|connect|bind|listen|accept|sendto|recvfrom)\s*\(", "网络/套接字调用"),
        (r"\b(?:fopen|freopen|creat|unlink|rename)\s*\(|\b(?:if|of)stream\b", "文件读写"),
        (r"\b(?:open|openat|mkdir|rmdir|symlink|link|clone|kill)\s*\(", "系统/文件调用"),
    ],
    "python3": [
        (r"\bos\.system\s*\(|\bos\.popen\s*\(", "调用 system/popen"),
        (r"\bsubprocess\b|\bPopen\s*\(", "创建子进程"),
        (r"\bimport\s+os\b|\bfrom\s+os\s+import\b", "导入 os 模块"),
        (r"\bfork\s*\(|\bposix_spawn\b", "创建进程"),
        (r"\bthreading\b|\bmultiprocessing\b|\bconcurrent\.futures\b|\basyncio\b", "并行化"),
        (r"\bctypes\b|\bcffi\b|\b__import__\s*\(", "动态加载/调用原生代码"),
        (r"\bsocket\b|\brequests\b|\burllib\.request\b", "网络访问"),
        (r"\bmmap\b|\bresource\b|\bsignal\b", "系统调用（资源/信号）"),
        # 沙箱加固：禁止文件读写与动态执行（可用字符串拼接绕过模块检查）
        (r"\bimport\s+(?:shutil|importlib|pty|fcntl|pathlib|glob|tempfile|builtins|gc|inspect)\b"
         r"|\bfrom\s+(?:shutil|importlib|pty|fcntl|pathlib|glob|tempfile|builtins|gc|inspect)\s+import\b",
         "导入系统/文件模块"),
        (r"\b(?:eval|exec|compile|getattr|setattr|delattr|globals|locals|vars)\s*\(", "动态执行/反射"),
        (r"\bopen\s*\(", "文件读写（评测只支持标准输入输出）"),
        (r"\b__builtins__\b|\bsys\.modules\b", "访问内建/模块表"),
        (r"__(?:class|base|bases|mro|subclasses|globals|code|closure|dict)__", "访问 Python 内部对象"),
    ],
}


def check_code_safety(code, lang):
    """返回 (是否合规, 原因)。命中禁止项直接判 CE。"""
    import re as _re
    pats = _UNSAFE_PATTERNS.get(lang, _UNSAFE_PATTERNS["cpp14"])
    for pattern, label in pats:
        if _re.search(pattern, code or ""):
            return False, "代码安全检查未通过：" + label + "，该写法在评测中禁止使用"
    return True, ""


# ---------- 讨论区 ----------
def create_post(uid, username, board, problem_id, title, content, is_admin=False):
    board = board if board in ("academic", "problem", "notice") else "academic"
    pid = int(problem_id or 0) if board == "problem" else 0
    if board == "problem" and pid <= 0:
        return None, "题目版必须选择题目编号"
    if board == "notice" and not is_admin:
        return None, "站务板仅管理员可发布公告"
    title, content = (title or "").strip(), (content or "").strip()
    if not title or not content:
        return None, "标题和内容不能为空"
    conn = db()
    cur = conn.execute("""INSERT INTO discussions (uid,username,board,problem_id,title,content)
        VALUES (?,?,?,?,?,?)""", (uid, username, board, pid, title, content))
    conn.commit()
    conn.close()
    new_id = cur.lastrowid
    notify_mentions(content, f"{username} 在讨论《{title}》中提到了你", f"/discuss/{new_id}",
                    actor_uid=uid, actor_name=username)
    return new_id, ""


def list_posts(board=None, problem_id=None, limit=100):
    conn = db()
    conds, vals = [], []
    if board in ("academic", "problem", "notice"):
        conds.append("board=?"); vals.append(board)
    if problem_id:
        conds.append("problem_id=?"); vals.append(int(problem_id))
    where = (" WHERE " + " AND ".join(conds)) if conds else ""
    rows = conn.execute("SELECT d.*,(SELECT COUNT(*) FROM discussion_replies r WHERE r.post_id=d.id) AS replies "
                        "FROM discussions d" + where + " ORDER BY d.id DESC LIMIT ?",
                        vals + [limit]).fetchall()
    conn.close()
    return rows


def get_post(pid):
    conn = db()
    row = conn.execute("SELECT * FROM discussions WHERE id=?", (pid,)).fetchone()
    conn.close()
    return row


def list_notices(limit=5):
    return list_posts("notice", limit=limit)


def list_replies(pid):
    conn = db()
    rows = conn.execute("SELECT * FROM discussion_replies WHERE post_id=? ORDER BY id", (pid,)).fetchall()
    conn.close()
    return rows


def add_reply(pid, uid, username, content):
    content = (content or "").strip()
    if not content:
        return False, "回复内容不能为空"
    conn = db()
    conn.execute("INSERT INTO discussion_replies (post_id,uid,username,content) VALUES (?,?,?,?)",
                 (pid, uid, username, content))
    conn.commit()
    conn.close()
    post = get_post(pid)
    # 通知 @ 提及的人，以及被回复的帖主
    extra = [post["uid"]] if post else []
    notify_mentions(content, f"{username} 回复了讨论《{post['title'] if post else pid}》",
                    f"/discuss/{pid}", actor_uid=uid, actor_name=username, extra=extra)
    return True, ""


def delete_post(pid, actor_uid=None, actor_name=""):
    """删除讨论：先给帖主与参与回复的人发通知，再删除数据。"""
    post = get_post(pid)
    if post:
        conn = db()
        uids = {post["uid"]}
        for r in conn.execute("SELECT DISTINCT uid FROM discussion_replies WHERE post_id=?", (pid,)).fetchall():
            uids.add(r["uid"])
        conn.close()
        for u in uids:
            notify(u, "discussion", f"讨论《{post['title']}》已被删除",
                   body=(f"处理人：{actor_name}" if actor_name else ""), link="/discuss")
    conn = db()
    conn.execute("DELETE FROM discussion_replies WHERE post_id=?", (pid,))
    conn.execute("DELETE FROM discussions WHERE id=?", (pid,))
    conn.commit()
    conn.close()


# ---------- 专栏文章 ----------
ARTICLE_CATEGORIES = (
    ("personal", "个人记录"), ("solution", "题解"), ("algorithm", "算法·理论"),
    ("engineering", "科技·工程"), ("travel", "游记"),
)
ARTICLE_CATEGORY_LABELS = dict(ARTICLE_CATEGORIES)


def create_article(uid, username, category, problem_id, title, content, domain="public"):
    category = category if category in ARTICLE_CATEGORY_LABELS else "personal"
    pid = int(problem_id or 0) if category == "solution" else 0
    if category == "solution" and pid <= 0:
        return None, "题解必须指定题目编号"
    title, content = (title or "").strip(), (content or "").strip()
    if not title or not content:
        return None, "标题和内容不能为空"
    dom = normalize_domain(domain)
    # 新文章一律「未审核」：不出现在专栏区，只能通过链接分享；审核通过后才推荐展示
    conn = db()
    cur = conn.execute("""INSERT INTO articles (uid,username,category,problem_id,title,content,audit_status,domain)
        VALUES (?,?,?,?,?,?,'',?)""", (uid, username, category, pid, title, content, dom))
    conn.commit()
    conn.close()
    aid = cur.lastrowid
    notify_mentions(content, f"{username} 在文章《{title}》中提到了你", f"/article/{aid}",
                    actor_uid=uid, actor_name=username)
    return aid, ""


def update_article(aid, category, problem_id, title, content, domain=None):
    category = category if category in ARTICLE_CATEGORY_LABELS else "personal"
    pid = int(problem_id or 0) if category == "solution" else 0
    if category == "solution" and pid <= 0:
        return False, "题解必须指定题目编号"
    title, content = (title or "").strip(), (content or "").strip()
    if not title or not content:
        return False, "标题和内容不能为空"
    conn = db()
    # 内容改了就回到「未审核」：之前通过审核的也不再推荐展示，需要重新申请
    conn.execute("""UPDATE articles SET category=?,problem_id=?,title=?,content=?,audit_status='',
        audit_uid=0,audit_note='',audited_at='',updated_at=datetime('now','localtime') WHERE id=?""",
                 (category, pid, title, content, aid))
    if domain is not None:
        conn.execute("UPDATE articles SET domain=? WHERE id=?", (normalize_domain(domain), aid))
    conn.commit()
    conn.close()
    return True, ""


def list_articles(uid=None, category=None, limit=1000):
    conn = db()
    conds, vals = [], []
    if uid is not None:
        conds.append("uid=?"); vals.append(int(uid))
    if category in ARTICLE_CATEGORY_LABELS:
        conds.append("category=?"); vals.append(category)
    where = (" WHERE " + " AND ".join(conds)) if conds else ""
    rows = conn.execute("SELECT * FROM articles" + where + " ORDER BY id DESC LIMIT ?",
                        vals + [limit]).fetchall()
    conn.close()
    return rows


def get_article(aid):
    conn = db()
    row = conn.execute("SELECT * FROM articles WHERE id=?", (aid,)).fetchone()
    conn.close()
    return row


AUDIT_LABELS = {"pending": "审核中", "approved": "已推荐", "rejected": "已驳回", "": "未审核"}


def set_article_domain(aid, domain):
    conn = db()
    conn.execute("UPDATE articles SET domain=? WHERE id=?", (normalize_domain(domain), aid))
    conn.commit()
    conn.close()
    return normalize_domain(domain)


def article_audit_state(a):
    """'' 未审核 / pending 审核中 / approved 已通过（推荐展示） / rejected 已驳回"""
    return (a["audit_status"] or "") if a else ""


def article_can_view(a, viewer):
    """可见性：
    - 隐藏域：只有作者与内容管理员能看（和题目/比赛的隐藏域一致）；
    - 已驳回：只有作者与审核员能看；
    - 其余（含未审核 / 审核中）：**任何人都可以凭链接访问**，只是不会出现在专栏区列表里。
    """
    if not a:
        return False
    dom = (a["domain"] if "domain" in a.keys() else "public") or "public"
    uid = viewer["uid"] if viewer else 0
    privileged = bool(viewer and (uid == 1 or has_any_perm(viewer)))
    if dom == "hidden":
        return bool(viewer) and (uid == a["uid"] or privileged)
    if (a["audit_status"] or "") == "rejected":
        return bool(viewer) and (uid == a["uid"] or has_perm(viewer, "solution") or privileged)
    return True


def article_listable(a, viewer, show_all=False):
    """是否出现在专栏区列表：公开域 + 已通过审核；作者本人/管理员筛选时可见全部。"""
    if not a:
        return False
    dom = (a["domain"] if "domain" in a.keys() else "public") or "public"
    uid = viewer["uid"] if viewer else 0
    if dom == "hidden" and not (viewer and (uid == a["uid"] or uid == 1 or has_any_perm(viewer))):
        return False
    if show_all:
        return article_can_view(a, viewer)
    return (a["audit_status"] or "") == "approved" and article_can_view(a, viewer)


def list_solutions(pid, viewer=None):
    """某题已通过审核的题解，按人气（浏览量）降序。"""
    conn = db()
    rows = conn.execute("""SELECT * FROM articles WHERE category='solution' AND problem_id=?
        AND (audit_status='approved' OR audit_status IS NULL OR audit_status='')
        ORDER BY views DESC, id DESC""", (pid,)).fetchall()
    conn.close()
    out = [r for r in rows]
    mine = []
    if viewer:
        conn = db()
        mine = conn.execute("""SELECT * FROM articles WHERE category='solution' AND problem_id=?
            AND uid=? AND audit_status IN ('pending','rejected') ORDER BY id DESC""",
                            (pid, viewer["uid"])).fetchall()
        conn.close()
    return out + mine


def list_pending_articles(limit=200):
    """待审核队列：所有「审核中」的专栏与题解（审核在工单里做，这里只做总览）。"""
    conn = db()
    rows = conn.execute("""SELECT * FROM articles WHERE audit_status='pending' ORDER BY id""").fetchall()
    conn.close()
    return rows[:limit]


def list_pending_solutions(limit=200):
    """兼容旧调用：只看题解的待审核队列。"""
    conn = db()
    rows = conn.execute("""SELECT * FROM articles WHERE category='solution' AND audit_status='pending'
        ORDER BY id""").fetchall()
    conn.close()
    return rows[:limit]


def audit_article(aid, status, reviewer, note=""):
    """专栏 / 题解审核：status ∈ approved/rejected。通过/驳回都会通知作者。"""
    if status not in ("approved", "rejected"):
        return False, "未知的审核结果"
    a = get_article(aid)
    if not a:
        return False, "文章不存在"
    conn = db()
    conn.execute("""UPDATE articles SET audit_status=?,audit_uid=?,audit_note=?,audited_at=?
        WHERE id=?""", (status, reviewer["uid"], (note or "").strip()[:500], _now_str(), aid))
    conn.commit()
    conn.close()
    label = ARTICLE_CATEGORY_LABELS.get(a["category"], "文章")
    if status == "approved":
        notify(a["uid"], "solution", f"{label}《{a['title']}》已通过审核",
               body=f"审核员：{reviewer['username']}" + (f"；评语：{note}" if note else "")
                    + "；已推荐展示。",
               link=f"/article/{aid}", actor_uid=reviewer["uid"], actor_name=reviewer["username"])
    else:
        notify(a["uid"], "solution", f"{label}《{a['title']}》未通过审核",
               body=(f"审核员：{reviewer['username']}；理由：{note or '未填写'}"),
               link=f"/article/{aid}", actor_uid=reviewer["uid"], actor_name=reviewer["username"])
    return True, ""


def audit_article_by_ticket(tid, aid, status, reviewer, note=""):
    """在工单里处理专栏/题解审核：写审核结果、回复工单、结单（作者会自动收到通知）。"""
    ok, err = audit_article(aid, status, reviewer, note)
    if not ok:
        return False, err, ""
    add_ticket_reply(tid, reviewer["uid"], reviewer["username"],
                     ("审核通过，内容已推荐展示。" if status == "approved"
                      else f"审核驳回：{note or '未填写理由'}"), is_admin=True)
    set_ticket_status(tid, "done" if status == "approved" else "rejected",
                      actor=reviewer,
                      note=("专栏审核通过" if status == "approved" else "专栏审核驳回"))
    return True, "", status


def article_open_audit_ticket(aid):
    """该文章当前处理中的审核工单号；没有返回 0。"""
    conn = db()
    row = conn.execute("""SELECT id FROM tickets WHERE kind='article' AND article_id=?
        AND status IN ('open','processing') ORDER BY id DESC LIMIT 1""", (aid,)).fetchone()
    conn.close()
    return int(row["id"]) if row else 0


def request_article_audit(aid, user):
    """作者（或管理员）为专栏/题解申请审核：状态置为审核中，并生成一条工单。

    审核改在工单里做：管理员会收到工单通知，处理结果也会通知作者，
    避免「在专栏区直接点通过」时没人盯着、内容一多就乱。
    """
    a = get_article(aid)
    if not a:
        return 0, "文章不存在"
    if user["uid"] != a["uid"] and not has_any_perm(user):
        return 0, "只能为自己的文章申请审核"
    if (a["audit_status"] or "") == "approved":
        return 0, "这篇已经通过审核了"
    exist = article_open_audit_ticket(aid)
    if exist:
        return 0, f"已经在工单 #{exist} 里等着审核了，请耐心等待"
    conn = db()
    conn.execute("UPDATE articles SET audit_status='pending' WHERE id=?", (aid,))
    conn.commit()
    conn.close()
    label = ARTICLE_CATEGORY_LABELS.get(a["category"], a["category"])
    body = (f"申请审核{label}《{a['title']}》。\n\n"
            f"- 文章链接：/article/{aid}\n"
            f"- 分类：{label}\n"
            f"- 作者：{a['username']}\n\n"
            f"审核通过后会进入"
            f"{'题目页的题解区' if a['category'] == 'solution' else '专栏区'}推荐展示。")
    tid, err = create_ticket(user["uid"], user["username"], "article",
                             f"专栏审核 #{aid}《{a['title']}》", body, article_id=aid)
    if not tid:
        # 建工单失败，状态回滚
        conn = db()
        conn.execute("UPDATE articles SET audit_status='' WHERE id=?", (aid,))
        conn.commit()
        conn.close()
        return 0, err
    return tid, ""


def bump_article_views(aid):
    conn = db()
    conn.execute("UPDATE articles SET views=views+1 WHERE id=?", (aid,))
    conn.commit()
    conn.close()
    return True


def delete_article(aid):
    conn = db()
    conn.execute("DELETE FROM articles WHERE id=?", (aid,))
    conn.commit()
    conn.close()
    return True


def delete_submission(sid):
    """删除一条提交（数据库记录 + 代码目录）。"""
    sid = int(sid or 0)
    conn = db()
    s = conn.execute("SELECT id,uid,username FROM submissions WHERE id=?", (sid,)).fetchone()
    if not s:
        conn.close()
        return False, "提交不存在"
    conn.execute("DELETE FROM submissions WHERE id=?", (sid,))
    conn.execute("UPDATE hacks SET sid=0 WHERE sid=?", (sid,))
    conn.commit()
    conn.close()
    shutil.rmtree(USERS_DIR / f"{s['uid']}_{s['username']}" / "submissions" / str(sid),
                  ignore_errors=True)
    return True, f"已删除提交 #{sid}"


def delete_ticket(tid, actor_name=""):
    """删除工单（连同回复）。管理员在工单详情/列表/批量操作里使用。"""
    tid = int(tid or 0)
    conn = db()
    t = conn.execute("SELECT id,uid,title FROM tickets WHERE id=?", (tid,)).fetchone()
    if not t:
        conn.close()
        return False, "工单不存在"
    conn.execute("DELETE FROM ticket_replies WHERE ticket_id=?", (tid,))
    conn.execute("DELETE FROM tickets WHERE id=?", (tid,))
    conn.commit()
    conn.close()
    if t["uid"]:
        notify(t["uid"], "ticket", f"工单 #{tid}《{t['title']}》已被删除",
               body=(f"处理人：{actor_name}" if actor_name else ""), link="/tickets")
    return True, f"已删除工单 #{tid}"


def bulk_delete(kind, ids, actor_uid=0, actor_name=""):
    """批量删除：discussion / article / ticket / submission。返回 (成功数, 失败信息列表)。"""
    ok, fail = 0, []
    for i in ids:
        try:
            i = int(i)
        except (TypeError, ValueError):
            continue
        if kind == "discussion":
            delete_post(i, actor_uid=actor_uid, actor_name=actor_name)
            ok += 1
        elif kind == "article":
            good, msg = delete_article(i), ""
            ok += 1 if good else 0
        elif kind == "ticket":
            good, msg = delete_ticket(i, actor_name=actor_name)
            ok += 1 if good else 0
            if not good:
                fail.append(msg)
        elif kind == "submission":
            good, msg = delete_submission(i)
            ok += 1 if good else 0
            if not good:
                fail.append(msg)
        else:
            fail.append(f"不支持的类型 {kind}")
            break
    return ok, fail


# ---------- 工单 ----------
TICKET_TYPES = (
    ("consult", "一般咨询", True),
    ("feedback", "建议/反馈", True),
    ("problem", "题目完善", True),
    ("article", "专栏 / 题解审核", False),
    ("solution", "申请/撤销题解", False),
    ("contest", "申请比赛", False),
    ("perm", "权限变更", False),
    ("deactivate", "申请注销", False),
)
TICKET_TYPE_LABELS = {k: v for k, v, _ in TICKET_TYPES}
TICKET_PUBLIC = {k: public for k, _, public in TICKET_TYPES}

# 「题目完善」工单：需要选择相关题号，并指明完善事项类别
PROBLEM_IMPROVE_ITEMS = (
    ("statement", "题面修缮（表述 / 格式 / 勘误）"),
    ("data", "要求配置 / 加强数据"),
    ("spj", "要求配置 / 加强交互逻辑或 SPJ"),
    ("other", "其它题目相关事项"),
)
PROBLEM_IMPROVE_LABELS = dict(PROBLEM_IMPROVE_ITEMS)
TICKET_PROBLEM_KINDS = ("problem", "solution")   # 可关联题目的工单类型

# 工单状态：区分「处理完毕关闭」与「无意义/不予处理关闭」
TICKET_STATUSES = (
    ("open", "待处理"),
    ("processing", "处理中"),
    ("done", "已完成"),
    ("closed", "已关闭"),
    ("rejected", "已驳回"),
)
TICKET_STATUS_LABELS = dict(TICKET_STATUSES)
TICKET_OPEN_STATUSES = ("open", "processing")   # 视为「正在处理中」的状态
TICKET_CLOSED_STATUSES = ("done", "closed", "rejected")

PERM_TARGETS = tuple((k, lbl) for k, lbl, _ in PERMISSIONS) + (("mute", "禁言状态"),)
PERM_ACTIONS = (("grant", "申请获得"), ("revoke", "申请解除"))


def ticket_status_label(status):
    return TICKET_STATUS_LABELS.get(status or "open", status or "待处理")


def ticket_status_badge(status):
    """状态徽章的 CSS 类（由 oj_server.CSS 提供配色）。"""
    s = status or "open"
    return {"open": "t-open", "processing": "t-processing", "done": "t-done",
            "closed": "t-closed", "rejected": "t-rejected"}.get(s, "t-open")


def unfinished_ticket_count(uid, kind=None):
    """未结束（待处理/处理中）的工单数；kind 指定时只统计该类型。"""
    conn = db()
    sql = "SELECT COUNT(*) FROM tickets WHERE uid=? AND status IN ('open','processing')"
    args = [uid]
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    n = conn.execute(sql, args).fetchone()[0]
    conn.close()
    return n


def create_ticket(uid, username, kind, title, content, problem_id=0, contest_id=0,
                  perm_target="", perm_action="", improve_item="", article_id=0, mute_days=0):
    kind = kind if kind in TICKET_TYPE_LABELS else "consult"
    title, content = (title or "").strip(), (content or "").strip()
    if not title or not content:
        return None, "标题和内容不能为空"
    conn = db()
    u = conn.execute("SELECT is_muted,mute_until,is_admin FROM users WHERE uid=?", (uid,)).fetchone()
    conn.close()
    muted = bool(u and u["is_muted"])
    if muted and (u["mute_until"] or "").strip() and _now_str() > u["mute_until"]:
        muted = False   # 已到期
    if muted:
        if kind != "perm":
            return None, "你当前处于禁言状态，只能提交「权限变更」工单（用于申请权限或申请解除禁言）"
        # 禁言期间同一时间只允许一个处理中的权限变更工单（其它工单不阻塞申诉）
        if unfinished_ticket_count(uid, kind="perm") > 0:
            return None, "禁言期间同时只能有一个处理中的工单，请等待当前工单处理完毕"
    if kind == "perm":
        if perm_action == "unmute":      # 兼容旧表单：申请解除禁言
            perm_target, perm_action = "mute", "revoke"
        if perm_target not in dict(PERM_TARGETS):
            perm_target = ""
        perm_action = perm_action if perm_action in ("grant", "revoke") else "grant"
        if perm_target == "mute" and perm_action == "grant" and muted:
            return None, "你已处于禁言状态，无需再次申请禁言"
    else:
        perm_target, perm_action = "", ""

    # 关联项按类型规范化：题目类工单只带题号、比赛类工单只带比赛号，其余一律清空。
    # 这样即便前端误提交/伪造，申请比赛工单也不会关联题目。
    pid = int(problem_id or 0)
    cid = int(contest_id or 0)
    if kind == "contest":
        pid = 0
    elif kind in TICKET_PROBLEM_KINDS:
        cid = 0
    else:
        pid, cid = 0, 0
    improve_item = (improve_item if improve_item in PROBLEM_IMPROVE_LABELS else "other") \
        if kind == "problem" else ""
    aid_rel = int(article_id or 0) if kind == "article" else 0
    if kind == "perm" and perm_target == "mute" and perm_action == "grant":
        try:
            md = int(mute_days or 0)
        except (TypeError, ValueError):
            md = 7
        mute_days = max(0, min(30, md))   # 0 = 永久
    else:
        mute_days = 0

    conn = db()
    if kind == "problem":
        if pid <= 0:
            conn.close()
            return None, "「题目完善」工单必须选择相关题目"
        if not conn.execute("SELECT 1 FROM problems WHERE id=?", (pid,)).fetchone():
            conn.close()
            return None, "相关题目不存在，请重新选择"
    if kind == "article":
        pid, cid = 0, 0
        if aid_rel <= 0:
            conn.close()
            return None, "「专栏 / 题解审核」工单必须指定文章"
        if not conn.execute("SELECT 1 FROM articles WHERE id=?", (aid_rel,)).fetchone():
            conn.close()
            return None, "要审核的文章不存在"
    cur = conn.execute("""INSERT INTO tickets (uid,username,kind,problem_id,contest_id,title,content,
        perm_target,perm_action,improve_item,article_id,mute_days) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (uid, username, kind, pid, cid, title, content,
                        perm_target, perm_action, improve_item, aid_rel, mute_days))
    conn.commit()
    conn.close()
    tid = cur.lastrowid
    notify_mentions(content, f"{username} 在工单 #%d 中提到了你" % tid, f"/ticket/{tid}",
                    actor_uid=uid, actor_name=username)
    # 通知工单管理员有新的待处理工单
    conn = db()
    mgrs = conn.execute("SELECT uid FROM users WHERE perm_ticket=1 AND is_banned=0 AND uid!=?",
                        (uid,)).fetchall()
    conn.close()
    for m in mgrs:
        notify(m["uid"], "ticket", f"新工单 #{tid}：{title}",
               body=f"{username} · {TICKET_TYPE_LABELS[kind]}", link=f"/ticket/{tid}",
               actor_uid=uid, actor_name=username)
    return tid, ""


def can_see_ticket(t, uid, is_manager=False):
    if not t:
        return False
    if is_manager or TICKET_PUBLIC.get(t["kind"], False):
        return True
    return bool(uid and uid == t["uid"])


def can_manage_tickets(user):
    """工单管理权（含用户管理）。题解审核员等其它管理权限不能看隐藏工单。"""
    return has_perm(user, "ticket")


def list_tickets(uid=None, is_admin=False):
    conn = db()
    rows = conn.execute("""SELECT t.*,(SELECT COUNT(*) FROM ticket_replies r WHERE r.ticket_id=t.id) AS replies
        FROM tickets t ORDER BY t.id DESC""").fetchall()
    conn.close()
    return [r for r in rows if can_see_ticket(r, uid, is_admin)]


def get_ticket(tid):
    conn = db()
    row = conn.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    conn.close()
    return row


def list_ticket_replies(tid):
    conn = db()
    rows = conn.execute("SELECT * FROM ticket_replies WHERE ticket_id=? ORDER BY id", (tid,)).fetchall()
    conn.close()
    return rows


def add_ticket_reply(tid, uid, username, content, is_admin=False):
    content = (content or "").strip()
    if not content:
        return False, "回复内容不能为空"
    conn = db()
    conn.execute("""INSERT INTO ticket_replies (ticket_id,uid,username,is_admin,content)
        VALUES (?,?,?,?,?)""", (tid, uid, username, 1 if is_admin else 0, content))
    t = conn.execute("SELECT status,uid,title FROM tickets WHERE id=?", (tid,)).fetchone()
    # 管理员回复待处理工单 → 自动转为「处理中」；已结束的工单不自动重开
    new_status = t["status"] if t else "open"
    if t and is_admin and t["status"] == "open":
        new_status = "processing"
    conn.execute("UPDATE tickets SET status=?, updated_at=datetime('now','localtime') WHERE id=?",
                 (new_status, tid))
    conn.commit()
    conn.close()
    if t:
        notify(t["uid"], "ticket", f"工单 #{tid} 有新回复",
               body=f"{username}：{content[:80]}", link=f"/ticket/{tid}",
               actor_uid=uid, actor_name=username)
    notify_mentions(content, f"工单 #{tid} 的回复中提到了你", f"/ticket/{tid}",
                    actor_uid=uid, actor_name=username)
    return True, ""


def set_ticket_status(tid, status, actor=None, note=""):
    """设定工单状态，并通知发起人。"""
    if status not in TICKET_STATUS_LABELS:
        status = "open"
    conn = db()
    t = conn.execute("SELECT uid,title,status FROM tickets WHERE id=?", (tid,)).fetchone()
    if not t:
        conn.close()
        return False, "工单不存在"
    conn.execute("UPDATE tickets SET status=?, updated_at=datetime('now','localtime') WHERE id=?",
                 (status, tid))
    conn.commit()
    conn.close()
    if t["status"] != status:
        who = actor["username"] if actor else "管理员"
        notify(t["uid"], "ticket", f"工单 #{tid} 状态变更为「{ticket_status_label(status)}」",
               body=(note or f"处理人：{who}"), link=f"/ticket/{tid}",
               actor_uid=(actor["uid"] if actor else 0), actor_name=who)
    return True, ""


def approve_perm_ticket(tid, actor):
    """处理权限变更工单：授予/解除目标权限，或解除禁言。"""
    t = get_ticket(tid)
    if not t or t["kind"] != "perm":
        return False, "工单不存在或不是权限变更工单"
    target = (t["perm_target"] or "").strip()
    action = (t["perm_action"] or "grant").strip()
    conn = db()
    u = conn.execute("SELECT * FROM users WHERE uid=?", (t["uid"],)).fetchone()
    conn.close()
    if not u:
        return False, "申请人不存在"
    if action == "unmute" or (target == "mute" and action == "revoke"):
        unmute_user(t["uid"])
        msg = "已解除该用户的禁言。"
    elif target == "mute" and action == "grant":
        try:
            days = max(0, min(30, int(_uval(t, "mute_days", 0) or 0)))
        except (TypeError, ValueError):
            days = 7
        ok, err = mute_user(t["uid"], days=days,
                            reason=f"本人申请禁言（工单 #{tid}）", by_uid=actor["uid"])
        if not ok:
            return False, err
        msg = f"已按本人申请禁言{'永久' if days <= 0 else str(days) + ' 天'}。"
    elif target == "mute":
        return False, "「禁言状态」只能申请解除或本人自请禁言"
    elif target in dict(PERM_TARGETS):
        give = (action == "grant")
        cur = get_perms(t["uid"])
        cur[target] = give
        set_perms(t["uid"], cur)
        label = dict(PERM_TARGETS)[target]
        msg = f"已{'授予' if give else '解除'}该用户的「{label}」权限。"
        notify(t["uid"], "system", f"权限变更：{label} 已{'授予' if give else '解除'}",
               body=f"处理人：{actor['username']}", link=f"/ticket/{tid}",
               actor_uid=actor["uid"], actor_name=actor["username"])
    else:
        return False, "工单未指定有效的权限项"
    add_ticket_reply(tid, actor["uid"], actor["username"], msg, is_admin=True)
    set_ticket_status(tid, "done", actor=actor, note=msg)
    return True, msg


# ---------- 用户主页文本 ----------
def set_home_text(uid, text):
    conn = db()
    conn.execute("UPDATE users SET home_text=? WHERE uid=?", ((text or "").strip()[:2000], uid))
    conn.commit()
    conn.close()


# ---------- 练习统计（近 N 天）----------
def practice_stats(uid, days=180):
    """返回 (按日期的 AC 数 dict, 各难度已通过题号 dict)。"""
    from datetime import date, timedelta
    conn = db()
    since = (date.today() - timedelta(days=days - 1)).isoformat()
    daily = {}
    for r in conn.execute("""SELECT substr(created_at,1,10) d, COUNT(*) n FROM submissions
        WHERE uid=? AND status='AC' AND created_at>=? GROUP BY d""", (uid, since)).fetchall():
        daily[r["d"]] = r["n"]
    passed = {}
    rows = conn.execute("""SELECT DISTINCT p.id,p.title,p.difficulty FROM submissions s
        JOIN problems p ON s.problem_id=p.id WHERE s.uid=? AND s.status='AC' ORDER BY p.id""", (uid,)).fetchall()
    for r in rows:
        passed.setdefault(normalize_difficulty(r["difficulty"]), []).append((r["id"], r["title"]))
    conn.close()
    return daily, passed


# ===================== 比赛赛制（Contest Rules） =====================
# 规则说明参考 HydroOJ 帮助 / 洛谷乐多赛制 / Codeforces 计分与 Hack。
# 所有赛制都「实时评测」（避免赛后集中评测压垮服务器），差别只在
# 出分时机、榜单可见性、计分公式、罚时与封榜、Hack。
CONTEST_RULES = (
    ("ioi", "IOI", "实时出分、实时排行榜；每道题取历次提交中的最高分，按总分排名（同分并列）。"),
    ("oi", "OI", "实时评测但赛时不出分、不显示排行榜，赛后统一公布；每道题以最后一次提交为准。"),
    ("icpc", "ICPC", "只区分通过 / 未通过，实时排行榜；按过题数降序、罚时升序排名，支持封榜与罚时。"),
    ("leduo", "乐多", "多次提交按比例递减得分，降到下限封底；排行榜显示该题历次折算分的最高值。"),
    ("atcoder", "AtCoder", "实时出分与排行榜；按总分降序、同分按罚时（最后通过时刻＋错误罚时）升序排名。"),
    ("codeforces", "Codeforces", "分值随比赛时间与错误提交递减并设保底比例，支持 Hack 加减分。"),
    ("ioi_strict", "IOI（严格）", "实时出分但排行榜赛时关闭，赛后展示；按每个子任务（测试点）在历次提交中的最大得分之和计分。"),
)
RULE_KEYS = tuple(k for k, _, _ in CONTEST_RULES)
RULE_LABELS = {k: label for k, label, _ in CONTEST_RULES}
RULE_DESC = {k: desc for k, _, desc in CONTEST_RULES}
DEFAULT_RULE = "ioi"
_TFMT = "%Y-%m-%d %H:%M:%S"

try:
    from datetime import datetime as _datetime
except ImportError:  # pragma: no cover
    _datetime = None
import math as _math


def normalize_rule(v):
    v = (str(v or "")).strip().lower()
    return v if v in RULE_KEYS else DEFAULT_RULE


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


def _minutes_between(start, end):
    """两个时间字符串之间的分钟数（非负）；无法解析返回 0。"""
    a, b = _parse_dt(start), _parse_dt(end)
    if not a or not b:
        return 0
    return max(0, int((b - a).total_seconds() // 60))


def normalize_contest_time(s):
    """把表单里的时间统一成 YYYY-MM-DD HH:MM:SS，保证字符串比较可靠。"""
    d = _parse_dt(s)
    return d.strftime(_TFMT) if d else str(s or "").strip()


def contest_pids(ct):
    raw = str(_rg(ct, "problem_ids", "") or "")
    return [x.strip() for x in raw.split(",") if x.strip()]


def contest_scores_map(ct):
    """{题号字符串: 满分}，与 problem_ids 顺序对齐；缺失或不合法一律补 100。"""
    pids = contest_pids(ct)
    raw = str(_rg(ct, "problem_scores", "") or "")
    parts = [x.strip() for x in raw.split(",")]
    out = {}
    for i, pid in enumerate(pids):
        v = parts[i] if i < len(parts) else ""
        try:
            full = int(float(v))
        except (ValueError, TypeError):
            full = 100
        out[pid] = max(0, min(100000, full))
    return out


def serialize_scores(pids, mapping):
    """把 {pid: 满分} 按题号顺序序列化为 problem_scores 字符串。"""
    return ",".join(str(max(0, int(mapping.get(str(p), 100) or 0))) for p in pids)


def _is_manager(user):
    """管理视角：超级管理员或拥有比赛管理权限。"""
    return bool(user and (user.get("is_admin") or has_perm(user, "contest")))


def contest_settings(ct):
    """把 contests 行解析为完整赛制配置 dict（全部字段带默认值）。"""
    def _i(k, d, lo=None, hi=None):
        try:
            v = int(float(_rg(ct, k, d)))
        except (ValueError, TypeError):
            v = d
        if lo is not None:
            v = max(lo, v)
        if hi is not None:
            v = min(hi, v)
        return v

    def _f(k, d, lo=0.0, hi=1.0):
        try:
            v = float(_rg(ct, k, d))
        except (ValueError, TypeError):
            v = d
        return max(lo, min(hi, v))

    return {
        "id": _rg(ct, "id", 0),
        "title": _rg(ct, "title", ""),
        "start_time": str(_rg(ct, "start_time", "") or ""),
        "end_time": str(_rg(ct, "end_time", "") or ""),
        "rule": normalize_rule(_rg(ct, "rule", DEFAULT_RULE)),
        "pids": contest_pids(ct),
        "scores": contest_scores_map(ct),
        "freeze_time": normalize_contest_time(_rg(ct, "freeze_time", "")),
        "penalty_min": _i("penalty_min", 20, 0, 600),
        "leduo_decay": _f("leduo_decay", 0.95, 0.01, 1.0),
        "leduo_floor": _f("leduo_floor", 0.7, 0.0, 1.0),
        "cf_submit_penalty": _i("cf_submit_penalty", 50, 0, 10000),
        "cf_time_penalty": _i("cf_time_penalty", 250, 1, 100000),
        "cf_min_ratio": _f("cf_min_ratio", 0.3, 0.0, 1.0),
        "hack_enabled": _i("hack_enabled", 0, 0, 1),
        "hack_success_score": _i("hack_success_score", 100, 0, 10000),
        "hack_fail_penalty": _i("hack_fail_penalty", 50, 0, 10000),
        "hack_open": _i("hack_open", 0, 0, 1),
        "rated": _i("rated", 0, 0, 1),
        "rating_done": _i("rating_done", 0, 0, 1),
    }


def parse_contest_form(p):
    """把创建/编辑比赛表单参数净化成可写入 contests 的赛制字段 dict。"""
    def _i(k, d, lo=None, hi=None):
        try:
            v = int(float(p.get(k, d)))
        except (ValueError, TypeError):
            v = d
        if lo is not None:
            v = max(lo, v)
        if hi is not None:
            v = min(hi, v)
        return v

    def _f(k, d, lo=0.0, hi=1.0):
        try:
            v = float(p.get(k, d))
        except (ValueError, TypeError):
            v = d
        return max(lo, min(hi, v))

    return {
        "rule": normalize_rule(p.get("rule")),
        "freeze_time": normalize_contest_time(p.get("freeze_time")),
        "penalty_min": _i("penalty_min", 20, 0, 600),
        "leduo_decay": _f("leduo_decay", 0.95, 0.01, 1.0),
        "leduo_floor": _f("leduo_floor", 0.7, 0.0, 1.0),
        "cf_submit_penalty": _i("cf_submit_penalty", 50, 0, 10000),
        "cf_time_penalty": _i("cf_time_penalty", 250, 1, 100000),
        "cf_min_ratio": _f("cf_min_ratio", 0.3, 0.0, 1.0),
        "hack_enabled": 1 if str(p.get("hack_enabled", "")) in ("1", "on", "yes", "true") else 0,
        "hack_success_score": _i("hack_success_score", 100, 0, 10000),
        "hack_fail_penalty": _i("hack_fail_penalty", 50, 0, 10000),
        "rated": 1 if str(p.get("rated", "")) in ("1", "on", "yes", "true") else 0,
    }


def contest_phase(ct, now=None):
    """before / running / ended。"""
    now = now or _now_str()
    st = str(_rg(ct, "start_time", "") or "")
    et = str(_rg(ct, "end_time", "") or "")
    if st and now < st:
        return "before"
    if et and now > et:
        return "ended"
    return "running"


def contest_board_mode(ct, user=None, now=None):
    """返回 (mode, note)。mode: full / frozen / hidden。
    hidden = 赛制规定赛时不公开排行榜（OI、IOI 严格）；frozen = 封榜中。"""
    s = contest_settings(ct)
    now = now or _now_str()
    phase = contest_phase(ct, now)
    mgr = _is_manager(user)
    if not mgr and phase != "ended" and s["rule"] in ("oi", "ioi_strict"):
        return "hidden", "该赛制的排行榜在比赛结束后公布"
    if not mgr and phase == "running" and s["freeze_time"] and now >= s["freeze_time"]:
        return "frozen", "榜单已封榜，封榜后的提交暂不计入（封榜时刻 %s）" % s["freeze_time"]
    return "full", ""


def contest_score_visible(ct, user=None, now=None):
    """OI 赛时对普通用户隐藏评测分数（赛后公布）；其它赛制始终可见。"""
    s = contest_settings(ct)
    if s["rule"] != "oi":
        return True
    if _is_manager(user):
        return True
    return contest_phase(ct, now) == "ended"


def contest_hack_available(ct, user=None, now=None):
    """(bool, 原因)。启用 Hack 后，比赛结束或管理员开放 Hack 阶段才可进行。"""
    s = contest_settings(ct)
    if not s["hack_enabled"]:
        return False, "本场比赛未启用 Hack"
    if _is_manager(user) or s["hack_open"] or contest_phase(ct, now) == "ended":
        return True, ""
    return False, "比赛结束（或管理员开放 Hack 阶段）后才可进行 Hack"


def _sub_effective(sub, full):
    """把一次评测的原始得分按题目满分折算（含部分分）。"""
    if sub["status"] in ("CE", "PENDING"):
        return 0
    try:
        d = json.loads(sub["detail"]) if str(sub["detail"] or "").startswith("{") else {}
    except (ValueError, TypeError):
        d = {}
    try:
        mx = int(d.get("max_score", 0) or 0)
    except (ValueError, TypeError):
        mx = 0
    if mx <= 0:
        mx = 100
    try:
        sc = int(sub["score"] or 0)
    except (ValueError, TypeError):
        sc = 0
    ratio = min(1.0, max(0.0, sc / float(mx)))
    return int(round(ratio * full))


def _sub_case_scores(sub):
    """返回 (case->score, case->是否AC, 单次评测满分)。供 IOI 严格模式使用。"""
    try:
        d = json.loads(sub["detail"]) if str(sub["detail"] or "").startswith("{") else {}
    except (ValueError, TypeError):
        return {}, {}, 0
    out, ac, mx = {}, {}, 0
    try:
        mx = int(d.get("max_score", 0) or 0)
    except (ValueError, TypeError):
        mx = 0
    for r in d.get("results", []):
        idx = r.get("case")
        if idx is None:
            continue
        try:
            sc = int(r.get("score", 0) or 0)
        except (ValueError, TypeError):
            sc = 0
        out[idx] = sc
        ac[idx] = bool(ac.get(idx)) or r.get("status") == "AC"
    return out, ac, mx


def _strict_best(subs, full):
    """IOI 严格：每个测试点取历次提交中的最大得分再求和。"""
    best, any_ac, mx_total, weighted = {}, {}, 0, False
    for sub in subs:
        if sub["status"] in ("CE", "PENDING"):
            continue
        cases, ac, mx = _sub_case_scores(sub)
        mx_total = max(mx_total, mx)
        for idx, sc in cases.items():
            if sc:
                weighted = True
            best[idx] = max(best.get(idx, 0), sc)
            any_ac[idx] = bool(any_ac.get(idx)) or bool(ac.get(idx))
    if not best:
        return 0
    if weighted:
        denom = mx_total if mx_total > 0 else sum(best.values())
        ratio = min(1.0, sum(best.values()) / float(denom)) if denom > 0 else 0.0
    else:
        # 均分模式：测试点本身无权，按「至少一次通过的测试点数 / 总测试点数」
        ratio = sum(1 for v in any_ac.values() if v) / float(len(best))
    return int(round(ratio * full))


def contest_standings(conn, ct, user=None, now=None, force_full=False, vp_mode=False):
    """按赛制计算排行榜。返回结构化 dict，由 oj_server 负责渲染与署名脱敏。
    vp_mode=True 时只统计 VP 提交，并把每个人的 VP 开始时刻当作比赛开始时刻。"""
    s = contest_settings(ct)
    cid, rule, pids, scores = s["id"], s["rule"], s["pids"], s["scores"]
    now = now or _now_str()
    mode, note = ("full", "") if force_full else contest_board_mode(ct, user, now)
    hidden = (mode == "hidden")
    phase = contest_phase(ct, now)
    starts = {}

    if vp_mode:
        allrows = conn.execute(
            "SELECT * FROM submissions WHERE contest_id=? AND COALESCE(vp,0)>0 ORDER BY id",
            (cid,)).fetchall()
        rows = allrows
        pending = set()
        mode, note, hidden = "full", "", False
        sess = {r["id"]: r for r in conn.execute(
            "SELECT * FROM vp_sessions WHERE contest_id=?", (cid,)).fetchall()}
        for r in allrows:
            ss = sess.get(int(r["vp"] or 0))
            if ss and r["uid"] not in starts:
                starts[r["uid"]] = ss["start_at"]
    else:
        allrows = conn.execute(
            "SELECT * FROM submissions WHERE contest_id=? AND COALESCE(vp,0)=0 ORDER BY id",
            (cid,)).fetchall()
        if mode == "frozen":
            rows = [r for r in allrows if str(r["created_at"] or "") <= s["freeze_time"]]
        else:
            rows = allrows
        pending = set()
        if mode == "frozen":
            for r in allrows:
                if str(r["created_at"] or "") > s["freeze_time"]:
                    pending.add((r["uid"], str(r["problem_id"])))

    # Hack 加减分（成功/失败记录；管理员测试用的 invalid 不计分）
    hack_delta = {}
    if not vp_mode:
        for h in conn.execute(
                "SELECT hacker_uid,delta FROM hacks WHERE contest_id=? AND verdict IN ('success','fail')",
                (cid,)).fetchall():
            try:
                hack_delta[h["hacker_uid"]] = hack_delta.get(h["hacker_uid"], 0) + int(h["delta"] or 0)
            except (ValueError, TypeError):
                pass

    # 按用户 / 题目分组（被 Hack 成功的提交作废，不参与计分）
    by_user = {}
    names = {}
    for r in allrows:
        names.setdefault(r["uid"], r["username"])
    for u in conn.execute("SELECT uid,username FROM users").fetchall():
        names.setdefault(u["uid"], u["username"])
    for r in rows:
        pid = str(r["problem_id"])
        if pid not in scores or int(r["hacked"] or 0):
            continue
        by_user.setdefault(r["uid"], {}).setdefault(pid, []).append(r)

    uids = set(by_user) | set(hack_delta)
    out = []
    for uid in uids:
        cells, total, solved, penalty = {}, 0.0, 0, 0
        t0 = starts.get(uid, s["start_time"])
        for pid in pids:
            subs = by_user.get(uid, {}).get(pid, [])
            full = scores[pid]
            n = len(subs)
            ac_subs = [r for r in subs if r["status"] == "AC"]
            wrong_all = sum(1 for r in subs if r["status"] not in ("AC", "CE"))
            cell = {"score": 0, "text": "—", "cls": "cell-none",
                    "tries": n, "solved": False, "pending": (uid, pid) in pending}
            if rule == "icpc":
                first_ac, wrong_before = None, 0
                for r in subs:
                    if r["status"] == "AC":
                        first_ac = r
                        break
                    if r["status"] != "CE":
                        wrong_before += 1
                if first_ac:
                    rel = _minutes_between(t0, first_ac["created_at"])
                    penalty += rel + s["penalty_min"] * wrong_before
                    solved += 1
                    cell.update(score=1, text="+" + (str(wrong_before) if wrong_before else ""),
                                cls="cell-ac", solved=True)
                elif n:
                    cell.update(text="-" + str(n), cls="cell-wa")
            elif rule == "oi":
                if subs:
                    v = _sub_effective(subs[-1], full)
                    total += v
                    cell.update(score=v, text=str(v), cls=("cell-ac" if v >= full else
                                "cell-part" if v > 0 else "cell-wa" if n else "cell-none"))
            elif rule == "ioi_strict":
                v = _strict_best(subs, full)
                total += v
                cell.update(score=v, text=str(v), cls=("cell-ac" if v >= full else
                            "cell-part" if v > 0 else "cell-wa" if n else "cell-none"))
            elif rule == "leduo":
                best = 0
                for k, r in enumerate(subs):
                    v = _sub_effective(r, full)
                    factor = max(s["leduo_decay"] ** k, s["leduo_floor"])
                    best = max(best, int(round(v * factor)))
                total += best
                cell.update(score=best, text=str(best), cls=("cell-ac" if best >= full else
                            "cell-part" if best > 0 else "cell-wa" if n else "cell-none"))
            elif rule == "atcoder":
                best = max((_sub_effective(r, full) for r in subs), default=0)
                total += best
                cell.update(score=best, text=str(best), cls=("cell-ac" if best >= full else
                            "cell-part" if best > 0 else "cell-wa" if n else "cell-none"))
                if ac_subs:
                    rel = _minutes_between(t0, ac_subs[-1]["created_at"])
                    penalty = max(penalty, rel + s["penalty_min"] * wrong_all)
            elif rule == "codeforces":
                if ac_subs:
                    rel = _minutes_between(t0, ac_subs[-1]["created_at"])
                    raw = full - s["cf_submit_penalty"] * wrong_all - full * rel / float(s["cf_time_penalty"])
                    v = max(int(round(s["cf_min_ratio"] * full)), int(_math.ceil(raw)))
                    v = min(full, v)
                    total += v
                    penalty = max(penalty, rel)
                    cell.update(score=v, text=str(v), cls=("cell-ac" if v >= full else "cell-part"))
                elif n:
                    cell.update(text="-" + str(n), cls="cell-wa")
            else:  # ioi
                best = max((_sub_effective(r, full) for r in subs), default=0)
                total += best
                cell.update(score=best, text=str(best), cls=("cell-ac" if best >= full else
                            "cell-part" if best > 0 else "cell-wa" if n else "cell-none"))
            cells[pid] = cell

        hd = hack_delta.get(uid, 0)
        if rule == "icpc":
            key = (-solved, penalty, -hd)
            shown_total = solved
        else:
            shown_total = int(round(total + hd))
            key = (-shown_total, penalty) if rule in ("atcoder", "codeforces") else (-shown_total,)
        out.append({"uid": uid, "username": names.get(uid, "UID %s" % uid),
                    "cells": cells, "total": shown_total, "solved": solved,
                    "penalty": penalty, "hack": hd, "rank": 0, "_key": key})

    out.sort(key=lambda r: (r["_key"], r["uid"]))
    prev, rank = None, 0
    for i, r in enumerate(out):
        if r["_key"] != prev:
            rank = i + 1
            prev = r["_key"]
        r["rank"] = rank
        r.pop("_key", None)

    letters = {pid: (chr(65 + i) if i < 26 else str(i + 1)) for i, pid in enumerate(pids)}
    return {"rule": rule, "pids": pids, "letters": letters, "scores": scores,
            "rows": out, "mode": mode, "hidden": hidden, "note": note,
            "frozen": mode == "frozen", "phase": phase, "settings": s,
            "hack_enabled": bool(s["hack_enabled"])}


# ---------- Hack（参照 Codeforces）----------
def run_on_input(code, lang, stdin_data, tl_ms=1000, mem_bytes=256 * MB):
    """用给定输入运行一次提交，返回 (status, 输出/错误信息)。"""
    safe, reason = check_code_safety(code, lang)
    if not safe:
        return "CE", reason
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    wd = Path(tempfile.mkdtemp(prefix="hack_", dir=str(RUN_DIR)))
    try:
        ok, msg, run_cmd = compile_code(lang, code, wd)
        if not ok:
            return "CE", str(msg).replace(str(wd) + os.sep, "").replace(str(wd), "")
        try:
            r = subprocess.run(run_cmd, input=stdin_data.encode("utf-8", errors="replace"),
                               capture_output=True, timeout=max(0.1, min(10.0, tl_ms / 1000.0)),
                               cwd=str(wd), preexec_fn=_limits_preexec(mem_bytes))
        except subprocess.TimeoutExpired:
            return "TLE", ""
        except Exception as e:
            return "RE", str(e)
        if r.returncode != 0:
            return "RE", _decode_console(r.stderr)[:300]
        return "AC", _decode_console(r.stdout)
    finally:
        shutil.rmtree(wd, ignore_errors=True)


def auto_lock_finished(conn, ct):
    """比赛结束 / 管理员开放 Hack 阶段后，自动把本赛全部通过提交视为「已锁定」。
    选手也可在比赛进行中主动锁定自己的提交，让他人提前 Hack（CF 的 lock 语义）。"""
    s = contest_settings(ct)
    if not s["hack_enabled"]:
        return
    if contest_phase(ct) == "ended" or s["hack_open"]:
        conn.execute("""UPDATE submissions SET locked=1
            WHERE contest_id=? AND status='AC' AND COALESCE(locked,0)=0
            AND COALESCE(vp,0)=0""", (s["id"],))
        conn.commit()


def lock_submission(conn, sid, uid, is_manager=False):
    """锁定一条提交（仅本人或管理权限）。返回 (ok, 原因)。"""
    s = conn.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
    if not s:
        return False, "提交不存在"
    if not is_manager and s["uid"] != uid:
        return False, "只能锁定自己的提交"
    if s["status"] != "AC":
        return False, "只能锁定已通过的提交"
    cid = int(s["contest_id"] or 0)
    if not cid:
        return False, "该提交不属于任何比赛"
    ct = conn.execute("SELECT * FROM contests WHERE id=?", (cid,)).fetchone()
    if ct is None or not contest_settings(ct)["hack_enabled"]:
        return False, "该比赛未启用 Hack"
    if int(s["locked"] or 0):
        return True, "该提交已锁定"
    conn.execute("UPDATE submissions SET locked=1 WHERE id=?", (sid,))
    conn.commit()
    return True, "已锁定"


def contest_hack_targets(conn, ct, limit=200):
    """本赛可被 Hack 的提交：必须已锁定（比赛结束会自动锁定）且未被 Hack 成功。"""
    auto_lock_finished(conn, ct)
    cid = _rg(ct, "id", 0)
    return [dict(r) for r in conn.execute(
        """SELECT s.id,s.uid,s.username,s.problem_id,s.status,s.created_at,s.locked
           FROM submissions s WHERE s.contest_id=? AND s.status='AC'
           AND COALESCE(s.locked,0)=1 AND COALESCE(s.hacked,0)=0 AND COALESCE(s.vp,0)=0
           ORDER BY s.id DESC LIMIT ?""",
        (cid, limit)).fetchall()]


def list_hacks(conn, cid, limit=100):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM hacks WHERE contest_id=? ORDER BY id DESC LIMIT ?",
        (cid, limit)).fetchall()]


def set_hack_open(cid, value):
    conn = db()
    conn.execute("UPDATE contests SET hack_open=? WHERE id=?", (1 if value else 0, cid))
    conn.commit()
    conn.close()


def perform_hack(conn, ct, hacker, sid, input_data, now=None):
    """执行一次 Hack。返回 (ok, verdict, msg, delta)。
    verdict: success / fail / invalid（invalid 不计罚分，也不写成功/失败记录）。"""
    s = contest_settings(ct)
    cid = s["id"]
    available, why = contest_hack_available(ct, hacker, now)
    if not available:
        return False, "invalid", why, 0
    auto_lock_finished(conn, ct)
    data = str(input_data or "")
    if not data.strip() or len(data.encode("utf-8", errors="replace")) > 4096:
        return False, "invalid", "Hack 输入不能为空，且不得超过 4KB", 0
    target = conn.execute("SELECT * FROM submissions WHERE id=? AND contest_id=?",
                          (sid, cid)).fetchone()
    if not target:
        return False, "invalid", "目标提交不存在或不属于本场比赛", 0
    if target["uid"] == hacker["uid"]:
        return False, "invalid", "不能 Hack 自己的提交", 0
    if target["status"] != "AC":
        return False, "invalid", "只能 Hack 已通过（AC）的提交", 0
    if int(target["hacked"] or 0):
        return False, "invalid", "该提交已被 Hack 成功", 0
    if not int(target["locked"] or 0):
        return False, "invalid", "该提交尚未锁定，需由提交者锁题后才能 Hack", 0
    if conn.execute("SELECT 1 FROM hacks WHERE sid=? AND hacker_uid=? AND verdict!='invalid'",
                    (sid, hacker["uid"])).fetchone():
        return False, "invalid", "你已经对该提交发起过 Hack", 0

    # 标准答案：同题已通过且未作废的其它提交，优先出题人，其次最早的一条
    prow = conn.execute("SELECT owner_uid FROM problems WHERE id=?",
                        (target["problem_id"],)).fetchone()
    owner_uid = prow["owner_uid"] if prow else 0
    candidates = conn.execute(
        """SELECT * FROM submissions WHERE problem_id=? AND status='AC'
           AND COALESCE(hacked,0)=0 AND id<>? ORDER BY id""",
        (target["problem_id"], sid)).fetchall()
    if not candidates:
        return False, "invalid", "该题暂无可作为标准答案的通过提交，无法 Hack", 0
    jury = next((r for r in candidates if r["uid"] == owner_uid), candidates[0])
    target_code, jury_code = read_submission_code(target), read_submission_code(jury)
    if not target_code or not jury_code:
        return False, "invalid", "提交源代码缺失，无法 Hack", 0

    tl, mem = 1000, 256 * MB
    got = read_problem_text(target["problem_id"])
    if got:
        try:
            tl = int(got[2].get("time_limit", 1000) or 1000)
            mem = int(got[2].get("memory_limit", 256 * MB) or 256 * MB)
        except (ValueError, TypeError, AttributeError):
            pass

    js, jout = run_on_input(jury_code, jury["language"], data, tl, mem)
    if js != "AC":
        return False, "invalid", "标准程序在该输入上运行失败（%s），请改用合法输入" % js, 0
    ts, tout = run_on_input(target_code, target["language"], data, tl, mem)
    success = (ts != "AC") or (_norm(tout) != _norm(jout))
    if success:
        conn.execute("UPDATE submissions SET hacked=1 WHERE id=?", (sid,))
        verdict, delta = "success", int(s["hack_success_score"])
        msg = "Hack 成功！目标提交在该输入上未通过，成绩已作废"
    else:
        verdict, delta = "fail", -int(s["hack_fail_penalty"])
        msg = "Hack 失败：目标提交输出正确"
    conn.execute(
        """INSERT INTO hacks (contest_id,problem_id,sid,hacker_uid,hacker_name,input_data,
           verdict,jury_status,target_status,delta) VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (cid, target["problem_id"], sid, hacker["uid"], hacker["username"], data,
         verdict, js, ts, delta))
    conn.commit()
    return True, verdict, msg, delta


# ---------- 题单（训练清单）----------
def create_list(uid, username, title, description="", domain="public"):
    title = (title or "").strip()
    if not title:
        return None, "题单标题不能为空"
    conn = db()
    cur = conn.execute("""INSERT INTO problem_lists (owner_uid,owner_name,title,description,domain)
        VALUES (?,?,?,?,?)""",
        (uid, username, title, (description or "").strip(), normalize_domain(domain)))
    conn.commit()
    conn.close()
    return cur.lastrowid, ""


def update_list(lid, title, description="", domain="public"):
    title = (title or "").strip()
    if not title:
        return False, "题单标题不能为空"
    conn = db()
    conn.execute("""UPDATE problem_lists SET title=?,description=?,domain=?,
        updated_at=datetime('now','localtime') WHERE id=?""",
        (title, (description or "").strip(), normalize_domain(domain), lid))
    conn.commit()
    conn.close()
    return True, ""


def delete_list(lid):
    conn = db()
    conn.execute("DELETE FROM problem_list_items WHERE list_id=?", (lid,))
    conn.execute("DELETE FROM problem_lists WHERE id=?", (lid,))
    conn.commit()
    conn.close()


def get_list(lid):
    conn = db()
    row = conn.execute("SELECT * FROM problem_lists WHERE id=?", (lid,)).fetchone()
    conn.close()
    return row


def list_lists(owner_uid=None, viewer=None):
    conn = db()
    sql = """SELECT l.*,(SELECT COUNT(*) FROM problem_list_items i WHERE i.list_id=l.id) AS n_items
        FROM problem_lists l"""
    args = []
    if owner_uid:
        sql += " WHERE l.owner_uid=?"
        args.append(owner_uid)
    sql += " ORDER BY l.updated_at DESC, l.id DESC"
    rows = conn.execute(sql, args).fetchall()
    conn.close()
    return [r for r in rows if can_see(viewer, r["domain"])]


def list_items(lid):
    conn = db()
    rows = conn.execute("""SELECT i.*,p.title,p.difficulty,p.tags,p.domain FROM problem_list_items i
        LEFT JOIN problems p ON p.id=i.problem_id WHERE i.list_id=?
        ORDER BY i.sort_order, i.id""", (lid,)).fetchall()
    conn.close()
    return rows


# 普通用户每题单最多放这么多题（管理员/题管不限）；洛谷也是 50
MAX_LIST_ITEMS = 50


def count_list_items(lid):
    conn = db()
    n = conn.execute("SELECT COUNT(*) FROM problem_list_items WHERE list_id=?", (lid,)).fetchone()[0]
    conn.close()
    return n


def add_list_problem(lid, pid, note="", limit=None):
    conn = db()
    p = conn.execute("SELECT id FROM problems WHERE id=?", (pid,)).fetchone()
    if not p:
        conn.close()
        return False, "题目不存在"
    if conn.execute("SELECT 1 FROM problem_list_items WHERE list_id=? AND problem_id=?",
                    (lid, pid)).fetchone():
        conn.close()
        return False, "该题已在题单中"
    if limit:
        n = conn.execute("SELECT COUNT(*) FROM problem_list_items WHERE list_id=?",
                         (lid,)).fetchone()[0]
        if n >= int(limit):
            conn.close()
            return False, f"每题单最多 {int(limit)} 道题，请分成多个题单"
    nxt = conn.execute("SELECT COALESCE(MAX(sort_order),0)+1 FROM problem_list_items WHERE list_id=?",
                       (lid,)).fetchone()[0]
    conn.execute("INSERT INTO problem_list_items (list_id,problem_id,note,sort_order) VALUES (?,?,?,?)",
                 (lid, pid, (note or "").strip(), nxt))
    conn.execute("UPDATE problem_lists SET updated_at=datetime('now','localtime') WHERE id=?", (lid,))
    conn.commit()
    conn.close()
    return True, ""


def remove_list_problem(lid, pid):
    conn = db()
    conn.execute("DELETE FROM problem_list_items WHERE list_id=? AND problem_id=?", (lid, pid))
    conn.execute("UPDATE problem_lists SET updated_at=datetime('now','localtime') WHERE id=?", (lid,))
    conn.commit()
    conn.close()


def reorder_list_items(lid, ordered_pids):
    """按给定的题号顺序重排题单（只认这个题单里现有的题，其它忽略）。"""
    conn = db()
    have = {r[0] for r in conn.execute(
        "SELECT problem_id FROM problem_list_items WHERE list_id=?", (lid,)).fetchall()}
    seq = [int(x) for x in ordered_pids if str(x).strip().isdigit() and int(x) in have]
    seen, order = set(), []
    for pid in seq:                     # 去重，保持首次出现的位置
        if pid not in seen:
            seen.add(pid)
            order.append(pid)
    for pid in sorted(have - seen):     # 没传的按原顺序补在后面
        order.append(pid)
    for i, pid in enumerate(order):
        conn.execute("UPDATE problem_list_items SET sort_order=? WHERE list_id=? AND problem_id=?",
                     (i + 1, lid, pid))
    conn.execute("UPDATE problem_lists SET updated_at=datetime('now','localtime') WHERE id=?", (lid,))
    conn.commit()
    conn.close()
    return len(order)


def user_ac_pids(uid):
    if not uid:
        return set()
    conn = db()
    rows = conn.execute("SELECT DISTINCT problem_id FROM submissions WHERE uid=? AND status='AC'",
                        (uid,)).fetchall()
    conn.close()
    return {r["problem_id"] for r in rows}


def user_tried_pids(uid):
    """提交过但未通过的题号（用于题单列表区分「未尝试」与「提交未通过」）。

    评测中的和主动取消的不算尝试过，避免把还没出结果的提交标成 ✗。
    """
    if not uid:
        return set()
    conn = db()
    rows = conn.execute(
        "SELECT DISTINCT problem_id FROM submissions "
        "WHERE uid=? AND COALESCE(status,'') NOT IN ('AC','PENDING','CANCELLED')",
        (uid,)).fetchall()
    conn.close()
    return {r["problem_id"] for r in rows}


# ---------- 比赛期间题解保护 ----------
def contest_solution_block(conn, pid, user=None, contest_id=0, now=None):
    """比赛模式（含进行中的 VP）下禁止查看题解。返回 (blocked, reason)。

    题目管理权限 / 超级管理员豁免；比赛结束后自动开放。
    """
    if user and has_perm(user, "problem"):
        return False, ""
    now = now or _now_str()
    pid_s = str(pid)

    def used(ct):
        return pid_s in [x.strip() for x in (ct["problem_ids"] or "").split(",") if x.strip()]

    if contest_id:
        ct = conn.execute("SELECT id,title,start_time,end_time,problem_ids FROM contests WHERE id=?",
                          (contest_id,)).fetchone()
        if ct and str(now) <= str(ct["end_time"]):
            return True, "比赛《%s》尚未结束，比赛期间不能查看题解" % ct["title"]
        if ct and user:
            vp = conn.execute("""SELECT end_at FROM vp_sessions WHERE contest_id=? AND uid=?
                AND status='running' ORDER BY id DESC LIMIT 1""",
                (contest_id, user["uid"])).fetchone()
            if vp and str(vp["end_at"]) >= str(now):
                return True, "VP 进行中，不能查看题解"
    # 兜底：题目被某个「限时」比赛（时长 ≤ 30 天）正在使用时也禁止看题解。
    # 常年的练习赛/题单式比赛（例如示例练习赛 2020~2099）不算限时比赛，避免题解被永久封住。
    for ct in conn.execute("SELECT id,title,start_time,end_time,problem_ids FROM contests").fetchall():
        if (str(ct["start_time"]) <= str(now) <= str(ct["end_time"]) and used(ct)
                and _minutes_between(ct["start_time"], ct["end_time"]) <= 30 * 24 * 60):
            return True, ("题目 #%s 正在比赛《%s》中使用，赛后才能查看题解"
                          % (pid_s, ct["title"]))
    # 当前用户有进行中的 VP 时，即使没带 contest 参数也不能看该场赛题的题解
    if user:
        for vp in conn.execute("""SELECT contest_id,end_at FROM vp_sessions
                WHERE status='running' AND uid=?""", (user["uid"],)).fetchall():
            if str(vp["end_at"]) < str(now):
                continue
            ct = conn.execute("SELECT title,problem_ids FROM contests WHERE id=?",
                              (vp["contest_id"],)).fetchone()
            if ct and used(ct):
                return True, "VP 进行中，不能查看题解"
    return False, ""


# ---------- 用户估值（咕值，参照洛谷）----------
# 咕值由五项 0~100 的指标相加而成（总分 0~500），决定用户名颜色。
GUZHI_ITEMS = (
    ("credit", "基础信用", "正常使用账号获得基础分；账号被封禁清零，禁言等处罚扣分，之后随时间逐步恢复"),
    ("community", "社区贡献", "通过审核的题解、专栏文章、讨论与举办公开赛；长期无贡献会缓慢下降"),
    ("contest", "比赛情况", "参加计入 Rating 的比赛即可加分，名次越高分越多；长期不参赛会缓慢下降"),
    ("practice", "练习情况", "在公开题库通过题目，按题目难度非线性加分；长期不刷题会缓慢下降"),
    ("achievement", "获得成就", "通过高难度题、题解人气、比赛前三名、Rating 峰值等站内成就"),
)
GUZHI_LEVELS = ((0, "灰名", "gz-gray"), (100, "蓝名", "gz-blue"),
                (120, "绿名", "gz-green"), (170, "橙名", "gz-orange"),
                (230, "红名", "gz-red"))
GUZHI_TTL_DAYS = 7      # 与洛谷一致：正常情况下一周重算一次


def guzhi_level(total):
    cur = GUZHI_LEVELS[0]
    for lv in GUZHI_LEVELS:
        if total >= lv[0]:
            cur = lv
    return {"name": cur[1], "class": cur[2], "min": cur[0]}


def _days_since(s, now):
    try:
        return max(0.0, (_parse_dt(now) - _parse_dt(s)).total_seconds() / 86400.0)
    except Exception:
        return 0.0


def _guzhi_decay(value, last_active, now, floor=0.6, half_days=180):
    """长期无活动按半衰期缓慢下降，最低保留 floor 比例。"""
    if not last_active or not value:
        return value
    d = _days_since(last_active, now)
    if d <= 30:
        return value
    k = max(floor, 0.5 ** ((d - 30) / half_days))
    return max(0, int(round(value * k)))


def calc_guzhi(uid, conn=None, save=True):
    """重算某用户咕值，返回五项 0~100 与总分（0~500）。"""
    own = conn is None
    conn = conn or db()
    now = _now_str()
    try:
        u = conn.execute("SELECT * FROM users WHERE uid=?", (uid,)).fetchone()
        if not u:
            return None
        # ① 基础信用：正常使用 50 + 持续使用 50；封禁清零，禁言扣 50 并按时间恢复，
        #    再按信用分（处罚扣分）折算；被标记为作弊者时直接归零
        if u["is_banned"]:
            credit = 0
        else:
            n_sub = conn.execute("SELECT COUNT(*) FROM submissions WHERE uid=?", (uid,)).fetchone()[0]
            age = _days_since(u["created_at"], now)
            credit = 50 + (50 if (n_sub > 0 and age >= 3) else 0)
            if u["is_muted"] or (u["muted_at"] or "").strip():
                penalty = 50.0
                if (u["muted_at"] or "").strip():
                    d = _days_since(u["muted_at"], now)
                    penalty -= 50 * (0.5 * min(d, 90) / 90.0
                                     + 0.43 * max(0.0, min(d, 365) - 90) / 275.0)
                credit = max(0, int(round(credit - penalty)))
            cscore = max(0, min(CREDIT_MAX, int(_uval(u, "credit", CREDIT_MAX))))
            credit = max(0, int(round(credit * cscore / float(CREDIT_MAX))))
        if _uval(u, "is_cheater", 0):
            credit = 0
        # ② 社区贡献：过审题解 / 文章 / 讨论 / 公开赛
        sol = conn.execute("""SELECT COUNT(*) FROM articles WHERE uid=? AND category='solution'
            AND COALESCE(audit_status,'approved')='approved'""", (uid,)).fetchone()[0]
        arts = conn.execute("SELECT COUNT(*) FROM articles WHERE uid=? AND category!='solution'",
                            (uid,)).fetchone()[0]
        posts = conn.execute("SELECT COUNT(*) FROM discussions WHERE uid=?", (uid,)).fetchone()[0]
        replies = conn.execute("SELECT COUNT(*) FROM discussion_replies WHERE uid=?", (uid,)).fetchone()[0]
        pub_ct = conn.execute("SELECT COUNT(*) FROM contests WHERE owner_uid=? AND domain='public'",
                              (uid,)).fetchone()[0]
        last_contrib = conn.execute("""SELECT MAX(d) FROM (
            SELECT MAX(created_at) d FROM articles WHERE uid=? UNION ALL
            SELECT MAX(created_at) d FROM discussions WHERE uid=? UNION ALL
            SELECT MAX(created_at) d FROM contests WHERE owner_uid=?)""",
            (uid, uid, uid)).fetchone()[0]
        community = min(100, int(round(18 * sol + 6 * arts + 1.5 * posts
                                       + 0.5 * replies + 12 * pub_ct)))
        community = _guzhi_decay(community, last_contrib, now)
        # ③ 比赛情况：参加 Rated 比赛至少 +1，名次越高分越多
        hs = conn.execute("SELECT rank,created_at FROM rating_history WHERE uid=?", (uid,)).fetchall()
        contest = min(100, sum(max(1, 30 - 5 * (int(h["rank"] or 1) - 1)) for h in hs))
        contest = _guzhi_decay(contest, max((h["created_at"] for h in hs), default=""),
                               now, floor=0.5, half_days=150)
        # ④ 练习情况：公开题库 AC 按难度加权、开方使其非线性
        ac = conn.execute("""SELECT DISTINCT p.id,p.difficulty FROM submissions s
            JOIN problems p ON s.problem_id=p.id WHERE s.uid=? AND s.status='AC'
            AND COALESCE(p.domain,'public')='public'""", (uid,)).fetchall()
        weight = sum(1 + diff_index(r["difficulty"]) for r in ac)
        practice = min(100, int(round(22 * (weight ** 0.5))))
        last_ac = conn.execute("SELECT MAX(created_at) FROM submissions WHERE uid=? AND status='AC'",
                               (uid,)).fetchone()[0]
        practice = _guzhi_decay(practice, last_ac, now)
        # ⑤ 获得成就：高难度题、题解人气、比赛前三、Rating 峰值
        hard = sum(1 for r in ac if diff_index(r["difficulty"]) >= 6)
        views = conn.execute("SELECT COALESCE(SUM(views),0) FROM articles WHERE uid=?",
                             (uid,)).fetchone()[0]
        top3 = conn.execute("SELECT COUNT(*) FROM rating_history WHERE uid=? AND rank<=3",
                            (uid,)).fetchone()[0]
        rmax = int(u["rating_max"] or 1500)
        achievement = min(100, int(round(8 * hard + min(40, views // 10) + 10 * top3
                                         + max(0, (rmax - 1500) // 20))))
        items = {"credit": credit, "community": community, "contest": contest,
                 "practice": practice, "achievement": achievement}
        items = {k: max(0, min(100, int(v))) for k, v in items.items()}
        total = sum(items.values())
        d = {"uid": uid, "items": items, "total": total,
             "level": guzhi_level(total), "updated_at": now}
        if save:
            conn.execute("UPDATE users SET guzhi=?,guzhi_detail=?,guzhi_updated=? WHERE uid=?",
                         (total, json.dumps(d, ensure_ascii=False), now, uid))
            if own:
                conn.commit()
        return d
    finally:
        if own:
            conn.close()


def ensure_guzhi(uid, force=False):
    """按需（超过一周）重算，返回明细 dict。"""
    conn = db()
    u = conn.execute("SELECT guzhi,guzhi_detail,guzhi_updated FROM users WHERE uid=?", (uid,)).fetchone()
    if not u:
        conn.close()
        return None
    if (not force and u["guzhi_updated"]
            and _days_since(u["guzhi_updated"], _now_str()) < GUZHI_TTL_DAYS):
        try:
            d = json.loads(u["guzhi_detail"])
            conn.close()
            return d
        except Exception:
            pass
    d = calc_guzhi(uid, conn=conn, save=True)
    conn.commit()
    conn.close()
    return d


_GUZHI_REFRESH_TS = 0


def refresh_all_guzhi(max_age_seconds=3600):
    """全站重算（供咕值榜调用）；一小时内不重复全量刷新。"""
    global _GUZHI_REFRESH_TS
    if time.time() - _GUZHI_REFRESH_TS < max_age_seconds:
        return
    conn = db()
    uids = [r[0] for r in conn.execute("SELECT uid FROM users").fetchall()]
    for uid in uids:
        try:
            calc_guzhi(uid, conn=conn, save=True)
        except Exception:
            pass
    conn.commit()
    conn.close()
    _GUZHI_REFRESH_TS = time.time()


def guzhi_class(uid):
    """用户名颜色 class（由 oj_server.shown 按请求缓存调用）。"""
    if not uid:
        return "gz-gray"
    conn = db()
    u = conn.execute("SELECT guzhi,guzhi_updated FROM users WHERE uid=?", (uid,)).fetchone()
    conn.close()
    if not u:
        return "gz-gray"
    if not u["guzhi_updated"]:
        try:
            d = ensure_guzhi(uid, force=True)
            return ((d or {}).get("level") or {}).get("class", "gz-gray")
        except Exception:
            return "gz-gray"
    return guzhi_level(int(u["guzhi"] or 0))["class"]


def user_name_class(uid):
    """全站署名颜色优先级：作弊者棕名 > 管理员紫名 > 咕值色。

    「管理员」= 拥有任一管理权限（含 uid=1 超级管理员、is_admin 与残留 perm_user）。
    用 SELECT * + _uval 取值，旧库缺列时也不会抛异常。
    """
    if not uid:
        return "gz-gray"
    conn = db()
    u = conn.execute("SELECT * FROM users WHERE uid=?", (uid,)).fetchone()
    conn.close()
    if not u:
        return "gz-gray"
    if _uval(u, "is_cheater", 0):
        return "name-cheater"
    if (uid == 1 or _uval(u, "is_admin", 0) or _uval(u, "perm_user", 0)
            or any(_uval(u, "perm_" + p, 0) for p, _, _ in PERMISSIONS)):
        return "name-admin"
    if not _uval(u, "guzhi_updated", ""):
        try:
            d = ensure_guzhi(uid, force=True)
            return ((d or {}).get("level") or {}).get("class", "gz-gray")
        except Exception:
            return "gz-gray"
    return guzhi_level(int(_uval(u, "guzhi", 0)))["class"]


def guzhi_rank(limit=100):
    conn = db()
    rows = conn.execute("""SELECT uid,username,guzhi,guzhi_detail,guzhi_updated FROM users
        WHERE is_banned=0 ORDER BY guzhi DESC, uid LIMIT ?""", (limit,)).fetchall()
    conn.close()
    return rows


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


# ---------- 比赛 VP（虚拟参赛）----------
def contest_duration_minutes(ct):
    try:
        m = _minutes_between(ct["start_time"], ct["end_time"])
        return max(1, int(m))
    except Exception:
        return 120


def get_vp(conn, cid, uid):
    return conn.execute("SELECT * FROM vp_sessions WHERE contest_id=? AND uid=? ORDER BY id DESC LIMIT 1",
                        (cid, uid)).fetchone()


def active_vp(conn, cid, uid, now=None):
    """返回仍在进行中的 VP 会话；已超时的自动标记为 finished。"""
    now = now or _now_str()
    row = get_vp(conn, cid, uid)
    if not row:
        return None
    if row["status"] != "running":
        return None
    if str(row["end_at"]) < now:
        conn.execute("UPDATE vp_sessions SET status='finished' WHERE id=?", (row["id"],))
        conn.commit()
        return None
    return row


def start_vp(conn, ct, user, now=None):
    """开始 VP：仅限已结束的比赛，每场每人一次（可重置）。"""
    now = now or _now_str()
    if contest_phase(ct, now) != "ended":
        return None, "比赛尚未结束，无法开始 VP"
    if get_vp(conn, ct["id"], user["uid"]):
        return None, "你已参加本场 VP，如需重来请先点「重置 VP」"
    from datetime import datetime as _dt, timedelta as _td
    try:
        st = _dt.strptime(now, _TFMT)
    except ValueError:
        st = _dt.now()
    end = st + _td(minutes=contest_duration_minutes(ct))
    cur = conn.execute("""INSERT INTO vp_sessions (contest_id,uid,username,start_at,end_at,status)
        VALUES (?,?,?,?,?,'running')""",
        (ct["id"], user["uid"], user["username"], now, end.strftime(_TFMT)))
    conn.commit()
    return cur.lastrowid, ""


def stop_vp(conn, cid, uid, now=None):
    now = now or _now_str()
    conn.execute("UPDATE vp_sessions SET status='finished', end_at=? "
                 "WHERE contest_id=? AND uid=? AND status='running'", (now, cid, uid))
    conn.commit()


def reset_vp(conn, ct, user, now=None):
    """重置 VP：删除本次 VP 产生的提交记录（只删 VP 提交，不动正式成绩），重新开始计时。"""
    conn.execute("DELETE FROM submissions WHERE contest_id=? AND uid=? AND COALESCE(vp,0)>0",
                 (ct["id"], user["uid"]))
    conn.execute("DELETE FROM vp_sessions WHERE contest_id=? AND uid=?", (ct["id"], user["uid"]))
    conn.commit()
    return start_vp(conn, ct, user, now)


def vp_start_map(conn, cid):
    rows = conn.execute("SELECT uid,start_at,end_at FROM vp_sessions WHERE contest_id=? ORDER BY id",
                        (cid,)).fetchall()
    return {r["uid"]: r for r in rows}


# ---------- Rating（赛后 Elo 自动结算）----------
# 单进程内串行化结算，避免后台线程与多个请求同时触发造成重复写入
_RATING_LOCK = threading.Lock()


def rating_title(r):
    try:
        r = int(r)
    except (TypeError, ValueError):
        r = 1500
    for lim, name in ((3000, "Legendary"), (2600, "Grandmaster"), (2400, "Master"),
                      (2100, "Candidate Master"), (1900, "Expert"), (1700, "Specialist"),
                      (1500, "Pupil"), (0, "Newbie")):
        if r >= lim:
            return name
    return "Newbie"


def rating_color(r):
    try:
        r = int(r)
    except (TypeError, ValueError):
        r = 1500
    for lim, color in ((2600, "#ff3333"), (2400, "#ff8c00"), (2100, "#a0a"),
                      (1900, "#0000ff"), (1700, "#03a89e"), (1500, "#808080"), (0, "#808080")):
        if r >= lim:
            return color
    return "#808080"


def calc_rating(conn, ct, now=None):
    """按 Elo 结算一场比赛的 Rating。返回 (ok, msg)。"""
    now = now or _now_str()
    if contest_phase(ct, now) != "ended":
        return False, "比赛尚未结束，无法结算 Rating"
    if not int(_rg(ct, "rated", 0) or 0):
        return False, "本场比赛未设置为计入 Rating"
    if int(_rg(ct, "rating_done", 0) or 0):
        return False, "本场 Rating 已结算，不能重复结算"
    if conn.execute("SELECT 1 FROM rating_history WHERE contest_id=? LIMIT 1", (ct["id"],)).fetchone():
        return False, "本场已有 Rating 记录，不能重复结算"
    board = contest_standings(conn, ct, user=None, now=now, force_full=True)
    rows = [r for r in board["rows"] if r.get("uid")]
    admin_uids = {u["uid"] for u in conn.execute("SELECT uid FROM users WHERE is_admin=1").fetchall()}
    rows = [r for r in rows if r["uid"] not in admin_uids]
    if len(rows) < 1:
        # 无人参赛也把本场标记为「已处理」，否则自动结算会每轮反复重算，页面一直显示待结算
        conn.execute("UPDATE contests SET rating_done=1 WHERE id=?", (ct["id"],))
        conn.commit()
        return True, "本场没有有效参赛者，已自动跳过结算"
    cur = {u["uid"]: int(u["rating"] or 1500) for u in conn.execute("SELECT uid,rating FROM users").fetchall()}
    n = len(rows)
    k = 32.0 * (1.0 + min(n, 30) / 30.0)
    changes = []
    for r in rows:
        ri = cur.get(r["uid"], 1500)
        if n == 1:
            # 单人参赛：仍完成结算（记录 / 通知 / 标记已结算），只是没有对手可比，Rating 不变
            delta = 0
        else:
            exp_sum, act_sum = 0.0, 0.0
            for j in rows:
                if j["uid"] == r["uid"]:
                    continue
                rj = cur.get(j["uid"], 1500)
                exp_sum += 1.0 / (1.0 + 10 ** ((rj - ri) / 400.0))
                if r["rank"] < j["rank"]:
                    act_sum += 1.0
                elif r["rank"] == j["rank"]:
                    act_sum += 0.5
            expected = exp_sum / (n - 1)
            actual = act_sum / (n - 1)
            delta = int(round(k * (actual - expected)))
            delta = max(-150, min(150, delta))
        new = max(100, ri + delta)
        changes.append((r, ri, new, new - ri))
    notes = []
    for r, old, new, delta in changes:
        conn.execute("INSERT INTO rating_history (uid,username,contest_id,contest_title,rank,"
                     "old_rating,new_rating,delta) VALUES (?,?,?,?,?,?,?,?)",
                     (r["uid"], r["username"], ct["id"], ct["title"], r["rank"], old, new, delta))
        conn.execute("""UPDATE users SET rating=?,rating_max=MAX(COALESCE(rating_max,1500),?)
            WHERE uid=?""", (new, new, r["uid"]))
        notes.append((r["uid"], old, new, delta, r["rank"]))
    conn.execute("UPDATE contests SET rating_done=1 WHERE id=?", (ct["id"],))
    conn.commit()
    # 通知放在提交之后，避免 notify 另开连接写库时撞上写锁
    for uid, old, new, delta, rank in notes:
        notify(uid, "rating", "Rating 已更新",
               "比赛《%s》结算完成：%d → %d（%+d），排名第 %d。"
               % (ct["title"], old, new, delta, rank), "/user/%d?tab=rating" % uid)
    tail = "（参赛人数不足 2 人，Rating 不变）" if n == 1 else ""
    return True, "已结算 %d 名选手的 Rating%s" % (len(changes), tail)


def auto_settle_ratings(conn=None, now=None, limit=50):
    """比赛结束后自动结算 Rating，无需人工审批或点击。

    扫描「计入 Rating 且未结算」的比赛，用 contest_phase 判断是否已结束
    （兼容 end_time 中 'T' 与空格两种写法），逐一按 Elo 结算。
    conn 为 None 时自行开关连接；返回本次成功处理的比赛 id 列表。
    """
    now = now or _now_str()
    own = conn is None
    if own:
        conn = db()
    settled = []
    try:
        todo = conn.execute(
            "SELECT * FROM contests WHERE COALESCE(rated,0)=1 AND COALESCE(rating_done,0)=0 "
            "ORDER BY id LIMIT ?", (limit,)).fetchall()
        todo = [ct for ct in todo if contest_phase(ct, now) == "ended"]
        if not todo:
            return settled
        with _RATING_LOCK:
            for ct in todo:
                # 进入锁后重新读取，防止后台线程与请求线程并发重复结算
                fresh = conn.execute("SELECT * FROM contests WHERE id=?", (ct["id"],)).fetchone()
                if not fresh or int(_rg(fresh, "rating_done", 0) or 0):
                    continue
                try:
                    ok, msg = calc_rating(conn, fresh, now=now)
                except Exception as e:
                    # 单场异常不影响其它比赛，也不让自动结算卡死
                    print("[rating] 自动结算比赛 %s 失败：%s" % (fresh["id"], e), flush=True)
                    continue
                if ok:
                    settled.append(fresh["id"])
                    print("[rating] 比赛 %s 已自动结算：%s" % (fresh["id"], msg), flush=True)
    finally:
        if own:
            conn.close()
    return settled


def list_rating_history(uid, limit=200):
    conn = db()
    rows = conn.execute("SELECT * FROM rating_history WHERE uid=? ORDER BY id DESC LIMIT ?",
                        (uid, limit)).fetchall()
    conn.close()
    return rows


def contest_rating_deltas(conn, cid):
    rows = conn.execute("SELECT uid,delta,old_rating,new_rating FROM rating_history WHERE contest_id=?",
                        (cid,)).fetchall()
    return {r["uid"]: r for r in rows}


if __name__ == "__main__":
    init_db()
    seed_demo()
    print("数据库初始化完成:", DB_PATH)
    print("运行配置:", PORTABLE_CONFIG)
