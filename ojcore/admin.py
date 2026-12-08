# -*- coding: utf-8 -*-
"""hywOJ 核心子模块：管理维护：全站编号前移、重测与迁移。

由原 oj_core.py 按功能拆分；对外接口由 oj_core.py 统一再导出，行为不变。
"""
from .common import *
from .common import _now_str, _rg, _decode_console
from .problems import *
from .judge import *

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


def rejudge_one(sid, silent=False):
    """用题目当前数据重测一条提交，返回 (ok, status, msg)

    silent=True（全站重测用）时不把提交标成「评测中」，也不提前改写任何字段：
    后台默默跑完再一次性更新结果，用户视角完全无感（失败时状态保持原样）。
    """
    conn = db()
    s = conn.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
    conn.close()
    if not s:
        return False, "", "提交记录不存在"
    # 先确认「能测」再置 PENDING：缺源码/缺题目/没测试数据时保持原状态，
    # 避免用户看到永久“评测中”。
    code = read_submission_code(s)
    if code is None:
        return False, "", "源代码文件缺失"
    got = read_problem_text(s["problem_id"])
    if not got:
        return False, "", "题目数据不存在"
    cfg = got[2]
    cases = get_cases_for_judge(s["problem_id"], lazy=True)
    if not cases:
        return False, "", "题目没有测试数据，无法重测"
    old = (s["status"], s["score"], s["runtime"], s["detail"])
    if not silent:
        mark_submissions_pending([sid])
    try:
        result = judge(code, s["language"], cases, cfg.get("scoring", "average"),
                       job={"sid": sid, "uid": s["uid"], "username": s["username"],
                            "rejudge": True})
    except Exception as e:
        # 评测过程本身异常：恢复原状态，别把提交卡死在 PENDING
        conn = db()
        conn.execute("UPDATE submissions SET status=?,score=?,runtime=?,detail=? WHERE id=?",
                     (old[0], old[1], old[2], old[3], sid))
        conn.commit()
        conn.close()
        return False, "", "重测失败：%s" % e
    conn = db()
    conn.execute("UPDATE submissions SET status=?,score=?,runtime=?,detail=? WHERE id=?",
                 (result.status, result.score, result.runtime, result.detail, sid))
    conn.commit()
    conn.close()
    save_submission_files(s["uid"], s["username"], sid, code, s["language"], result)
    return True, result.status, ""


def list_rejudge_targets(kind, target=0, status_filter=""):
    """列出需要重测的提交 id；kind=problem/contest/all。

    status_filter：""=全部，"nonac"=跳过已通过（AC），"ac"=只重测已通过。
    全站重测（kind=all）按提交号顺序返回，先老后新。
    """
    where, args = [], []
    try:
        target = int(target or 0)
    except (TypeError, ValueError):
        target = 0
    if kind == "problem":
        if target <= 0:
            return []
        where.append("problem_id=?")
        args.append(target)
    elif kind == "contest":
        if target <= 0:
            return []
        where.append("contest_id=?")
        args.append(target)
    elif kind != "all":
        return []
    if status_filter == "nonac":
        where.append("status<>'AC'")
    elif status_filter == "ac":
        where.append("status='AC'")
    sql = "SELECT id FROM submissions"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id"
    conn = db()
    rows = conn.execute(sql, args).fetchall()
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


