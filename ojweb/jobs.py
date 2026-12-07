# -*- coding: utf-8 -*-
"""hywOJ Web 子模块：重测任务进度与 Rating 后台结算。

由原 oj_server.py 按页面资产 / 路由 / 上传 / 基础 Handler 拆分，行为不变。
"""

import os, sys, json, html, urllib.parse, re, time, threading, secrets, shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import datetime

import oj_core as core

from .state import *
from .assets import *


_JOB_LOCK = threading.Lock()
JOB = {"running": False, "total": 0, "done": 0, "ok": 0, "failed": 0,
       "label": "", "errors": [], "finished": False}


def start_rejudge_job(kind, target, label):
    sids = core.list_rejudge_targets(kind, target)
    with _JOB_LOCK:
        if JOB["running"]:
            return None, "已有重测任务在运行"
        JOB.update(running=True, total=len(sids), done=0, ok=0, failed=0,
                   label=label, errors=[], finished=False)
    # 排队中的提交先显示「评测中」，不要继续挂旧结果
    core.mark_submissions_pending(sids)

    def work():
        for sid in sids:
            try:
                good, _, msg = core.rejudge_one(sid)
            except Exception as e:
                good, msg = False, str(e)
            with _JOB_LOCK:
                JOB["done"] += 1
                if good:
                    JOB["ok"] += 1
                else:
                    JOB["failed"] += 1
                    if len(JOB["errors"]) < 20:
                        JOB["errors"].append(f"#{sid}: {msg}")
        with _JOB_LOCK:
            JOB["running"] = False
            JOB["finished"] = True

    threading.Thread(target=work, daemon=True).start()
    return len(sids), ""


def job_snapshot():
    with _JOB_LOCK:
        return dict(JOB)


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


