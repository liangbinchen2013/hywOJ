# -*- coding: utf-8 -*-
"""hywOJ v2 Web 服务（兼容入口）。

页面资产与路由已拆分到 ojweb/ 包：state / assets / jobs / base / helpers / uploads /
routes_get / routes_post；本文件只保留启动入口并再导出原有名字。
"""
import os, sys, json, html, urllib.parse, re, time, threading, secrets, shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import datetime

import types as _types

import oj_core as core
import ojweb as _impl

for _n in dir(_impl):
    if _n.startswith("__"):
        continue
    _v = getattr(_impl, _n)
    if isinstance(_v, _types.ModuleType):
        continue
    globals()[_n] = _v
del _n, _v, _types, _impl


def main():
    core.init_db()
    core.seed_demo()
    # 部署体检：systemd 里误设 LimitCPU / LimitAS 会把常驻服务反复杀掉，
    # 从外面看就是「部署完服务器就炸了」。这里尽量自救，救不了就大声提示。
    try:
        for _name, _soft, _hard, _hint in core.check_process_limits():
            print("\n" + "=" * 72, flush=True)
            print("[部署警告] 检测到资源限制 %s = %s（硬上限 %s）" % (_name, _soft, _hard),
                  flush=True)
            print("            %s" % _hint, flush=True)
            print("=" * 72 + "\n", flush=True)
    except Exception as _e:
        print("[部署警告] 资源限制自检失败：%s" % _e, flush=True)
    # 上次运行残留的分片上传临时文件（进程重启后 token 已失效，直接清空）
    try:
        shutil.rmtree(upload_dir(), ignore_errors=True)
        upload_dir()
    except OSError:
        pass
    _si = core.sandbox_info()
    print("[sandbox] backend=%s enabled=%s runner=%s %s" %
          (_si.get("backend"), _si.get("enabled"), _si.get("runner") or "-",
           _si.get("bwrap", "")), flush=True)
    print("[judge] 并行评测 workers=%d（系统核数 %s，默认取一半，可用 HYWOJ_JUDGE_WORKERS 覆盖）"
          % (core.judge_workers(), os.cpu_count()), flush=True)
    _pool = core.slot_stats()
    print("[judge] 并发额度：正常评测 %d，重测可额外用 %d（有重测任务时才开）"
          % (_pool["base"], _pool["extra"]), flush=True)
    if not _si.get("enabled") and os.name == "posix":
        print("[sandbox] 警告：未启用沙箱，提交代码将直接运行（apt install -y bubblewrap 后重启）",
              flush=True)
    # 服务（重新）启动时先补结算一次，覆盖停机期间结束的计分比赛
    _auto_rating_tick()
    _stale = core.fail_stale_pending()
    if _stale:
        print("[judge] 已把 %d 条上次中断的「评测中」记录标记为已中止" % _stale, flush=True)
    threading.Thread(target=_rating_daemon, args=(60,), daemon=True).start()
    srv = BoundedHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"hywOJ v2 running on http://0.0.0.0:{PORT}（并发请求上限 {srv.max_conn}）", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
