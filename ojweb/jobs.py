# -*- coding: utf-8 -*-
"""hywOJ Web 子模块：重测任务队列与 Rating 后台结算。

重测任务全部进入**同一个 FIFO 队列**：可以同时提交多个任务（例如先重测题目 3，
再重测比赛 7、再全站），按加入顺序一条提交一条提交地跑，不会互相顶掉。
超出并发额度的重测会卡在 core.judge 的闸门前排队（重测优先级低于选手的实时评测）。
"""

import os, sys, json, html, urllib.parse, re, time, threading, secrets, shutil, queue
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import datetime

import oj_core as core

from .state import *
from .assets import *


_RJ_LOCK = threading.Lock()
_RJ_QUEUE = queue.Queue()     # 队列元素：(任务号, 提交号)
_RJ_TASKS = []                # 最近的任务，新的在前
_RJ_KEEP = 12                 # 最多保留多少个历史任务（状态接口和面板都只展示这些）
_RJ_SEQ = [0]
_RJ_WORKER = None


# ---------- 任务队列 ----------

def _find_task(tid):
    with _RJ_LOCK:
        for t in _RJ_TASKS:
            if t["id"] == tid:
                return t
    return None


def _ensure_worker():
    """懒启动唯一的排队执行线程：它按 FIFO 顺序把队列里的提交喂给 rejudge_one。"""
    global _RJ_WORKER
    with _RJ_LOCK:
        if _RJ_WORKER is not None and _RJ_WORKER.is_alive():
            return
        _RJ_WORKER = threading.Thread(target=_worker_loop, daemon=True, name="rejudge")
        _RJ_WORKER.start()


def _worker_loop():
    while True:
        try:
            tid, sid = _RJ_QUEUE.get()
        except (TypeError, ValueError):
            continue
        task = _find_task(tid)
        if task is None:
            continue
        with _RJ_LOCK:
            cancelled = bool(task["cancelled"])
            if not cancelled:
                task["running"] = True
        good, msg = False, ""
        if not cancelled:
            try:
                good, _status, msg = core.rejudge_one(sid, silent=task["silent"])
            except Exception as e:
                good, msg = False, str(e)
        with _RJ_LOCK:
            task["done"] += 1
            if not cancelled:
                if good:
                    task["ok"] += 1
                else:
                    task["failed"] += 1
                    if len(task["errors"]) < 20:
                        task["errors"].append("#%s: %s" % (sid, msg or "重测失败"))
            if task["done"] >= task["total"]:
                task["running"] = False
                task["finished"] = True


def start_rejudge_job(kind, target, label, silent=False, status_filter=""):
    """把一次重测任务追加到队列末尾，返回 (任务号, 提交条数, 错误信息)。"""
    sids = core.list_rejudge_targets(kind, target, status_filter)
    if not sids:
        return None, 0, "没有需要重测的提交"
    with _RJ_LOCK:
        _RJ_SEQ[0] += 1
        tid = _RJ_SEQ[0]
        task = {"id": tid, "label": label, "total": len(sids), "done": 0, "ok": 0,
                "failed": 0, "running": False, "finished": False, "cancelled": False,
                "silent": bool(silent), "errors": [],
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        _RJ_TASKS.insert(0, task)
        del _RJ_TASKS[_RJ_KEEP:]
    for sid in sids:
        _RJ_QUEUE.put((tid, sid))
    _ensure_worker()
    return tid, len(sids), ""


def cancel_rejudge_jobs():
    """清空还没开始的重测任务：正在跑的那一条会跑完，其余排队条目直接跳过。"""
    n = 0
    with _RJ_LOCK:
        for t in _RJ_TASKS:
            if not t["finished"] and not t["cancelled"]:
                t["cancelled"] = True
                n += 1
    return n


def _task_copy(t):
    d = {k: t.get(k) for k in ("id", "label", "total", "done", "ok", "failed",
                               "running", "finished", "silent", "cancelled", "created_at")}
    d["errors"] = list(t.get("errors") or [])
    return d


def job_snapshot():
    """重测队列状态（JSON 接口 + 面板展示共用）。

    既有字段（running/total/done/ok/failed/label）保持兼容，另外给出 tasks 列表。
    """
    with _RJ_LOCK:
        tasks = [_task_copy(t) for t in _RJ_TASKS]
        queued = _RJ_QUEUE.qsize()
    running = [t for t in tasks if t["running"]]
    cur = running[0] if running else (tasks[0] if tasks else None)
    return {"running": bool(running) or queued > 0,
            "queued": queued,
            "total": sum(t["total"] for t in tasks),
            "done": sum(t["done"] for t in tasks),
            "ok": sum(t["ok"] for t in tasks),
            "failed": sum(t["failed"] for t in tasks),
            "label": (cur or {}).get("label", ""),
            "errors": list((cur or {}).get("errors") or []),
            "finished": (not running) and queued == 0 and bool(tasks),
            "task_count": len(tasks),
            "unfinished": sum(1 for t in tasks if not t["finished"]),
            "tasks": tasks}


def rejudge_state_text(t):
    """单任务状态文案。"""
    if t.get("cancelled") and not t.get("finished"):
        return "已取消"
    if t.get("running"):
        return "运行中"
    if t.get("finished"):
        return "已完成"
    return "排队中"


def rejudge_box_html(limit=8):
    """重测任务列表（服务端首屏渲染；前端轮询用同一套结构覆盖）。"""
    snap = job_snapshot()
    if not snap["tasks"]:
        return '<p class="meta">当前没有重测任务。</p>'
    rows = []
    for t in snap["tasks"][:limit]:
        errs = ('<div class="meta">%s</div>' % esc("；".join(t["errors"]))) if t["errors"] else ""
        silent_tag = ' · <span class="meta">静默</span>' if t["silent"] else ""
        added = (" · 加入于 " + esc(t["created_at"])) if t.get("created_at") else ""
        rows.append(
            '<div class="rj-task"><b>%s</b> · %s%s'
            '<div class="meta">进度 %d/%d · 成功 %d · 失败 %d%s</div>%s</div>'
            % (esc(t["label"]), rejudge_state_text(t), silent_tag,
               t["done"], t["total"], t["ok"], t["failed"], added, errs))
    if snap["queued"]:
        rows.append('<p class="meta">队列中还有 %d 条提交待重测。</p>' % snap["queued"])
    return "".join(rows)


def _auto_rating_tick():
    """请求进来时顺手触发一次 Rating 自动结算（轻量探测，无待结算比赛会立即返回）。"""
    try:
        core.auto_settle_ratings()
    except Exception as e:
        print("[rating] 自动结算触发失败：%s" % e, flush=True)


def _rating_daemon(interval=60):
    """后台定时结算：即使无人访问页面，比赛结束后也会自动完成 Rating 结算。"""
    while True:
        try:
            core.auto_settle_ratings()
        except Exception as e:
            print("[rating] 后台自动结算失败：%s" % e, flush=True)
        time.sleep(interval)
