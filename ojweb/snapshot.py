# -*- coding: utf-8 -*-
"""hywOJ Web 子模块：管理面板「保存 OJ 快照」（需要「备份服务器数据」权限）。

点一下把整个 data/ 打包成 hywoj_data_YYYY-MM-DD.zip（包内结构与「数据导入」一致），
文件先落在服务器 run/snapshots/，再让浏览器下载到本地。
真正的打包逻辑在 ojcore.dataio.build_data_snapshot，这里只负责任务状态与页面片段。
"""
import os, re, time, threading, secrets, urllib.parse
from pathlib import Path

import oj_core as core

from .state import *
from .assets import esc

SNAPSHOT_CONFIRM = "保存快照"
_SNAP_JOBS = {}                       # job_id -> {state,text,pct,started,file,filename}
_SNAP_LOCK = threading.Lock()
_SNAP_BUSY = False                    # 同一时间只跑一个打包任务


def _sweep_jobs():
    now = time.time()
    for k in [k for k, v in _SNAP_JOBS.items() if now - v.get("started", now) > 86400]:
        _SNAP_JOBS.pop(k, None)


def snapshot_busy():
    return _SNAP_BUSY


def snapshot_job_snapshot(job_id):
    with _SNAP_LOCK:
        rec = _SNAP_JOBS.get(str(job_id or ""))
        if not rec:
            return {"state": "unknown", "text": "任务不存在或服务器已重启", "pct": 0}
        out = {"state": rec["state"], "text": rec["text"], "pct": rec["pct"]}
        if rec["state"] == "done":
            out.update({"filename": rec.get("filename", ""),
                        "mb": rec.get("mb", 0),
                        "url": "/admin/snapshot_download?job=" +
                               urllib.parse.quote(str(job_id))})
        return out


def start_snapshot_job():
    """开一个后台打包任务，返回 (job_id, 错误信息)。"""
    global _SNAP_BUSY
    if core.IMPORT_FLAG.is_set():
        return "", "正在导入数据，等导入结束后再保存快照"
    with _SNAP_LOCK:
        if _SNAP_BUSY:
            return "", "已有一个快照任务在进行，请等它完成"
        _sweep_jobs()
        job_id = secrets.token_urlsafe(12)
        _SNAP_JOBS[job_id] = {"state": "running", "text": "准备中…", "pct": 0,
                              "started": time.time(), "file": "", "filename": "", "mb": 0}
        _SNAP_BUSY = True
    threading.Thread(target=_run_snapshot_job, args=(job_id,), daemon=True).start()
    return job_id, ""


def _run_snapshot_job(job_id):
    global _SNAP_BUSY

    def progress(pct, text):
        with _SNAP_LOCK:
            rec = _SNAP_JOBS.get(job_id)
            if rec:
                rec["pct"] = max(0, min(99, int(pct)))
                rec["text"] = text

    state, msg, fname, fpath, mb = "error", "", "", "", 0.0
    built = None
    try:
        core.SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
        # 先打包到任务专属的临时名，成功后换成 hywoj_data_YYYY-MM-DD.zip
        built = core.SNAPSHOT_DIR / (".build_" + job_id + ".zip")
        stats = core.build_data_snapshot(built, progress=progress)
        built = Path(stats["zip_path"])
        fname = core.snapshot_filename()
        final = core.SNAPSHOT_DIR / fname
        try:
            os.replace(str(built), str(final))
        except OSError:
            # 同名包正被下载占用（Windows 常见）：改用带时间的名字，仍然保持同样格式
            fname = fname[: -len(".zip")] + "_" + time.strftime("%H%M%S") + ".zip"
            final = core.SNAPSHOT_DIR / fname
            os.replace(str(built), str(final))
        built = None
        core.prune_snapshots()
        fpath, mb = str(final), final.stat().st_size / 1048576
        msg = ("快照已生成：%s（%.1f MB，压缩前 %.0f MB，共 %d 个文件）"
               % (fname, mb, stats["raw_mb"], stats["files"]))
        if stats.get("skipped"):
            msg += "；有 %d 个条目未打包（磁盘名含 Windows 非法字符或已被删除）" % len(stats["skipped"])
        state = "done"
    except Exception as e:
        msg = "生成快照失败：%s" % (e or e.__class__.__name__)
    finally:
        if built is not None:
            try:
                os.unlink(str(built))
            except OSError:
                pass
        with _SNAP_LOCK:
            rec = _SNAP_JOBS.get(job_id)
            if rec:
                rec.update({"state": state, "text": msg, "pct": 100,
                            "file": fpath, "filename": fname, "mb": mb})
            _SNAP_BUSY = False


def resolve_snapshot_file(job_id="", name=""):
    """下载目标：按 job 或按文件名定位（都只允许 run/snapshots/ 下的 hywoj_data_*.zip）。"""
    job_id = str(job_id or "").strip()
    name = str(name or "").strip()
    if job_id:
        with _SNAP_LOCK:
            rec = _SNAP_JOBS.get(job_id)
            if not rec or rec.get("state") != "done":
                return None
            candidate = Path(rec.get("file") or "")
            name = rec.get("filename") or candidate.name
        if not candidate.is_file():
            return None
    else:
        if not re.fullmatch(r"hywoj_data_[A-Za-z0-9_.-]+\.zip", name) or "/" in name or "\\" in name:
            return None
        candidate = core.SNAPSHOT_DIR / name
    root = core.SNAPSHOT_DIR.resolve()
    try:
        if candidate.resolve().parent != root or not candidate.is_file():
            return None
    except OSError:
        return None
    return candidate, name


