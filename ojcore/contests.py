# -*- coding: utf-8 -*-
"""hywOJ 核心子模块：比赛：赛制与计分、Hack、VP、咕值、Rating。

由原 oj_core.py 按功能拆分；对外接口由 oj_core.py 统一再导出，行为不变。
"""
from .common import *
import math as _math
from .common import _TFMT, _rg, _now_str, _parse_dt, _decode_console, CREDIT_MAX, _uval
from .problems import *
from .judge import *
from .judge import _norm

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


def normalize_contest_time_strict(s):
    """严格版：无法解析时返回 None（创建/编辑比赛时拒绝非法时间）。"""
    d = _parse_dt(s)
    return d.strftime(_TFMT) if d else None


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

    jury_job = {"sid": int(jury["id"]), "uid": int(jury["uid"]),
                "username": jury["username"], "lang": jury["language"],
                "kind": "hack-jury", "contest": cid}
    target_job = {"sid": int(target["id"]), "uid": int(target["uid"]),
                  "username": target["username"], "lang": target["language"],
                  "kind": "hack-target", "contest": cid, "hacker_uid": hacker["uid"]}
    js, jout = run_on_input(jury_code, jury["language"], data, tl, mem, job=jury_job)
    if js != "AC":
        return False, "invalid", "标准程序在该输入上运行失败（%s），请改用合法输入" % js, 0
    ts, tout = run_on_input(target_code, target["language"], data, tl, mem, job=target_job)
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


_GUZHI_ASYNC_LOCK = threading.Lock()
_GUZHI_ASYNC_STATE = {"running": False}


def refresh_all_guzhi_async(max_age_seconds=3600):
    """后台触发全站咕值重算，避免咕值榜首屏同步遍历全部用户。"""
    if time.time() - _GUZHI_REFRESH_TS < max_age_seconds:
        return False
    with _GUZHI_ASYNC_LOCK:
        if _GUZHI_ASYNC_STATE["running"]:
            return False
        _GUZHI_ASYNC_STATE["running"] = True

    def _work():
        try:
            refresh_all_guzhi(max_age_seconds)
        finally:
            with _GUZHI_ASYNC_LOCK:
                _GUZHI_ASYNC_STATE["running"] = False

    threading.Thread(target=_work, daemon=True).start()
    return True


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