def _human_mb(mb):
    return ("%.1f MB" % mb) if mb < 1024 else ("%.2f GB" % (mb / 1024.0))


def _existing_table():
    rows = ""
    try:
        d = core.SNAPSHOT_DIR
        items = sorted([p for p in d.glob("hywoj_data_*.zip") if p.is_file()],
                       key=lambda x: x.stat().st_mtime, reverse=True) if d.exists() else []
    except OSError:
        items = []
    for p in items:
        try:
            st = p.stat()
        except OSError:
            continue
        rows += ('<tr><td><code>%s</code></td><td class="nowrap">%s</td><td class="nowrap">%s</td>'
                 '<td><a class="btn blue sm" href="/admin/snapshot_download?f=%s">下载</a></td></tr>'
                 % (esc(p.name),
                    time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
                    _human_mb(st.st_size / 1048576.0),
                    urllib.parse.quote(p.name)))
    if not rows:
        rows = '<tr><td colspan="4" class="meta">还没有生成过快照</td></tr>'
    return ('<div class="card"><h2>服务器上的快照（只保留最近 %d 份）</h2>'
            '<p class="meta">生成后会留在服务器 <code>run/snapshots/</code>，可随时重新下载；'
            '超出保留份数的旧快照会被自动清理。</p>'
            '<table><tr><th>文件</th><th>生成时间</th><th>大小</th><th>操作</th></tr>%s</table></div>'
            % (core.SNAPSHOT_KEEP, rows))


_CARD_HEAD = """<div class="card"><h2>保存 OJ 快照（需要「备份服务器数据」权限）</h2>
<p class="meta">把服务器上的整个 <code>data/</code> 目录打包成 <code>hywoj_data_YYYY-MM-DD.zip</code>
并下载到本地：包含 <code>data/oj.db</code>（用 SQLite 在线备份生成，正在写入的提交也不会损坏）、
<code>data/problems/</code>（题目与测试数据）、<code>data/users/</code>（用户目录与提交文件）。
包内结构与「数据导入」完全一致，可以直接拿到另一台服务器上导入。</p>
<div class="rulebox"><b>说明</b>：打包在后台进行，期间站点照常使用；快照先存到服务器
<code>run/snapshots/</code>，生成完成后浏览器自动开始下载。数据包通常几百 MB，
如果本站是通过 Cloudflare 隧道访问的，单次下载可能被 ~100 MB 的上限截断——
这种情况请用服务器的直连地址（如 <code>http://IP:8000</code>）打开本页下载。</div>
<form method="post" action="/admin/snapshot" onsubmit="return confirm('现在把 data/ 打包成快照并下载？大站可能需要一两分钟。')">
<div style="margin-top:12px"><button class="btn blue" type="submit">生成并下载快照</button></div>
</form></div>
"""

_CARD_JOB = """<div class="card" id="snapBox"><h2>快照进度</h2>
<div id="snapPhase" class="meta">准备中…</div>
<div style="height:10px;background:#e6eef8;border-radius:6px;overflow:hidden;margin:10px 0">
<div id="snapBar" style="height:100%;width:0%;background:#2f6db5;transition:width .3s"></div></div>
<div id="snapOut" class="meta"></div></div>
<script>
(function(){
  var job = "__JOB__";
  var bar = document.getElementById('snapBar');
  var ph = document.getElementById('snapPhase');
  var out = document.getElementById('snapOut');
  var fired = false;
  function tick(){
    fetch('/admin/snapshot_status?job=' + encodeURIComponent(job), {credentials:'same-origin'})
      .then(function(r){ return r.json(); })
      .then(function(j){
        if (j.state === 'unknown') {
          ph.textContent = j.text; bar.style.background = '#94a3b8';
          out.innerHTML = '<a class="btn grey sm" href="/manage?tab=snapshot">重新生成</a>';
          return;
        }
        ph.textContent = j.text || '';
        bar.style.width = (j.pct || 0) + '%';
        if (j.state === 'done') {
          bar.style.background = '#1f9d55';
          out.innerHTML = '<div class="flash">' + j.text + '</div>'
            + '<div style="margin-top:8px"><a class="btn blue" href="' + j.url + '">下载到本地</a> '
            + '<a class="btn grey" href="/manage?tab=snapshot">刷新列表</a></div>';
          if (!fired) { fired = true; window.location.href = j.url; }
          return;
        }
        if (j.state === 'error') {
          bar.style.background = '#c0392b';
          out.innerHTML = '<div class="err">' + j.text + '</div>';
          return;
        }
        setTimeout(tick, 1000);
      })
      .catch(function(){ setTimeout(tick, 2500); });
  }
  tick();
})();
</script>"""


def snapshot_card_html(job_id="", msg=""):
    flash = '<div class="flash">%s</div>' % esc(msg) if msg else ""
    job_id = str(job_id or "").strip()
    body = _CARD_HEAD + flash
    if job_id:
        body += _CARD_JOB.replace("__JOB__", esc(job_id))
    body += _existing_table()
    return body
