# -*- coding: utf-8 -*-
"""hywOJ v2 - 类洛谷在线评测系统 Web 服务"""
import os, sys, json, html, urllib.parse, re, time, threading, secrets, shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import datetime

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oj_core as core

BASE = Path(__file__).resolve().parent
PORT = int(os.environ.get("HYWOJ_PORT", "8000"))
# 单个请求体上限（题目数据 zip 上传等）。nginx 的 client_max_body_size 必须 ≥ 该值，
# 否则会先被 nginx 拦成 413；用环境变量 HYWOJ_MAX_UPLOAD_MB 可按磁盘/内存调整。
MAX_UPLOAD_MB = max(1, int(os.environ.get("HYWOJ_MAX_UPLOAD_MB", "512")))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024

# 分片上传：浏览器把大 zip 切片后逐片 POST，单片远小于 Cloudflare Quick Tunnel 的
# ~100MB 单请求上限，因此公网也能传超过 100MB 的数据包（总大小仍受 MAX_UPLOAD_MB 约束）。
CHUNK_SIZE = 4 * 1024 * 1024
UPLOAD_TTL = 2 * 3600          # 未消费的分片临时文件保留时长（秒）
UPLOAD_MAX_ACTIVE = 3          # 同一用户同时进行中的上传数上限
_UPLOADS = {}                  # token -> {uid, path, total, got, chunks, ts}
_UPLOAD_LOCK = threading.Lock()


def upload_dir():
    d = core.RUN_DIR / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def purge_uploads():
    """清掉过期/遗留的分片临时文件（每次 begin 顺手做一次，不需要后台线程）。"""
    now = time.time()
    dead = []
    with _UPLOAD_LOCK:
        for tok, rec in list(_UPLOADS.items()):
            if now - rec["ts"] > UPLOAD_TTL:
                dead.append(_UPLOADS.pop(tok))
    for rec in dead:
        try:
            os.unlink(rec["path"])
        except OSError:
            pass
# 公网模式：总开关由 VM 的 systemd 设置；经 nginx 反代（带 X-Hywoj-Public 头）的请求
# 会启用提交间隔与自测登录校验。注册、管理在公网同样开放（用户要求）。
PUBLIC_MODE = os.environ.get("HYWOJ_PUBLIC", "0") == "1"
SUBMIT_MIN_GAP = int(os.environ.get("HYWOJ_SUBMIT_GAP", "5"))  # 同一用户两次提交最小间隔(秒)

CDN_KATEX_CSS = '<link rel="stylesheet" href="/static/katex/katex.min.css">'
CDN_KATEX_JS = '<script defer src="/static/katex/katex.min.js"></script><script defer src="/static/katex/auto-render.min.js"></script>'
CDN_CODEMIRROR_CSS = '<link rel="stylesheet" href="/static/codemirror/codemirror.min.css">'
# 半屏 IDE 的亮色主题（GitHub Light 配色），与站内浅蓝风格、Markdown 代码块保持一致
CM_LIGHT_CSS = """<style>
.CodeMirror{background:#fbfcfe;color:#24292f;border:1px solid #e1e6eb;border-radius:6px;font-size:14px}
.CodeMirror-gutters{background:#f3f6fa;border-right:1px solid #e1e6eb}
.CodeMirror-linenumber{color:#9aa7b4}
.CodeMirror-cursor{border-left:2px solid #24292f}
.CodeMirror-selected,.CodeMirror-line::selection,.CodeMirror-line>span::selection{background:#dbeafe}
.CodeMirror-activeline-background{background:#f1f6fd}
.CodeMirror-matchingbracket{color:#0b5cad !important;background:#dceafc;border-radius:2px}
.cm-keyword{color:#cf222e} .cm-atom{color:#0550ae} .cm-number{color:#0550ae}
.cm-def{color:#8250df} .cm-variable{color:#24292f} .cm-variable-2{color:#0550ae}
.cm-property{color:#0550ae} .cm-operator{color:#0550ae} .cm-comment{color:#6e7781;font-style:italic}
.cm-string,.cm-string-2{color:#0a3069} .cm-meta{color:#953800} .cm-builtin{color:#8250df}
.cm-tag{color:#116329} .cm-attribute{color:#0550ae} .cm-qualifier{color:#953800}
.cm-type{color:#953800} .cm-bracket{color:#57606a}
</style>"""
CDN_CODEMIRROR_JS = '<script src="/static/codemirror/codemirror.min.js"></script><script src="/static/codemirror/clike.min.js"></script><script src="/static/codemirror/python.min.js"></script>'

# 共用编辑器初始化（半屏 IDE / 提交页都用它）
# 注意：这里必须用 raw 字符串 —— 普通三引号会把 \t \r \n 真的转义成控制字符，
# 塞进 JS 字符串字面量里就会变成真实换行，整段脚本语法错误，编辑器直接不渲染。
CM_SETUP_JS = r"""<script>
function ojCMInit(el, opts){
  if(!el || !window.CodeMirror){ return null; }
  opts = opts || {};
  var cm = CodeMirror.fromTextArea(el, {
    mode: opts.mode || 'text/x-c++src',
    lineNumbers: true, indentUnit: 4, tabSize: 4, lineWrapping: false
  });
  var pairs = {'(':')', '[':']', '{':'}'};
  function opener(ch){
    var sel = cm.getSelection();
    if(sel){ cm.replaceSelection(ch + sel + pairs[ch]); return; }
    var c = cm.getCursor(), line = cm.getLine(c.line) || '';
    var next = line.charAt(c.ch);
    if(next && !/[\s)\]}>.,;:]/.test(next)){ cm.replaceSelection(ch); return; }
    cm.replaceSelection(ch + pairs[ch]);
    cm.setCursor({line: c.line, ch: c.ch + 1});
  }
  function closer(ch){
    var c = cm.getCursor(), line = cm.getLine(c.line) || '';
    if(line.charAt(c.ch) === ch){ cm.setCursor({line: c.line, ch: c.ch + 1}); }
    else { cm.replaceSelection(ch); }
  }
  function quote(ch){
    var sel = cm.getSelection();
    if(sel){ cm.replaceSelection(ch + sel + ch); return; }
    var c = cm.getCursor(), line = cm.getLine(c.line) || '';
    if(line.charAt(c.ch) === ch){ cm.setCursor({line: c.line, ch: c.ch + 1}); return; }
    cm.replaceSelection(ch + ch);
    cm.setCursor({line: c.line, ch: c.ch + 1});
  }
  function backspace(){
    var c = cm.getCursor(), line = cm.getLine(c.line) || '';
    var prev = line.charAt(c.ch - 1), next = line.charAt(c.ch);
    if((pairs[prev] && pairs[prev] === next) || ((prev === '"' || prev === "'") && prev === next)){
      cm.replaceRange('', {line: c.line, ch: c.ch - 1}, {line: c.line, ch: c.ch + 1});
    } else { cm.execCommand('delCharBefore'); }
  }
  var keys = {};
  Object.keys(pairs).forEach(function(k){
    keys[k] = function(){ opener(k); };
    keys[pairs[k]] = function(){ closer(pairs[k]); };
  });
  keys['"'] = function(){ quote('"'); };
  keys["'"] = function(){ quote("'"); };
  keys['Backspace'] = backspace;
  keys['Enter'] = 'newlineAndIndent';
  /* CodeMirror 默认不接管 Tab（会跳出输入框），这里显式绑定 */
  keys['Tab'] = function(cm){
    if(cm.somethingSelected()){ cm.indentSelection('add'); }
    else { cm.replaceSelection('    ', 'end'); }
  };
  keys['Shift-Tab'] = function(cm){ cm.indentSelection('subtract'); };
  cm.addKeyMap(keys);
  /* 兜底：某些浏览器/输入法不把可打印字符送进 keymap，这里在插入后补右半边 */
  cm.on('inputRead', function(cm, change){
    if(!change.text || change.text.length !== 1){ return; }
    var ch = change.text[0];
    if(!pairs[ch]){ return; }
    var c = change.from, line = cm.getLine(c.line) || '';
    var after = line.charAt(c.ch + 1);
    if(after === pairs[ch]){ return; }
    if(after && /[A-Za-z0-9_]/.test(after)){ return; }
    cm.replaceRange(pairs[ch], {line: c.line, ch: c.ch + 1});
  });
  var modes = {python3: 'text/x-python', plusc: 'text/x-c'};
  cm.ojSetLang = function(lang){ cm.setOption('mode', modes[lang] || 'text/x-c++src'); };
  return cm;
}
</script>"""


def cm_page_assets(extra_js=""):
    """CodeMirror 页面需要的 (extra_head, extra_script)。"""
    return (CDN_CODEMIRROR_CSS + CM_LIGHT_CSS), (CDN_CODEMIRROR_JS + CM_SETUP_JS + extra_js)


# 普通提交页（/submit 与题目「提交」标签）的初始化：把 id=code 的 textarea 换成编辑器，
# 语言下拉框变化时同步高亮模式。CodeMirror 会把内容实时写回 textarea，表单照常提交。
CM_SUBMIT_JS = """<script>
(function(){
  var el = document.getElementById('code');
  if(!el){ return; }
  var cm = ojCMInit(el, {mode:'text/x-c++src'});
  var sel = el.form ? el.form.querySelector('select[name="language"]') : null;
  if(cm && sel){
    cm.ojSetLang(sel.value);
    sel.addEventListener('change', function(){ cm.ojSetLang(sel.value); });
  }
})();
</script>"""


def cm_submit_assets():
    return cm_page_assets(CM_SUBMIT_JS)


def esc(s):
    return html.escape(str(s if s is not None else ""))


def filesize(n):
    """人类可读体积：B / KB / MB / GB。"""
    try:
        n = float(n or 0)
    except (TypeError, ValueError):
        n = 0.0
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"


def _first_diff(expected, got):
    """返回首个差异的 (行, 列, 期望片段, 实际片段)，行列从 1 开始。"""
    e, g = str(expected or ""), str(got or "")
    n = min(len(e), len(g))
    i = 0
    while i < n and e[i] == g[i]:
        i += 1
    line = e[:i].count("\n") + 1
    col = i - (e.rfind("\n", 0, i) + 1) + 1

    def snippet(s):
        part = s[i:i + 20].split("\n")[0]
        return part if part else "（无内容）"

    return line, col, snippet(e), snippet(g)


# 批量重测任务（后台线程，避免 HTTP 请求超时）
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


CSS = """
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;background:#f6f9fd;color:#222;line-height:1.6}
header{background:#10233f;color:#fff;padding:0 24px;display:flex;align-items:center;gap:24px;height:58px}
.brand{font-size:20px;font-weight:700;color:#fff;text-decoration:none;letter-spacing:1px}
.brand span{color:#2f6db5}
nav{display:flex;gap:2px;flex:1}
.nav-item{color:#94a3b8;text-decoration:none;padding:8px 14px;border-radius:6px;font-size:14px}
.nav-item:hover{background:#152b46;color:#fff}
.nav-item.sel{background:#2f6db5;color:#fff}
.user-area{display:flex;align-items:center;gap:12px;font-size:14px;white-space:nowrap;margin-left:auto}
.user-area a{color:#2f6db5;text-decoration:none}
.uid-badge{background:#152b46;color:#2f6db5;padding:2px 8px;border-radius:10px;font-size:12px}
.admin-badge{background:#e0566b;color:#fff;padding:2px 8px;border-radius:10px;font-size:12px}
.wrap{max-width:1120px;margin:22px auto;padding:0 20px}
.card{background:#fff;border-radius:10px;padding:22px;margin-bottom:16px;box-shadow:0 1px 4px rgba(0,0,0,.06)}
h1{font-size:25px;margin-bottom:14px;color:#10233f}
h2{font-size:19px;margin-bottom:10px;color:#10233f}
h3{font-size:16px;margin:12px 0 6px;color:#152b46}
a{color:#2f6db5;text-decoration:none} a:hover{text-decoration:underline}
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{padding:9px 11px;text-align:left;border-bottom:1px solid rgba(47,109,181,.10)}
th{background:rgba(47,109,181,.06);color:#475569;font-weight:600;white-space:nowrap}
tr:hover td{background:rgba(47,109,181,.04)}
.btn{display:inline-block;background:#2f6db5;color:#fff;border:none;padding:9px 18px;border-radius:6px;cursor:pointer;font-size:14px;text-decoration:none}
.btn:hover{background:#1f4f8f;text-decoration:none}
.btn.blue{background:#2f6db5} .btn.blue:hover{background:#2f6db5}
.btn.red{background:#e74c3c} .btn.red:hover{background:#c0392b}
.btn.grey{background:#94a3b8}
input,select,textarea{width:100%;padding:9px;border:1px solid rgba(47,109,181,.18);border-radius:6px;font-size:14px;font-family:inherit}
textarea{font-family:Consolas,Monaco,monospace;line-height:1.5;resize:vertical}
label{display:block;margin:10px 0 5px;font-weight:600;color:#475569;font-size:14px}
.row{display:flex;gap:14px;flex-wrap:wrap}
.row>*{flex:1;min-width:190px}
.tag{display:inline-block;background:rgba(77,210,122,.14);color:#1f7a45;padding:2px 9px;border-radius:12px;font-size:12px;margin-right:5px}
.tag.mid{background:rgba(255,180,84,.16);color:#c2760b} .tag.hard{background:rgba(208,48,80,.10);color:#b3253f}
.tag.hide{background:rgba(47,109,181,.10);color:#475569}
.st{font-weight:700;padding:2px 8px;border-radius:4px;font-size:13px}
.st.AC{color:#1f7a45} .st.WA{color:#b3253f} .st.TLE{color:#c2760b}
.st.CE{color:#8e24aa} .st.RE{color:#d32f2f} .st.OLE{color:#b26a00} .st.PENDING{color:#64748b}
.st.MLE{color:#7b1fa2}
pre.errout{max-height:240px;overflow:auto;white-space:pre-wrap}
.st.CANCELLED{color:#64748b;background:rgba(100,116,139,.12);border-radius:4px}
pre{background:#f6f8fa;color:#24292f;padding:13px;border-radius:6px;overflow-x:auto;font-size:13px;line-height:1.5;border:1px solid #e1e6eb}
/* 行内代码：需要明显底板，和正文区分开 */
code{background:#eef2f7;color:#b3253f;border:1px solid #e2e8f0;border-radius:4px;padding:1px 5px;font-size:.92em;font-family:'JetBrains Mono',ui-monospace,Consolas,monospace;white-space:pre-wrap;word-break:break-word}
/* 代码块里的 <code> 不再套一层底板 */
pre code{background:none;border:0;padding:0;color:inherit;font-size:inherit;font-family:inherit;white-space:pre}
/* 题目/专栏里的表格：宽了就横向滚动，不撑破正文 */
.md-table{border-collapse:collapse;margin:12px 0;font-size:13.5px;display:block;max-width:100%;overflow-x:auto}
.md-table th,.md-table td{border:1px solid #dde4ec;padding:6px 12px;text-align:left;vertical-align:top}
.md-table th{background:#f1f5fa;font-weight:600;color:#10233f;white-space:nowrap}
.md-table tr:nth-child(even) td{background:#fbfcfe}
/* ::cute-table{...} 可爱表格容器：横向滚动 + 圆角边框 */
.cute-table{margin:14px 0;max-width:100%;overflow-x:auto;border:1px solid #e1e6eb;border-radius:8px;background:#fff;padding:2px 4px}
.cute-table .md-table{margin:8px 0;display:table;min-width:100%}
.cute-table .md-table th:first-child,.cute-table .md-table td:first-child{border-left:0}
.cute-table .md-table th:last-child,.cute-table .md-table td:last-child{border-right:0}
.cute-table .md-table tr:first-child th{border-top:0}
.cute-table .md-table tr:last-child td{border-bottom:0}
.desc{margin:8px 0}
.card-head{display:flex;align-items:center;gap:10px;justify-content:space-between;margin-bottom:8px}
.card-head h3{margin:0}
pre.code-view{max-height:600px;overflow:auto;white-space:pre}
.meta{color:#64748b;font-size:13px}
.hero{text-align:center;padding:44px 20px}
.hero h1{font-size:34px;margin-bottom:8px}
.hero p{color:#64748b;font-size:16px}
.stat-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:16px;margin-top:26px}
.stat{background:#fff;border-radius:10px;padding:20px;text-align:center;box-shadow:0 1px 4px rgba(0,0,0,.06)}
.stat b{display:block;font-size:28px;color:#2f6db5}
.flash{background:rgba(77,210,122,.14);color:#1f7a45;padding:10px 14px;border-radius:6px;margin-bottom:14px}
.err{background:rgba(208,48,80,.10);color:#b3253f;padding:10px 14px;border-radius:6px;margin-bottom:14px}
.tabs{display:flex;gap:4px;border-bottom:2px solid rgba(47,109,181,.10);margin-bottom:18px;flex-wrap:wrap}
.tab{padding:10px 18px;text-decoration:none;color:#475569;font-size:14px;border-bottom:2px solid transparent;margin-bottom:-2px}
.tab.sel{color:#2f6db5;border-bottom-color:#2f6db5;font-weight:600}
.CodeMirror{height:420px;border:1px solid rgba(47,109,181,.18);border-radius:6px;font-size:14px}
.ide-split{display:grid;grid-template-columns:1fr 1fr;gap:16px}
.ide-left,.ide-right{background:#fff;border-radius:10px;padding:18px;box-shadow:0 1px 4px rgba(0,0,0,.06);max-height:80vh;overflow:auto}
/* 半屏 IDE 左侧展示整道题：长题面靠滚轮上下浏览，滚动条更明显 */
.ide-left{scrollbar-gutter:stable;overscroll-behavior:contain}
.ide-left::-webkit-scrollbar{width:10px}
.ide-left::-webkit-scrollbar-track{background:#f4f6f8;border-radius:6px}
.ide-left::-webkit-scrollbar-thumb{background:#94a3b8;border-radius:6px}
.ide-left::-webkit-scrollbar-thumb:hover{background:#cbd5e1}
.ide-left h3{margin:16px 0 6px}
.ide-left .md-body{margin-bottom:6px}
.math-inline{color:inherit}
.math-block{background:none;border:0;padding:0;margin:14px 0;text-align:center}
.desc img,.md-body img{max-width:100%;height:auto;border-radius:6px;margin:8px 0;
  box-shadow:0 2px 12px rgba(16,35,63,.10)}
.md-img-blocked{display:inline-block;color:#94a3b8;font-size:12px;background:rgba(47,109,181,.06);
  border-radius:4px;padding:2px 8px}
.desc p{margin:8px 0}
.desc ul,.md-body ul{padding-left:24px;margin:6px 0 6px 2px;list-style:disc}
.desc ol,.md-body ol{padding-left:24px;margin:6px 0 6px 2px}
.desc li{margin:2px 0;padding-left:0;line-height:1.5}
.desc table{width:auto;min-width:0;max-width:100%;margin:10px 0;border-collapse:collapse;border:1px solid rgba(47,109,181,.12);white-space:normal}
.desc th,.desc td{border:1px solid rgba(47,109,181,.12);padding:6px 12px;text-align:center;white-space:normal}
.desc th{background:rgba(47,109,181,.06);font-weight:600;color:#1e293b}
.desc hr{border:none;border-top:1px solid rgba(47,109,181,.12);margin:16px 0}
.lg-info{background:rgba(47,109,181,.06);border-left:3px solid #2f6db5;border-radius:4px;padding:10px 14px;margin:10px 0}
.lg-info summary{cursor:pointer;font-weight:600;color:#10233f;outline:none}
.lg-info[open] summary{margin-bottom:8px}
.desc h4{margin:12px 0 6px;font-size:15px;color:#1e293b}
.quota{font-size:13px;color:#475569;background:rgba(47,109,181,.06);padding:8px 12px;border-radius:6px;margin-bottom:12px}
.inline{display:inline}
.inline button,.inline .btn{padding:4px 10px;font-size:12px;border-radius:4px}
.btn.sm{padding:4px 10px;font-size:12px;border-radius:4px}
/* 样例：同一组样例的输入 / 输出左右各占一半 */
.sample-pair{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin:8px 0 16px;align-items:start}
.sample-pair .sp-col{min-width:0}
.sample-pair .sp-label{font-size:13px;font-weight:600;color:#475569;margin-bottom:5px}
.sample-pair pre{margin:0;max-height:320px;overflow:auto}
.sample-pair pre.sp-in{background:#f2f7ff}
@media(max-width:780px){.sample-pair{grid-template-columns:1fr}}
/* 批量样例输入行 */
.sample-row{border:1px solid rgba(47,109,181,.10);border-radius:8px;padding:10px 12px 4px;margin-bottom:10px;background:rgba(47,109,181,.03)}
.sample-row .sr-head{display:flex;justify-content:space-between;align-items:center;margin-bottom:2px}
.sample-row .sr-head b{font-size:13px;color:#1e293b}
.btn.orange{background:#c2760b} .btn.orange:hover{background:#e65100}
.btn.dark{background:#475569}
.btnline{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.warnbox{background:rgba(255,180,84,.16);border-left:3px solid #c2760b;padding:10px 14px;border-radius:4px;margin:10px 0;font-size:13px}
.jobbox{background:rgba(77,210,122,.14);border-left:3px solid #2f6db5;padding:10px 14px;border-radius:4px;margin:10px 0;font-size:13px}
.banned{color:#b3253f;font-weight:600}
/* 洛谷八档难度配色 */
.tag.diff{color:#fff;font-weight:600;white-space:nowrap}
.tag.diff-0{background:#e53935}.tag.diff-1{background:#fb8c00}.tag.diff-2{background:#fdd835;color:#5d4037}
.tag.diff-3{background:#43a047}.tag.diff-4{background:#00acc1}.tag.diff-5{background:#1e88e5}
.tag.diff-6{background:#8e24aa}.tag.diff-7,.tag.diff-8{background:#212121}
/* 讨论区 */
.post-item{border-bottom:1px solid rgba(47,109,181,.10);padding:10px 0}
.post-item:last-child{border-bottom:none}
.post-title{font-size:15px;font-weight:600;color:#10233f;text-decoration:none}
.post-title:hover{color:#2f6db5}
.post-body{white-space:pre-wrap;line-height:1.7;background:rgba(47,109,181,.06);padding:14px;border-radius:6px}
/* 练习热力图 */
.heat-grid{display:grid;grid-auto-flow:column;grid-template-rows:repeat(7,12px);gap:3px;overflow-x:auto;padding:6px 0}
.heat-cell{width:12px;height:12px;border-radius:2px;background:rgba(47,109,181,.10);title:''}
.heat-0{background:rgba(47,109,181,.10)}.heat-1{background:#b7e4cd}.heat-2{background:#7ecfa8}.heat-3{background:#40b47a}.heat-4{background:#1a7f4b}
/* 分页 */
.pager{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:12px;font-size:13px}
.pager .info{color:#64748b;margin-right:8px}
.pg{display:inline-block;min-width:30px;padding:5px 9px;text-align:center;border:1px solid rgba(47,109,181,.18);border-radius:4px;color:#10233f;text-decoration:none;background:#fff}
a.pg:hover{border-color:#2f6db5;color:#2f6db5}
.pg.cur{background:#2f6db5;border-color:#2f6db5;color:#fff;font-weight:600}
.pg.off{color:#cbd5e1;background:rgba(47,109,181,.06);border-color:rgba(47,109,181,.10);cursor:default}
/* 预设标签选择 */
.tagopt{display:inline-flex;align-items:center;gap:5px;margin:3px 14px 3px 0;font-weight:400;color:#1e293b}
.tagopt input{width:auto;margin:0}
.tag-chip{display:inline-block;color:#fff;padding:3px 10px;border-radius:12px;font-size:12px;margin:2px 4px 2px 0}
/* 标签颜色选择与分组 */
.color-picker{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
.color-opt{display:inline-block;margin:0;cursor:pointer}
.color-opt input{position:absolute;opacity:0;width:0;height:0}
.color-dot{display:inline-block;width:24px;height:24px;border-radius:50%;border:2px solid transparent;box-shadow:0 0 0 1px rgba(47,109,181,.18)}
.color-opt input:checked + .color-dot{border-color:#10233f;box-shadow:0 0 0 2px #fff,0 0 0 3px #10233f}
.tag-preview{display:inline-block;padding:6px 16px;border-radius:12px;color:#fff;font-size:13px;margin-top:8px}
.color-groups{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:14px}
.color-group{border:1px solid rgba(47,109,181,.10);border-radius:8px;padding:12px}
.color-group-head{display:flex;align-items:center;gap:8px;margin-bottom:10px;padding-bottom:8px;border-bottom:1px solid rgba(47,109,181,.08)}
.color-group-head .color-dot{width:18px;height:18px}
.color-group-body{display:flex;flex-direction:column;gap:8px}
.tag-item{display:flex;align-items:center;gap:8px}
.tag-item .meta{flex:1}
.tag-group-row{display:flex;align-items:center;gap:10px;padding:6px 0;border-bottom:1px dashed rgba(47,109,181,.10)}
.tag-group-row:last-child{border-bottom:none}
.tag-group-row .color-dot{flex:0 0 auto;width:16px;height:16px}
.tag-group-items{display:flex;flex-wrap:wrap;gap:2px}
/* 详情页左右分栏 */
.detail-grid{display:grid;grid-template-columns:minmax(0,1fr) 288px;gap:16px;align-items:start}
.detail-side .card{padding:18px}
.page-head{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:14px}
.head-stats{display:flex;gap:24px;text-align:center}
.head-stats div{font-size:12px;color:#64748b}
.head-stats b{display:block;font-size:17px;color:#10233f;line-height:1.3}
.info-list{display:grid;grid-template-columns:auto 1fr;gap:9px 12px;font-size:14px;align-items:center}
.info-list dt{color:#64748b}
.info-list dd{text-align:right;font-weight:600;color:#10233f}
.side-links{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}
.side-links a{font-size:13px;color:#2f6db5}
.side-links a.btn{color:#fff;font-size:13px;padding:7px 14px}
.side-links a.btn.grey{color:#fff}
@media(max-width:920px){.detail-grid{grid-template-columns:1fr}}
@media(max-width:800px){.ide-split{grid-template-columns:1fr}.wrap{padding:0 12px}}
/* cqq / C 系代码块：亮色主题（GitHub Light 配色），与整站浅色风格一致 */
.cqq-block{background:#f6f8fa;border:1px solid #e1e6eb;border-radius:8px;overflow:hidden;margin:12px 0;box-shadow:0 2px 10px rgba(16,35,63,.06);font-family:Consolas,Monaco,"Courier New",monospace}
.cqq-bar{display:flex;align-items:center;gap:10px;background:#eef2f7;padding:7px 12px;border-bottom:1px solid #e1e6eb}
.cqq-dots{display:inline-flex;gap:6px}
.cqq-dots i{width:10px;height:10px;border-radius:50%;display:block}
.cqq-dots i:nth-child(1){background:#ff5f56}.cqq-dots i:nth-child(2){background:#ffbd2e}.cqq-dots i:nth-child(3){background:#27c93f}
.cqq-lang{color:#2f6db5;font-size:12px;font-weight:600;letter-spacing:.3px}
.cqq-copy{margin-left:auto;background:#fff;color:#475569;border:1px solid #d0d7de;border-radius:5px;padding:3px 12px;font-size:12px;cursor:pointer;font-family:inherit}
.cqq-copy:hover{background:#eef2f7;color:#10233f;border-color:#b9c6d4}
.cqq-code{overflow-x:auto;padding:10px 0}
.cqq-line{display:flex;width:max-content;min-width:100%;min-height:1.55em;line-height:1.55em;font-size:13px}
.cqq-line:hover{background:rgba(47,109,181,.05)}
.cqq-ln{flex:0 0 48px;text-align:right;padding-right:14px;margin-right:14px;color:#9aa7b4;user-select:none;border-right:1px solid #e1e6eb}
.cqq-src{white-space:pre;color:#24292f;flex:0 0 auto;padding-right:16px}
.cqq-code .cm-keyword{color:#cf222e}
.cqq-code .cm-type{color:#953800}
.cqq-code .cm-atom{color:#0550ae}
.cqq-code .cm-number{color:#0550ae}
.cqq-code .cm-def{color:#8250df}
.cqq-code .cm-string{color:#0a3069}
.cqq-code .cm-comment{color:#6e7781;font-style:italic}
.cqq-code .cm-meta{color:#953800}
.cqq-code .cm-builtin{color:#8250df}
.cqq-code .cm-operator{color:#0550ae}
@media(max-width:560px){.cqq-ln{flex-basis:36px;padding-right:10px;margin-right:10px}}
/* 比赛赛制 */
.rulebox{background:#f3f8ff;border-left:3px solid #2f6db5;border-radius:4px;padding:10px 14px;margin:0 0 16px;font-size:13px;color:#1e293b;line-height:1.7}
.rulebox b{color:#10233f}
.rule-badge{display:inline-block;background:#eef4ff;color:#1d6fc4;border:1px solid #cfe2fb;padding:2px 9px;border-radius:12px;font-size:12px;margin-right:6px;white-space:nowrap}
.settings-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:12px;margin-top:10px}
.settings-grid .field{background:rgba(47,109,181,.06);border-radius:8px;padding:10px 12px}
.settings-grid label{margin:0 0 5px;font-size:13px}
.settings-grid .hint{font-size:12px;color:#90a4ae;margin-top:5px;display:block;line-height:1.5}
.chkline{display:flex;align-items:center;gap:8px;margin:12px 0 4px}
.chkline input{width:auto}
label.chk{display:flex;align-items:center;gap:8px;margin:10px 0 4px;font-weight:600}
label.chk input{width:auto;margin:0}
.score-table td{padding:6px 10px}
.score-table input{padding:5px 8px}
/* 排行榜 */
.board-wrap{overflow-x:auto}
.board{border-collapse:collapse;font-size:13px;min-width:100%;width:max-content}
.board th,.board td{border:1px solid #e4e9ed;padding:6px 9px;text-align:center;white-space:nowrap}
.board th{background:rgba(47,109,181,.06);color:#475569;font-weight:600}
.board td.who{text-align:left;min-width:140px}
.board .cell-ac{background:#e6f6ea;color:#1b7f3a;font-weight:700}
.board .cell-part{background:#fff6e0;color:#b26a00;font-weight:600}
.board .cell-wa{background:#fdecec;color:#c0392b}
.board .cell-none{color:#cbd5e1}
.board .cell-pending{background:rgba(47,109,181,.10);color:#64748b}
.board tr.me td{background:#f2fbf8}
.board .rank{font-weight:700;color:#10233f}
/* Hack */
.hack-item{border:1px solid rgba(47,109,181,.10);border-radius:8px;padding:12px 14px;margin-bottom:10px}
.hack-item h3{margin:0 0 6px}
.hack-ok{color:#1b7f3a;font-weight:700}
.hack-fail{color:#c0392b;font-weight:700}
.hack-invalid{color:#64748b}
.hack-input{font-family:Consolas,Monaco,monospace;font-size:13px}
/* 通知 */
.nav-dot{display:inline-block;min-width:16px;height:16px;line-height:16px;padding:0 5px;margin-left:5px;
  border-radius:9px;background:#e53935;color:#fff;font-size:11px;text-align:center;vertical-align:middle}
.notif{display:flex;gap:10px;padding:12px 14px;border-bottom:1px solid #eef2f5}
.notif:last-child{border-bottom:none}
.notif.unread{background:#f4fbf9}
.notif .dot{flex:0 0 auto;width:8px;height:8px;border-radius:50%;background:#94a3b8;margin-top:7px}
.notif.unread .dot{background:#2f6db5}
.notif .ntitle{font-weight:600;color:#10233f;text-decoration:none}
.notif .ntitle:hover{color:#2f6db5}
.notif .nbody{font-size:13px;color:#64748b;margin-top:3px;line-height:1.6;word-break:break-word}
.notif .nmeta{font-size:12px;color:#90a4ae;margin-top:4px}
/* 工单状态 */
.tstat{display:inline-block;padding:2px 9px;border-radius:12px;font-size:12px;border:1px solid transparent;white-space:nowrap}
.t-open{background:rgba(255,180,84,.14);color:#b26a00;border-color:#ffe2a8}
.t-processing{background:#e8f1ff;color:#1d6fc4;border-color:#cfe2fb}
.t-done{background:#e6f6ea;color:#1b7f3a;border-color:#bfe3c8}
.t-closed{background:rgba(47,109,181,.10);color:#475569;border-color:#d7dee2}
.t-rejected{background:#fdecec;color:#c0392b;border-color:#f6cfcf}
.mutebox{background:#fff4f4;border-left:3px solid #e0566b;border-radius:4px;padding:10px 14px;
  margin:0 0 16px;font-size:13px;color:#8e2a2a;line-height:1.7}
/* 题解审核 */
.audit-item{border:1px solid rgba(47,109,181,.10);border-radius:8px;padding:12px 14px;margin-bottom:10px}
.audit-item h3{margin:0 0 6px;font-size:16px}
.audit-note{font-family:inherit}
/* 题单 */
.list-card{display:flex;flex-direction:column;gap:8px;border:1px solid #e8eef2;border-radius:10px;
  padding:16px 18px;margin-bottom:12px;background:#fff}
.list-card h2{margin:0;font-size:18px}
.list-card .meta{margin:0}
.prog{height:7px;background:rgba(47,109,181,.10);border-radius:4px;overflow:hidden;margin-top:4px}
.prog > i{display:block;height:100%;background:linear-gradient(90deg,#26a69a,#2f6db5)}
.prog-txt{font-size:12px;color:#64748b;margin-top:3px}
/* Rating */
.rating-badge{display:inline-block;padding:2px 10px;border-radius:12px;color:#fff;font-weight:700;font-size:13px}
.rt-up{color:#c0392b;font-weight:700}
.rt-down{color:#1b7f3a;font-weight:700}
.rating-spark{display:flex;align-items:flex-end;gap:3px;height:70px;margin-top:10px}
.rating-spark i{flex:1;background:#b2dfdb;border-radius:2px 2px 0 0;min-height:2px}
/* 用户估值（咕值） */
.gz-gray{color:#90a4ae}.gz-blue{color:#2f6db5}.gz-green{color:#27ae60}
.gz-orange{color:#e67e22;font-weight:600}.gz-red{color:#d32f2f;font-weight:700}
.gz-total{font-size:30px;font-weight:700;line-height:1.2}
.gz-item{margin:10px 0}
.gz-item .lab{display:flex;justify-content:space-between;gap:10px;font-size:13px;margin-bottom:4px}
.gz-bar{height:10px;background:#eef2f5;border-radius:5px;overflow:hidden}
.gz-bar i{display:block;height:100%;background:linear-gradient(90deg,#4db6ac,#26a69a)}
.gz-legend{font-size:12px;color:#64748b;font-weight:400}
.okbox{background:rgba(77,210,122,.14);color:#1b5e20;padding:10px 14px;border-radius:6px;margin-bottom:14px}
/* 处罚（作弊者棕名） / 管理员紫名：优先于估值颜色 */
.name-cheater{color:#8d5524;font-weight:700}
.name-admin{color:#8e24aa;font-weight:700}
.credit-num{font-weight:700}
.credit-low{color:#8d5524;font-weight:700}
.cheat-tag{display:inline-block;padding:1px 7px;border-radius:10px;background:#f6e9dc;
  color:#8d5524;font-size:11px;border:1px solid #e3c6a8;white-space:nowrap}
/* VP */
.vpbox{background:rgba(47,109,181,.06);border-left:3px solid #2f6db5;border-radius:4px;padding:10px 14px;
  margin:0 0 16px;font-size:13px;color:#1f4f8f;line-height:1.7}
.vp-tag{display:inline-block;padding:1px 7px;border-radius:10px;background:rgba(47,109,181,.10);color:#2f6db5;
  font-size:11px;border:1px solid rgba(47,109,181,.18);margin-left:6px}
/* 题库的通过状态 / 题解通道打勾打叉 */
.pv-cell{text-align:center;width:64px}
/* 题单题目编排：洛谷风的可拖动列表 */
.nowrap{white-space:nowrap}
.arrange-list{border:1px solid #e1e6eb;border-radius:8px;background:#fff;max-height:560px;overflow:auto}
.arrange-item{display:flex;align-items:center;gap:10px;padding:9px 12px;border-bottom:1px solid #eef2f7;background:#fff}
.arrange-item:last-child{border-bottom:0}
.arrange-item:hover{background:#f7fbff}
.arrange-item.dragging{opacity:.45;background:#eef4ff;border:1px dashed #9db9dc}
.arrange-grip{cursor:grab;color:#9aa7b4;user-select:none;font-size:15px;letter-spacing:-1px}
.arrange-idx{color:#9aa7b4;font-size:12px;min-width:18px;text-align:right}
.arrange-title{flex:1;min-width:0;color:#1f4f8f;text-decoration:none;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.arrange-title:hover{text-decoration:underline}
.arrange-meta{display:flex;gap:5px;align-items:center;flex-wrap:wrap;justify-content:flex-end;max-width:56%}
.arrange-mv{background:none;border:1px solid #dbe3ec;border-radius:4px;color:#64748b;font-size:12px;cursor:pointer;padding:1px 6px;line-height:1.4}
.arrange-mv:hover{border-color:#9db9dc;color:#1f4f8f}
.arrange-x{background:none;border:0;color:#94a3b8;font-size:19px;line-height:1;cursor:pointer;padding:0 6px;border-radius:4px}
.arrange-x:hover{color:#e74c3c;background:#fdecea}
.arrange-foot{display:flex;align-items:center;gap:12px;margin-top:10px}
.arrange-empty{padding:26px;text-align:center}
.pv{display:inline-block;min-width:16px;font-weight:700;font-size:14px;line-height:1}
.pv-ac{color:#1f7a45}
.pv-wa{color:#b3253f}
.pv-none{color:#9aa5ad;font-weight:400}
/* 超大测试文件：只给预览 */.big-note{background:rgba(255,180,84,.14);border-left:3px solid #e0a020;border-radius:4px;padding:8px 12px;
  margin:6px 0 8px;font-size:12.5px;color:#8a5a00;line-height:1.7}
.data-preview{max-height:260px;overflow:auto;background:#f4f8fd;border:1px solid rgba(47,109,181,.14);
  border-radius:6px;padding:10px 12px;margin:0 0 10px;font-size:12px;line-height:1.55;
  white-space:pre-wrap;word-break:break-all;color:#334155}

/* ===== 视觉更新：参考 rusin-dev/lgs-blog（洛谷风格浅蓝） ===== */
:root{
  --ui-primary:#2f6db5; --ui-primary-hover:#4b83c2; --ui-primary-pressed:#1f4f8f;
  --ui-ink:#10233f; --ui-text:#334155; --ui-muted:#64748b;
  --ui-border:rgba(47,109,181,.12); --ui-panel:rgba(47,109,181,.06);
  --ui-radius:6px; --ui-shadow:0 14px 36px rgba(47,109,181,.08);
  --ui-ring:0 0 0 4px rgba(47,109,181,.12);
}
html{-webkit-text-size-adjust:100%}
body{
  font-family:'Plus Jakarta Sans','PingFang SC','Noto Sans SC','Microsoft YaHei',system-ui,-apple-system,
              'Segoe UI',Roboto,sans-serif;
  background:linear-gradient(180deg,#f7fbff 0%,#eef6ff 100%) fixed;
  color:var(--ui-text); line-height:1.72;
  -webkit-font-smoothing:antialiased; text-rendering:optimizeLegibility;
}
header{
  position:sticky; top:0; z-index:60; height:60px; padding:0 20px; gap:18px;
  background:rgba(255,255,255,.82); backdrop-filter:saturate(180%) blur(12px);
  border-bottom:1px solid var(--ui-border); box-shadow:0 1px 0 rgba(47,109,181,.05);
  color:var(--ui-ink);
}
.brand{color:var(--ui-ink); font-weight:800; font-size:19px; letter-spacing:.4px}
.brand span{color:var(--ui-primary)}
nav{gap:2px}
.nav-item{color:#475569; border-radius:var(--ui-radius); padding:7px 12px;
  transition:background .12s ease,color .12s ease}
.nav-item:hover{background:rgba(47,109,181,.08); color:var(--ui-primary)}
.nav-item.sel{background:rgba(47,109,181,.12); color:var(--ui-primary); font-weight:600}
.user-area a{color:var(--ui-primary)}
.uid-badge{background:rgba(47,109,181,.10); color:var(--ui-primary); border-radius:999px}
.admin-badge{border-radius:999px}
.wrap{max-width:1180px; margin:24px auto 44px; padding:0 20px}
.card{background:#fff; border:1px solid var(--ui-border); border-radius:var(--ui-radius);
  padding:20px 22px; margin-bottom:14px; box-shadow:var(--ui-shadow)}
.card>h1:first-child,.card>h2:first-child,.card>h3:first-child{margin-top:0}
h1{font-size:23px; color:var(--ui-ink); letter-spacing:-.2px; margin-bottom:12px}
h2{font-size:18px; color:var(--ui-ink)}
h3{font-size:15px; color:var(--ui-ink)}
a{color:var(--ui-primary)} a:hover{color:var(--ui-primary-hover)}
table{font-size:14px}
th{background:var(--ui-panel); color:#475569; font-weight:600; border-bottom:1px solid var(--ui-border)}
th,td{border-bottom:1px solid var(--ui-border); padding:10px 12px}
tr:hover td{background:rgba(47,109,181,.045)}
.btn{background:var(--ui-primary); border-radius:var(--ui-radius); font-weight:600;
  padding:9px 16px; box-shadow:0 4px 12px rgba(47,109,181,.16);
  transition:background .12s ease, box-shadow .12s ease, transform .06s ease}
.btn:hover{background:var(--ui-primary-hover); box-shadow:0 8px 20px rgba(47,109,181,.24); text-decoration:none}
.btn:active{transform:translateY(1px)}
.btn.blue{background:var(--ui-primary)} .btn.blue:hover{background:var(--ui-primary-hover)}
.btn.grey{background:#e6edf6; color:#475569; box-shadow:none}
.btn.grey:hover{background:#d8e3f0; color:#334155}
/* a:hover 的特异性高于 .btn，会让链接式按钮悬停时文字变成蓝色、在蓝底上看不见 */
a.btn, a.btn:hover{color:#fff}
a.btn.grey, a.btn.grey:hover{color:#475569}
a.btn.grey:hover{color:#334155}
.btn.sm,.inline button,.inline .btn{border-radius:4px; box-shadow:none; padding:4px 10px}
input,select,textarea{border:1px solid rgba(47,109,181,.18); border-radius:var(--ui-radius);
  background:#fff; padding:9px 11px; transition:border-color .12s ease, box-shadow .12s ease}
input:focus,select:focus,textarea:focus{outline:none; border-color:var(--ui-primary); box-shadow:var(--ui-ring)}
label{color:#475569; font-weight:600}
.tabs{border-bottom:1px solid var(--ui-border); gap:6px; margin-bottom:16px}
.tab{border-radius:var(--ui-radius) var(--ui-radius) 0 0; color:#475569; padding:9px 16px;
  transition:background .12s ease,color .12s ease}
.tab:hover{background:rgba(47,109,181,.06); color:var(--ui-primary); text-decoration:none}
.tab.sel{color:var(--ui-primary); border-bottom-color:var(--ui-primary);
  background:rgba(47,109,181,.08); font-weight:600}
.tag{border-radius:4px; background:rgba(47,109,181,.10); color:var(--ui-primary); font-weight:500}
.tag.hide{background:#eef2f7; color:#64748b}
.tag.diff{border-radius:4px}
.pager .pg{border-radius:var(--ui-radius); border-color:var(--ui-border); color:var(--ui-ink)}
.pg.cur{background:var(--ui-primary); border-color:var(--ui-primary); color:#fff}
a.pg:hover{border-color:var(--ui-primary); color:var(--ui-primary); text-decoration:none}
.hero{padding:52px 20px 40px}
.hero h1{font-size:34px; letter-spacing:-.6px}
.hero p{color:var(--ui-muted); font-size:16px}
.stat{background:#fff; border:1px solid var(--ui-border); border-radius:var(--ui-radius);
  box-shadow:var(--ui-shadow)}
.stat b{color:var(--ui-primary)}
.flash,.err{border-radius:var(--ui-radius)}
.flash{background:rgba(77,210,122,.14); color:#1f7a45; border:1px solid rgba(77,210,122,.28);
  padding:10px 14px; margin-bottom:14px}
.err{background:rgba(208,48,80,.10); color:#b3253f; border:1px solid rgba(208,48,80,.22);
  padding:10px 14px; margin-bottom:14px}
.meta{color:var(--ui-muted)}
.rulebox,.warnbox,.jobbox,.quota,.mutebox{border-radius:var(--ui-radius)}
pre{border-radius:var(--ui-radius); background:#f6f8fa; color:#24292f}
.desc th{background:rgba(47,109,181,.06)}
.ide-left,.ide-right{border:1px solid var(--ui-border); border-radius:var(--ui-radius); box-shadow:var(--ui-shadow)}
.post-body{background:rgba(47,109,181,.05); border:1px solid var(--ui-border)}
.post-item{border-bottom:1px solid var(--ui-border)}
.math-block{background:none; border:0}
.nav-dot{background:#e0566b}
@media(max-width:980px){
  header{height:auto; min-height:60px; flex-wrap:wrap; padding:10px 14px; gap:10px}
  .wrap{margin:16px auto 32px; padding:0 14px}
  h1{font-size:21px}
}
/* 细节：表格勾叉列不换行、滚动条与选中色统一 */
.pv-cell{white-space:nowrap; width:84px}
::selection{background:rgba(47,109,181,.18)}
*::-webkit-scrollbar{width:10px;height:10px}
*::-webkit-scrollbar-track{background:transparent}
*::-webkit-scrollbar-thumb{background:rgba(47,109,181,.22);border-radius:999px;
  border:2px solid transparent;background-clip:content-box}
*::-webkit-scrollbar-thumb:hover{background:rgba(47,109,181,.38);background-clip:content-box}
pre{font-family:'JetBrains Mono',ui-monospace,SFMono-Regular,Menlo,Consolas,'Liberation Mono',monospace;
  border:1px solid rgba(47,109,181,.16)}
/* ===== 三栏布局：左侧导航 + 主内容 + 右侧信息栏 ===== */
header{height:56px; gap:14px}
header .brand{font-size:19px}
.topsearch{display:flex; flex:1; max-width:380px; margin-left:8px}
.topsearch input{height:34px; border-radius:999px; padding:0 14px; font-size:13px;
  background:rgba(47,109,181,.05); border:1px solid var(--ui-border)}
.topsearch input:focus{outline:none; border-color:var(--ui-primary); background:#fff;
  box-shadow:0 0 0 4px rgba(47,109,181,.10)}
.menu-btn{display:none; align-items:center; justify-content:center; width:34px; height:34px;
  border:1px solid var(--ui-border); background:#fff; border-radius:8px; color:var(--ui-ink); cursor:pointer}
.shell{display:grid; grid-template-columns:212px minmax(0,1fr); gap:20px;
  max-width:1440px; margin:20px auto 44px; padding:0 20px; align-items:start}
.side{position:sticky; top:74px; background:#fff; border:1px solid var(--ui-border);
  border-radius:12px; padding:10px 8px; box-shadow:var(--ui-shadow);
  max-height:calc(100vh - 96px); overflow:auto}
.side .grp{margin-bottom:4px}
.side .grp+.grp{border-top:1px solid var(--ui-border); padding-top:6px; margin-top:6px}
.side .grp-t{padding:8px 10px 4px; font-size:11px; color:#94a3b8; letter-spacing:.08em}
.side a{display:flex; align-items:center; gap:10px; padding:8px 10px; border-radius:8px;
  color:#334155; font-size:14px; text-decoration:none; transition:background .12s ease,color .12s ease}
.side a:hover{background:rgba(47,109,181,.07); color:var(--ui-primary); text-decoration:none}
.side a.sel{background:rgba(47,109,181,.12); color:#1f4f8f; font-weight:600}
.side a svg{flex:none; opacity:.75}
.side a.sel svg{opacity:1}
.side .dot{margin-left:auto; background:#e0566b; color:#fff; font-size:11px; line-height:16px;
  padding:0 6px; border-radius:9px}
.main{min-width:0}
.main>h1:first-child{margin-top:2px}
.rail{position:sticky; top:74px; display:flex; flex-direction:column; gap:12px}
.rcard{background:#fff; border:1px solid var(--ui-border); border-radius:12px;
  padding:14px 16px; box-shadow:var(--ui-shadow); font-size:13px}
.rcard h4{font-size:11px; color:#94a3b8; font-weight:600; letter-spacing:.08em;
  margin:0 0 10px; text-transform:uppercase}
.rcard .me{display:flex; gap:10px; align-items:center}
.rcard .avatar{width:42px; height:42px; border-radius:50%; flex:none; color:#fff; font-weight:700;
  display:flex; align-items:center; justify-content:center;
  background:linear-gradient(135deg,#2f6db5,#6ba3de)}
.rcard .me b{display:block; font-size:14px; color:var(--ui-ink)}
.rcard .links{display:flex; flex-wrap:wrap; gap:6px; margin-top:12px}
.rcard .links a{background:rgba(47,109,181,.07); border-radius:999px; padding:4px 10px;
  font-size:12px; color:#334155}
.rcard .links a:hover{background:rgba(47,109,181,.14); text-decoration:none}
.rcard .kvs{display:flex; justify-content:space-between; padding:5px 0; color:#475569}
.rcard .kvs b{color:var(--ui-ink)}
.rcard .kvs+.kvs{border-top:1px dashed rgba(47,109,181,.10)}
.rcard .notice{display:block; padding:5px 0; color:#334155; line-height:1.5}
.rcard .notice:hover{color:var(--ui-primary)}
@media(max-width:1280px){
  .shell{grid-template-columns:204px minmax(0,1fr)}
  .rail{display:none}
}
@media(max-width:900px){
  header{flex-wrap:nowrap; padding:0 12px}
  .menu-btn{display:inline-flex}
  .shell{grid-template-columns:minmax(0,1fr); padding:0 12px; margin-top:12px}
  .side{position:fixed; left:0; top:56px; bottom:0; width:232px; z-index:70; border-radius:0;
    max-height:none; transform:translateX(-102%); transition:transform .2s ease}
  body.nav-open .side{transform:none; box-shadow:0 12px 40px rgba(16,35,63,.18)}
  body.nav-open::after{content:''; position:fixed; inset:56px 0 0; background:rgba(16,35,63,.22); z-index:65}
}
/* ===== 半屏 IDE：整屏铺满，题面 / 代码各自内部滚动，页面本身不再被撑出长空白 =====
   原来两栏是 max-height:80vh，窄屏又堆叠成两行，整页会被撑到近两倍视口高，
   往下滚只能看到一片空白；这里给 .ide-split 一个精确的「剩余视口高度」，
   两栏（窄屏时上下两行）平分它，靠各自的 overflow:auto 浏览长内容，并锁住整页滚动。
   140px ≈ 顶栏 56~60 + shell 上边距 12~20 + tabs 43 + tabs 下边距 16（下边距已归零）。 */
body.ide-page{overflow:hidden}
body.ide-page .shell{margin-bottom:0}
body.ide-page .ide-split{height:calc(100vh - 140px);height:calc(100dvh - 140px);
  max-height:none;min-height:0;grid-template-rows:minmax(0,1fr)}
body.ide-page .ide-left,body.ide-page .ide-right{max-height:none;height:auto;min-height:0;
  overflow:auto;overscroll-behavior:contain}
/* 矮屏时编辑器跟着视口缩短，减少右栏内还要滚很久才能看到完整代码 */
body.ide-page .CodeMirror{height:clamp(180px,calc(100vh - 300px),480px)}
@media(max-width:800px){
  body.ide-page .ide-split{grid-template-columns:1fr;grid-template-rows:minmax(0,1fr) minmax(0,1fr)}
  body.ide-page .CodeMirror{height:clamp(180px,calc(50vh - 110px),420px)}
}
"""

# 多组样例的增删脚本（创建/编辑题目共用）
SAMPLE_ROWS_JS = """<script>
var __SAMPLE_ROW_HTML =
  '<div class="sample-row"><div class="sr-head"><b class="sr-title">样例</b>' +
  '<button class="btn grey sm" type="button" onclick="delSample(this)">删除</button></div>' +
  '<div class="row"><div><label>输入</label><textarea name="sample_in" rows="3"></textarea></div>' +
  '<div><label>输出</label><textarea name="sample_out" rows="3"></textarea></div></div></div>';
function __sampleRenumber(){
  var rows = document.querySelectorAll('#sampleRows .sample-row');
  for (var i = 0; i < rows.length; i++) {
    var t = rows[i].querySelector('.sr-title');
    if (t) { t.textContent = rows.length > 1 ? ('样例 ' + (i + 1)) : '样例'; }
    var d = rows[i].querySelector('.sr-head button');
    if (d) { d.style.display = rows.length > 1 ? '' : 'none'; }
  }
}
function addSample(){
  var box = document.getElementById('sampleRows');
  if (!box) { return; }
  box.insertAdjacentHTML('beforeend', __SAMPLE_ROW_HTML);
  __sampleRenumber();
}
function delSample(btn){
  var row = btn.closest('.sample-row');
  var box = document.getElementById('sampleRows');
  if (!row || !box) { return; }
  row.parentNode.removeChild(row);
  if (!box.querySelector('.sample-row')) { box.insertAdjacentHTML('beforeend', __SAMPLE_ROW_HTML); }
  __sampleRenumber();
}
__sampleRenumber();
</script>"""


# 大文件分片上传：>4MB 的 zip 由浏览器切片，每片一个 4MB 请求
# （Cloudflare 对单请求体积敏感，>4MB 容易触发盾/502，所以片要小；每片失败自动重试）
CHUNK_UPLOAD_JS = """<script>
(function(){
  var CHUNK = 4 * 1024 * 1024;
  function say(form, t){ var s = form.querySelector('.up-status'); if (s) { s.textContent = t; } }
  function mb(n){ return (n / 1048576).toFixed(1) + ' MB'; }
  function ask(form){
    var cm = form.getAttribute('data-confirm');
    return (!cm) || confirm(cm);
  }
  async function jget(res){
    try { return await res.json(); }
    catch (e) { throw new Error('服务器返回异常（登录可能已过期，刷新页面后重试）'); }
  }
  async function chunked(form, fi){
    if (!ask(form)) { return; }
    var f = fi.files[0];
    fi.disabled = true;                                  // 防止重复提交，同时不再随表单再发一遍
    say(form, '准备上传 ' + mb(f.size) + '…');
    try {
      var r = await fetch('/upload/begin', {method:'POST', credentials:'same-origin',
        headers:{'Content-Type':'application/x-www-form-urlencoded'},
        body:'total=' + encodeURIComponent(f.size)});
      var j = await jget(r);
      if (!j.ok) { throw new Error(j.msg || '初始化失败'); }
      var token = j.token, size = j.chunk || CHUNK;
      var n = Math.ceil(f.size / size);
      for (var i = 0; i < n; i++) {
        var blob = f.slice(i * size, Math.min(f.size, (i + 1) * size));
        var jj = null, lastErr = null;
        for (var attempt = 0; attempt < 3; attempt++) {
          try {
            var res = await fetch('/upload/chunk?token=' + encodeURIComponent(token) + '&index=' + i,
              {method:'POST', credentials:'same-origin',
               headers:{'Content-Type':'application/octet-stream'}, body: blob});
            jj = await jget(res);
            if (jj.ok) { break; }
            lastErr = new Error(jj.msg || ('服务器返回 HTTP ' + res.status));
          } catch (e2) { lastErr = e2; }
          jj = null;
          say(form, '第 ' + (i + 1) + ' 片失败，正在重试（' + (attempt + 1) + '/3）…');
          await new Promise(function(t){ setTimeout(t, 700 * (attempt + 1)); });
        }
        if (!jj || !jj.ok) {
          throw new Error('第 ' + (i + 1) + '/' + n + ' 片上传失败：' +
                          ((lastErr && lastErr.message) || '网络错误') + '（已重试 3 次）');
        }
        say(form, '正在上传 ' + Math.floor((i + 1) * 100 / n) + '%（' + (i + 1) + '/' + n + ' 片）');
      }
      var fr = await fetch('/upload/finish?token=' + encodeURIComponent(token),
                           {method:'POST', credentials:'same-origin'});
      var jf = await jget(fr);
      if (!jf.ok) { throw new Error(jf.msg || '合并失败'); }
      var hid = document.createElement('input');
      hid.type = 'hidden'; hid.name = 'upload_token'; hid.value = token;
      form.appendChild(hid);
      say(form, '上传完成（' + mb(f.size) + '），正在提交…');
      form.submit();
    } catch (e) {
      fi.disabled = false;
      say(form, '上传失败：' + e.message + '（可重试）');
    }
  }
  function bind(){
    var forms = document.querySelectorAll('form[data-big-upload]');
    for (var k = 0; k < forms.length; k++) {
      (function(form){
        form.addEventListener('submit', function(ev){
          var fi = form.querySelector('input[type=file][name=datafile]');
          var big = fi && fi.files && fi.files.length && fi.files[0].size > CHUNK;
          if (!big) {                                    // 小文件：普通表单提交
            if (!ask(form)) { ev.preventDefault(); }
            return;
          }
          ev.preventDefault();
          chunked(form, fi);
        });
      })(forms[k]);
    }
  }
  if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', bind); }
  else { bind(); }
})();
</script>"""

# ===================== 管理面板 · 数据导入（快照包整体覆写） =====================
IMPORT_CONFIRM_WORD = "覆盖导入"
_IMPORT_JOBS = {}                 # job_id -> {state, text, pct, started, result}
_IMPORT_JOBS_LOCK = threading.Lock()


def import_job_snapshot(job_id):
    with _IMPORT_JOBS_LOCK:
        rec = _IMPORT_JOBS.get(str(job_id or ""))
        if not rec:
            return {"state": "unknown", "text": "任务不存在或服务器已重启", "pct": 0}
        return {"state": rec["state"], "text": rec["text"], "pct": rec["pct"],
                "result": rec.get("result")}


def _import_counts_text(counts):
    names = [("users", "用户"), ("problems", "题目"), ("submissions", "提交"),
             ("problem_lists", "题单"), ("tickets", "工单"), ("discussions", "讨论"),
             ("articles", "专栏"), ("contests", "比赛")]
    parts = [f"{label} {counts[k]}" for k, label in names if isinstance(counts.get(k), int) and counts[k] >= 0]
    return " · ".join(parts)


def _run_import_job(job_id, zip_path):
    """后台线程：解压校验并把 data/ 整体换掉。前端轮询 /admin/import_status 看进度。"""
    def progress(pct, text):
        with _IMPORT_JOBS_LOCK:
            rec = _IMPORT_JOBS.get(job_id)
            if rec:
                rec["pct"] = max(0, min(99, int(pct)))
                rec["text"] = text

    state, msg, result = "error", "", None
    try:
        stats = core.import_data_package(zip_path, progress=progress)
        counts = stats.get("counts") or {}
        msg = (f"导入完成：解压 {stats['files']} 个文件（{stats['unzip_mb']:.0f} MB），"
               f"已整体替换现有数据。{_import_counts_text(counts)}")
        if stats.get("backup"):
            msg += f"；旧数据备份在 {stats['backup']}（仅保留最近一份，确认无误后可手动删除）"
        state, result = "done", stats
    except Exception as e:
        msg = f"导入失败：{e or e.__class__.__name__}（现有数据保持原样）"
    finally:
        core.IMPORT_FLAG.clear()
        try:
            os.unlink(str(zip_path))
        except OSError:
            pass
    with _IMPORT_JOBS_LOCK:
        rec = _IMPORT_JOBS.get(job_id)
        if rec:
            rec.update({"state": state, "text": msg, "pct": 100, "result": result})


_IMPORT_CARD_BODY = """<div class="card"><h2>数据导入（整体覆写）</h2>
<p class="meta">上传本站导出的数据快照包（<code>.zip</code>，内含 <code>data/oj.db</code>、
<code>data/problems/</code>、<code>data/users/</code>）。服务器会先解压到临时目录并校验数据库，
通过后把整个 <code>data/</code> 目录替换掉——数据库、题目与测试数据、用户目录一次到位。</p>
<div class="rulebox" style="border-left:4px solid #c0392b">
<b class="err">危险操作</b><b>：</b>导入成功后本站现有的账号、提交、题目、工单、题单等<b>全部按包内数据为准</b>，
现有内容会被搬走并删除（只保留最近一份 <code>data_backup_*</code> 备份目录，确认无误后可手动删掉）。
导入期间站点会短暂显示「正在导入数据」并拒绝其它操作。</div>
<p class="meta">包内结构（与「导出数据」一致）：<code>data/oj.db</code> +
<code>data/problems/&lt;id&gt;/…</code> + <code>data/users/&lt;uid&gt;_&lt;用户名&gt;/…</code>；
也接受把 <code>oj.db</code>、<code>problems/</code>、<code>users/</code> 直接放在压缩包根目录。</p>
<form method="post" action="/admin/import_data" enctype="multipart/form-data" data-big-upload
      data-confirm="确定用包内数据整体覆写现有数据？现有账号与提交会被替换，旧数据只保留一份备份。">
<label>数据快照包（.zip）</label>
<input type="file" name="datafile" accept=".zip,application/zip" required>
<label style="margin-top:10px">确认口令（请输入 <code>覆盖导入</code> 四个字）</label>
<input name="confirm" required autocomplete="off" placeholder="覆盖导入">
<div style="margin-top:12px;display:flex;align-items:center;gap:10px;flex-wrap:wrap">
<button class="btn red" type="submit">开始导入并覆写</button>
<span class="up-status meta"></span></div>
</form>
<p class="meta" style="margin-top:6px">超过 4 MB 的包会自动分片上传（每片 4 MB、失败自动重试），
总大小受 <code>HYWOJ_MAX_UPLOAD_MB</code> 限制（当前 __MAXMB__ MB）。</p>
</div>"""

_IMPORT_JOB_CARD = """<div class="card"><h2>导入进度</h2>
<div id="importPhase" class="meta">准备中…</div>
<div style="height:10px;background:#e6eef8;border-radius:6px;overflow:hidden;margin:10px 0">
<div id="importBar" style="height:100%;width:0%;background:#2f6db5;transition:width .3s"></div></div>
<div id="importOut"></div></div>
<script>
(function(){
  var job = "__JOB__";
  var bar = document.getElementById('importBar');
  var ph = document.getElementById('importPhase');
  var out = document.getElementById('importOut');
  function done(ok, text){
    bar.style.background = ok ? '#1f9d55' : '#c0392b';
    out.innerHTML = (ok ? '<div class="flash">' : '<div class="err">') + text + '</div>';
  }
  function tick(){
    fetch('/admin/import_status?job=' + encodeURIComponent(job), {credentials:'same-origin'})
      .then(function(r){ return r.json(); })
      .then(function(j){
        if (j.state === 'unknown') { ph.textContent = j.text; bar.style.background = '#94a3b8'; return; }
        ph.textContent = j.text || '';
        bar.style.width = (j.pct || 0) + '%';
        if (j.state === 'done') { done(true, j.text); return; }
        if (j.state === 'error') { done(false, j.text); return; }
        setTimeout(tick, 1200);
      })
      .catch(function(){ setTimeout(tick, 2500); });
  }
  tick();
})();
</script>"""


def import_card_html(job_id=""):
    body = _IMPORT_CARD_BODY.replace("__MAXMB__", str(MAX_UPLOAD_MB))
    job_id = str(job_id or "").strip()
    if job_id:
        body += _IMPORT_JOB_CARD.replace("__JOB__", esc(job_id))
    return body


CQQ_SCRIPT = """<script>
/* 通用复制：优先 Clipboard API，失败退回 execCommand（http 内网也能用） */
function ojCopyText(txt, btn){
  var orig=btn.getAttribute('data-label')||btn.textContent;
  btn.setAttribute('data-label', orig);
  function done(){btn.textContent='已复制';setTimeout(function(){btn.textContent=orig;},1200);}
  function fallback(){
    var ta=document.createElement('textarea');ta.value=txt;ta.style.position='fixed';ta.style.opacity='0';
    document.body.appendChild(ta);ta.select();
    var ok=false;try{ok=document.execCommand('copy');}catch(e){}
    document.body.removeChild(ta);
    if(ok){done();}else{btn.textContent='请手动复制';setTimeout(function(){btn.textContent=orig;},1500);}
  }
  if(navigator.clipboard&&navigator.clipboard.writeText&&window.isSecureContext){
    navigator.clipboard.writeText(txt).then(done,fallback);
  }else{fallback();}
}
function ojCopyUrl(url, btn){
  var orig=btn.getAttribute('data-label')||btn.textContent;
  btn.setAttribute('data-label', orig);
  btn.textContent='复制中…';
  fetch(url,{credentials:'same-origin'}).then(function(r){
    if(!r.ok){throw new Error('HTTP '+r.status);}
    return r.text();
  }).then(function(t){
    btn.textContent=orig;
    ojCopyText(t, btn);
  }).catch(function(){
    btn.textContent=orig;
    window.open(url,'_blank');
  });
}
function cqqCopy(btn){
  var box=btn.closest('.cqq-block'); if(!box){return;}
  var raw=box.querySelector('.cqq-raw');
  ojCopyText(raw?raw.value:'', btn);
}
</script>"""

PAGE_SIZE = 50  # 列表默认每页条数（题库/比赛/记录/讨论/管理面板）
MAX_CONTEST_PROBLEMS = 26  # 普通用户单场比赛最多添加的赛题数（管理权限不限）


_ICONS = {
    "home": '<path d="M3 10.6 12 3l9 7.6"/><path d="M5 9.6V21h14V9.6"/>',
    "book": '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/>'
            '<path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/>',
    "list": '<path d="M9 6h12M9 12h12M9 18h12"/><circle cx="4" cy="6" r="1.2"/>'
            '<circle cx="4" cy="12" r="1.2"/><circle cx="4" cy="18" r="1.2"/>',
    "flag": '<path d="M5 21V4"/><path d="M5 4h11l-1.6 4L16 12H5"/>',
    "file": '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/>'
            '<path d="M14 3v5h5"/><path d="M9 13h6M9 17h6"/>',
    "msg": '<path d="M21 12a8 8 0 0 1-11.6 7.1L4 21l1.9-5.4A8 8 0 1 1 21 12z"/>',
    "inbox": '<path d="M22 12h-6l-2 3h-4l-2-3H2"/>'
             '<path d="M5.5 5.1 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.5-6.9A2 2 0 0 0 16.8 4H7.2'
             'a2 2 0 0 0-1.7 1.1z"/>',
    "code": '<path d="m16 18 6-6-6-6"/><path d="m8 6-6 6 6 6"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "chart": '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>',
    "bell": '<path d="M18 8a6 6 0 1 0-12 0c0 7-3 8-3 8h18s-3-1-3-8"/>'
            '<path d="M13.7 21a2 2 0 0 1-3.4 0"/>',
    "gear": '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/>'
            '<path d="m4.9 4.9 2.1 2.1M17 17l2.1 2.1M19.1 4.9 17 7M7 17l-2.1 2.1"/>',
    "shield": '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
    "user": '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
}


def _icon(name, size=18):
    return ('<svg width="%d" height="%d" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
            'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">%s</svg>'
            % (size, size, _ICONS.get(name, "")))


_SITE_CACHE = {"t": 0.0, "d": None}


def site_stats():
    """右栏站点数据（30 秒缓存，避免每页都查库）。"""
    now = time.time()
    if _SITE_CACHE["d"] is not None and now - _SITE_CACHE["t"] < 30:
        return _SITE_CACHE["d"]
    d = {"problems": 0, "users": 0, "submissions": 0, "notice": None}
    try:
        conn = core.db()
        d["problems"] = conn.execute("SELECT COUNT(*) FROM problems").fetchone()[0]
        d["users"] = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        d["submissions"] = conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0]
        row = conn.execute("SELECT id,title FROM discussions WHERE board='notice' "
                           "ORDER BY id DESC LIMIT 1").fetchone()
        if row:
            d["notice"] = (row[0], row[1])
        conn.close()
    except Exception:
        pass
    _SITE_CACHE.update(t=now, d=d)
    return d


def _right_rail(user):
    """右侧信息栏：用户卡 + 快捷入口 + 站点数据 + 最新公告（洛谷式）。"""
    st = site_stats()
    if user:
        uname = esc(user["username"])
        uc = core.user_name_class(user["uid"])
        if uc:
            uname = '<span class="%s">%s</span>' % (uc, uname)
        info = core.get_user(user["uid"]) or {}
        head = ('<div class="me"><div class="avatar">%s</div><div><b><a href="/user/%s">%s</a></b>'
                '<div class="meta">UID %s</div></div></div>'
                % (esc((user["username"] or "?")[:1].upper()), user["uid"], uname, user["uid"]))
        head += ('<div class="kvs"><span>Rating</span><b>%s</b></div>'
                 '<div class="kvs"><span>信用分</span><b>%s</b></div>'
                 % (info.get("rating", 1500), info.get("credit", 100)))
        links = ('<div class="links"><a href="/submissions">我的提交</a>'
                 '<a href="/articles?uid=%s">我的专栏</a><a href="/tickets">我的工单</a>'
                 '<a href="/notifications">通知</a><a href="/settings">设置</a></div>' % user["uid"])
        user_card = '<div class="rcard"><h4>我的</h4>' + head + links + '</div>'
    else:
        user_card = ('<div class="rcard"><h4>还没有登录</h4>'
                     '<p class="meta">登录后可以提交代码、写题解、参加比赛。</p>'
                     '<div class="links"><a href="/login">登录</a><a href="/register">注册</a></div></div>')
    stat_card = ('<div class="rcard"><h4>站点数据</h4>'
                 '<div class="kvs"><span>题目</span><b>%d</b></div>'
                 '<div class="kvs"><span>用户</span><b>%d</b></div>'
                 '<div class="kvs"><span>提交</span><b>%d</b></div></div>'
                 % (st["problems"], st["users"], st["submissions"]))
    notice_card = ""
    if st.get("notice"):
        nid, ntitle = st["notice"]
        notice_card = ('<div class="rcard"><h4>最新公告</h4>'
                       '<a class="notice" href="/discuss/%s">%s</a></div>' % (nid, esc(ntitle)))
    return '<aside class="rail">' + user_card + stat_card + notice_card + '</aside>'


# 导入期间的占位页：完全静态，不碰数据库（此刻 data/ 可能正被换掉）
_IMPORT_WAIT_HTML = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="4"><title>正在导入数据 - hywOJ</title>
<style>body{font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;background:#f6f9fd;
color:#222;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}
.box{background:#fff;border:1px solid #dbe6f5;border-radius:8px;padding:28px 32px;max-width:540px;
box-shadow:0 2px 10px rgba(16,35,63,.06)}h1{margin:0 0 10px;font-size:20px;color:#10233f}
p{margin:6px 0;color:#475569;font-size:14px;line-height:1.7}</style>
</head><body><div class="box"><h1>正在导入数据…</h1>
<p>服务器正在用上传的快照整体替换数据库、题目数据与用户目录，通常几十秒到一两分钟。</p>
<p>本页每 4 秒自动刷新，完成后即可正常访问。</p></div></body></html>"""


def page(title, body, user=None, active="", extra_head="", extra_script="", rail=False, body_class=""):
    groups = [
        ("", [("/", "主页", "home", "home"), ("/problems", "题库", "problems", "book"),
              ("/lists", "题单", "lists", "list"), ("/contests", "比赛", "contests", "flag")]),
        ("社区", [("/articles", "专栏", "articles", "file"), ("/discuss", "讨论", "discuss", "msg"),
                ("/tickets", "工单", "tickets", "inbox")]),
        ("练习", [("/submit", "提交", "submit", "code"), ("/submissions", "记录", "submissions", "clock"),
                ("/guzhi", "估值", "guzhi", "chart")]),
    ]
    account = []
    unread = core.unread_count(user["uid"]) if user else 0
    if user:
        account.append(("/notifications", "通知", "notify", "bell", unread))
        account.append(("/user/%s" % user["uid"], "个人主页", "me", "user", 0))
        account.append(("/settings", "设置", "settings", "gear", 0))
    if core.has_any_perm(user):
        account.append(("/manage", "管理面板", "manage", "shield", 0))
    if account:
        groups.append(("账户", account))

    side_html = ""
    for gname, items in groups:
        inner = ""
        for it in items:
            url, label, key, icon = it[0], it[1], it[2], it[3]
            badge = ""
            if len(it) > 4 and it[4]:
                badge = '<span class="dot">%s</span>' % (it[4] if it[4] < 100 else "99+")
            sel = " sel" if active == key else ""
            inner += ('<a class="%s" href="%s">%s<span>%s</span>%s</a>'
                      % (sel.strip(), url, _icon(icon), label, badge))
        if gname:
            inner = '<div class="grp-t">%s</div>' % gname + inner
        side_html += '<div class="grp">%s</div>' % inner
    side = '<aside class="side" id="side">%s</aside>' % side_html

    if user:
        uc = core.user_name_class(user["uid"])
        uname = ('<span class="%s">%s</span>' % (uc, esc(user["username"]))
                 if uc else esc(user["username"]))
        badge = ('<span class="nav-dot">%s</span>' % (unread if unread < 100 else "99+")) if unread else ""
        user_html = ('<div class="user-area"><span class="uid-badge">UID %s</span>'
                     '<a href="/notifications" title="通知">%s%s</a>'
                     '<a href="/user/%s">%s</a>'
                     '<a href="/logout">登出</a></div>'
                     % (user["uid"], _icon("bell", 17), badge, user["uid"], uname))
    else:
        user_html = ('<div class="user-area"><a href="/login">登录</a>'
                     '<a href="/register">注册</a></div>')
    rail_html = _right_rail(user) if rail else ""
    shell_cls = "shell"
    return """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>%s - hywOJ</title>%s%s
<style>%s</style></head><body class="%s">
<header><button class="menu-btn" onclick="document.body.classList.toggle('nav-open')"
  aria-label="菜单"><svg width="18" height="18" viewBox="0 0 24 24" fill="none"
  stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M3 6h18M3 12h18M3 18h18"/></svg>
</button><a class="brand" href="/">hyw<span>OJ</span></a>
<form class="topsearch" action="/problems" method="get">
<input name="q" placeholder="搜索题目 / 编号 / 标签" aria-label="搜索">
</form>%s</header>
<div class="%s">%s<main class="main">%s</main>%s</div>%s%s%s
<script>
document.addEventListener('click',function(e){
  if(e.target.closest('.side')||e.target.closest('.menu-btn')) return;
  document.body.classList.remove('nav-open');
});
function __renderMath(){
  if(typeof renderMathInElement!=='function'){setTimeout(__renderMath,100);return;}
  document.querySelectorAll('.math-inline,.math-block').forEach(function(el){
    try{renderMathInElement(el,{delimiters:[
      {left:'$$',right:'$$',display:true},{left:'$',right:'$',display:false}
    ]});}catch(e){}
  });
}
if(document.readyState==='loading'){document.addEventListener('DOMContentLoaded',__renderMath);}
else{__renderMath();}
</script></body></html>""" % (esc(title), CDN_KATEX_CSS, extra_head, CSS, body_class, user_html,
                              shell_cls, side, body, rail_html, CDN_KATEX_JS, CQQ_SCRIPT, extra_script)
def redirect(loc):
    return ("", [("Location", loc)])


class RequestTooLarge(Exception):
    """请求体超限：params() 里已直接回过 413 页面，上层只需安静收尾。"""


class Handler(BaseHTTPRequestHandler):
    # 单次请求的 socket 读写超时：67MB 的 zip 经隧道上传可能要好几分钟，
    # 这里只限制「两次成功读取之间的间隔」，慢速但持续的上传不受影响。
    timeout = 600

    def log_message(self, fmt, *args):
        pass

    def send(self, status, body, ctype="text/html; charset=utf-8", headers=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or []):
            self.send_header(k, v)
        self.end_headers()
        # HEAD 探测只回响应头，不写正文（避免 BaseHTTPRequestHandler 默认 501）
        if not getattr(self, "_head_only", False):
            self.wfile.write(data)

    def _drain(self, n, limit=16 * 1024 * 1024):
        """把客户端还在发的 body 读掉一小段（不存内存），让它能正常读到我们的响应。

        不排空的话直接 close 会让浏览器/curl 只看到连接被重置。
        最多排空 16MB，再大的就直接断开，避免被人用超大 body 拖死。
        """
        left = min(int(n), limit)
        try:
            while left > 0:
                chunk = self.rfile.read(min(65536, left))
                if not chunk:
                    break
                left -= len(chunk)
        except Exception:
            pass

    def _reject_too_large(self, n):
        """请求体超过 MAX_UPLOAD_BYTES：不回 500，也不把 body 读进内存，直接给可读页面。"""
        mb = n / (1024.0 * 1024.0)
        self._drain(n)
        self.close_connection = True
        self.send(413, page("上传内容过大", (
            f'<div class="err"><b>上传内容过大</b>：本次 {mb:.1f} MB，'
            f'上限 {MAX_UPLOAD_MB} MB。</div>'
            '<div class="card"><p class="meta">建议压缩测试数据后再上传；'
            '单个测试点文件不要过大，能拆成多个测试点更好。'
            '如果是自建服务，可以调大环境变量 <code>HYWOJ_MAX_UPLOAD_MB</code>，'
            '并把 nginx 的 <code>client_max_body_size</code> 设为不小于它的值。</p>'
            '<p><a class="btn grey" href="javascript:history.back()">返回修改</a></p></div>'),
            self.current_user()),
            headers=[("Connection", "close")])
        raise RequestTooLarge()

    def params(self):
        ct = self.headers.get("Content-Type", "")
        if self.command == "POST":
            n = int(self.headers.get("Content-Length", 0) or 0)
            if n > MAX_UPLOAD_BYTES:
                self._reject_too_large(n)
        if self.command == "POST" and "multipart/form-data" in ct:
            body = self.rfile.read(n)
            m = re.search(r"boundary=(.+)", ct)
            boundary = m.group(1).strip('"').encode() if m else b""
            fields, files = {}, {}
            for part in body.split(b"--" + boundary):
                if b"Content-Disposition:" not in part or b"\r\n\r\n" not in part:
                    continue
                head, val = part.split(b"\r\n\r\n", 1)
                hm = re.search(rb'name="([^"]+)"', head)
                if not hm:
                    continue
                name = hm.group(1).decode("utf-8", errors="replace")
                if val.endswith(b"\r\n"):
                    val = val[:-2]
                if b"filename=" in head:
                    # 文件部分保留原始字节：几十 MB 的 zip 解码成 str 会白白多占一倍内存
                    files.setdefault(name, []).append(val)
                else:
                    fields.setdefault(name, []).append(val.decode("utf-8", errors="replace"))
            self._multi = fields
            self._upload_files = files
            self._raw_body = b""
            return {k: v[0] for k, v in fields.items()}
        if self.command == "POST":
            body_bytes = self.rfile.read(n)
            self._raw_body = body_bytes
            # 只有表单编码才当文本解析；分片上传的二进制 body 保持原样给 _raw_body 用
            raw = body_bytes.decode("utf-8", errors="replace") if (
                (not ct) or "application/x-www-form-urlencoded" in ct) else ""
        else:
            raw = urllib.parse.urlparse(self.path).query
        self._multi = urllib.parse.parse_qs(raw, keep_blank_values=True)
        return {k: v[0] for k, v in self._multi.items()}

    def client_ip(self):
        """真实访客 IP。

        公网链路是 cloudflared → nginx(127.0.0.1) → OJ，nginx 已用 real_ip 还原并写入
        X-Real-IP；只有请求确实来自本机回环时才采信这些头，避免直连时伪造 IP。
        """
        addr = ""
        try:
            addr = self.client_address[0]
        except (IndexError, TypeError, AttributeError):
            pass
        if addr in ("127.0.0.1", "::1", "localhost"):
            for h in ("X-Real-IP", "CF-Connecting-IP", "X-Forwarded-For"):
                v = (self.headers.get(h) or "").strip()
                if v:
                    return v.split(",")[0].strip()[:64]
        return (addr or "")[:64]

    def current_user(self):
        cookie = self.headers.get("Cookie", "")
        token = ""
        for part in cookie.split(";"):
            if part.strip().startswith("oj_token="):
                token = part.strip().split("=", 1)[1]
        u = core.get_session(token)
        self._viewer = u  # 供 shown() 判断「非管理员显示封禁用户」
        return u

    def shown(self, row, name_key="username", uid_key="uid"):
        """署名显示（已 HTML 转义）：被封禁用户显示「封禁用户」；
        作弊者棕名 > 管理员紫名 > 咕值颜色。"""
        try:
            uid = row[uid_key]
        except (KeyError, IndexError, TypeError):
            uid = None
        try:
            name = row[name_key]
        except (KeyError, IndexError, TypeError):
            name = ""
        text = esc(core.display_name(uid, name, getattr(self, "_viewer", None)))
        if not uid or text == "封禁用户":
            return text
        cache = getattr(self, "_gz_cache", None)
        if cache is None:
            cache = self._gz_cache = {}
        if uid not in cache:
            cache[uid] = core.user_name_class(uid)
        cls = cache[uid]
        if not cls:
            return text
        tip = ' title="作弊者（已被处罚）"' if cls == "name-cheater" else ""
        return f'<span class="{cls}"{tip}>{text}</span>'

    def need_login(self, user):
        if not user:
            self.send(303, "", headers=[("Location", "/login")])
            return True
        return False

    def is_public(self):
        """是否来自公网穿透入口（nginx 注入专用头，外部无法伪造：8000 不对外）"""
        return PUBLIC_MODE and self.headers.get("X-Hywoj-Public") == "1"

    # ---------- 域（仅管理员可见）----------
    def domain_select(self, cur="public"):
        """域设置下拉。只在管理员界面调用，普通用户界面不出现任何域相关内容。"""
        cur = core.normalize_domain(cur)
        opts = "".join(
            f'<option value="{d}" {"selected" if d == cur else ""}>{core.DOMAIN_LABELS[d]}</option>'
            for d in core.DOMAINS)
        return f'<label>域</label><select name="domain">{opts}</select>'

    def domain_badge(self, domain):
        """域标记，仅管理员界面调用。"""
        d = core.normalize_domain(domain)
        cls = "hide" if d == "hidden" else ""
        return f'<span class="tag {cls}">{core.DOMAIN_LABELS[d]}</span>'

    # ---------- 比赛赛制 ----------
    def rule_badge(self, ct):
        r = core.normalize_rule(core._rg(ct, "rule", core.DEFAULT_RULE))
        return f'<span class="rule-badge">赛制 {esc(core.RULE_LABELS[r])}</span>'

    def rule_select(self, cur="ioi"):
        cur = core.normalize_rule(cur)
        opts = "".join(
            f'<option value="{k}" {"selected" if k == cur else ""}>{esc(label)}</option>'
            for k, label, _ in core.CONTEST_RULES)
        return (f'<label>赛制</label><select name="rule" id="ruleSel">{opts}</select>'
                f'<div class="meta" id="ruleDesc" style="margin-top:6px"></div>')

    def rule_settings_form(self, ct):
        """赛制参数输入区（不含 card 外壳）。data-rules 控制按赛制显隐。"""
        s = core.contest_settings(ct)
        v = s  # 简写

        def field(rules, label, name, value, hint="", typ="number", extra=""):
            return (f'<div class="field" data-rules="{rules}"><label>{label}</label>'
                    f'<input name="{name}" type="{typ}" value="{esc(value)}" {extra}>'
                    f'<span class="hint">{hint}</span></div>')

        parts = [
            field("icpc", "封榜时刻", "freeze_time", v["freeze_time"],
                  "格式 2026-12-01 15:00:00；留空表示不封榜。封榜后普通用户榜单冻结，赛后解冻。", "text",
                  'placeholder="留空不封榜"'),
            field("icpc atcoder", "错误提交罚时（分钟）", "penalty_min", v["penalty_min"],
                  "ICPC 每次错误提交加罚时（默认 20）；AtCoder 常设为 5。CE 不计罚时。", "number", 'min="0"'),
            field("leduo", "每次提交衰减比例", "leduo_decay", v["leduo_decay"],
                  "乐多：得分 × 该比例^提交次数，默认 0.95。", "number", 'step="0.01" min="0.01" max="1"'),
            field("leduo", "最低分比例", "leduo_floor", v["leduo_floor"],
                  "衰减到该比例后封底，默认 0.7（工单里的 0.7）。", "number", 'step="0.01" min="0" max="1"'),
            field("codeforces", "每次错误提交扣分", "cf_submit_penalty", v["cf_submit_penalty"],
                  "Codeforces 提交罚分，默认 50。", "number", 'min="0"'),
            field("codeforces", "时间罚分分母 N", "cf_time_penalty", v["cf_time_penalty"],
                  "每分钟扣「该题满分 / N」，默认 N=250。", "number", 'min="1"'),
            field("codeforces", "最低分比例", "cf_min_ratio", v["cf_min_ratio"],
                  "分值下降的保底比例，默认 0.3（工单里的 0.3）。", "number", 'step="0.01" min="0" max="1"'),
            field("all", "Hack 成功加分", "hack_success_score", v["hack_success_score"],
                  "Hack 成功时给发起者的加分，默认 100。", "number", 'min="0"'),
            field("all", "Hack 失误罚分", "hack_fail_penalty", v["hack_fail_penalty"],
                  "Hack 失败时扣发起者的分，默认 50（工单要求可输入）。", "number", 'min="0"'),
        ]
        checked = "checked" if v["hack_enabled"] else ""
        chk = (f'<div class="chkline" data-rules="all"><input type="checkbox" id="hackEnabled" '
               f'name="hack_enabled" value="1" {checked}>'
               f'<label for="hackEnabled" style="margin:0">启用 Hack（参照 Codeforces）</label></div>'
               f'<span class="hint" data-rules="all" style="display:block;margin-bottom:8px">'
               f'比赛结束、提交锁定后，参赛者可查看他人已通过的提交并发起 Hack；'
               f'管理员也可在 Hack 页手动提前开放。成功加分、失误罚分，被 Hack 成功的提交作废。</span>')
        rated_checked = "checked" if v["rated"] else ""
        rated_chk = (f'<div class="chkline" data-rules="all"><input type="checkbox" id="ratedChk" '
                     f'name="rated" value="1" {rated_checked}>'
                     f'<label for="ratedChk" style="margin:0">计入 Rating（比赛结束后自动结算）</label></div>'
                     f'<span class="hint" data-rules="all" style="display:block;margin-bottom:8px">'
                     f'比赛结束后系统自动按 Elo 结算，无需举办者审批或点击；结果写入个人主页的 Rating 曲线，每场只结算一次。</span>')
        desc_json = json.dumps(core.RULE_DESC, ensure_ascii=False)
        script = f"""<script>
(function(){{
  var sel=document.getElementById('ruleSel'), desc=document.getElementById('ruleDesc');
  var D={desc_json};
  function apply(){{
    var r=sel?sel.value:'ioi';
    if(desc) desc.textContent=D[r]||'';
    document.querySelectorAll('[data-rules]').forEach(function(el){{
      var list=(el.getAttribute('data-rules')||'').split(/\\s+/);
      el.style.display=(list.indexOf('all')>=0||list.indexOf(r)>=0)?'':'none';
    }});
  }}
  if(sel) sel.addEventListener('change',apply);
  apply();
}})();
</script>"""
        return (f'<h3 style="margin-top:18px">赛制参数</h3>'
                f'<p class="meta">仅对当前选中的赛制生效；未涉及的参数会保存但不会计分。</p>'
                f'<div class="settings-grid">{"".join(parts)}</div>{chk}{rated_chk}{script}')

    def rule_box(self, ct):
        """比赛详情页的赛制说明条。"""
        s = core.contest_settings(ct)
        r = s["rule"]
        extras = []
        if r == "icpc":
            extras.append(f"每次错误提交罚时 {s['penalty_min']} 分钟")
            extras.append("已设置封榜 " + s["freeze_time"] if s["freeze_time"] else "未封榜")
        elif r == "atcoder":
            extras.append(f"每次错误提交罚时 {s['penalty_min']} 分钟")
        elif r == "leduo":
            extras.append(f"衰减 {s['leduo_decay']} / 下限 {s['leduo_floor']}")
        elif r == "codeforces":
            extras.append(f"提交罚分 {s['cf_submit_penalty']} · 时间罚分 满分/{s['cf_time_penalty']} 每分钟 · 保底 {s['cf_min_ratio']}")
        if s["hack_enabled"]:
            extras.append(f"启用 Hack（成功 +{s['hack_success_score']} / 失误 -{s['hack_fail_penalty']}）")
        totals = ", ".join(f"{pid} 题 {full} 分" for pid, full in s["scores"].items()) if r != "icpc" else ""
        if totals:
            extras.append("满分：" + totals)
        more = (" · " + " · ".join(extras)) if extras else ""
        return (f'<div class="rulebox"><b>赛制：{esc(core.RULE_LABELS[r])}</b> · '
                f'{esc(core.RULE_DESC[r])}{esc(more)}</div>')

    def st_badge(self, status):
        """状态徽章：CANCELLED 之类显示中文。"""
        st = status or ""
        return f'<span class="st {st}">{esc(core.status_text(st))}</span>'

    def score_cell_text(self, ct, s_row, user, c=None):
        """按赛制脱敏后的 (状态 HTML, 得分文本)。用于结果页与记录列表。"""
        cid = int(s_row["contest_id"] or 0)
        if not cid:
            return (self.st_badge(s_row["status"]), str(s_row["score"]))
        ctrow = ct
        if ctrow is None and c is not None:
            ctrow = c.execute("SELECT * FROM contests WHERE id=?", (cid,)).fetchone()
        if ctrow is None:
            return (self.st_badge(s_row["status"]), str(s_row["score"]))
        stt = core.contest_settings(ctrow)
        if not core.contest_score_visible(ctrow, user):
            return '<span class="st PENDING">已评测</span>', "—"
        if stt["rule"] == "icpc":
            label = "通过" if s_row["status"] == "AC" else "未通过"
            cls = "AC" if s_row["status"] == "AC" else "WA"
            return f'<span class="st {cls}">{label}</span>', "—"
        full = stt["scores"].get(str(s_row["problem_id"]), 100)
        try:
            val = core._sub_effective(s_row, full)
        except Exception:
            val = s_row["score"]
        return (self.st_badge(s_row["status"]), str(val))

    def hidden_404(self, user, what="内容"):
        """隐藏域内容对非管理员统一回 404，不泄露存在性。"""
        return self.send(404, page("404", f"<div class='card'>{what}不存在</div>", user))

    def diff_badge(self, name):
        """洛谷八档难度标签。"""
        d = core.normalize_difficulty(name)
        return f'<span class="tag diff diff-{core.diff_index(d)}">{esc(d)}</span>'

    def rating_badge(self, rating, show_title=True):
        """Rating 徽章（未参加过计分比赛时显示「未定级」）。"""
        try:
            r = int(rating or 1500)
        except (TypeError, ValueError):
            r = 1500
        color = core.rating_color(r)
        title = core.rating_title(r)
        tip = f' <span class="meta">{title}</span>' if show_title else ""
        return (f'<span class="rating-badge" style="background:{color}">{r}</span>{tip}')

    def tag_badges(self, value, empty="无"):
        """把标签串渲染成彩色 badge，颜色取自预设标签库（实例内缓存）。"""
        names = core.split_tags(value)
        if not names:
            return f'<span class="meta">{empty}</span>'
        colors = getattr(self, "_tag_colors", None)
        if colors is None:
            colors = {t["name"]: t["color"] for t in core.list_tags()}
            self._tag_colors = colors
        return "".join(f'<span class="tag-chip" style="background:{colors.get(n, "#78909c")}">{esc(n)}</span>'
                       for n in names)

    def tag_checkboxes(self, selected=""):
        """题目表单里的预设标签多选区，按颜色分组。"""
        chosen = set(core.split_tags(selected))
        tags = core.list_tags()
        if not tags:
            return '<span class="meta">暂无预设标签，请先在题库页「标签管理」添加</span>'
        groups = {}
        for t in tags:
            groups.setdefault(t["color"], []).append(t)
        parts = []
        for color, items in groups.items():
            boxes = "".join(
                f'<label class="tagopt"><input type="checkbox" name="tags" value="{esc(t["name"])}" '
                f'{"checked" if t["name"] in chosen else ""}>'
                f'<span class="tag-chip" style="background:{color}">{esc(t["name"])}</span></label>'
                for t in items)
            parts.append(f'<div class="tag-group-row"><span class="color-dot" style="background:{color}"></span>'
                         f'<div class="tag-group-items">{boxes}</div></div>')
        return "".join(parts)

    # ---------- 分页 ----------
    def paginate(self, rows, key="page", per_page=PAGE_SIZE, base=None):
        """把已过滤好的列表按 ?page=N 切片，返回 (当前页数据, 分页条 HTML)。
        key 可自定义，便于同一页面内多张表各翻各的页，互不干扰。"""
        params = {k: v for k, v in self.params().items() if v != ""}
        base = base or urllib.parse.urlparse(self.path).path
        total = len(rows)
        pages = max(1, (total + per_page - 1) // per_page)
        try:
            page = max(1, int(params.get(key, "1")))
        except (TypeError, ValueError):
            page = 1
        page = min(page, pages)
        cur = rows[(page - 1) * per_page: page * per_page]

        def link(n):
            q = dict(params)
            if n == 1:
                q.pop(key, None)
            else:
                q[key] = str(n)
            qs = urllib.parse.urlencode(q)
            return base + ("?" + qs if qs else "")

        info = f'<span class="info">共 {total} 条 · 每页 {per_page} · 第 {page}/{pages} 页</span>'
        if pages <= 1:
            return cur, f'<div class="pager">{info}</div>'
        nums = sorted({1, pages, *range(max(1, page - 2), min(pages, page + 2) + 1)})
        parts = [info]
        parts.append(f'<a class="pg" href="{link(page-1)}">« 上一页</a>' if page > 1
                     else '<span class="pg off">« 上一页</span>')
        prev = 0
        for n in nums:
            if n - prev > 1:
                parts.append('<span class="pg off">…</span>')
            parts.append(f'<span class="pg cur">{n}</span>' if n == page
                         else f'<a class="pg" href="{link(n)}">{n}</a>')
            prev = n
        parts.append(f'<a class="pg" href="{link(page+1)}">下一页 »</a>' if page < pages
                     else '<span class="pg off">下一页 »</span>')
        return cur, '<div class="pager">' + "".join(parts) + "</div>"

    def view_meta(self, c, pid, meta):
        """题目展示元数据以数据库为准。洛谷难度迁移只改了索引表 problems，
        题面 meta.json 仍是旧值，直接读会被 normalize_difficulty 兜底成「入门」。"""
        m = dict(meta)
        row = c.execute("SELECT title,difficulty,tags FROM problems WHERE id=?", (pid,)).fetchone()
        if row:
            for k in ("title", "difficulty", "tags"):
                if row[k] is not None:
                    m[k] = row[k]
        return m

    def visible(self, user, kind, ident):
        """按域判断当前用户能否看到该题目/比赛。

        隐藏域对「作者本人」与「有对应管理权限的人（题管/赛管）」同样可见，
        不再只有超级管理员能看。
        """
        try:
            ident = int(ident or 0)
        except (TypeError, ValueError):
            return False
        conn = core.db()
        if kind == "problem":
            row = conn.execute("SELECT domain,owner_uid FROM problems WHERE id=?", (ident,)).fetchone()
            perm = "problem"
        else:
            row = conn.execute("SELECT domain,owner_uid FROM contests WHERE id=?", (ident,)).fetchone()
            perm = "contest"
        conn.close()
        if not row:
            return False
        return core.can_see(user, row["domain"], row["owner_uid"], perm)

    def see(self, user, row, perm=None):
        """列表里按行判断可见性（行需含 domain 与 owner_uid）。"""
        return core.can_see_row(user, row, perm)

    def do_GET(self):
        import traceback
        path = urllib.parse.urlparse(self.path).path
        if core.IMPORT_FLAG.is_set():
            # 数据导入进行中：数据库/目录可能正被整体换掉，只放行进度查询与静态资源
            if path == "/admin/import_status":
                return self._json(import_job_snapshot(self._qget("job")))
            if not path.startswith("/static/"):
                return self._import_wait_page()
        if not path.startswith("/static/"):
            _auto_rating_tick()
        if not path.startswith("/static/") and core.ip_banned(self.client_ip()):
            return self.send(403, page("访问受限",
                '<div class="card"><h1>访问受限</h1>'
                f'<p>你的 IP（<code>{esc(self.client_ip())}</code>）已被本站封禁。</p>'
                '<p class="meta">如有异议，请通过其它网络访问并提交申诉。</p></div>', None))
        try:
            self.route_get(path)
        except ValueError as e:
            # URL 里的编号参数被塞了非数字（典型：?problem_id=1 OR 1=1）
            traceback.print_exc()
            return self.send(400, page("参数错误",
                f'<div class="card"><h1>参数格式不正确</h1>'
                f'<p class="meta">{esc(e)}</p>'
                f'<p><a class="btn grey sm" href="/">返回首页</a></p></div>', None))
        except Exception as e:
            traceback.print_exc()
            self.send(500, page("错误", f'<div class="card"><h1>服务器错误</h1><pre>{esc(e)}</pre></div>'))

    def do_POST(self):
        import traceback
        path = urllib.parse.urlparse(self.path).path
        if core.IMPORT_FLAG.is_set():
            return self._import_wait_page()      # 导入期间不接受任何写操作
        _auto_rating_tick()
        if core.ip_banned(self.client_ip()):
            return self.send(403, page("访问受限",
                '<div class="card"><h1>访问受限</h1>'
                f'<p>你的 IP（<code>{esc(self.client_ip())}</code>）已被本站封禁。</p></div>', None))
        try:
            self.route_post(path)
        except RequestTooLarge:
            return                      # 已经在 params() 里回过 413 页面，不必再写一次
        except ValueError as e:
            # 表单里的编号/时限等字段被塞了非数字（典型：problem_id=1 OR 1=1）
            traceback.print_exc()
            return self.send(400, page("参数错误",
                f'<div class="card"><h1>参数格式不正确</h1>'
                f'<p class="meta">{esc(e)}</p>'
                f'<p><a class="btn grey sm" href="/">返回首页</a></p></div>'))
        except Exception as e:
            traceback.print_exc()
            self.send(500, page("错误", f'<div class="card"><h1>服务器错误</h1><pre>{esc(e)}</pre></div>'))

    def do_HEAD(self):
        """健康检查/探测：走与 GET 相同的路由，但只返回响应头。"""
        import traceback
        self._head_only = True
        path = urllib.parse.urlparse(self.path).path
        try:
            self.route_get(path)
        except Exception:
            traceback.print_exc()
            self.send(500, "")

    # ===================== GET 路由 =====================
    def route_get(self, path):
        if path == "/admin/import_status":
            # 导入进度：只读内存状态，不碰数据库（导入正把 data/ 换掉的瞬间也能用）
            return self._json(import_job_snapshot(self._qget("job")))
        if path == "/admin/rejudge_status":
            user = self.current_user()
            if not core.has_any_perm(user):
                return self.send(403, "{}", "application/json; charset=utf-8")
            return self.send(200, json.dumps(job_snapshot(), ensure_ascii=False),
                             "application/json; charset=utf-8")
        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            f = (BASE / "static" / rel).resolve()
            if f.is_file() and str(f).startswith(str((BASE / "static").resolve())):
                ctype = "text/css" if f.suffix == ".css" else ("application/javascript" if f.suffix == ".js" else
                        ("font/woff2" if f.suffix == ".woff2" else "application/octet-stream"))
                return self.send(200, f.read_bytes(), ctype)
            return self.send(404, "not found", "text/plain")
        user = self.current_user()
        conn = core.db()
        c = conn.cursor()

        if path == "/":
            notices = core.list_notices(limit=3)
            notice_html = "".join(
                f"""<div class="post-item"><span class="tag diff-1" style="color:#fff">公告</span>
<a class="post-title" href="/discuss/{p['id']}">{esc(p['title'])}</a>
<div class="meta">{esc(p['created_at'])}</div></div>""" for p in notices)
            posts = core.list_posts(limit=10)
            items = ""
            for p in posts:
                tag = (f'<a href="/problem/{p["problem_id"]}" class="tag">题目 #{p["problem_id"]}</a>'
                       if p["board"] == "problem" else ('<span class="tag diff-1" style="color:#fff">公告</span>'
                       if p["board"] == "notice" else '<span class="tag">学术</span>'))
                items += f"""<div class="post-item">{tag}
<a class="post-title" href="/discuss/{p['id']}">{esc(p['title'])}</a>
<div class="meta">{self.shown(p)} · {esc(p['created_at'])} · 回复 {p['replies']}</div></div>"""
            new_tab = ('<a class="tab" href="/discuss/new">发表讨论</a>' if user else "")
            body = f"""<div class="tabs"><a class="tab sel" href="/">最新讨论</a>
<a class="tab" href="/discuss">全部讨论</a>{new_tab}</div>
{('<div class="card"><h2>站务公告</h2>' + notice_html + '</div>') if notices else ''}
<div class="card"><h1>最新讨论</h1>
{items or '<p class="meta">还没有讨论，来发第一条吧。</p>'}</div>"""
            conn.close()
            return self.send(200, page("首页", body, user, "home"))

        # ---------- 讨论区 ----------
        if path == "/discuss" or path.startswith("/discuss?"):
            q = self.params()
            board = q.get("board", "").strip()
            pid_filter = q.get("problem_id", "").strip()
            if not pid_filter.isdigit():      # 非法题号直接忽略筛选，不抛异常
                pid_filter = ""
            posts = core.list_posts(board if board in ("academic", "problem", "notice") else None,
                                    pid_filter or None, limit=1000000)
            posts, pager = self.paginate(posts)
            items = ""
            for p in posts:
                tag = (f'<a href="/problem/{p["problem_id"]}" class="tag">题目 #{p["problem_id"]}</a>'
                       if p["board"] == "problem" else ('<span class="tag diff-1" style="color:#fff">公告</span>'
                       if p["board"] == "notice" else '<span class="tag">学术</span>'))
                items += f"""<div class="post-item">{tag}
<a class="post-title" href="/discuss/{p['id']}">{esc(p['title'])}</a>
<div class="meta">{self.shown(p)} · {esc(p['created_at'])} · 回复 {p['replies']}</div></div>"""
            bsel = "".join(f'<option value="{v}" {"selected" if v==board else ""}>{n}</option>'
                           for v, n in (("", "全部"), ("notice", "站务板"), ("academic", "学术版"), ("problem", "题目版")))
            new_tab = ('<a class="tab" href="/discuss/new">+ 发表讨论</a>' if user else "")
            body = f"""<div class="tabs"><a class="tab sel" href="/discuss">讨论区</a>{new_tab}</div>
<div class="card"><form method="get" action="/discuss" class="row" style="align-items:end">
<div><label>版块</label><select name="board">{bsel}</select></div>
<div><label>题目编号（题目版）</label><input name="problem_id" value="{esc(pid_filter)}" placeholder="如 4"></div>
<div style="flex:0 0 auto"><button class="btn" type="submit">筛选</button><a href="/discuss" class="btn grey">重置</a></div></form></div>
<div class="card">{items or '<p class="meta">暂无讨论</p>'}{pager}</div>"""
            conn.close()
            return self.send(200, page("讨论区", body, user, "discuss"))

        if path == "/discuss/new":
            if self.need_login(user):
                conn.close()
                return
            rows = c.execute("SELECT id,title,domain,owner_uid FROM problems ORDER BY id").fetchall()
            opts = "".join(f'<option value="{r["id"]}">{r["id"]}. {esc(r["title"])}</option>'
                           for r in rows if core.can_see_row(user, r, "problem"))
            notice_opt = '<option value="notice">站务板（发布公告，所有人可见）</option>' if core.has_perm(user, "discuss") else ""
            if core.is_muted(user):
                body = (f'<h1>发表讨论</h1><div class="mutebox"><b>你当前处于禁言状态（{esc(core.mute_left_text(user))}）</b>'
                        f'<br>禁言期间无法发布讨论与回复。如需解除，请提交「权限变更」工单说明情况。</div>'
                        f'<div class="card"><a class="btn" href="/tickets/new?kind=perm">提交权限变更工单</a> '
                        f'<a class="btn grey" href="/discuss">返回讨论区</a></div>')
                conn.close()
                return self.send(200, page("发表讨论", body, user, "discuss"))
            body = f"""<h1>发表讨论</h1>
<div class="card"><form method="post" action="/discuss/new">
<label>版块</label><select name="board" id="boardSel" onchange="document.getElementById('pidRow').style.display=this.value==='problem'?'':'none'">
{notice_opt}<option value="academic">学术版（其他问题）</option><option value="problem">题目版（绑定题号）</option></select>
<div id="pidRow" style="display:none"><label>题目编号</label><select name="problem_id">{opts}</select></div>
<label>标题</label><input name="title" required>
<label>内容（支持 Markdown）</label><textarea name="content" rows="10" placeholder="支持 Markdown；用 @用户名 可以让对方收到通知" required></textarea>
<div style="margin-top:14px"><button class="btn" type="submit">发布</button>
<a href="/discuss" class="btn grey">取消</a></div></form></div>"""
            conn.close()
            return self.send(200, page("发表讨论", body, user, "discuss"))

        m = re.fullmatch(r"/discuss/(\d+)", path)
        if m:
            pid = int(m.group(1))
            post = core.get_post(pid)
            if not post:
                conn.close()
                return self.send(404, page("404", "<div class='card'>讨论不存在</div>", user))
            if post["board"] == "problem" and not self.visible(user, "problem", post["problem_id"]):
                conn.close()
                return self.hidden_404(user, "讨论")
            tag = (f'<a href="/problem/{post["problem_id"]}" class="tag">题目 #{post["problem_id"]}</a>'
                   if post["board"] == "problem" else ('<span class="tag diff-1" style="color:#fff">公告</span>'
                   if post["board"] == "notice" else '<span class="tag">学术</span>'))
            replies = core.list_replies(pid)
            rhtml = "".join(f"""<div class="post-item"><b>{self.shown(r)}</b>
<span class="meta">{esc(r['created_at'])}</span><div class="post-body">{core.md_render(r['content'])}</div></div>"""
                            for r in replies)
            admin_del = (f'<form class="inline" method="post" action="/discuss/{pid}/delete" '
                         f'onsubmit="return confirm(\'删除该讨论？\')"><button class="btn red sm" type="submit">删除</button></form>'
                         if core.has_perm(user, "discuss") else "")
            reply_form = ""
            if user:
                if core.is_muted(user):
                    reply_form = (f'<div class="mutebox">你当前处于禁言状态（{esc(core.mute_left_text(user))}），无法回复讨论。'
                                  f'<a href="/tickets/new?kind=perm">提交权限变更工单申请解除 →</a></div>')
                else:
                    reply_form = (f"""<div class="card"><h3>回复</h3><form method="post" action="/discuss/{pid}/reply">
<textarea name="content" rows="4" placeholder="支持 Markdown，可用 @用户名 通知对方" required></textarea>
<div style="margin-top:10px"><button class="btn" type="submit">回复</button></div></form></div>""")
            body = f"""<div class="tabs"><a class="tab" href="/discuss">← 返回讨论区</a></div>
<div class="card">{tag}<h1>{esc(post['title'])}</h1>
<p class="meta">{self.shown(post)} · {esc(post['created_at'])}</p>
<div class="post-body">{core.md_render(post['content'])}</div><div style="margin-top:12px">{admin_del}</div></div>
{reply_form}
<div class="card"><h2>回复（{len(replies)}）</h2>{rhtml or '<p class="meta">暂无回复</p>'}</div>"""
            conn.close()
            return self.send(200, page(post["title"], body, user, "discuss"))

        if path == "/login":
            if user:
                conn.close()
                return self.send(303, "", headers=[("Location", "/")])
            body = """<div class="card" style="max-width:440px;margin:40px auto"><h1>登录</h1>
<form method="post" action="/login"><label>用户名或 UID</label>
<input name="username" required autofocus placeholder="用户名，或 UID（如 3 / UID 3）">
<p class="meta" style="margin:-4px 0 10px">支持用户名与 UID 两种写法，忘记用户名时可直接用 UID 登录。</p>
<label>密码</label><input name="password" type="password" required>
<div style="margin-top:16px"><button class="btn" type="submit">登录</button>
<a href="/register" class="btn grey">注册</a></div></form></div>"""
            conn.close()
            return self.send(200, page("登录", body, user, ""))

        if path == "/register":
            if user:
                conn.close()
                return self.send(303, "", headers=[("Location", "/")])
            # 公网与内网均开放自助注册（用户要求）
            body = """<div class="card" style="max-width:460px;margin:40px auto"><h1>注册</h1>
<form method="post" action="/register">
<label>用户名</label><input name="username" required pattern="[A-Za-z0-9_.\\-]{2,24}"
  title="只能包含英文字母、数字、下划线、短横线、点，长度 2~24 位">
<p class="meta" style="margin:-4px 0 10px">只能包含英文字母、数字、下划线、短横线、点，长度 2~24 位；不能含中文或 / \\ ? ! 等特殊字符（会影响文件路径）。</p>
<label>昵称</label><input name="nickname" maxlength="24">
<p class="meta" style="margin:-4px 0 10px">可选，显示用，可用中文。留空则与用户名相同。</p>
<label>密码</label><input name="password" type="password" required minlength="6" maxlength="64"
  title="6~64 位，可用字母、数字与 . - ? ! 等特殊字符，不能有空格或中文">
<p class="meta" style="margin:-4px 0 10px">长度 6~64 位，可用英文字母、数字与 <code>. - ? ! @ # $ %</code> 等特殊字符；不能含空格或中文。</p>
<div style="margin-top:16px"><button class="btn" type="submit">注册</button></div></form></div>"""
            conn.close()
            return self.send(200, page("注册", body, user, ""))

        if path == "/logout":
            token = self._token()
            if token:
                core.delete_session(token)
            conn.close()
            return self.send(303, "", headers=[("Location", "/"), ("Set-Cookie", "oj_token=; Max-Age=0; Path=/")])

        # ===================== 通知 =====================
        if path == "/notifications":
            if self.need_login(user):
                conn.close()
                return
            only = self.params().get("unread", "")
            rows = core.list_notifications(user["uid"], limit=200, unread_only=(only == "1"))
            rows, pager = self.paginate(rows, per_page=30)
            items = ""
            for n in rows:
                unread_cls = "" if n["is_read"] else " unread"
                link = n["link"] or "/notifications"
                body = f'<div class="nbody">{esc(n["body"])}</div>' if n["body"] else ""
                items += (f'<div class="notif{unread_cls}"><div class="dot"></div><div style="flex:1">'
                          f'<a class="ntitle" href="/notifications/{n["id"]}">{esc(n["title"])}</a>'
                          f'{body}<div class="nmeta">{esc(n["created_at"])}'
                          f'{(" · " + esc(n["actor_name"])) if n["actor_name"] else ""}'
                          f'</div></div></div>')
            total_unread = core.unread_count(user["uid"])
            body = f"""<div class="tabs"><a class="tab sel" href="/notifications">通知中心</a>
<a class="tab" href="/notifications?unread=1">只看未读（{total_unread}）</a></div>
<div class="card" style="padding:0">
<div style="display:flex;justify-content:space-between;align-items:center;padding:12px 14px;border-bottom:1px solid #eef2f5">
<b>共 {len(core.list_notifications(user["uid"], limit=1000))} 条通知 · 未读 {total_unread}</b>
<form class="inline" method="post" action="/notifications/read_all">
<button class="btn grey sm" type="submit">全部标为已读</button></form></div>
{items or '<div style="padding:24px" class="meta">还没有通知。被 @ 提及、讨论被删除、工单状态变更、题解审核结果都会在这里提醒你。</div>'}
</div>{pager}
<p class="meta">在讨论、工单、文章中写 <b>@用户名</b> 即可通知对方（用户名需与注册名完全一致）。</p>"""
            conn.close()
            return self.send(200, page("通知", body, user, "notify"))

        m = re.fullmatch(r"/notifications/(\d+)", path)
        if m:
            if self.need_login(user):
                conn.close()
                return
            nid = int(m.group(1))
            n = core.get_notification(nid)
            if not n or n["uid"] != user["uid"]:
                conn.close()
                return self.send(404, page("404", "<div class='card'>通知不存在</div>", user))
            core.mark_notifications_read(user["uid"], nid)
            conn.close()
            return self.send(303, "", headers=[("Location", n["link"] or "/notifications")])

        # ===================== 专栏文章 =====================
        if path == "/articles" or path.startswith("/articles?"):
            q = self.params()
            cat = q.get("category", "").strip()
            uid_filter = q.get("uid", "").strip()
            # 专栏区只展示「公开域 + 已通过审核」；按作者筛选或管理员查看时可以看到自己的全部文章
            show_all = bool(user and (core.has_any_perm(user)
                                      or (uid_filter.isdigit() and int(uid_filter) == user["uid"])))
            rows = [a for a in core.list_articles(uid=int(uid_filter) if uid_filter.isdigit() else None,
                                                  category=cat if cat in core.ARTICLE_CATEGORY_LABELS else None)
                    if core.article_listable(a, user, show_all=show_all)]
            rows, pager = self.paginate(rows, per_page=20)
            items = ""
            for a in rows:
                label = core.ARTICLE_CATEGORY_LABELS.get(a["category"], a["category"])
                prob = (f' · <a href="/problem/{a["problem_id"]}">题目 #{a["problem_id"]}</a>'
                        if a["category"] == "solution" and a["problem_id"] else "")
                stat = core.article_audit_state(a)
                abadge = ""
                if stat != "approved":
                    cls = {"pending": "t-open", "rejected": "t-rejected"}.get(stat, "t-closed")
                    abadge = (f' <span class="tstat {cls}">{esc(core.AUDIT_LABELS.get(stat, stat))}</span>')
                dom = (a["domain"] if "domain" in a.keys() else "public") or "public"
                if show_all and dom == "hidden":
                    abadge += self.domain_badge(dom)
                items += f"""<div class="card"><h2><a href="/article/{a['id']}">{esc(a['title'])}</a></h2>
<p class="meta">{esc(label)}{prob}{abadge} · <a href="/user/{a['uid']}">{self.shown(a)}</a> · {esc(a['created_at'])}</p>
<div class="desc">{core.md_render(a['content'][:400])}</div></div>"""
            cat_opts = '<option value="">全部分类</option>' + "".join(
                f'<option value="{k}" {"selected" if k==cat else ""}>{esc(v)}</option>'
                for k, v in core.ARTICLE_CATEGORIES)
            body = f"""<h1>专栏</h1>
<div class="tabs"><a class="tab sel" href="/articles">专栏文章</a>
{('<a class="tab" href="/articles/new">+ 写文章</a>' if user else '')}</div>
<div class="rulebox">专栏区只展示<b>已通过审核</b>的公开文章。新文章默认<b>不展示</b>，你可以把
<code>/article/&lt;编号&gt;</code> 链接直接分享给别人阅读；确认内容没问题后点「申请审核」提交工单，
审核通过后才会出现在这里被推荐。</div>
<div class="card"><form method="get" action="/articles" class="row" style="align-items:end">
<div><label>分类</label><select name="category">{cat_opts}</select></div>
<div><label>作者 UID</label><input name="uid" value="{esc(uid_filter)}" placeholder="可选"></div>
<div style="flex:0 0 auto"><button class="btn" type="submit">筛选</button><a href="/articles" class="btn grey">重置</a></div></form></div>
{items or '<div class="card">暂无文章</div>'}{pager}"""
            conn.close()
            return self.send(200, page("专栏", body, user, "articles"))

        if path == "/articles/new":
            if self.need_login(user):
                conn.close()
                return
            qq = self.params()
            pre_pid = qq.get("problem_id", "").strip()
            cat_opts = "".join(
                f'<option value="{k}" {"selected" if (k == "solution" and pre_pid.isdigit()) else ""}>{esc(v)}</option>'
                for k, v in core.ARTICLE_CATEGORIES)
            prob_opts = "".join(
                f'<option value="{r["id"]}" {"selected" if pre_pid.isdigit() and int(pre_pid)==r["id"] else ""}>'
                f'{r["id"]}. {esc(r["title"])}</option>'
                for r in c.execute("""SELECT p.id,p.title,p.domain,p.allow_solution,p.owner_uid FROM problems p
                                      ORDER BY p.id""").fetchall()
                if core.can_see_row(user, r, "problem"))
            # 只有管理员能设域；普通用户发的一律公开
            dom_field = self.domain_select("public") if core.has_any_perm(user) else ""
            body = f"""<h1>写文章</h1>
<div class="card"><form method="post" action="/articles/new">
<label>标题</label><input name="title" required>
<label>分类</label><select name="category" id="catSel" onchange="document.getElementById('pidRow').style.display=this.value==='solution'?'':'none'">{cat_opts}</select>
<div id="pidRow" style="display:{('block' if pre_pid.isdigit() else 'none')}"><label>题目编号（题解必填）</label>
<select name="problem_id" id="problem_id"><option value="0">请选择题目</option>{prob_opts}</select></div>
{dom_field}
<label>内容（支持 Markdown 与 LaTeX）</label><textarea name="content" rows="14" placeholder="支持 Markdown：标题、列表、链接、加粗、公式、代码块等"></textarea>
<p class="meta" style="margin-top:6px">标题与内容均不能为空。代码块加语言标注即可获得 IDE 同款代码框（行号 / 语法高亮 / 复制）：<code>```python</code>、<code>```cpp</code>、<code>```cqq</code> 等；不带标注的代码块保持纯文本。
<br><b>发布后默认不展示在专栏区</b>：你可以直接把链接分享给别人；想被推荐展示，点文章页的「申请审核」提交工单，审核通过后才会出现在专栏区（题解则出现在题目页）。
未开放题解通道的题目不能提交题解。用 <code>@用户名</code> 可以通知其他用户。</p>
<div style="margin-top:14px"><button class="btn" type="submit">发布</button> <a href="/articles" class="btn grey">取消</a></div></form></div>"""
            conn.close()
            return self.send(200, page("写文章", body, user, "articles"))

        m = re.fullmatch(r"/article/(\d+)/edit", path)
        if m:
            aid = int(m.group(1))
            a = core.get_article(aid)
            if not a:
                conn.close()
                return self.send(404, page("404", "<div class='card'>文章不存在</div>", user))
            if self.need_login(user):
                conn.close()
                return
            if user["uid"] != a["uid"] and not core.has_any_perm(user):
                conn.close()
                return self.send(403, page("403", "<div class='card'>只能编辑自己的文章</div>", user))
            cat_opts = "".join(
                f'<option value="{k}" {"selected" if k==a["category"] else ""}>{esc(v)}</option>'
                for k, v in core.ARTICLE_CATEGORIES)
            prob_opts = "".join(
                f'<option value="{r["id"]}" {"selected" if str(r["id"])==str(a["problem_id"]) else ""}>'
                f'{r["id"]}. {esc(r["title"])}</option>'
                for r in c.execute("SELECT id,title,domain,owner_uid FROM problems ORDER BY id").fetchall()
                if core.can_see_row(user, r, "problem"))
            cur_dom = (a["domain"] if "domain" in a.keys() else "public") or "public"
            dom_field = self.domain_select(cur_dom) if core.has_any_perm(user) else ""
            body = f"""<h1>编辑文章 #{aid}</h1>
<div class="card"><form method="post" action="/article/{aid}/edit">
<label>标题</label><input name="title" value="{esc(a['title'])}" required>
<label>分类</label><select name="category" id="catSel" onchange="document.getElementById('pidRow').style.display=this.value==='solution'?'':'none'">{cat_opts}</select>
<div id="pidRow" style="display:{('block' if a['category']=='solution' else 'none')}"><label>题目编号（题解必填）</label>
<select name="problem_id"><option value="0">请选择题目</option>{prob_opts}</select></div>
{dom_field}
<label>内容（支持 Markdown 与 LaTeX）</label><textarea name="content" rows="14">{esc(a['content'])}</textarea>
<p class="meta" style="margin-top:6px">代码块加语言标注即可获得 IDE 同款代码框（行号 / 语法高亮 / 复制）：<code>```python</code>、<code>```cpp</code>、<code>```cqq</code> 等；不带标注的代码块保持纯文本。
<br><b>改动内容会回到「未审核」状态</b>：改完需要重新点「申请审核」，通过后才会再次出现在专栏区/题目页。</p>
<div style="margin-top:14px"><button class="btn" type="submit">保存修改</button>
<a href="/article/{aid}" class="btn grey">取消</a></div></form></div>"""
            conn.close()
            return self.send(200, page("编辑文章", body, user, "articles"))

        m = re.fullmatch(r"/article/(\d+)", path)
        if m:
            aid = int(m.group(1))
            a = core.get_article(aid)
            if not a:
                conn.close()
                return self.send(404, page("404", "<div class='card'>文章不存在</div>", user))
            if not core.article_can_view(a, user):
                conn.close()
                return self.hidden_404(user, "文章")
            label = core.ARTICLE_CATEGORY_LABELS.get(a["category"], a["category"])
            prob = (f' · <a href="/problem/{a["problem_id"]}">题目 #{a["problem_id"]}</a>'
                    if a["category"] == "solution" and a["problem_id"] else "")
            stat = core.article_audit_state(a)
            dom = (a["domain"] if "domain" in a.keys() else "public") or "public"
            state_cls = {"pending": "t-open", "approved": "t-done", "rejected": "t-rejected"}.get(stat, "t-closed")
            bar = [f'<b>审核状态：</b><span class="tstat {state_cls}">{esc(core.AUDIT_LABELS.get(stat, stat))}</span>']
            if stat == "approved":
                bar.append(' · 已通过审核，展示在' + ('题目页题解区' if a["category"] == "solution" else '专栏区'))
            elif stat == "pending":
                bar.append(' · 已提交审核工单，管理员处理后会通知你')
            elif stat == "rejected":
                bar.append(' · 审核未通过，修改后可重新申请')
            else:
                bar.append(' · 未审核：<b>不会</b>出现在' + ('题目页题解区' if a["category"] == "solution" else '专栏区')
                           + '，可以先把链接分享给别人阅读')
            if a["audit_note"]:
                bar.append(f' · 评语：{esc(a["audit_note"])}')
            if core.has_any_perm(user):
                bar.append(f' · 域：{esc(core.DOMAIN_LABELS.get(dom, dom))}')
            bar.append(f' · 分享链接：<code>/article/{aid}</code>')
            audit_bar = '<div class="rulebox">' + "".join(bar) + '</div>'

            audit_tools = ""
            if stat in ("", "rejected") and user and (user["uid"] == a["uid"] or core.has_any_perm(user)):
                audit_tools = (f'<form method="post" action="/article/{aid}/request_audit" style="margin-top:10px">'
                               f'<button class="btn sm" type="submit">申请审核（提交工单）</button>'
                               f'<span class="meta" style="margin-left:8px">通过后会出现在专栏区并被推荐展示</span>'
                               f'</form>')
            elif stat == "pending":
                atid = core.article_open_audit_ticket(aid)
                if atid:
                    audit_tools = (f'<div style="margin-top:10px" class="meta">审核工单：'
                                   f'<a href="/ticket/{atid}">#{atid}</a>（管理员在工单里处理）</div>')
            tools = ""
            if user and (user["uid"] == a["uid"] or core.has_any_perm(user)):
                tools = f"""<div class="btnline" style="margin-top:12px">
<a class="btn blue sm" href="/article/{aid}/edit">编辑</a>
<form class="inline" method="post" action="/article/{aid}/delete" onsubmit="return confirm('删除文章《{esc(a['title'])}》？')">
<button class="btn red sm" type="submit">删除</button></form></div>"""
            body = f"""<div class="tabs"><a class="tab" href="/articles">专栏文章</a>
<a class="tab" href="/articles?uid={a['uid']}">该作者的文章</a>{tools}</div>
{audit_bar}{audit_tools}
<div class="card"><h1>{esc(a['title'])}</h1>
<p class="meta">{esc(label)}{prob} · <a href="/user/{a['uid']}">{self.shown(a)}</a> · {esc(a['created_at'])}</p>
<div class="desc md-body">{core.md_render(a['content'])}</div></div>"""
            core.bump_article_views(aid)
            conn.close()
            return self.send(200, page(a["title"], body, user, "articles"))

        # ===================== 工单 =====================
        if path == "/tickets" or path.startswith("/tickets?"):
            rows = core.list_tickets(uid=user["uid"] if user else None,
                                     is_admin=core.can_manage_tickets(user))
            q = self.params()
            st_filter = q.get("status", "").strip()
            kd_filter = q.get("kind", "").strip()
            if st_filter:
                rows = [r for r in rows if (r["status"] or "open") == st_filter]
            if kd_filter in core.TICKET_TYPE_LABELS:
                rows = [r for r in rows if (r["kind"] or "") == kd_filter]
            rows, pager = self.paginate(rows, per_page=30)
            items = ""
            for t in rows:
                label = core.TICKET_TYPE_LABELS.get(t["kind"], t["kind"])
                vis = "公开" if core.TICKET_PUBLIC.get(t["kind"]) else "隐藏"
                st = t["status"] or "open"
                rel = ""
                if t["problem_id"]:
                    rel = f' · <a href="/problem/{t["problem_id"]}">题目 #{t["problem_id"]}</a>'
                    if t["kind"] == "problem":
                        imp = t["improve_item"] if "improve_item" in t.keys() else ""
                        rel += f' · {esc(core.PROBLEM_IMPROVE_LABELS.get(imp or "other", "其它题目相关事项"))}'
                elif t["contest_id"]:
                    rel = f' · <a href="/contest/{t["contest_id"]}">比赛 #{t["contest_id"]}</a>'
                items += f"""<div class="card"><h2><a href="/ticket/{t['id']}">{esc(t['title'])}</a></h2>
<p class="meta"><span class="tag">{esc(label)}</span> <span class="tag {'hide' if vis=='隐藏' else ''}">{vis}</span>
 <span class="tstat {core.ticket_status_badge(st)}">{esc(core.ticket_status_label(st))}</span>
 · {self.shown(t)} · {esc(t['created_at'])} · 回复 {t['replies']}{rel}</p></div>"""
            st_opts = '<option value="">全部状态</option>' + "".join(
                f'<option value="{k}" {"selected" if k==st_filter else ""}>{esc(v)}</option>'
                for k, v in core.TICKET_STATUSES)
            muted_note = ""
            if core.is_muted(user):
                muted_note = (f'<div class="mutebox"><b>你当前处于禁言状态（{esc(core.mute_left_text(user))}）</b>'
                              f'：无法发布讨论与普通工单，只能提交「权限变更」工单申请解除。</div>')
            body = f"""<div class="tabs"><a class="tab sel" href="/tickets">工单列表</a>
{('<a class="tab" href="/tickets/new">+ 提交工单</a>' if user else '')}</div>{muted_note}
<div class="card"><form method="get" action="/tickets" class="row" style="align-items:end">
<div><label>状态</label><select name="status">{st_opts}</select></div>
<div style="flex:0 0 auto"><button class="btn" type="submit">筛选</button><a href="/tickets" class="btn grey">重置</a></div></form></div>
<p class="meta" style="margin-bottom:12px">一般咨询、建议/反馈、题目完善公开可见；申请题解、申请比赛、权限变更、申请注销仅本人与工单管理员可见。
「题目完善」工单需选择相关题号与完善事项，用于题面修缮、要求配置/加强数据、要求配置/加强交互逻辑或 SPJ 等题目相关事项；「申请比赛」工单只关联比赛。
状态含义：<b>待处理</b> 刚提交 · <b>处理中</b> 已有人跟进 · <b>已完成</b> 处理完毕关闭 · <b>已关闭</b> 无意义/不再处理 · <b>已驳回</b> 申请未通过。</p>
{items or '<div class="card">暂无工单</div>'}{pager}"""
            conn.close()
            return self.send(200, page("工单", body, user, "tickets"))

        if path == "/tickets/new":
            if self.need_login(user):
                conn.close()
                return
            muted = core.is_muted(user)
            q = self.params()
            preselect = q.get("kind", "").strip()
            preselect_pid = q.get("problem_id", "").strip()
            types = [t for t in core.TICKET_TYPES
                     if (not muted or t[0] == "perm") and t[0] != "article"]
            if muted:
                preselect = "perm"
            type_opts = "".join(
                f'<option value="{k}" {"selected" if k == preselect else ""}>'
                f'{esc(v)}（{"公开" if pub else "隐藏"}）</option>'
                for k, v, pub in types)
            prob_opts = "".join(
                f'<option value="{r["id"]}" {"selected" if str(r["id"]) == preselect_pid else ""}>'
                f'{r["id"]}. {esc(r["title"])}</option>'
                for r in c.execute("SELECT id,title,domain,owner_uid FROM problems ORDER BY id").fetchall()
                if core.can_see_row(user, r, "problem"))
            ct_opts = "".join(f'<option value="{r["id"]}">{r["id"]}. {esc(r["title"])}</option>'
                              for r in c.execute("SELECT id,title,domain,owner_uid FROM contests ORDER BY id DESC").fetchall()
                              if core.can_see_row(user, r, "contest"))
            improve_opts = "".join(f'<option value="{k}">{esc(v)}</option>'
                                   for k, v in core.PROBLEM_IMPROVE_ITEMS)
            perm_opts = "".join(
                f'<option value="{k}" {"selected" if (muted and k == "mute") else ""}>{esc(lbl)}</option>'
                for k, lbl in core.PERM_TARGETS)
            mute_box = ""
            unfinished = core.unfinished_ticket_count(user["uid"]) if muted else 0
            if muted:
                mute_box = (f'<div class="mutebox"><b>你已被禁言（{esc(core.mute_left_text(user))}）</b><br>'
                            f'禁言期间无法发布讨论与普通工单，只能在下方提交「权限变更」工单申请解除禁言；'
                            f'并且同时只能有一个处理中的工单。'
                            + (f'<br>当前已有 {unfinished} 个处理中的工单，请等待处理完毕后再提交。'
                               if unfinished else "") + '</div>')
            body = f"""<h1>提交工单</h1>{mute_box}
<div class="card"><form method="post" action="/tickets/new">
<label>工单类型</label><select name="kind" id="kindSel" onchange="ticketKind(this.value)">{type_opts}</select>
<div id="permRow" style="display:none"><div class="row">
<div><label>申请项</label><select name="perm_target" id="permTarget" onchange="ticketKind(document.getElementById('kindSel').value)">{perm_opts}</select></div>
<div><label>申请 / 申请解除</label><select name="perm_action" id="permAction" onchange="ticketKind(document.getElementById('kindSel').value)">
<option value="grant" {'selected' if not muted else ''}>申请获得</option>
<option value="revoke" {'selected' if muted else ''}>申请解除</option></select></div></div>
<div id="muteDayRow" style="display:none">
<label>自请禁言天数（1~30，0 为永久）</label><input name="mute_days" type="number" min="0" max="30" value="7">
<p class="meta">仅用于自己申请禁言；管理员批准后生效。想提前结束仍可提交「禁言状态 + 申请解除」。</p></div>
<p class="meta">申请管理权限：选对应权限项 +「申请获得」；撤销已有权限：选「申请解除」；
<b>自己申请禁言</b>：选「禁言状态」+「申请获得」并填天数；被禁言后申请解除：选「禁言状态」+「申请解除」，不需要申请任何管理权限。</p></div>
<div id="probRow" style="display:none">
<label>相关题目</label><select name="problem_id" id="problem_id"><option value="0">不指定</option>{prob_opts}</select>
<p class="meta">「题目完善」与「申请/撤销题解」需选择相关题目，其中<b>题目完善必须选择</b>。</p></div>
<div id="ctRow" style="display:none">
<label>相关比赛</label><select name="contest_id" id="contest_id"><option value="0">不指定</option>{ct_opts}</select>
<p class="meta">申请比赛公开时请指定对应比赛，管理员可在工单内一键设为公开。</p></div>
<div id="improveRow" style="display:none">
<label>完善事项</label><select name="improve_item" id="improve_item">{improve_opts}</select>
<p class="meta">适用于题面修缮、要求配置 / 加强数据、要求配置 / 加强交互逻辑或 SPJ，以及其它题目相关事项；具体说明请写在下方内容里。</p></div>
<label>标题</label><input name="title" required>
<label>内容（支持 Markdown 与 LaTeX）</label><textarea name="content" id="content" rows="12" placeholder="请描述清楚你的问题或申请内容"></textarea>
<p class="meta" style="margin-top:6px">标题与内容均不能为空。用 <b>@用户名</b> 可以让对方收到通知。</p>
<div style="margin-top:14px"><button class="btn" type="submit">提交</button> <a href="/tickets" class="btn grey">取消</a></div></form></div>
<script>
function ticketKind(v){{
  var isProb=(v==='solution'||v==='problem'), isCt=(v==='contest'),
      isImp=(v==='problem'), isPerm=(v==='perm');
  document.getElementById('probRow').style.display=isProb?'':'none';
  document.getElementById('ctRow').style.display=isCt?'':'none';
  document.getElementById('improveRow').style.display=isImp?'':'none';
  document.getElementById('permRow').style.display=isPerm?'':'none';
  var mu = isPerm && document.getElementById('permTarget').value==='mute'
    && document.getElementById('permAction').value==='grant';
  document.getElementById('muteDayRow').style.display=mu?'':'none';
  document.querySelector('[name="mute_days"]').disabled=!mu;
  // 隐藏的关联项一并禁用，避免误提交：申请比赛工单不再携带「相关题目」字段
  document.getElementById('problem_id').disabled=!isProb;
  document.getElementById('contest_id').disabled=!isCt;
  document.getElementById('improve_item').disabled=!isImp;
  document.getElementById('content').placeholder=isImp
    ?'请描述需要完善的内容：例如题面表述勘误、数据范围/测试点需要加强、需要配置交互题或 SPJ 等，越具体越好'
    :'请描述清楚你的问题或申请内容';
}}
ticketKind(document.getElementById('kindSel').value);
</script>"""
            conn.close()
            return self.send(200, page("提交工单", body, user, "tickets"))

        m = re.fullmatch(r"/ticket/(\d+)", path)
        if m:
            tid = int(m.group(1))
            t = core.get_ticket(tid)
            if not t:
                conn.close()
                return self.send(404, page("404", "<div class='card'>工单不存在</div>", user))
            is_admin = core.can_manage_tickets(user)
            if not core.can_see_ticket(t, user["uid"] if user else None, is_admin):
                conn.close()
                return self.hidden_404(user, "工单")
            label = core.TICKET_TYPE_LABELS.get(t["kind"], t["kind"])
            vis = "公开" if core.TICKET_PUBLIC.get(t["kind"]) else "隐藏"
            st = t["status"] or "open"
            replies_html = ""
            for r in core.list_ticket_replies(tid):
                replies_html += f"""<div class="post-item"><p class="meta">{self.shown(r)} · {esc(r['created_at'])}</p>
<div class="post-body">{core.md_render(r['content'])}</div></div>"""
            reply_box = ""
            if user:
                reply_box = f"""<div class="card"><h3>回复工单</h3><form method="post" action="/ticket/{tid}/reply">
<textarea name="content" rows="6" placeholder="支持 Markdown，可用 @用户名 通知对方" required></textarea>
<div style="margin-top:10px"><button class="btn" type="submit">回复</button></div></form></div>"""
            perm_info = ""
            if t["kind"] == "perm":
                act = {"grant": "申请获得", "revoke": "申请解除", "unmute": "申请解除"}.get(
                    (t["perm_action"] or "grant"), "申请获得")
                target = dict(core.PERM_TARGETS).get((t["perm_target"] or ""), "（未指定）")
                extra = ""
                if (t["perm_target"] or "") == "mute" and (t["perm_action"] or "") == "grant":
                    md = int(t["mute_days"] or 0)
                    extra = f'，期限 {"永久" if md <= 0 else str(md) + " 天"}'
                perm_info = (f'<div class="rulebox"><b>权限变更申请：</b>{esc(act)} · '
                             f'申请项 {esc(target)}{esc(extra)}</div>')
            rel_info = ""
            pid_rel = int(t["problem_id"] or 0)
            cid_rel = int(t["contest_id"] or 0)
            if pid_rel:
                prow = c.execute("SELECT title,domain,owner_uid FROM problems WHERE id=?", (pid_rel,)).fetchone()
                ptitle = (esc(prow["title"]) if prow and core.can_see_row(user, prow, "problem")
                          else "（题目不可见或已删除）")
                rel_info += (f'<div class="rulebox"><b>相关题目：</b>'
                             f'<a href="/problem/{pid_rel}">#{pid_rel} {ptitle}</a>')
                if t["kind"] == "problem":
                    imp = t["improve_item"] if "improve_item" in t.keys() else ""
                    rel_info += (f' · <b>完善事项：</b>'
                                 f'{esc(core.PROBLEM_IMPROVE_LABELS.get(imp or "other", "其它题目相关事项"))}')
                rel_info += "</div>"
            aid_rel = int(t["article_id"] or 0) if "article_id" in t.keys() else 0
            if aid_rel:
                arow = core.get_article(aid_rel)
                if arow:
                    astat = core.article_audit_state(arow)
                    rel_info += (f'<div class="rulebox"><b>相关文章：</b>'
                                 f'<a href="/article/{aid_rel}">#{aid_rel} {esc(arow["title"])}</a>'
                                 f' · 当前状态 {esc(core.AUDIT_LABELS.get(astat, astat))}</div>')
                else:
                    rel_info += ('<div class="rulebox"><b>相关文章：</b>（文章已删除）</div>')
            if cid_rel:
                crow = c.execute("SELECT title,domain,owner_uid FROM contests WHERE id=?", (cid_rel,)).fetchone()
                ctitle = (esc(crow["title"]) if crow and core.can_see_row(user, crow, "contest")
                          else "（比赛不可见或已删除）")
                rel_info += (f'<div class="rulebox"><b>相关比赛：</b>'
                             f'<a href="/contest/{cid_rel}">#{cid_rel} {ctitle}</a></div>')
            admin_box = ""
            if is_admin:
                opts = "".join(f'<option value="{k}" {"selected" if k == st else ""}>{esc(v)}</option>'
                               for k, v in core.TICKET_STATUSES)
                admin_box = f"""<div class="card"><h3>工单管理</h3>
<form method="post" action="/ticket/{tid}/status" class="row" style="align-items:end">
<div><label>状态</label><select name="status">{opts}</select></div>
<div><label>备注（会通知发起人）</label><input name="note" placeholder="可留空"></div>
<div style="flex:0 0 auto"><button class="btn sm" type="submit">保存状态</button></div></form>
<div class="btnline" style="margin-top:10px">"""
                if t["kind"] == "contest" and t["contest_id"]:
                    admin_box += f"""<form class="inline" method="post" action="/ticket/{tid}/make_public" onsubmit="return confirm('将比赛 #{t['contest_id']} 设为公开？')">
<input type="hidden" name="contest_id" value="{t['contest_id']}"><button class="btn blue sm" type="submit">通过：设为公开</button></form>"""
                if t["kind"] == "perm":
                    admin_box += f"""<form class="inline" method="post" action="/ticket/{tid}/approve_perm" onsubmit="return confirm('按申请内容执行权限变更？')">
<button class="btn sm" type="submit">批准：执行权限变更</button></form>"""
                if t["kind"] == "article" and aid_rel:
                    admin_box += f"""<form method="post" action="/ticket/{tid}/article_audit" class="row" style="align-items:end;margin-top:8px">
<div><label>审核意见（驳回时必填，会通知作者）</label><input name="note" placeholder="可留空"></div>
<div style="flex:0 0 auto"><button class="btn sm" type="submit" name="status" value="approved">通过：推荐展示</button>
<button class="btn red sm" type="submit" name="status" value="rejected">驳回</button></div></form>"""
                if t["kind"] == "deactivate" and core.has_perm(user, "user"):
                    admin_box += f"""<form class="inline" method="post" action="/ticket/{tid}/approve_deactivate" onsubmit="return confirm('批准注销并封禁该账号？仅打标记、不删除任何信息，之后可解封。')">
<button class="btn red sm" type="submit">批准：封禁账号</button></form>"""
                if t["uid"] != 1:
                    admin_box += f"""<form class="inline" method="post" action="/admin/mute_user" onsubmit="return confirm('禁言该用户？禁言期间不能发讨论与普通工单。')">
<input type="hidden" name="uid" value="{t['uid']}"><input type="hidden" name="back" value="/ticket/{tid}">
<input type="hidden" name="days" value="7"><button class="btn orange sm" type="submit">禁言 7 天</button></form>"""
                admin_box += f"""<form class="inline" method="post" action="/admin/delete_ticket"
  onsubmit="return confirm('删除工单 #{tid}？工单与其全部回复都会被删除，且不可恢复。')">
<input type="hidden" name="tid" value="{tid}"><input type="hidden" name="back" value="/manage">
<button class="btn red sm" type="submit">删除工单</button></form>"""
                admin_box += "</div></div>"
            body = f"""<div class="tabs"><a class="tab sel" href="/ticket/{tid}">工单 #{tid}</a>
<a class="tab" href="/tickets">返回列表</a></div>
<div class="card"><h1>{esc(t['title'])}</h1>
<p class="meta"><span class="tag">{esc(label)}</span> <span class="tag {'hide' if vis=='隐藏' else ''}">{vis}</span>
 <span class="tstat {core.ticket_status_badge(st)}">{esc(core.ticket_status_label(st))}</span>
 · <a href="/user/{t['uid']}">{self.shown(t)}</a> · {esc(t['created_at'])}</p>
{perm_info}{rel_info}<div class="post-body">{core.md_render(t['content'])}</div></div>
{admin_box}<div class="card"><h2>回复</h2>{replies_html or '<p class="meta">暂无回复</p>'}</div>{reply_box}"""
            conn.close()
            return self.send(200, page(t["title"], body, user, "tickets"))

        # ===================== 题单 =====================
        if path == "/guzhi" or path.startswith("/guzhi?"):
            core.refresh_all_guzhi()
            rows = core.guzhi_rank(100)
            trs = ""
            for i, r in enumerate(rows, 1):
                d = core.ensure_guzhi(r["uid"]) or {}
                items = d.get("items") or {}
                lv = core.guzhi_level(int(r["guzhi"] or 0))
                mini = " ".join(
                    f'<span class="gz-legend">{esc(lab[:2])} {int(items.get(k, 0))}</span>'
                    for k, lab, _ in core.GUZHI_ITEMS)
                trs += (f'<tr><td>{i}</td><td><a href="/user/{r["uid"]}">{self.shown(r)}</a></td>'
                        f'<td><b class="{lv["class"]}">{int(r["guzhi"] or 0)}</b> '
                        f'<span class="gz-legend">{esc(lv["name"])}</span></td><td>{mini}</td></tr>')
            body = f"""<h1>用户估值（咕值）榜</h1>
<div class="card"><div class="rulebox">参照洛谷「咕值」：由 <b>基础信用 / 社区贡献 / 比赛情况 / 练习情况 / 获得成就</b>
五项组成，每项 0~100，总分 0~500。用户名颜色按总分划分：
<span class="gz-gray">灰名 0~99</span> · <span class="gz-blue">蓝名 100~119</span> ·
<span class="gz-green">绿名 120~169</span> · <span class="gz-orange">橙名 170~229</span> ·
<span class="gz-red">红名 230~500</span>。正常情况下每周重算一次，打开本页会刷新全站数据；
账号被封禁、被禁言、长期不活跃都会影响对应分项。
被处罚的作弊者固定显示 <span class="name-cheater">棕名</span>，拥有任一管理权限的用户固定显示
<span class="name-admin">紫名</span>，两者优先于估值颜色。</div></div>
<div class="card"><table><tr><th>#</th><th>用户</th><th>估值</th><th>分项</th></tr>
{trs or '<tr><td colspan="4">暂无用户</td></tr>'}</table></div>"""
            conn.close()
            return self.send(200, page("估值榜", body, user, "guzhi"))

        if path == "/lists" or path.startswith("/lists?"):
            scope = self.params().get("scope", "").strip()
            owner = int(scope) if scope.isdigit() else None
            rows = core.list_lists(owner_uid=owner, viewer=user)
            rows, pager = self.paginate(rows, per_page=12)
            passed = core.user_ac_pids(user["uid"]) if user else set()
            cards = ""
            for l in rows:
                items = [i for i in core.list_items(l["id"])
                         if i["title"] and core.can_see_row(user, i, "problem")]
                done = sum(1 for i in items if i["problem_id"] in passed)
                total = len(items)
                pct = int(done * 100 / total) if total else 0
                prog = (f'<div class="prog"><i style="width:{pct}%"></i></div>'
                        f'<div class="prog-txt">已通过 {done}/{total} 题</div>') if user else ""
                dom = (f' <span class="tag hide">隐藏</span>'
                       if l["domain"] == "hidden" and core.has_perm(user, "problem") else "")
                cards += f"""<div class="list-card"><h2><a href="/list/{l['id']}">{esc(l['title'])}</a>{dom}</h2>
<p class="meta">{esc(l['owner_name'])} · {total} 道题 · 更新于 {esc(l['updated_at'])}</p>
<div class="desc">{esc(core.text_excerpt(l['description'], 20))}</div>{prog}</div>"""
            mine = (f'<a class="tab" href="/lists?scope={user["uid"]}">我的题单</a>' if user else "")
            if user:
                mine += '<a class="tab" href="/list/new">+ 新建题单</a>'
            body = f"""<div class="tabs"><a class="tab sel" href="/lists">题单广场</a>{mine}</div>
<div class="warnbox">题单是自由组合的练习清单：可以按专题、难度或自己的学习计划整理题目。登录后会显示每份题单的完成进度。</div>
{cards or '<div class="card">暂无题单，来创建第一份吧。</div>'}{pager}"""
            conn.close()
            return self.send(200, page("题单", body, user, "lists"))

        if path == "/list/new":
            if self.need_login(user):
                conn.close()
                return
            body = f"""<h1>新建题单</h1><div class="card"><form method="post" action="/list/new">
<label>题单标题</label><input name="title" required placeholder="如：基础 DP 二十题">
<label>说明（支持 Markdown）</label><textarea name="description" rows="6" placeholder="这份题单的用途、推荐顺序等"></textarea>
<label>可见性</label><select name="domain">
<option value="public">公开（所有人可见）</option><option value="hidden">隐藏（仅自己与管理员可见）</option></select>
<p class="meta" style="margin-top:6px">创建后可在题单页用题号逐题添加。</p>
<div style="margin-top:14px"><button class="btn" type="submit">创建</button>
<a href="/lists" class="btn grey">取消</a></div></form></div>"""
            conn.close()
            return self.send(200, page("新建题单", body, user, "lists"))

        m = re.fullmatch(r"/list/(\d+)/edit", path)
        if m:
            lid = int(m.group(1))
            l = core.get_list(lid)
            if not l:
                conn.close()
                return self.send(404, page("404", "<div class='card'>题单不存在</div>", user))
            if not user or not (user["uid"] == l["owner_uid"] or core.has_perm(user, "problem")):
                conn.close()
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            q = self.params()
            tab = q.get("tab", "basic")
            if tab not in ("basic", "arrange"):
                tab = "basic"
            flash = ""
            if q.get("msg"):
                flash = f'<div class="flash">{esc(q["msg"])}</div>'
            if q.get("err"):
                flash = f'<div class="err">{esc(q["err"])}</div>'
            sel_pub = "selected" if l["domain"] != "hidden" else ""
            sel_hid = "selected" if l["domain"] == "hidden" else ""
            tab_bar = f"""<div class="tabs">
<a class="tab {'sel' if tab == 'basic' else ''}" href="/list/{lid}/edit?tab=basic">基本信息</a>
<a class="tab {'sel' if tab == 'arrange' else ''}" href="/list/{lid}/edit?tab=arrange">题目编排</a>
<a class="tab" href="/list/{lid}">返回题单</a></div>"""

            if tab == "basic":
                body = tab_bar + flash + f"""<h1>编辑题单 · 基本信息</h1>
<div class="card"><form method="post" action="/list/{lid}/edit">
<input type="hidden" name="tab" value="basic">
<label>题单标题</label><input name="title" value="{esc(l['title'])}" required>
<label>说明（支持 Markdown）</label><textarea name="description" rows="8">{esc(l['description'] or '')}</textarea>
<label>可见性</label><select name="domain">
<option value="public" {sel_pub}>公开（所有人可见）</option>
<option value="hidden" {sel_hid}>隐藏（仅自己与管理员可见）</option></select>
<div style="margin-top:14px"><button class="btn" type="submit">保存</button>
<a href="/list/{lid}/edit?tab=arrange" class="btn grey">下一步：题目编排 →</a></div></form></div>"""
            else:
                items = [i for i in core.list_items(lid)
                         if i["title"] and core.can_see_row(user, i, "problem")]
                limited = not core.has_perm(user, "problem")
                cap = core.MAX_LIST_ITEMS
                rows_html, rms = "", ""
                order = []
                for idx, i in enumerate(items, 1):
                    pid_i = i["problem_id"]
                    order.append(str(pid_i))
                    rows_html += f"""<div class="arrange-item" draggable="true" data-pid="{pid_i}">
<span class="arrange-grip" title="拖动排序">≡</span>
<span class="arrange-idx">{idx}</span>
<a class="arrange-title" href="/problem/{pid_i}" target="_blank">{pid_i}. {esc(i['title'])}</a>
<span class="arrange-meta">{self.diff_badge(i['difficulty'])}{self.tag_badges(i['tags'])}</span>
<button type="button" class="arrange-mv" title="上移" onclick="ojArrangeMove(this,-1)">↑</button>
<button type="button" class="arrange-mv" title="下移" onclick="ojArrangeMove(this,1)">↓</button>
<button type="submit" class="arrange-x" form="rmf_{pid_i}" title="从题单移除"
 onclick="return confirm('从题单移除题目 #{pid_i}？')">×</button></div>"""
                    rms += (f'<form id="rmf_{pid_i}" method="post" action="/list/{lid}/remove_problem">'
                            f'<input type="hidden" name="problem_id" value="{pid_i}">'
                            f'<input type="hidden" name="tab" value="arrange"></form>')
                order_str = ",".join(order)
                n_now = len(items)
                cap_txt = (f"{n_now}/{cap}" if limited else f"{n_now} 道（管理员不限）")
                hint = (f"拖动行首的「≡」或点「↑ / ↓」调整顺序，最多 {cap} 道题"
                        if limited else "拖动行首的「≡」或点「↑ / ↓」调整顺序")
                body = tab_bar + flash + f"""<h1>编辑题单 · 题目编排</h1>
<div class="card">
<div style="display:flex;gap:12px;align-items:flex-end;flex-wrap:wrap;margin-bottom:12px">
<form method="post" action="/list/{lid}/add_problem"
 style="display:flex;gap:8px;align-items:flex-end;flex-wrap:wrap;flex:1;min-width:300px">
<input type="hidden" name="tab" value="arrange">
<div style="flex:0 0 110px"><label>题号</label><input name="problem_id" required></div>
<div style="flex:1;min-width:160px"><label>备注（选填）</label><input name="note"></div>
<div style="flex:0 0 auto"><button class="btn" type="submit">添加</button></div></form>
<span class="meta">{cap_txt}</span></div>
<form method="post" action="/list/{lid}/reorder" id="arrangeForm">
<input type="hidden" name="order" id="orderInput" value="{order_str}" data-orig="{order_str}">
<input type="hidden" name="tab" value="arrange">
<div class="arrange-list" id="arrangeList">{rows_html or '<div class="arrange-empty meta">题单还是空的，先在上面添加题目。</div>'}</div>
<div class="arrange-foot"><span class="meta">{esc(hint)}</span>
<span class="meta" id="arrangeDirty"></span>
<button class="btn" type="submit" style="margin-left:auto">保存顺序</button></div>
</form>
<div style="display:none">{rms}</div>
</div>"""
            conn.close()
            script = """<script>
(function(){
  var list = document.getElementById('arrangeList');
  if(!list){ return; }
  var orderInput = document.getElementById('orderInput');
  var dirtyEl = document.getElementById('arrangeDirty');
  function rows(){ return Array.prototype.slice.call(list.querySelectorAll('.arrange-item')); }
  function sync(mark){
    if(!orderInput){ return; }
    orderInput.value = rows().map(function(el){ return el.getAttribute('data-pid'); }).join(',');
    rows().forEach(function(el, i){
      var x = el.querySelector('.arrange-idx'); if(x){ x.textContent = i + 1; }
    });
    if(mark && dirtyEl){ dirtyEl.textContent = '顺序已改动，请点右侧「保存顺序」'; }
  }
  var dragEl = null;
  rows().forEach(function(el){
    el.addEventListener('dragstart', function(e){
      dragEl = el; el.classList.add('dragging');
      if(e.dataTransfer){ e.dataTransfer.effectAllowed = 'move'; }
    });
    el.addEventListener('dragend', function(){
      el.classList.remove('dragging'); dragEl = null; sync(true);
    });
    el.addEventListener('dragover', function(e){
      e.preventDefault();
      if(!dragEl || dragEl === el){ return; }
      var b = el.getBoundingClientRect();
      if(e.clientY < b.top + b.height / 2){ list.insertBefore(dragEl, el); }
      else { list.insertBefore(dragEl, el.nextElementSibling); }
    });
  });
  window.ojArrangeMove = function(btn, dir){
    var el = btn.closest('.arrange-item');
    var sib = dir < 0 ? el.previousElementSibling : el.nextElementSibling;
    if(!sib || !sib.classList.contains('arrange-item')){ return; }
    if(dir < 0){ list.insertBefore(el, sib); } else { list.insertBefore(sib, el); }
    sync(true);
  };
  sync(false);
})();
</script>"""
            return self.send(200, page("编辑题单", body, user, "lists", extra_script=script))

        m = re.fullmatch(r"/list/(\d+)", path)
        if m:
            lid = int(m.group(1))
            l = core.get_list(lid)
            if not l or not core.can_see(user, l["domain"], l["owner_uid"], "problem"):
                conn.close()
                return self.send(404, page("404", "<div class='card'>题单不存在</div>", user))
            q = self.params()
            tab = q.get("tab", "desc")
            if tab not in ("desc", "problems"):
                tab = "desc"
            flash = ""
            if q.get("msg"):
                flash = f'<div class="flash">{esc(q["msg"])}</div>'
            if q.get("err"):
                flash = f'<div class="err">{esc(q["err"])}</div>'
            can_edit = bool(user and (user["uid"] == l["owner_uid"] or core.has_perm(user, "problem")))
            items = [i for i in core.list_items(lid)
                     if i["title"] and core.can_see_row(user, i, "problem")]
            passed = core.user_ac_pids(user["uid"]) if user else set()
            tried = (core.user_tried_pids(user["uid"]) - passed) if user else set()
            total = len(items)
            done, first_unsolved = 0, None
            for i in items:
                if i["problem_id"] in passed:
                    done += 1
                elif first_unsolved is None:
                    first_unsolved = i["problem_id"]
            pct = int(done * 100 / total) if total else 0
            dom_badge = self.domain_badge(l["domain"]) if core.has_perm(user, "problem") else ""

            prog = ""
            if user and total:
                prog = (f'<div class="prog" style="margin-top:10px"><i style="width:{pct}%"></i></div>'
                        f'<div class="prog-txt">已通过 {done}/{total} 题</div>')
            tools = ""
            if can_edit:
                tools = f"""<div class="btnline" style="margin-top:12px">
<a class="btn blue sm" href="/list/{lid}/edit?tab=basic">编辑题单</a>
<a class="btn grey sm" href="/list/{lid}/edit?tab=arrange">题目编排</a>
<form class="inline" method="post" action="/list/{lid}/delete"
 onsubmit="return confirm('删除该题单？不会删除题目本身。')">
<button class="btn red sm" type="submit">删除题单</button></form></div>"""
            start_btn = ""
            if user and total:
                go = first_unsolved if first_unsolved is not None else items[0]["problem_id"]
                start_btn = (f'<a class="btn" href="/problem/{go}">{"继续练习" if first_unsolved is not None else "开始练习"}</a>')

            tab_bar = f"""<div class="tabs"><a class="tab" href="/lists">题单广场</a>
<a class="tab {'sel' if tab == 'desc' else ''}" href="/list/{lid}?tab=desc">题单简介</a>
<a class="tab {'sel' if tab == 'problems' else ''}" href="/list/{lid}?tab=problems">题目列表</a></div>"""
            head = f"""<div class="card page-head"><div><h1>{esc(l['title'])} {dom_badge}</h1>
<p class="meta">{total} 道题 · 创建者 {esc(l['owner_name'])} · 更新于 {esc(l['updated_at'])}</p></div>
<div class="head-stats"><div><b>{done if user else total}</b>{'已通过' if user else '题目'}</div>
<div><b>{pct if user else 0}%</b>完成度</div></div></div>"""

            if tab == "desc":
                desc = core.md_render(l["description"] or "") or '<p class="meta">还没有写说明。</p>'
                main = (f'<div class="card"><h2>题单说明</h2><div class="desc md-body">{desc}</div></div>')
                side = f"""<aside class="detail-side"><div class="card"><h3>题单信息</h3><dl class="info-list">
<dt>创建者</dt><dd><a href="/user/{l['owner_uid']}">{esc(l['owner_name'])}</a></dd>
<dt>题目数</dt><dd>{total}</dd><dt>更新时间</dt><dd class="meta">{esc(l['updated_at'])}</dd></dl>
{prog}<div class="side-links" style="margin-top:10px">{start_btn}
<a href="/list/{lid}?tab=problems">查看题目列表 →</a></div>{tools}</div></aside>"""
                body = (tab_bar + flash + head +
                        f'<div class="detail-grid"><div class="detail-main">{main}</div>{side}</div>')
            else:
                trs = ""
                for idx, i in enumerate(items, 1):
                    pid_i = i["problem_id"]
                    if pid_i in passed:
                        mark = '<span class="pv pv-ac nowrap" title="已通过">✓</span>'
                    elif pid_i in tried:
                        mark = '<span class="pv pv-wa nowrap" title="提交过但未通过">✗</span>'
                    else:
                        tt = ' title="未尝试"' if user else ""
                        mark = f'<span class="pv pv-none nowrap"{tt}>–</span>'
                    rm = ""
                    if can_edit:
                        rm = (f'<td class="nowrap"><form class="inline" method="post" '
                              f'action="/list/{lid}/remove_problem" '
                              f'onsubmit="return confirm(\'从题单移除题目 #{i["problem_id"]}？\')">'
                              f'<input type="hidden" name="problem_id" value="{i["problem_id"]}">'
                              f'<input type="hidden" name="tab" value="problems">'
                              f'<button class="btn red sm" type="submit">移除</button></form></td>')
                    trs += (f'<tr><td class="pv-cell">{mark}</td><td>{i["problem_id"]}</td>'
                            f'<td><a href="/problem/{i["problem_id"]}">{esc(i["title"])}</a></td>'
                            f'<td class="nowrap">{self.diff_badge(i["difficulty"])}</td>'
                            f'<td>{self.tag_badges(i["tags"])}</td>'
                            f'<td class="meta">{esc(i["note"] or "")}</td>{rm}</tr>')
                add_box = ""
                if can_edit:
                    n_now = core.count_list_items(lid)
                    limited = not core.has_perm(user, "problem")
                    cap = (f'（{n_now}/{core.MAX_LIST_ITEMS}）' if limited else f'（{n_now} 道，管理员不限）')
                    add_box = f"""<div class="card"><h3>添加题目 {cap}</h3>
<form class="row" method="post" action="/list/{lid}/add_problem" style="align-items:end">
<div><label>题号</label><input name="problem_id" required></div>
<div style="flex:2"><label>备注（选填）</label><input name="note"></div>
<input type="hidden" name="tab" value="problems">
<div style="flex:0 0 auto"><button class="btn" type="submit">加入题单</button></div></form>
<p class="meta" style="margin-top:8px">要调整顺序，去 <a href="/list/{lid}/edit?tab=arrange">题目编排</a>。</p></div>"""
                rm_th = "<th>操作</th>" if can_edit else ""
                colspan = 7 if can_edit else 6
                table = (f'<div class="card"><table><tr><th>状态</th><th>编号</th><th>题目</th>'
                         f'<th>难度</th><th>标签</th><th>备注</th>{rm_th}</tr>'
                         + (trs or f'<tr><td colspan="{colspan}">题单还是空的。</td></tr>')
                         + '</table></div>')
                body = tab_bar + flash + head + f'<div class="detail-main">{table}{add_box}</div>'
            conn.close()
            return self.send(200, page(l["title"], body, user, "lists"))

        # ===================== 账号设置 =====================
        if path == "/settings":
            if self.need_login(user):
                conn.close()
                return
            msg = self.params().get("msg", "")
            err = self.params().get("err", "")
            flash = (f'<div class="flash">{esc(msg)}</div>' if msg else
                     (f'<div class="err">{esc(err)}</div>' if err else ""))
            can_rename, need_days, last_change = core.rename_cooldown(user["uid"])
            if user["uid"] == core.ADMIN_UID:
                rename_box = '<p class="meta" style="margin:0">超级管理员账号不可改名。</p>'
            elif can_rename:
                rename_box = """<form method="post" action="/settings/username">
<label>新用户名</label><input name="username" required pattern="[A-Za-z0-9_.\\-]{2,24}" maxlength="24"
  title="2~24 位，只能包含英文字母、数字、下划线、短横线、点">
<p class="meta" style="margin:-4px 0 10px">2~24 位，只能含英文字母、数字、下划线、短横线、点；改名后 <b>30 天内不能再改</b>，昵称与历史署名会一起更新。</p>
<label>当前密码</label><input type="password" name="password" required autocomplete="current-password">
<div style="margin-top:12px"><button class="btn" type="submit">修改用户名</button></div></form>"""
            else:
                day = last_change[:10] if last_change else "最近"
                rename_box = (f'<p class="err">你在 {esc(day)} 改过一次用户名，还需 <b>{need_days}</b> 天才能再次修改。</p>'
                              '<p class="meta">如确有需要，可联系管理员强制改名：管理员不受 30 天限制，且不会让你退出登录。</p>')
            body = f"""<h1>账号设置</h1>{flash}
<div class="detail-grid"><div class="detail-main">
<div class="card"><h2>修改昵称</h2>
<form method="post" action="/settings/profile">
<label>昵称（留空则显示用户名）</label><input name="nickname" value="{esc(user.get('nickname') or '')}" maxlength="24">
<div style="margin-top:12px"><button class="btn" type="submit">保存昵称</button></div></form></div>
<div class="card"><h2>修改用户名</h2>
<p class="meta" style="margin-top:0">当前用户名：<b>{esc(user['username'])}</b>（UID {user['uid']}）</p>{rename_box}</div>
<div class="card"><h2>修改密码</h2>
<form method="post" action="/settings/password">
<label>当前密码</label><input type="password" name="old_password" required autocomplete="current-password">
<label>新密码（6~64 位，可用字母数字与 . - ? ! 等特殊字符）</label><input type="password" name="new_password" required autocomplete="new-password">
<label>确认新密码</label><input type="password" name="confirm_password" required autocomplete="new-password">
<p class="meta" style="margin-top:6px">修改成功后，其它设备上的登录状态会全部失效，当前浏览器保持登录。</p>
<div style="margin-top:12px"><button class="btn" type="submit">修改密码</button></div></form></div>
</div><aside class="detail-side"><div class="card"><h3>账号信息</h3><dl class="info-list">
<dt>用户名</dt><dd>{esc(user['username'])}</dd><dt>UID</dt><dd>{user['uid']}</dd>
<dt>Rating</dt><dd>{self.rating_badge(user.get('rating'))}</dd></dl>
<div class="side-links"><a href="/user/{user['uid']}">我的主页</a>
<a href="/notifications">通知中心</a></div></div></aside></div>"""
            conn.close()
            return self.send(200, page("账号设置", body, user, ""))

        if path == "/problems":
            q = self.params().get("q", "").strip()
            df = self.params().get("difficulty", "").strip()
            tag = self.params().get("tag", "").strip()
            conds, vals = [], []
            if q:
                conds.append("(p.title LIKE ? OR p.tags LIKE ? OR CAST(p.id AS TEXT) LIKE ?)")
                kw = "%" + q + "%"
                vals += [kw, kw, kw]
            if df in core.DIFFICULTIES:
                conds.append("p.difficulty=?"); vals.append(df)
            if tag:
                conds.append("p.tags LIKE ?"); vals.append("%" + tag + "%")
            where = (" WHERE " + " AND ".join(conds)) if conds else ""
            rows = [r for r in c.execute("SELECT p.*,u.nickname FROM problems p JOIN users u ON p.owner_uid=u.uid"
                                          + where + " ORDER BY p.id", vals).fetchall()
                    if core.can_see_row(user, r, "problem")]
            is_admin = core.has_perm(user, "problem")
            # 当前用户的通过情况：AC 过的题打勾、提交过但没 AC 打叉、没提交过打横杠
            status_map = {}
            if user:
                for s in c.execute("""SELECT problem_id,
                        MAX(CASE WHEN status='AC' THEN 1 ELSE 0 END) AS ac,
                        COUNT(*) AS n
                        FROM submissions WHERE uid=? GROUP BY problem_id""", (user["uid"],)).fetchall():
                    status_map[s["problem_id"]] = "ac" if s["ac"] else "wa"
            rows, pager = self.paginate(rows)
            trs = ""
            for r in rows:
                dom_col = f"<td>{self.domain_badge(r['domain'])}</td>" if is_admin else ""
                st = status_map.get(r["id"])
                mark = {"ac": '<span class="pv pv-ac" title="已通过">✓</span>',
                        "wa": '<span class="pv pv-wa" title="提交过但未通过">✗</span>'}.get(
                            st, '<span class="pv pv-none" title="没有提交记录">–</span>')
                allow_sol = r["allow_solution"] if "allow_solution" in r.keys() else 1
                sol_mark = ('<span class="pv pv-ac" title="已开放题解通道">✓</span>' if allow_sol
                            else '<span class="pv pv-wa" title="未开放题解通道，不能提交题解">✗</span>')
                trs += f"""<tr><td class="pv-cell">{mark}</td><td>{r['id']}</td>
<td><a href="/problem/{r['id']}">{esc(r['title'])}</a></td>
<td>{self.diff_badge(r['difficulty'])}</td><td>{self.tag_badges(r['tags'])}</td>
<td class="meta">{self.shown(r, 'nickname', 'owner_uid')}</td>{dom_col}
<td class="pv-cell">{sol_mark}</td></tr>"""
            dom_th = "<th>域</th>" if is_admin else ""
            colspan = 8 if is_admin else 7
            diff_opts = '<option value="">全部难度</option>' + "".join(
                f'<option value="{d}" {"selected" if d==df else ""}>{d}</option>' for d in core.DIFFICULTIES)
            tag_opts = '<option value="">全部标签</option>' + "".join(
                f'<option value="{esc(t["name"])}" {"selected" if t["name"]==tag else ""}>{esc(t["name"])}</option>'
                for t in core.list_tags())
            body = f"""<h1>题库</h1>
<div class="tabs"><a class="tab sel" href="/problems">题目列表</a>
{('<a class="tab" href="/create_problem">+ 创建题目</a>' if user else '')}
{('<a class="tab" href="/tags">标签管理</a>' if core.has_perm(user, "problem") else '')}</div>
<div class="card"><form method="get" action="/problems" class="row" style="align-items:end">
<div style="flex:2"><label>搜索（编号 / 标题 / 标签）</label><input name="q" value="{esc(q)}" placeholder="如：斐波那契"></div>
<div><label>难度</label><select name="difficulty">{diff_opts}</select></div>
<div><label>标签</label><select name="tag">{tag_opts}</select></div>
<div style="flex:0 0 auto"><button class="btn" type="submit">搜索</button><a href="/problems" class="btn grey">重置</a></div></form></div>
<div class="card"><table><tr><th>通过</th><th>编号</th><th>题目</th><th>难度</th><th>标签</th><th>出题人</th>{dom_th}<th>题解通道</th></tr>
{trs or f'<tr><td colspan="{colspan}">暂无题目</td></tr>'}</table>{pager}</div>"""
            conn.close()
            return self.send(200, page("题库", body, user, "problems"))

        if path == "/tags":
            if not core.has_perm(user, "problem"):
                conn.close()
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1><p>仅题目管理员可管理标签</p></div>", user))
            groups = {}
            for t in core.list_tags():
                used = c.execute("SELECT COUNT(*) FROM problems WHERE tags LIKE ?",
                                 ("%" + t["name"] + "%",)).fetchone()[0]
                groups.setdefault(t["color"], []).append((t, used))
            sections = ""
            for color, items in groups.items():
                chips = ""
                for t, used in items:
                    confirm = "return confirm('删除标签「%s」？已有题目上的文字标记会保留。')" % esc(t["name"])
                    chips += (f'<div class="tag-item">'
                              f'<span class="tag-chip" style="background:{color}">{esc(t["name"])}</span>'
                              f'<span class="meta">{used} 道题</span>'
                              f'<form class="inline" method="post" action="/tags/delete" onsubmit="{confirm}">'
                              f'<input type="hidden" name="id" value="{t["id"]}">'
                              '<button class="btn red sm" type="submit">删除</button></form></div>')
                sections += (f'<div class="color-group"><div class="color-group-head">'
                             f'<span class="color-dot" style="background:{color}"></span>'
                             f'<span class="meta">{color} · {len(items)} 个标签</span></div>'
                             f'<div class="color-group-body">{chips}</div></div>')
            palette = ("#e53935", "#fb8c00", "#fdd835", "#43a047", "#00acc1",
                       "#1e88e5", "#8e24aa", "#546e7a", "#3949ab", "#6a1b9a")
            swatches = "".join(
                f'<label class="color-opt"><input type="radio" name="color" value="{col}" '
                f'{"checked" if i == 0 else ""}><span class="color-dot" style="background:{col}"></span></label>'
                for i, col in enumerate(palette))
            body = f"""<div class="tabs"><a class="tab" href="/problems">题目列表</a><a class="tab sel" href="/tags">标签管理</a></div>
<div class="card"><h2>预设标签库</h2>
<p class="meta">按颜色分组展示。创建/编辑题目时从这里勾选标签，避免分隔符不统一；删除标签不会改动已有题目的文字标记。</p>
<div class="color-groups">{sections or '<p class="meta">暂无标签</p>'}</div></div>
<div class="card"><h3>新增标签</h3><form method="post" action="/tags/add" class="row" style="align-items:end">
<div style="flex:3"><label>标签名</label><input name="name" maxlength="20" required placeholder="如：动态规划"></div>
<div style="flex:2"><label>颜色（点色块选择）</label><div class="color-picker">{swatches}</div></div>
<div style="flex:1"><label>预览</label><div class="tag-preview" id="tagPreview" style="background:{palette[0]}">标签预览</div></div>
<div style="flex:0 0 auto"><button class="btn" type="submit">添加</button></div></form></div>"""
            script = """<script>
document.querySelectorAll('input[name="color"]').forEach(function(r){
  r.addEventListener('change', function(){
    var p=document.getElementById('tagPreview'); if(p) p.style.background=r.value;
  });
});
</script>"""
            conn.close()
            return self.send(200, page("标签管理", body, user, "problems", extra_script=script))

        m = re.fullmatch(r"/problem/(\d+)/src", path)
        if m:
            pid = int(m.group(1))
            conn.close()
            if not self.visible(user, "problem", pid):
                return self.send(404, "not found", "text/plain; charset=utf-8")
            f = core.problem_dir(pid) / "statement.md"
            try:
                text = f.read_text(encoding="utf-8")
            except OSError:
                return self.send(404, "not found", "text/plain; charset=utf-8")
            return self.send(200, text, "text/plain; charset=utf-8")

        if re.fullmatch(r"/problem/\d+", path):
            pid = int(path.split("/")[-1])
            filedata = core.read_problem_files(pid, skip_big=core.DATA_INLINE_LIMIT)
            if not filedata:
                conn.close()
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            dom = core.get_problem_domain(pid)
            if not self.visible(user, "problem", pid):
                conn.close()
                return self.hidden_404(user, "题目")
            dom_badge = self.domain_badge(dom) if core.has_perm(user, "problem") else ""
            meta, st, cfg, cases = filedata
            meta = self.view_meta(c, pid, meta)
            q = self.params()
            tab = q.get("tab", "")
            contest_id = int(q.get("contest", 0) or 0)
            ctrow = c.execute("SELECT start_time,end_time FROM contests WHERE id=?", (contest_id,)).fetchone() if contest_id else None
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            in_contest = bool(ctrow and ctrow["start_time"] <= now <= ctrow["end_time"])
            sol_blocked, sol_reason = core.contest_solution_block(conn, pid, user, contest_id)
            sol_q = f"?contest={contest_id}" if contest_id else ""
            # 出题人昵称从数据库取
            urow = c.execute("""SELECT u.nickname,p.owner_uid FROM problems p JOIN users u ON p.owner_uid=u.uid
                WHERE p.id=?""", (pid,)).fetchone()
            owner_uid = urow["owner_uid"] if urow else meta.get("owner_uid")
            nickname = self.shown(urow, 'nickname', 'owner_uid') if urow else "?"
            n_tests = sum(1 for x in cases if not x[5])
            samples = [x for x in cases if x[5]]
            title = meta.get("title", f"题目 {pid}")
            tl = cfg.get("time_limit", 1000)
            ml = cfg.get("memory_limit", 256 * core.MB)
            cq = f"&contest={contest_id}" if contest_id else ""
            paused_msg = core.judge_block_reason(pid, contest_id)
            paused_box = (f'<div class="warnbox"><b>评测已暂停：</b>{esc(paused_msg)}</div>'
                          if paused_msg else "")
            # tab 栏：题目 / 提交（核心），其余次要
            tabs = f"""<div class="tabs"><a class="tab {'sel' if tab!='submit' else ''}" href="/problem/{pid}?tab=problem{cq}">题目</a>
<a class="tab {'sel' if tab=='submit' else ''}" href="/problem/{pid}?tab=submit{cq}">提交</a>
<a class="tab" href="/ide/{pid}{('?contest='+str(contest_id)) if contest_id else ''}">半屏 IDE</a>
{(f'<a class="tab" href="/problem/{pid}/solutions{sol_q}">查看题解</a>' if not sol_blocked else '<span class="tab" style="opacity:.45;cursor:not-allowed" title="比赛期间不可查看题解">查看题解（赛后开放）</span>')}
<a class="tab" href="/problem/{pid}/submissions">本题记录</a>
{('<a class="tab" href="/problem/'+str(pid)+'/edit">编辑</a>' if core.has_perm(user, 'problem') or (user and user['uid']==meta.get('owner_uid')) else '')}</div>"""
            if tab == "submit":
                langs = "".join(f'<option value="{k}">{v["name"]}</option>' for k, v in core.LANGS.items())
                submit_body = f"""<div class="card" style="max-width:820px"><h2>提交代码 · {pid}. {esc(title)}</h2>
{paused_box}
<form method="post" action="/submit">
<input type="hidden" name="problem_id" value="{pid}">
<input type="hidden" name="contest_id" value="{contest_id}">
<label>语言</label><select name="language">{langs}</select>
<label>代码</label><textarea id="code" name="code" rows="18" placeholder="粘贴代码，或使用半屏 IDE..."></textarea>
<div style="margin-top:14px"><button class="btn" type="submit" {'disabled' if paused_msg else ''}>{'评测已暂停' if paused_msg else '提交评测'}</button></div></form></div>"""
                conn.close()
                cm_head, cm_script = cm_submit_assets()
                return self.send(200, page("提交", tabs + submit_body, user, "problems", cm_head, cm_script))
            sample = ""
            for i, s in enumerate(samples, 1):
                lbl = f"样例 {i}" if len(samples) > 1 else "样例"
                sample += (f'<div class="sample-pair">'
                           f'<div class="sp-col"><div class="sp-label">{lbl} · 输入</div>'
                           f'<pre class="sp-in">{esc(s[0])}</pre></div>'
                           f'<div class="sp-col"><div class="sp-label">{lbl} · 输出</div>'
                           f'<pre>{esc(s[1])}</pre></div></div>')
            dr = st.get("data_range", "")
            sub_stat = c.execute("SELECT COUNT(*) n, SUM(CASE WHEN status='AC' THEN 1 ELSE 0 END) ac "
                                 "FROM submissions WHERE problem_id=?", (pid,)).fetchone()
            n_sub, n_ac = (sub_stat["n"] or 0), (sub_stat["ac"] or 0)
            main_cards = ""
            if st.get("background"):
                main_cards += (f'<div class="card"><h3>题目背景</h3>'
                               f'<div class="desc md-body">{core.md_render(st.get("background", ""))}</div></div>')
            for heading, key in (("题目描述", "description"), ("输入格式", "input_desc"), ("输出格式", "output_desc")):
                if st.get(key):
                    main_cards += (f'<div class="card"><h3>{heading}</h3>'
                                   f'<div class="desc md-body">{core.md_render(st.get(key, ""))}</div></div>')
            if samples:
                main_cards += f'<div class="card"><h3>样例</h3>{sample}</div>'
            if dr:
                main_cards += f'<div class="card"><h3>数据范围</h3><div class="desc">{core.md_render(dr)}</div></div>'
            if not main_cards:
                main_cards = '<div class="card"><p class="meta">题目暂无描述</p></div>'
            stats = f"""<div class="head-stats"><div><b>{n_sub}</b>提交</div><div><b>{n_ac}</b>通过</div>
<div><b>{tl}ms</b>时间限制</div><div><b>{ml//(1024*1024)}MiB</b>内存限制</div></div>"""
            # 题目难度投票已下线；「估值」现指用户估值（咕值），见 /guzhi 与个人主页
            my_lists = core.list_lists(owner_uid=user["uid"], viewer=user) if user else []
            list_box = ""
            if my_lists:
                lopts = "".join(f'<option value="{l["id"]}">{esc(l["title"])}</option>' for l in my_lists[:30])
                list_box = (f'<div class="card"><h3>加入题单</h3>'
                            f'<form method="post" action="/problem/{pid}/add_to_list">'
                            f'<div style="display:flex;gap:6px"><select name="list_id">{lopts}</select>'
                            f'<button class="btn sm" type="submit">加入</button></div></form></div>')
            side = f"""<aside class="detail-side">
<div class="card"><h3>题目信息</h3><dl class="info-list">
<dt>题目编号</dt><dd>{pid}</dd><dt>出题人</dt><dd>{nickname}</dd>
<dt>难度</dt><dd>{self.diff_badge(meta.get('difficulty'))}</dd>
<dt>通过率</dt><dd>{(round(n_ac * 100.0 / n_sub, 1) if n_sub else 0)}%</dd></dl>
<div class="side-links"><a href="/problem/{pid}?tab=submit{cq}">提交代码</a>
<a href="/problem/{pid}/submissions">本题记录</a>
<a href="/ide/{pid}{('?contest=' + str(contest_id)) if contest_id else ''}">半屏 IDE</a>
{(f'<a href="/problem/{pid}/solutions{sol_q}">查看题解</a>' if not sol_blocked else '<span class="meta">题解赛后开放</span>')}
<button class="btn grey sm" type="button" onclick="ojCopyUrl('/problem/{pid}/src', this)" style="margin-top:6px">复制 Markdown 源码</button></div></div>
<div class="card"><h3>标签</h3>{self.tag_badges(meta.get('tags', ''))}</div>
{list_box}
<div class="card"><h3>相关讨论</h3><p class="meta">题目版讨论，欢迎提问交流；题面、数据或 SPJ 需要完善可提交工单。</p>
<div class="side-links"><a href="/discuss?board=problem&problem_id={pid}">查看讨论 →</a>
<a href="/tickets/new?kind=problem&problem_id={pid}">提交题目完善工单 →</a></div></div>
</aside>"""
            sol_notice = (f'<div class="warnbox">{esc(sol_reason)}</div>' if sol_blocked else '')
            body = tabs + sol_notice + f"""<div class="card page-head"><div class="card-head" style="margin:0">
<h1 style="margin:0">{pid}. {esc(title)} {dom_badge}</h1>
<button class="btn grey sm" type="button" onclick="ojCopyUrl('/problem/{pid}/src', this)">复制 Markdown</button></div>{stats}</div>
<div class="detail-grid"><div class="detail-main">{main_cards}</div>{side}</div>"""
            conn.close()
            return self.send(200, page(title, body, user, "problems"))

        if re.fullmatch(r"/problem/\d+/edit", path):
            pid = int(path.split("/")[2])
            filedata = core.read_problem_files(pid, skip_big=core.DATA_INLINE_LIMIT)
            if not filedata:
                conn.close()
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            meta, st, cfg, cases = filedata
            meta = self.view_meta(c, pid, meta)
            dom = core.get_problem_domain(pid)
            if not self.visible(user, "problem", pid):
                conn.close()
                return self.hidden_404(user, "题目")
            is_admin = core.has_perm(user, "problem")
            dom_field = self.domain_select(dom) if is_admin else ""
            owner = meta.get("owner_uid", 0)
            if not user or (not core.has_perm(user, "problem") and user["uid"] != owner):
                conn.close()
                return self.send(403, page("403", "<div class='card'>只有出题人或管理员可以编辑</div>", user))
            sample_case = next((x for x in cases if x[5]), ("", ""))
            allow_sol = core.problem_allow_solution(pid)
            diff_opts = "".join(f'<option value="{d}" {"selected" if d==meta.get("difficulty") else ""}>{d}</option>'
                                for d in core.DIFFICULTIES)
            sample_rows = "".join(
                f'<div class="sample-row"><div class="sr-head"><b class="sr-title">样例</b>'
                f'<button class="btn grey sm" type="button" onclick="delSample(this)">删除</button></div>'
                f'<div class="row"><div><label>输入</label><textarea name="sample_in" rows="3">{esc(s[0])}</textarea></div>'
                f'<div><label>输出</label><textarea name="sample_out" rows="3">{esc(s[1])}</textarea></div></div></div>'
                for s in ([x for x in cases if x[5]] or [sample_case]))
            body = f"""<div class="tabs"><a class="tab" href="/problem/{pid}">题目</a>
<a class="tab sel" href="/problem/{pid}/edit">编辑题面</a>
<a class="tab" href="/problem/{pid}/data">测试数据</a></div>
<h1>编辑题目 #{pid}</h1>
<div class="card"><form method="post" action="/problem/{pid}/edit">
<label>标题</label><input name="title" value="{esc(meta.get('title',''))}" required>
{dom_field}
<div class="row"><div><label>难度</label><select name="difficulty">{diff_opts}</select></div>
<div><label>时限(ms)</label><input name="time_limit" type="number" value="{cfg.get('time_limit',1000)}"></div>
<div><label>空间(MiB)</label><input name="memory_limit" type="number" value="{cfg.get('memory_limit',256*core.MB)//(1024*1024)}"></div></div>
<p class="meta" style="margin:-4px 0 12px">改这里的时限 / 空间会自动同步到所有「仍跟随题目设置」的测试点；
在「测试数据」页单独调过、数值与旧默认值不同的测试点保持原样。</p>
<label>标签（从预设标签库勾选，避免分隔符不统一）</label>
<div style="background:#f7f9fa;border-radius:6px;padding:12px">{self.tag_checkboxes(meta.get('tags',''))}</div>
<label class="chk"><input type="checkbox" name="allow_solution" value="1" {'checked' if allow_sol else ''}> 开放题解通道（允许提交本题题解；题库列表会显示 ✓/✗）</label>
<label>题目背景（可选，展示在题面最上方）</label><textarea name="background" rows="3">{esc(st.get('background',''))}</textarea>
<label>题目描述（洛谷格式 Markdown）</label><textarea name="description" rows="10">{esc(st.get('description',''))}</textarea>
<div class="row"><div><label>输入格式</label><textarea name="input_desc" rows="3">{esc(st.get('input_desc',''))}</textarea></div>
<div><label>输出格式</label><textarea name="output_desc" rows="3">{esc(st.get('output_desc',''))}</textarea></div></div>
<label>数据范围</label><textarea name="data_range" rows="3">{esc(st.get('data_range',''))}</textarea>
<label>样例（可添加多组，页面上左右并排展示）</label>
<div id="sampleRows">{sample_rows}</div>
<div style="margin-top:6px"><button class="btn blue sm" type="button" onclick="addSample()">+ 添加样例</button></div>
<div style="margin-top:14px"><button class="btn" type="submit">保存修改</button>
<a href="/problem/{pid}" class="btn grey">取消</a></div></form></div>
<div class="card"><h3>提示</h3><p class="meta">题面支持洛谷格式：# 标题、$$跨行公式$$、::::info[标题]{{open}} 折叠框、::cute-table 表格、代码块（<code>```python</code> / <code>```cpp</code> / <code>```cqq</code> 按 IDE 风格高亮）等。测试数据文件在 data/problems/{pid}/data/ 目录，可直接编辑；也可以到「测试数据」页上传 zip 批量覆盖。</p></div>"""
            conn.close()
            return self.send(200, page("编辑题目", body, user, "problems", extra_script=SAMPLE_ROWS_JS))

        if re.fullmatch(r"/problem/\d+/data", path):
            pid = int(path.split("/")[2])
            # 注意：这里绝不能把整题测试数据读进内存（一个几十 MB 的测试点
            # 会把页面拼成超大字符串，直接把服务撑死）。用轻量视图：小文件给全文，大文件只给预览。
            view = core.read_problem_view(pid)
            if not view:
                conn.close()
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            if not self.visible(user, "problem", pid):
                conn.close()
                return self.hidden_404(user, "题目")
            meta, cfg, items = view["meta"], view["config"], view["cases"]
            if not user or (not core.has_perm(user, "problem") and user["uid"] != meta.get("owner_uid", 0)):
                conn.close()
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            cards = ""
            n_sample = n_test = n_big = 0
            total_sample = sum(1 for x in items if x["is_sample"])
            for idx, it in enumerate(items):
                if it["is_sample"]:
                    n_sample += 1
                    kind = f"样例 {n_sample}" if total_sample > 1 else "样例"
                else:
                    n_test += 1
                    kind = f"测试点 {n_test}"
                del_btn = ""
                if it["is_sample"]:
                    del_btn = (f'<form class="inline" method="post" action="/problem/{pid}/data/{idx}/delete" '
                               f'onsubmit="return confirm(\'删除这个样例？\')" style="margin-left:8px">'
                               f'<button class="btn red sm" type="submit">删除样例</button></form>')
                fields = ""
                for key, label in (("input", "输入 (.in)"), ("output", "输出 (.out)")):
                    if it[key + "_big"]:
                        n_big += 1
                        fields += (f'<label>{label}</label>'
                                   f'<div class="big-note">文件 {filesize(it[key + "_size"])}（超过 '
                                   f'{core.DATA_PAGE_INLINE_LIMIT // 1024} KB），页面只显示开头 '
                                   f'{core.DATA_PREVIEW_BYTES // 1024} KB 预览（保存下面的时限/空间/分值'
                                   f'不会改动文件内容）。</div>'
                                   f'<pre class="data-preview">{esc(it[key + "_preview"])}</pre>')
                    else:
                        fields += f'<label>{label}</label><textarea name="{key}" rows="4">{esc(it[key])}</textarea>'
                cards += f"""<div class="card"><h3>{kind}{del_btn}</h3>
<form method="post" action="/problem/{pid}/data/{idx}">
{fields}
<div class="row"><div><label>时限(ms)</label><input name="time_limit" type="number" value="{it['time_limit']}"></div>
<div><label>空间(MiB)</label><input name="memory_limit" type="number" value="{int(it['memory_limit']) // (1024 * 1024)}"></div>
<div><label>分值</label><input name="score" type="number" value="{it['score']}"></div></div>
<div style="margin-top:10px"><button class="btn" type="submit">保存</button></div></form></div>"""
            big_hint = ""
            if n_big:
                big_hint = (f'<div class="big-note" style="margin-bottom:12px">本题有 {n_big} 个测试文件超过 '
                            f'{core.DATA_PAGE_INLINE_LIMIT // 1024} KB，页面只显示开头 '
                            f'{core.DATA_PREVIEW_BYTES // 1024} KB 预览、也不会把它们读进内存。'
                            f'要改这些文件请用下面的「上传 zip 覆盖」，或直接改服务器 '
                            f'data/problems/{pid}/data/ 里的文件。</div>')
            msg = self.params().get("msg", "")
            flash = f'<div class="flash">{esc(msg)}</div>' if msg else ""
            body = f"""<div class="tabs"><a class="tab" href="/problem/{pid}">题目</a>
<a class="tab" href="/problem/{pid}/edit">编辑题面</a>
<a class="tab sel" href="/problem/{pid}/data">测试数据</a></div>
<h1>管理测试数据 · #{pid} {esc(meta.get('title',''))}</h1>
{flash}{big_hint}
<p class="meta">文件位置：data/problems/{pid}/data/ · 样例排在最前，其余为正式测试点 · 当前 {total_sample} 组样例 / {n_test} 个测试点</p>
<div class="card"><h3>上传 zip 覆盖测试数据</h3>
<form method="post" action="/problem/{pid}/data/upload" enctype="multipart/form-data"
      data-big-upload data-confirm="上传后将覆盖当前所有正式测试点（样例保留），确定继续？">
<label>测试数据压缩包（zip，内含 1.in/1.out、2.in/2.out… 成对文件，也支持 .ans）</label>
<input type="file" name="datafile" accept=".zip" required>
<div class="up-status meta" style="margin-top:6px"></div>
<p class="meta" style="margin-top:6px">上限 {MAX_UPLOAD_MB} MB；超过 8 MB 会自动分片上传，公网（经 Cloudflare）也能传。
单个文件 ≤ 512 MB、解压后总量 ≤ 2 GB。
会删除现有全部正式测试点并替换为压缩包里的数据；样例不受影响（可在下方单独维护）。</p>
<div style="margin-top:10px"><button class="btn blue" type="submit">上传并覆盖</button></div></form></div>
{cards}
<div class="card"><h3>添加样例</h3>
<form method="post" action="/problem/{pid}/data/add_sample">
<div class="row"><div><label>样例输入</label><textarea name="input" rows="3"></textarea></div>
<div><label>样例输出</label><textarea name="output" rows="3"></textarea></div></div>
<div style="margin-top:10px"><button class="btn" type="submit">+ 添加样例</button></div></form></div>
<div class="card"><h3>添加测试点</h3>
<form method="post" action="/problem/{pid}/data/add">
<label>输入</label><textarea name="input" rows="3"></textarea>
<label>输出</label><textarea name="output" rows="3"></textarea>
<div style="margin-top:10px"><button class="btn blue" type="submit">+ 添加</button></div></form></div>"""
            conn.close()
            return self.send(200, page("测试数据", body, user, "problems", extra_script=CHUNK_UPLOAD_JS))

        if path.startswith("/ide/"):
            pid = int(path.split("/")[-1].split("?")[0])
            ide_cid = int(self.params().get("contest", 0) or 0)
            icq = f"?contest={ide_cid}" if ide_cid else ""
            icq2 = f"&contest={ide_cid}" if ide_cid else ""
            filedata = core.read_problem_files(pid, skip_big=core.DATA_INLINE_LIMIT)
            if not filedata:
                conn.close()
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            if not self.visible(user, "problem", pid):
                conn.close()
                return self.hidden_404(user, "题目")
            meta, st, cfg, tcases = filedata
            meta = self.view_meta(c, pid, meta)
            samples = [x for x in tcases if x[5]]
            s_in = (samples[0][0] or "") if samples else ""
            sample_html = ""
            for i, x in enumerate(samples, 1):
                slabel = f"样例 {i}" if len(samples) > 1 else "样例"
                sample_html += (f'<div class="sample-pair">'
                                f'<div class="sp-col"><div class="sp-label">{slabel} · 输入</div>'
                                f'<pre class="sp-in">{esc(x[0])}</pre></div>'
                                f'<div class="sp-col"><div class="sp-label">{slabel} · 输出</div>'
                                f'<pre>{esc(x[1])}</pre></div></div>')
            secs = ""
            if st.get("background"):
                secs += (f'<h3>题目背景</h3>'
                         f'<div class="desc md-body">{core.md_render(st.get("background", ""))}</div>')
            for heading, key in (("题目描述", "description"), ("输入格式", "input_desc"),
                                 ("输出格式", "output_desc")):
                if st.get(key):
                    secs += (f'<h3>{heading}</h3>'
                             f'<div class="desc md-body">{core.md_render(st.get(key, ""))}</div>')
            if sample_html:
                secs += f'<h3>样例</h3>{sample_html}'
            if st.get("data_range"):
                secs += (f'<h3>数据范围</h3>'
                         f'<div class="desc md-body">{core.md_render(st["data_range"])}</div>')
            if st.get("hint"):
                secs += (f'<h3>提示</h3>'
                         f'<div class="desc md-body">{core.md_render(st["hint"])}</div>')
            if not secs:
                secs = '<p class="meta">题目暂无描述</p>'
            tl = cfg.get("time_limit", 1000)
            ml = cfg.get("memory_limit", 256 * core.MB)
            info = (f'<p class="meta" style="margin:4px 0 12px">{self.diff_badge(meta.get("difficulty"))} '
                    f'{self.tag_badges(meta.get("tags", ""), empty="")} '
                    f'· 时间限制 {tl} ms · 内存限制 {ml // (1024 * 1024)} MiB</p>')
            opts = "".join(f'<option value="{k}">{v["name"]}</option>' for k, v in core.LANGS.items())
            body = f"""<div class="tabs"><a class="tab" href="/problem/{pid}{icq}">题目</a>
<a class="tab" href="/problem/{pid}?tab=submit{icq2}">提交</a><a class="tab sel" href="/ide/{pid}{icq}">半屏 IDE</a></div>
<div class="ide-split">
<div class="ide-left"><h2>{pid}. {esc(meta.get('title', ''))}
<a href="#ideTest" class="meta" style="float:right;font-size:12px;font-weight:400">↓ 快捷自测</a></h2>
{info}{secs}
<hr style="border:0;border-top:1px solid #eceff1;margin:18px 0">
<div id="ideTest"><h3>快捷自测</h3><label>输入数据</label><textarea id="testInput" rows="5">{esc(s_in)}</textarea>
<button class="btn blue" id="runBtn" style="margin-top:8px">运行自测</button>
<pre id="runOutput" style="margin-top:8px">点击"运行自测"查看输出（不写入提交记录）</pre></div></div>
<div class="ide-right"><div class="row"><div><label>语言</label><select id="lang">{opts}</select></div>
<div style="display:flex;align-items:end"><button class="btn" id="submitBtn" style="width:100%">提交评测</button></div></div>
<label>代码</label><textarea id="code"></textarea>
<input type="hidden" id="pid" value="{pid}">
<input type="hidden" id="contestId" value="{ide_cid}"></div></div>"""
            head, script = cm_page_assets("""<script>
var editor = ojCMInit(document.getElementById('code'), {mode:'text/x-c++src'});
var langSel = document.getElementById('lang');
if(langSel && editor){
  editor.ojSetLang(langSel.value);
  langSel.addEventListener('change', function(){ editor.ojSetLang(langSel.value); });
}
function getCode(){ return editor ? editor.getValue() : document.getElementById('code').value; }
document.getElementById('runBtn').onclick=function(){
  var data=new URLSearchParams({code:getCode(),lang:document.getElementById('lang').value,
    input:document.getElementById('testInput').value});
  fetch('/api/run',{method:'POST',body:data}).then(r=>r.json()).then(j=>{
    document.getElementById('runOutput').textContent=j.output||('错误: '+(j.error||''));
  });
};
document.getElementById('submitBtn').onclick=function(btn){
  /* 用真实表单提交：成功后浏览器会跟随服务器 303 跳到 /result/<sid>（对应提交记录），
     失败（提交过快/无数据/评测暂停）也会直接显示原因，不会静默留在 IDE。 */
  var f=document.createElement('form');
  f.method='post'; f.action='/submit';
  function hid(n,v){ var i=document.createElement('input'); i.type='hidden'; i.name=n; i.value=v; f.appendChild(i); }
  var lang=document.getElementById('lang').value;
  hid('code',getCode()); hid('lang',lang); hid('language',lang);
  hid('problem_id',document.getElementById('pid').value);
  hid('contest_id',document.getElementById('contestId').value);
  document.body.appendChild(f);
  this.disabled=true; this.textContent='提交中…';
  f.submit();
};
</script>""")
            conn.close()
            return self.send(200, page("IDE", body, user, "", head, script,
                                       rail=False, body_class="ide-page"))

        if path == "/submit":
            pid = self.params().get("problem_id", "")
            rows = c.execute("SELECT id,title,domain,owner_uid FROM problems ORDER BY id").fetchall()
            opts = "".join(f'<option value="{r["id"]}" {"selected" if str(r["id"])==str(pid) else ""}>{r["id"]}. {esc(r["title"])}</option>'
                           for r in rows if core.can_see_row(user, r, "problem"))
            langs = "".join(f'<option value="{k}">{v["name"]}</option>' for k, v in core.LANGS.items())
            body = f"""<div class="tabs"><a class="tab sel" href="/submit">提交代码</a>
<a class="tab" href="/submissions">我的提交</a></div>
<div class="card" style="max-width:820px"><h1>提交代码</h1>
<form method="post" action="/submit"><div class="row"><div><label>题目</label><select name="problem_id">{opts}</select></div>
<div><label>语言</label><select name="language">{langs}</select></div></div>
<label>代码</label><textarea id="code" name="code" rows="18" placeholder="粘贴代码，或使用半屏 IDE..."></textarea>
<div style="margin-top:14px"><button class="btn" type="submit">提交评测</button></div></form></div>"""
            conn.close()
            cm_head, cm_script = cm_submit_assets()
            return self.send(200, page("提交", body, user, "submit", cm_head, cm_script))

        if path == "/contests":
            q = self.params().get("q", "").strip()
            if q:
                kw = "%" + q + "%"
                rows = c.execute("""SELECT ct.*,u.nickname FROM contests ct JOIN users u ON ct.owner_uid=u.uid
                    WHERE ct.title LIKE ? OR ct.description LIKE ? OR CAST(ct.id AS TEXT) LIKE ?
                    ORDER BY ct.id DESC""", (kw, kw, kw)).fetchall()
            else:
                rows = c.execute("SELECT ct.*,u.nickname FROM contests ct JOIN users u ON ct.owner_uid=u.uid ORDER BY ct.id DESC").fetchall()
            rows = [r for r in rows if core.can_see_row(user, r, "contest")]
            is_admin = core.has_perm(user, "problem")
            rows, pager = self.paginate(rows)
            cards = ""
            for r in rows:
                now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                state = "进行中" if r["start_time"] <= now <= r["end_time"] else ("未开始" if now < r["start_time"] else "已结束")
                dom = self.domain_badge(r["domain"]) if is_admin else ""
                rated_tag = ('<span class="tag" style="background:#fff3e0;color:#b26a00">计入 Rating</span>'
                             if core._rg(r, "rated", 0) else "")
                cards += f"""<div class="card"><h2><a href="/contest/{r['id']}">{esc(r['title'])}</a>{self.rule_badge(r)}{dom}{rated_tag}<span class="tag">{state}</span></h2>
<p class="meta">{esc(r['start_time'])} ~ {esc(r['end_time'])} · 举办者 {self.shown(r, 'nickname', 'owner_uid')}</p>
<div class="desc">{core.md_render(r['description'])}</div></div>"""
            body = f"""<div class="tabs"><a class="tab sel" href="/contests">比赛列表</a>
{('<a class="tab" href="/create_contest">+ 创建比赛</a>' if user else '')}</div>
<div class="card"><form method="get" action="/contests" class="row" style="align-items:end">
<div style="flex:3"><label>搜索（编号 / 名称 / 描述）</label><input name="q" value="{esc(q)}" placeholder="如：练习赛"></div>
<div style="flex:0 0 auto"><button class="btn" type="submit">搜索</button><a href="/contests" class="btn grey">重置</a></div></form></div>
{('<div class="quota">已创建 ' + str(c.execute('SELECT COUNT(*) FROM contests WHERE owner_uid=?',(user['uid'],)).fetchone()[0]) + ' 场比赛 · 无数量限制；普通用户新建比赛默认隐藏，可通过「申请比赛」工单申请公开</div>') if user else ''}
{cards or '<div class="card">暂无比赛</div>'}{pager}"""
            conn.close()
            return self.send(200, page("比赛", body, user, "contests"))

        m = re.fullmatch(r"/contest/(\d+)/edit", path)
        if m:
            cid = int(m.group(1))
            if self.need_login(user):
                conn.close()
                return
            ct = c.execute("SELECT * FROM contests WHERE id=?", (cid,)).fetchone()
            if not ct:
                conn.close()
                return self.send(404, page("404", "<div class='card'>比赛不存在</div>", user))
            if not core.has_perm(user, "contest") and user["uid"] != ct["owner_uid"]:
                conn.close()
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1><p>只能编辑自己创建的比赛</p></div>", user))
            if not self.visible(user, "contest", cid):
                conn.close()
                return self.hidden_404(user, "比赛")
            is_admin = core.has_perm(user, "contest")
            dom_field = self.domain_select(ct["domain"]) if is_admin else ""
            s = core.contest_settings(ct)
            chosen = s["pids"]
            plist, score_rows = "", ""
            for pid in chosen:
                pp = c.execute("SELECT id,title,tags,difficulty,domain,owner_uid FROM problems WHERE id=?", (pid,)).fetchone()
                if not pp or not core.can_see_row(user, pp, "problem"):
                    continue
                remove_btn = (f'<form class="inline" method="post" action="/contest/{cid}/remove_problem" '
                              f'onsubmit="return confirm(\'移除赛题 #{pid}？\')">'
                              f'<input type="hidden" name="problem_id" value="{pid}">'
                              '<button class="btn red sm" type="submit">移除</button></form>')
                full = s["scores"].get(pid, 100)
                plist += f"""<tr><td>{pp['id']}</td><td><a href="/problem/{pp['id']}?contest={cid}">{esc(pp['title'])}</a></td>
<td>{self.tag_badges(pp['tags'])}</td><td>{self.diff_badge(pp['difficulty'])}</td><td>{full}</td><td>{remove_btn}</td></tr>"""
                score_rows += f"""<tr><td>{pid}</td><td>{esc(pp['title'])}</td>
<td style="width:130px"><input name="score_{pid}" type="number" min="0" max="100000" value="{full}"></td></tr>"""
            score_block = ""
            if score_rows:
                score_block = (f'<div data-rules="ioi oi leduo atcoder codeforces ioi_strict">'
                               f'<h3 style="margin-top:18px">每题满分</h3>'
                               f'<p class="meta">工单要求「每道题满分需输入（ICPC 除外）」。'
                               f'评测按百分制折算到这里的满分；留空或不合法按 100 分。</p>'
                               f'<table class="score-table"><tr><th>题号</th><th>题目</th><th>满分</th></tr>'
                               f'{score_rows}</table></div>')
            limit_txt = ("管理权限不限赛题数" if is_admin else
                         f"普通用户最多 {MAX_CONTEST_PROBLEMS} 道（当前 {len(chosen)}/{MAX_CONTEST_PROBLEMS}）")
            body = f"""<h1>编辑比赛 #{cid}</h1>
<div class="card"><form method="post" action="/contest/{cid}/edit">
<label>比赛名称</label><input name="title" value="{esc(ct['title'])}" required>
<label>描述（支持 Markdown）</label><textarea name="description" rows="4">{esc(ct['description'])}</textarea>
<div class="row"><div><label>开始时间</label><input name="start_time" value="{esc(ct['start_time'])}"></div>
<div><label>结束时间</label><input name="end_time" value="{esc(ct['end_time'])}"></div></div>
{dom_field}
{self.rule_select(s["rule"])}{self.rule_settings_form(ct)}
{score_block}
<div style="margin-top:14px"><button class="btn" type="submit">保存比赛设置</button>
<a class="btn grey" href="/contest/{cid}">返回比赛</a></div></form></div>
<div class="card"><h2>赛题管理</h2><p class="meta">{limit_txt} · 添加时只需输入题号；满分在上方表单中设置</p>
<form method="post" action="/contest/{cid}/add_problem" class="row" style="align-items:end">
<div style="flex:3"><label>添加赛题（题号）</label><input name="problem_id" type="number" min="1" required placeholder="如 4"></div>
<div style="flex:0 0 auto"><button class="btn" type="submit">添加赛题</button></div></form>
<table style="margin-top:12px"><tr><th>编号</th><th>题目</th><th>标签</th><th>难度</th><th>满分</th><th>操作</th></tr>
{plist or '<tr><td colspan="6">暂无赛题</td></tr>'}</table></div>"""
            conn.close()
            return self.send(200, page("编辑比赛", body, user, "contests"))

        m = re.fullmatch(r"/contest/(\d+)/submissions", path)
        if m:
            cid = int(m.group(1))
            if not self.visible(user, "contest", cid):
                conn.close()
                return self.hidden_404(user, "比赛")
            ctrow = c.execute("SELECT * FROM contests WHERE id=?", (cid,)).fetchone()
            rows = c.execute("""SELECT s.*,p.title FROM submissions s LEFT JOIN problems p ON s.problem_id=p.id
                WHERE s.contest_id=? ORDER BY s.id DESC""", (cid,)).fetchall()
            rows, pager = self.paginate(rows)
            trs = ""
            for r in rows:
                st_html, score_txt = self.score_cell_text(ctrow, r, user, c)
                trs += f"""<tr><td><a href="/result/{r['id']}">#{r['id']}</a></td><td>{self.shown(r)}</td>
<td><a href="/problem/{r['problem_id']}">{esc(r['title'] or r['problem_id'])}</a></td>
<td>{st_html}</td><td>{esc(score_txt)}</td><td class="meta">{r['created_at']}</td>
<td><button class="btn grey sm" type="button" onclick="ojCopyUrl('/result/{r['id']}/code', this)">复制</button></td></tr>"""
            head = (self.rule_box(ctrow) +
                    ('<div class="warnbox">该赛制在比赛进行中不公开分数，赛后统一公布。</div>'
                     if ctrow is not None and not core.contest_score_visible(ctrow, user) else ''))
            body = f"""<h1>本赛提交记录</h1>{head}
<div class="card"><a href="/contest/{cid}" class="btn grey">← 返回比赛</a></div>
<div class="card"><table><tr><th>ID</th><th>用户</th><th>题目</th><th>结果</th><th>得分</th><th>时间</th><th>代码</th></tr>
{trs or '<tr><td colspan="7">暂无提交</td></tr>'}</table>{pager}</div>"""
            conn.close()
            return self.send(200, page("本赛记录", body, user, "contests"))

        m = re.fullmatch(r"/contest/(\d+)", path)
        if m:
            cid = int(m.group(1))
            ct = c.execute("SELECT ct.*,u.nickname FROM contests ct JOIN users u ON ct.owner_uid=u.uid WHERE ct.id=?", (cid,)).fetchone()
            if not ct:
                conn.close()
                return self.send(404, page("404", "<div class='card'>比赛不存在</div>", user))
            if not core.can_see_row(user, ct, "contest"):
                conn.close()
                return self.hidden_404(user, "比赛")
            dom_badge = self.domain_badge(ct["domain"]) if core.has_perm(user, "contest") else ""
            can_edit = bool(user and (core.has_perm(user, "contest") or user["uid"] == ct["owner_uid"]))
            can_manage = core.has_perm(user, "contest")
            owner_tools = ""
            if can_edit:
                owner_tools = f"""<div class="btnline" style="margin-top:12px">
<a class="btn blue sm" href="/contest/{cid}/edit">编辑比赛</a>
<a class="btn orange sm" href="/contest/{cid}/submissions">本赛记录</a>
<form class="inline" method="post" action="/contest/{cid}/delete" onsubmit="return confirm('删除比赛《{esc(ct['title'])}》？该操作不可恢复。')">
<button class="btn red sm" type="submit">删除比赛</button></form></div>"""
            cs = core.contest_settings(ct)
            hack_on = bool(cs["hack_enabled"])
            allowed_tabs = ("desc", "problems", "rank", "hack", "vp") if hack_on else ("desc", "problems", "rank", "vp")
            q = self.params()
            tab = q.get("tab", "desc")
            flash = ""
            if q.get("msg"):
                flash = f'<div class="okbox">{esc(q["msg"])}</div>'
            if q.get("err"):
                flash += f'<div class="err">{esc(q["err"])}</div>'
            if tab not in allowed_tabs:
                tab = "desc"
            hack_sel = "sel" if tab == "hack" else ""
            hack_tab = (f'<a class="tab {hack_sel}" '
                        f'href="/contest/{cid}?tab=hack">Hack</a>') if hack_on else ""
            tabs = f"""<div class="tabs">
<a class="tab {'sel' if tab=='desc' else ''}" href="/contest/{cid}?tab=desc">比赛描述</a>
<a class="tab {'sel' if tab=='problems' else ''}" href="/contest/{cid}?tab=problems">题目列表</a>
<a class="tab {'sel' if tab=='rank' else ''}" href="/contest/{cid}?tab=rank">排行榜</a>
<a class="tab {'sel' if tab=='vp' else ''}" href="/contest/{cid}?tab=vp">VP</a>{hack_tab}</div>
{self.rule_box(ct)}"""
            if tab == "problems":
                rows_html = ""
                show_full = cs["rule"] != "icpc"
                for pid in cs["pids"]:
                    pp = c.execute("SELECT id,title,tags,difficulty,domain,owner_uid FROM problems WHERE id=?", (pid,)).fetchone()
                    if not pp or not core.can_see_row(user, pp, "problem"):
                        continue
                    remove_btn = ""
                    if can_manage:
                        remove_btn = (f'<form class="inline" method="post" action="/contest/{cid}/remove_problem" '
                                      f'onsubmit="return confirm(\'从比赛中移除题目 #{pid}？\')">'
                                      f'<input type="hidden" name="problem_id" value="{pid}">'
                                      '<input type="hidden" name="back" value="detail">'
                                      '<button class="btn red sm" type="submit">移除</button></form>')
                    full_td = f'<td>{cs["scores"].get(pid, 100)}</td>' if show_full else ""
                    rows_html += f"""<tr><td>{pp['id']}</td><td><a href="/problem/{pp['id']}?contest={cid}">{esc(pp['title'])}</a></td>
<td>{self.tag_badges(pp['tags'])}</td><td>{self.diff_badge(pp['difficulty'])}</td>{full_td}<td>{remove_btn}</td></tr>"""
                op_th = "<th>操作</th>" if can_manage else ""
                full_th = "<th>满分</th>" if show_full else ""
                ncols = 4 + (1 if show_full else 0) + (1 if can_manage else 0)
                empty_row = f'<tr><td colspan="{ncols}">暂无赛题</td></tr>'
                panel = f"""<div class="card"><h2>赛题列表</h2><table>
<tr><th>编号</th><th>题目</th><th>标签</th><th>难度</th>{full_th}{op_th}</tr>{rows_html or empty_row}</table></div>"""
            elif tab == "rank":
                rate_box = ""
                if cs["rated"]:
                    if cs["rating_done"]:
                        rate_box = ('<div class="okbox">本场 Rating 已自动结算完成，'
                                    '参赛者的 Rating 变化已写入个人主页。</div>')
                    else:
                        rate_box = ('<div class="warnbox">本场计入 Rating，比赛结束后系统会'
                                    '自动结算，无需举办者审批或点击。</div>')
                panel = f"""<div class="card"><h2>排行榜</h2>{rate_box}{self._rank_html(c, cid, ct, user)}</div>"""
            elif tab == "vp":
                panel = (self._vp_panel(c, cid, ct, user)
                         + f'<div class="card"><h2>VP 榜单</h2>'
                           f'{self._rank_html(c, cid, ct, user, vp_mode=True)}</div>')
            elif tab == "hack":
                panel = self._hack_panel(c, cid, ct, user)
            else:
                panel = f"""<div class="card"><h2>比赛描述</h2><div class="desc">{core.md_render(ct['description'])}</div></div>"""
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            state = ("进行中" if ct["start_time"] <= now_str <= ct["end_time"] else
                     ("未开始" if now_str < ct["start_time"] else "已结束"))
            n_prob = 0
            for pid in [x.strip() for x in ct["problem_ids"].split(",") if x.strip()]:
                pp = c.execute("SELECT domain FROM problems WHERE id=?", (pid,)).fetchone()
                if pp and core.can_see_row(user, pp, "problem"):
                    n_prob += 1
            n_sub = c.execute("SELECT COUNT(*) FROM submissions WHERE contest_id=?", (cid,)).fetchone()[0]
            top = f"""<div class="card page-head"><div><h1>{esc(ct['title'])} {self.rule_badge(ct)}{dom_badge}</h1>
<p class="meta">{esc(ct['start_time'])} ~ {esc(ct['end_time'])} · {self.shown(ct, 'nickname', 'owner_uid')}</p>{owner_tools}</div>
<div class="head-stats"><div><b>{state}</b>状态</div><div><b>{n_prob}</b>赛题</div><div><b>{n_sub}</b>提交</div></div></div>"""
            hack_link = f'<a href="/contest/{cid}?tab=hack">Hack</a>' if hack_on else ""
            hack_info = '<dt>Hack</dt><dd>' + ('启用' if hack_on else '未启用') + '</dd>'
            rating_info = ('<dt>Rating</dt><dd>' +
                           ('已自动结算' if cs["rating_done"] else
                            ('计入，赛后自动结算' if cs["rated"] else '不计入')) +
                           '</dd>')
            connx = c.connection
            my_vp = core.active_vp(connx, cid, user["uid"]) if user else None
            vp_info = ""
            if my_vp:
                vp_info = f'<div class="vpbox" style="margin-top:12px">VP 进行中，截止 {esc(my_vp["end_at"])}。' \
                          f'<a href="/contest/{cid}?tab=vp">查看 VP 榜单 →</a></div>'
            side = f"""<aside class="detail-side">
<div class="card"><h3>比赛信息</h3><dl class="info-list">
<dt>比赛编号</dt><dd>{cid}</dd><dt>赛制</dt><dd>{esc(core.RULE_LABELS[cs['rule']])}</dd><dt>状态</dt><dd>{state}</dd>
<dt>开始时间</dt><dd class="meta">{esc(ct['start_time'])}</dd>
<dt>结束时间</dt><dd class="meta">{esc(ct['end_time'])}</dd>
<dt>举办者</dt><dd>{self.shown(ct, 'nickname', 'owner_uid')}</dd><dt>赛题数</dt><dd>{n_prob}</dd>
{hack_info}{rating_info}</dl>{vp_info}</div>
<div class="card"><h3>快捷入口</h3><div class="side-links">
<a href="/contest/{cid}?tab=desc">比赛描述</a><a href="/contest/{cid}?tab=problems">题目列表</a>
<a href="/contest/{cid}?tab=rank">排行榜</a><a href="/contest/{cid}?tab=vp">VP 虚拟参赛</a>{hack_link}
<a href="/contest/{cid}/submissions">本赛记录</a></div></div></aside>"""
            body = tabs + flash + top + f'<div class="detail-grid"><div class="detail-main">{panel}</div>{side}</div>'
            conn.close()
            return self.send(200, page(ct["title"], body, user, "contests"))

        m = re.fullmatch(r"/problem/(\d+)/solutions", path)
        if m:
            pid = int(m.group(1))
            if not self.visible(user, "problem", pid):
                conn.close()
                return self.hidden_404(user, "题目")
            sq = self.params()
            sol_cid = int(sq.get("contest", 0) or 0)
            blocked, reason = core.contest_solution_block(conn, pid, user, sol_cid)
            if blocked:
                back = f"/problem/{pid}" + (f"?contest={sol_cid}" if sol_cid else "")
                conn.close()
                return self.send(200, page("题解暂不可用",
                    f"<h1>题解暂不可用</h1><div class='warnbox'>{esc(reason)}</div>"
                    f"<div class='card'><a href='{back}'>返回题目</a>"
                    f" · <a href='/contest/{sol_cid}'>返回比赛</a></div>", user, "problems"))
            allow_sol = core.problem_allow_solution(pid)
            rows = core.list_solutions(pid, viewer=user)
            total = len(rows)
            rows, pager = self.paginate(rows, per_page=20)
            items = ""
            for a in rows:
                stat = core.article_audit_state(a)
                badge = ""
                if stat != "approved":
                    badge = (f'<span class="tstat {core.ticket_status_badge("closed")}">'
                             f'{esc(core.AUDIT_LABELS.get(stat, stat))}·尚未推荐展示</span> ')
                items += f"""<div class="card"><h2><a href="/article/{a['id']}">{esc(a['title'])}</a></h2>
<p class="meta">{badge}<a href="/user/{a['uid']}">{self.shown(a)}</a> · {a['views']} 次浏览 · {esc(a['created_at'])}</p>
<div class="desc">{core.md_render(a['content'][:400])}</div></div>"""
            body = f"""<div class="tabs"><a class="tab" href="/problem/{pid}">题目</a>
<a class="tab sel" href="/problem/{pid}/solutions">查看题解</a>
<a class="tab" href="/problem/{pid}/submissions">本题记录</a>
{(f'<a class="tab" href="/articles/new?problem_id={pid}">+ 写题解</a>' if (user and allow_sol) else
  ('<span class="tab" style="opacity:.45;cursor:not-allowed" title="该题未开放题解通道">题解通道已关闭</span>' if user else ''))}</div>
<div class="card"><h1>题目 #{pid} 的题解</h1><p class="meta">按人气排序，共 {total} 篇。
题解发布后默认不展示，作者点「申请审核」提交工单、管理员通过后才会出现在这里。</p></div>
{items or '<div class="card">暂无题解，欢迎来写第一篇。</div>'}{pager}"""
            conn.close()
            return self.send(200, page("查看题解", body, user, "problems"))

        if path == "/submissions":
            q = self.params()
            uid = q.get("uid", "").strip()
            prob = q.get("problem_id", "").strip()
            status = q.get("status", "").strip()
            conds, vals = [], []
            if uid:
                conds.append("s.uid=?"); vals.append(uid)
            if prob:
                conds.append("s.problem_id=?"); vals.append(prob)
            if status:
                conds.append("s.status=?"); vals.append(status)
            where = (" WHERE " + " AND ".join(conds)) if conds else ""
            rows = [r for r in c.execute(f"""SELECT s.*,p.title,p.domain,p.owner_uid AS owner_uid FROM submissions s LEFT JOIN problems p ON s.problem_id=p.id
                {where} ORDER BY s.id DESC""", vals).fetchall()
                if core.can_see_row(user, r, "problem")]
            rows, pager = self.paginate(rows)
            trs = ""
            for r in rows:
                st = r["status"]
                st_html, score_txt = self.score_cell_text(None, r, user, c)
                trs += f"""<tr><td>{r['id']}</td><td><a href="/result/{r['id']}">#{r['id']}</a></td>
<td>{self.shown(r)} <span class="meta">UID {r['uid']}</span></td>
<td><a href="/submissions?problem_id={r['problem_id']}">{esc(r['title'] or r['problem_id'])}</a></td>
<td>{esc(core.LANGS.get(r['language'],{}).get('name',r['language']))}</td>
<td><a href="/submissions?status={st}">{st_html}</a></td><td>{esc(score_txt)}</td><td>{r['runtime']}ms</td>
<td class="meta">{r['created_at']}</td>
<td><button class="btn grey sm" type="button" onclick="ojCopyUrl('/result/{r['id']}/code', this)">复制</button></td></tr>"""
            st_opts = "".join(f'<option value="{s}" {"selected" if s==status else ""}>{s or "全部"}</option>'
                              for s in ["", "AC", "WA", "TLE", "OLE", "MLE", "CE", "RE", "PENDING"])
            body = f"""<h1>提交记录</h1>
<div class="card"><form method="get" action="/submissions" class="row" style="align-items:end">
<div><label>UID</label><input name="uid" value="{esc(uid)}" placeholder="用户 UID"></div>
<div><label>题目编号</label><input name="problem_id" value="{esc(prob)}" placeholder="如 1"></div>
<div><label>结果</label><select name="status">{st_opts}</select></div>
<div style="flex:0 0 auto"><button class="btn" type="submit">搜索</button>
<a href="/submissions" class="btn grey">重置</a></div></form></div>
<div class="card"><table>
<tr><th>ID</th><th>结果</th><th>用户</th><th>题目</th><th>语言</th><th>状态</th><th>得分</th><th>耗时</th><th>时间</th><th>代码</th></tr>
{trs or '<tr><td colspan="10">暂无提交</td></tr>'}</table>{pager}</div>"""
            conn.close()
            return self.send(200, page("提交记录", body, user, "submissions"))

        if path.startswith("/problem/") and path.endswith("/submissions"):
            pid = int(path.split("/")[2])
            if not self.visible(user, "problem", pid):
                conn.close()
                return self.hidden_404(user, "题目")
            rows = c.execute("""SELECT s.*,p.title FROM submissions s LEFT JOIN problems p ON s.problem_id=p.id
                WHERE s.problem_id=? ORDER BY s.id DESC""", (pid,)).fetchall()
            rows, pager = self.paginate(rows)
            trs = ""
            for r in rows:
                st_html, score_txt = self.score_cell_text(None, r, user, c)
                trs += f"""<tr><td><a href="/result/{r['id']}">#{r['id']}</a></td><td>{self.shown(r)}</td>
<td>{st_html}</td><td>{esc(score_txt)}</td><td class="meta">{r['created_at']}</td>
<td><button class="btn grey sm" type="button" onclick="ojCopyUrl('/result/{r['id']}/code', this)">复制</button></td></tr>"""
            body = f"""<h1>本题提交记录</h1>
<div class="card"><a href="/submissions?problem_id={pid}" class="btn blue">在全部记录中筛选本题 →</a></div>
<div class="card"><table>
<tr><th>ID</th><th>用户</th><th>状态</th><th>得分</th><th>时间</th><th>代码</th></tr>{trs or '<tr><td colspan="6">暂无提交</td></tr>'}</table>{pager}</div>"""
            conn.close()
            return self.send(200, page("本题记录", body, user, "problems"))

        m = re.fullmatch(r"/result/(\d+)/code", path)
        if m:
            sid = int(m.group(1))
            s = c.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
            conn.close()
            if not s or not self.visible(user, "problem", s["problem_id"]):
                return self.send(404, "not found", "text/plain; charset=utf-8")
            text = core.read_submission_code(s) or ""
            return self.send(200, text, "text/plain; charset=utf-8")

        if path.startswith("/result/"):
            sid = int(path.split("/")[-1])
            s = c.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
            if not s:
                conn.close()
                return self.send(404, page("404", "<div class='card'>记录不存在</div>", user))
            if not self.visible(user, "problem", s["problem_id"]):
                conn.close()
                return self.hidden_404(user, "记录")
            st = s["status"]
            ctrow = None
            if s["contest_id"]:
                ctrow = c.execute("SELECT * FROM contests WHERE id=?", (s["contest_id"],)).fetchone()
            if ctrow is not None:
                st_html, score_txt = self.score_cell_text(ctrow, s, user, c)
                cs = core.contest_settings(ctrow)
                hide_detail = (not core.contest_score_visible(ctrow, user)) or cs["rule"] == "icpc"
            else:
                st_html, score_txt = self.st_badge(st), str(s["score"])
                hide_detail = False
            if hide_detail:
                detail_html = ('<div class="warnbox">该赛制在比赛进行中不公开分数与测试点详情，'
                               '赛后统一公布。</div>' if ctrow is not None and
                               not core.contest_score_visible(ctrow, user) else '')
            else:
                try:
                    detail = json.loads(s["detail"]) if s["detail"].startswith("{") else {"text": s["detail"]}
                except Exception:
                    detail = {"text": s["detail"]}
                detail_html = ""
                for r in detail.get("results", []):
                    extra = ""
                    if r.get("got") is not None:
                        line, col, exp_s, got_s = _first_diff(r.get("expected", ""), r.get("got", ""))
                        extra = (f"<p class='meta'>第 {line} 行第 {col} 列：期望 <code>{esc(exp_s)}</code>，"
                                 f"实际 <code>{esc(got_s)}</code></p>")
                    if r.get("stderr"):
                        extra += ("<p class='meta'>运行时错误信息：</p>"
                                  f"<pre class='errout'>{esc(r['stderr'])}</pre>")
                    detail_html += f"""<h3>测试点 {r['case']} · <span class="st {r['status']}">{esc(core.status_text(r['status']))}</span> · {r.get('score',0)}分 · {r.get('runtime',0)}ms</h3>{extra}"""
                if detail.get("text"):
                    detail_html += f"<pre>{esc(detail['text'])}</pre>"
            # 从用户文件夹读取代码
            code_text = ""
            ud = core.USERS_DIR / f"{s['uid']}_{s['username']}" / "submissions" / str(sid)
            if ud.exists():
                for f in ud.glob("code.*"):
                    code_text = f.read_text(encoding="utf-8", errors="replace")
                    break
            rejudge_btn = ""
            if core.has_perm(user, "submit"):
                rejudge_btn = f"""<form class="inline" method="post" action="/admin/rejudge_one"
                onsubmit="return confirm('用当前题目数据重测这条提交？')">
<input type="hidden" name="sid" value="{s['id']}">
<button class="btn orange sm" type="submit">重测此提交</button></form>"""
            lock_btn = ""
            if (ctrow is not None and core.contest_settings(ctrow)["hack_enabled"]
                    and s["status"] == "AC" and user and not int(s["vp"] or 0)
                    and (user["uid"] == s["uid"] or core.has_perm(user, "contest"))):
                if int(s["locked"] or 0):
                    lock_btn = '<span class="rule-badge">已锁题 · 可被 Hack</span>'
                else:
                    lock_btn = ('<form class="inline" method="post" action="/result/'
                                + str(s["id"]) + '/lock">'
                                '<button class="btn blue sm" type="submit" onclick="return confirm(\''
                                '锁定后本题在本赛不能再提交，且开放给他人 Hack。确定？'
                                '\')">锁定此提交（锁题）</button></form>')
            hacked_note = ('<span class="tag hard">已被 Hack 成功 · 成绩作废</span>'
                           if int(s["hacked"] or 0) else '')
            contest_note = (f' · 比赛 <a href="/contest/{s["contest_id"]}?tab=rank">'
                            f'#{s["contest_id"]}</a>' if s["contest_id"] else '')
            if int(s["vp"] or 0):
                contest_note += ' <span class="vp-tag">VP</span> <span class="meta">（虚拟参赛，不计入正式成绩）</span>'
            body = f"""<h1>评测结果 #{s['id']} {rejudge_btn}{lock_btn}</h1>
<div class="card"><h2>{st_html} · 得分 {esc(score_txt)} · 耗时 {s['runtime']}ms {hacked_note}</h2>
<p class="meta">{self.shown(s)} · {s['created_at']} · 题目 <a href="/problem/{s['problem_id']}">#{s['problem_id']}</a>{contest_note}</p>{detail_html}</div>
<div class="card"><div class="card-head"><h3>提交的代码</h3>
<button class="btn grey sm" type="button" onclick="ojCopyUrl('/result/{s['id']}/code', this)">复制代码</button></div>
<pre class="code-view">{esc(code_text)}</pre></div>"""
            conn.close()
            return self.send(200, page("评测结果", body, user, "submissions"))

        m = re.fullmatch(r"/user/(\d+)", path)
        if m:
            uid = int(m.group(1))
            u = core.get_user(uid)
            if not u:
                conn.close()
                return self.send(404, page("404", "<div class='card'>用户不存在</div>", user))
            q = self.params()
            tab = q.get("tab", "home")
            mine = c.execute("SELECT COUNT(*) FROM submissions WHERE uid=?", (uid,)).fetchone()[0]
            ac = c.execute("SELECT COUNT(*) FROM submissions WHERE uid=? AND status='AC'", (uid,)).fetchone()[0]
            np = c.execute("SELECT COUNT(*) FROM problems WHERE owner_uid=?", (uid,)).fetchone()[0]
            nc = c.execute("SELECT COUNT(*) FROM contests WHERE owner_uid=?", (uid,)).fetchone()[0]
            banned_txt = ""
            if u.get("is_banned"):
                banned_txt = ("<p class='banned'>该账号已封禁，站内署名对普通用户显示为「封禁用户」。</p>"
                              "<p class='meta'>注销/封禁不会删除任何信息：文章、讨论、提交记录、个人主页均完整保留，"
                              "UID 永久保留不复用；管理员可随时解封，解封后署名自动恢复。</p>")
            is_self = bool(user and user["uid"] == uid)
            can_see_private = bool(is_self or core.has_perm(user, "user"))
            tabs = f"""<div class="tabs">
<a class="tab {'sel' if tab not in ('practice','articles','rating','guzhi') else ''}" href="/user/{uid}?tab=home">主页</a>
<a class="tab {'sel' if tab=='practice' else ''}" href="/user/{uid}?tab=practice">练习</a>
<a class="tab {'sel' if tab=='articles' else ''}" href="/user/{uid}?tab=articles">专栏</a>
<a class="tab {'sel' if tab=='rating' else ''}" href="/user/{uid}?tab=rating">Rating</a>
<a class="tab {'sel' if tab=='guzhi' else ''}" href="/user/{uid}?tab=guzhi">估值</a></div>"""
            history = core.list_rating_history(uid, 100)
            gz = core.ensure_guzhi(uid) or {"total": 0, "items": {},
                                            "level": core.guzhi_level(0), "updated_at": ""}
            credit = int(u.get("credit") if u.get("credit") is not None else 100)
            credit_cls = "credit-low" if credit < 100 else "credit-num"
            cheater = bool(u.get("is_cheater"))
            cheat_txt = ""
            if cheater:
                cheat_txt = (f'<p><span class="cheat-tag">作弊者 · 棕名</span> '
                             f'该账号因违规被处罚，信用分降至 <b class="credit-low">{credit}</b>/100，'
                             f'咕值中的基础信用项归零。原因：{esc(u.get("cheat_reason") or "未填写")}'
                             f' · {esc(u.get("cheated_at") or "")}。如有异议可通过工单申诉。</p>')
            header = f"""<div class="card"><h1>UID {u['uid']} · {self.shown(u)}</h1>
<p class="meta">注册于 {u['created_at']} · Rating {self.rating_badge(u.get('rating'))}
（最高 {u.get('rating_max') or 1500}） · 信用分 <b class="{credit_cls}">{credit}</b>/100 · 估值
<b class="{gz['level']['class']}">{gz['total']} · {gz['level']['name']}</b></p>
{banned_txt}{cheat_txt}<p>提交 {mine} 次 · AC {ac} 次 · 出题 {np} 道 · 办赛 {nc} 场 · 计分比赛 {len(history)} 场 · <a href="/submissions?uid={uid}">查看提交 →</a></p></div>"""
            if tab == "practice":
                from datetime import date, timedelta
                daily, passed = core.practice_stats(uid, 180)
                cells = ""
                start = date.today() - timedelta(days=179)
                for i in range(180):
                    d = start + timedelta(days=i)
                    n = daily.get(d.isoformat(), 0)
                    lvl = 0 if n == 0 else (1 if n == 1 else (2 if n <= 3 else (3 if n <= 6 else 4)))
                    cells += f'<div class="heat-cell heat-{lvl}" title="{d.isoformat()} · {n} 题"></div>'
                legend = '<span class="meta">少</span>' + "".join(
                    f'<span class="heat-cell heat-{i}" style="display:inline-block"></span>' for i in range(5)) + '<span class="meta">多</span>'
                heat = f"""<div class="card"><h2>近 180 天练习热力图</h2>
<div class="heat-grid">{cells}</div><div style="margin-top:6px">{legend}</div>
<p class="meta">共 {sum(daily.values())} 次通过（按天统计，公开）</p></div>"""
                passed_html = ""
                if can_see_private:
                    blocks = ""
                    for d in core.DIFFICULTIES:
                        items = passed.get(d, [])
                        if not items:
                            continue
                        links = " ".join(f'<a href="/problem/{p[0]}">{p[0]}</a>' for p in items)
                        blocks += f"<p>{self.diff_badge(d)} <b>{len(items)}</b> 题：{links}</p>"
                    passed_html = f"""<div class="card"><h2>已通过题目</h2>
{blocks or '<p class="meta">暂无通过记录</p>'}</div>"""
                body = tabs + header + heat + passed_html
            elif tab == "articles":
                arts = [a for a in core.list_articles(uid=uid, limit=50) if core.article_can_view(a, user)]
                arts_html = ""
                for a in arts:
                    label = core.ARTICLE_CATEGORY_LABELS.get(a["category"], a["category"])
                    arts_html += f"""<div class="post-item"><span class="tag">{esc(label)}</span>
<a class="post-title" href="/article/{a['id']}">{esc(a['title'])}</a>
<div class="meta">{esc(a['created_at'])}</div></div>"""
                body = tabs + header + f"""<div class="card"><h2>{self.shown(u)} 的专栏文章</h2>
{arts_html or '<p class="meta">暂无文章</p>'}
{('<div style="margin-top:12px"><a href="/articles/new" class="btn blue sm">+ 写文章</a></div>' if is_self else '')}</div>"""
            elif tab == "guzhi":
                gz_bars = ""
                for k, lab, desc in core.GUZHI_ITEMS:
                    v = int((gz.get("items") or {}).get(k, 0))
                    gz_bars += (f'<div class="gz-item"><div class="lab"><span><b>{esc(lab)}</b> '
                                f'<span class="gz-legend">{esc(desc)}</span></span>'
                                f'<span><b>{v}</b> / 100</span></div>'
                                f'<div class="gz-bar"><i style="width:{v}%"></i></div></div>')
                lv = gz["level"]
                body = tabs + header + f"""<div class="card"><h2>用户估值（咕值）</h2>
<div class="gz-total {lv['class']}">{gz['total']} <span class="gz-legend">/ 500 · {esc(lv['name'])}</span></div>
<p class="meta">用户名颜色由总分决定：<span class="gz-gray">灰名 0~99</span> ·
<span class="gz-blue">蓝名 100~119</span> · <span class="gz-green">绿名 120~169</span> ·
<span class="gz-orange">橙名 170~229</span> · <span class="gz-red">红名 230~500</span>；
被处罚的作弊者固定为 <span class="name-cheater">棕名</span>，拥有任一管理权限的用户固定为
<span class="name-admin">紫名</span>（优先于估值颜色）。
最近更新：{esc(gz.get('updated_at') or '—')}（正常情况下每周重算一次，访问本页或估值榜会自动刷新）。
<a href="/guzhi">查看全站估值榜 →</a></p></div>
<div class="card"><h3>分项明细</h3>{gz_bars}</div>"""
            elif tab == "rating":
                if history:
                    seq = [history[-1]["old_rating"]] + [h["new_rating"] for h in reversed(history)]
                    lo, hi = min(seq), max(seq)
                    span = max(1, hi - lo)
                    bars = "".join(
                        f'<i style="height:{max(8, int((v - lo) * 100 / span))}%" title="{v}"></i>'
                        for v in seq)
                    hrows = ""
                    for h in history:
                        cls = "rt-up" if h["delta"] > 0 else ("rt-down" if h["delta"] < 0 else "meta")
                        dtxt = ("+" + str(h["delta"])) if h["delta"] > 0 else str(h["delta"])
                        hrows += (f'<tr><td><a href="/contest/{h["contest_id"]}">{esc(h["contest_title"])}</a></td>'
                                  f'<td>#{h["rank"]}</td><td>{h["old_rating"]} → <b>{h["new_rating"]}</b></td>'
                                  f'<td class="{cls}">{dtxt}</td><td class="meta">{esc(h["created_at"])}</td></tr>')
                    body = tabs + header + f"""<div class="card"><h2>Rating 变化</h2>
<div class="rating-spark">{bars}</div>
<p class="meta">共 {len(history)} 场计分比赛 · 当前 {u.get('rating') or 1500} · 最高 {u.get('rating_max') or 1500}</p></div>
<div class="card"><table><tr><th>比赛</th><th>名次</th><th>Rating</th><th>变化</th><th>时间</th></tr>{hrows}</table></div>"""
                else:
                    body = tabs + header + ('<div class="card"><h2>Rating</h2>'
                                            '<p class="meta">还没有参加过计分比赛，参加一场计入 Rating 的比赛后就会出现在这里。</p></div>')
            else:
                text = (u.get("home_text") or "").strip() or f"{core.display_name(u['uid'], u['username'], user)} 到此一游"
                edit = ""
                if is_self and not u.get("is_banned"):
                    edit = f"""<div class="card"><h3>编辑主页</h3><form method="post" action="/user/{uid}/home">
<label>主页内容（支持 Markdown）</label>
<textarea name="home_text" rows="6" placeholder="支持 Markdown：标题、列表、链接、加粗、公式等">{esc(text)}</textarea>
<div style="margin-top:10px"><button class="btn" type="submit">保存</button></div></form></div>"""
                body = tabs + header + f"""<div class="card"><div class="post-body">{core.md_render(text)}</div></div>{edit}"""
            if is_self and not user.get("is_admin") and not u.get("is_banned"):
                body += """<div class="card"><h2>账号管理 · 申请注销</h2>
<div class="warnbox">注销需要提交工单，由管理员处理，提交后不会立即生效。注销只是封禁账号，<b>不会删除任何信息</b>：文章、讨论、提交记录、个人主页等全部保留，其他用户看到的署名统一变为「封禁用户」，UID 永久保留不复用。注销并非永久，管理员可随时解封恢复。</div>
<form method="post" action="/user/deactivate" onsubmit="return confirm('确定提交注销申请工单吗？')" style="max-width:520px">
<label>输入你的用户名以确认</label><input name="confirm_name" required placeholder="再次输入用户名">
<label>注销说明（选填，支持 Markdown）</label><textarea name="reason" rows="4" placeholder="可以说明注销原因，或留空"></textarea>
<div style="margin-top:12px"><button class="btn red" type="submit">提交注销申请工单</button></div></form></div>"""
            conn.close()
            return self.send(200, page("用户主页", body, user, ""))

        if path in ("/create_problem", "/create_contest"):
            if self.need_login(user):
                conn.close()
                return
            is_problem = path.endswith("problem")
            kind = "problem" if is_problem else "contest"
            ok, msg = core.quota_check(user["uid"], kind)
            if is_problem:
                n = c.execute("SELECT COUNT(*) FROM problems WHERE owner_uid=?", (user["uid"],)).fetchone()[0]
                quota = f"已创建 {n}/50 道题目"
                can_admin = core.has_perm(user, "problem")
                dom_field = self.domain_select("public") if can_admin else ""
                provider_field = ""
                if can_admin:
                    provider_opts = "".join(
                        f'<option value="{esc(r["username"])}">{esc(r["username"])}</option>'
                        for r in c.execute("SELECT username FROM users ORDER BY uid"))
                    provider_field = (f'<label>题目提供者（仅管理员可指定，留空则为你自己）</label>'
                                      f'<input name="provider" list="providerList" '
                                      f'placeholder="用户名或 UID，例如 CCF_NOI">'
                                      f'<datalist id="providerList">{provider_opts}</datalist>'
                                      f'<p class="meta" style="margin-top:4px">以指定用户的名义建题，不需要登录该账号；'
                                      f'题目会出现在该用户的「出题人」名下。</p>')
                body = f"""<h1>创建题目</h1><div class="quota">{quota}{' · 管理权限无限制' if can_admin else ''}</div>
<div class="card"><form method="post" action="/create_problem" enctype="multipart/form-data" data-big-upload>
<label>题目标题</label><input name="title" required>
{provider_field}{dom_field}
<div class="row"><div><label>难度</label><select name="difficulty">{"".join(f"<option>{d}</option>" for d in core.DIFFICULTIES)}</select></div>
<div><label>时间限制(ms)</label><input name="time_limit" type="number" value="1000"></div>
<div><label>空间限制(MiB)</label><input name="memory_limit" type="number" value="256"></div></div>
<label>标签（从预设标签库勾选，可在题库页「标签管理」增删）</label>
<div style="background:#f7f9fa;border-radius:6px;padding:12px">{self.tag_checkboxes("")}</div>
<label>计分方式</label><select name="scoring"><option value="average">均分（每题100分平分）</option><option value="custom">自定义（测试数据里指定）</option></select>
<label class="chk"><input type="checkbox" name="allow_solution" value="1" checked> 开放题解通道（允许提交本题题解；题库列表会显示 ✓/✗）</label>
<label>题目背景（可选，展示在题面最上方）</label><textarea name="background" rows="3"></textarea>
<label>题目描述（支持洛谷格式 Markdown 与 $LaTeX$ 公式）</label><textarea name="description" rows="5"></textarea>
<div class="row"><div><label>输入格式</label><textarea name="input_desc" rows="3"></textarea></div>
<div><label>输出格式</label><textarea name="output_desc" rows="3"></textarea></div></div>
<label>数据范围与提示（支持 Markdown 与 LaTeX）</label><textarea name="data_range" rows="3" placeholder="如：$1 \\le n \\le 10^5$"></textarea>
<label>提示（选填）</label><textarea name="hint" rows="2"></textarea>
<label>样例（可添加多组，页面上左右并排展示）</label>
<div id="sampleRows"><div class="sample-row"><div class="sr-head"><b class="sr-title">样例</b>
<button class="btn grey sm" type="button" onclick="delSample(this)">删除</button></div>
<div class="row"><div><label>输入</label><textarea name="sample_in" rows="3"></textarea></div>
<div><label>输出</label><textarea name="sample_out" rows="3"></textarea></div></div></div></div>
<div style="margin-top:6px"><button class="btn blue sm" type="button" onclick="addSample()">+ 添加样例</button></div>
<label>测试数据压缩包（zip，内含 1.in/1.out 等成对文件）</label><input type="file" name="datafile" accept=".zip">
<div class="up-status meta" style="margin-top:6px"></div>
<p class="meta" style="margin-top:6px">上限 {MAX_UPLOAD_MB} MB；超过 8 MB 会自动分片上传，公网（经 Cloudflare 隧道）也能传。
单个测试点文件 ≤ 512 MB、解压后总量 ≤ 2 GB。创建后仍可在「测试数据」页继续上传覆盖。默认时限 1s / 256MiB。普通用户：单题所有测试点总时限 ≤ 60s，单个测试点空间 ≤ 1GiB。单位以 1024 为基。</p>
<div style="margin-top:14px"><button class="btn" type="submit">创建题目</button></div></form></div>"""
            else:
                n = c.execute("SELECT COUNT(*) FROM contests WHERE owner_uid=?", (user["uid"],)).fetchone()[0]
                can_admin = core.has_perm(user, "contest")
                dom_field = self.domain_select("public") if can_admin else ""
                quota = f"已创建 {n}/10 场比赛"
                body = f"""<h1>创建比赛</h1><div class="quota">{quota}{' · 管理权限无限制' if can_admin else ''}</div>
<div class="card"><form method="post" action="/create_contest">
<label>比赛名称</label><input name="title" required>
<label>描述（支持 Markdown）</label><textarea name="description" rows="3" placeholder="支持 Markdown：标题、列表、链接、加粗、公式等"></textarea>
<div class="row"><div><label>开始时间</label><input name="start_time" value="{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"></div>
<div><label>结束时间</label><input name="end_time" value="2099-12-31 23:59:59"></div></div>
{dom_field}
{self.rule_select("ioi")}{self.rule_settings_form({})}
<p class="meta">创建后赛题列表为空，可在比赛编辑页用题号逐道添加并设置每题满分。普通用户新建的比赛默认为「隐藏」，确认后可通过「工单 → 申请比赛」申请公开。</p>
<div style="margin-top:14px"><button class="btn" type="submit">创建比赛</button></div></form></div>"""
            conn.close()
            return self.send(200, page("创建" if is_problem else "创建比赛", body, user, "",
                                       extra_script=(SAMPLE_ROWS_JS + CHUNK_UPLOAD_JS) if is_problem else ""))

        if path == "/manage":
            if self.need_login(user):
                conn.close()
                return
            if not core.has_any_perm(user):
                conn.close()
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1><p>仅管理员或获得管理权限的用户可访问</p></div>", user))
            msg = self.params().get("msg", "")
            flash = f'<div class="flash">{esc(msg)}</div>' if msg else ""
            P = {p: core.has_perm(user, p) for p, _, _ in core.PERMISSIONS}
            P["user"] = core.has_perm(user, "user")   # 用户管理已并入工单管理
            is_super = (user["uid"] == 1)
            job = job_snapshot()
            job_html = ""
            if job["running"] or job["finished"]:
                state = "运行中" if job["running"] else "已完成"
                job_html = f"""<div class="jobbox" id="jobbox"><b>批量重测 · {state}</b> — {esc(job['label'])}
<div>进度 {job['done']}/{job['total']} · 成功 {job['ok']} · 失败 {job['failed']}</div>
{('<div class="meta">' + esc('；'.join(job['errors'])) + '</div>') if job['errors'] else ''}</div>"""
            prob_rows = ""
            prob_list, prob_pager = self.paginate(
                c.execute("SELECT p.id,p.title,p.owner_uid,p.domain,u.nickname FROM problems p "
                          "LEFT JOIN users u ON p.owner_uid=u.uid ORDER BY p.id").fetchall(), key="ppage")
            for p in prob_list:
                cur_dom = core.normalize_domain(p["domain"])
                nxt = "hidden" if cur_dom == "public" else "public"
                nxt_label = "设为隐藏" if cur_dom == "public" else "设为公开"
                p_ops = ""
                if P["problem"]:
                    p_ops = f"""<form class="inline" method="post" action="/admin/set_domain">
<input type="hidden" name="kind" value="problem"><input type="hidden" name="id" value="{p['id']}">
<input type="hidden" name="domain" value="{nxt}"><button class="btn blue sm" type="submit">{nxt_label}</button></form>"""
                if P["submit"]:
                    p_ops += f"""<form class="inline" method="post" action="/admin/rejudge_problem" onsubmit="return confirm('用当前数据重测本题全部提交？')">
<input type="hidden" name="pid" value="{p['id']}"><button class="btn orange sm" type="submit">重测本题</button></form>"""
                if P["problem"]:
                    p_ops += f"""<form class="inline" method="post" action="/admin/delete_problem" onsubmit="return confirm('删除题目 #{p['id']}？该题所有提交也会被删除，不可恢复！')">
<input type="hidden" name="pid" value="{p['id']}"><button class="btn red sm" type="submit">删除</button></form>"""
                prob_rows += f"""<tr><td>{p['id']}</td><td><a href="/problem/{p['id']}">{esc(p['title'])}</a></td>
<td class="meta">{esc(p['nickname'] or p['owner_uid'])}</td><td>{self.domain_badge(cur_dom)}</td>
<td class="btnline">{p_ops}</td></tr>"""
            ct_rows = ""
            ct_list, ct_pager = self.paginate(
                c.execute("SELECT ct.id,ct.title,ct.owner_uid,ct.domain,u.nickname FROM contests ct "
                          "LEFT JOIN users u ON ct.owner_uid=u.uid ORDER BY ct.id").fetchall(), key="cpage")
            for ct in ct_list:
                cur_dom = core.normalize_domain(ct["domain"])
                nxt = "hidden" if cur_dom == "public" else "public"
                nxt_label = "设为隐藏" if cur_dom == "public" else "设为公开"
                ct_ops = ""
                if P["contest"]:
                    ct_ops = f"""<form class="inline" method="post" action="/admin/set_domain">
<input type="hidden" name="kind" value="contest"><input type="hidden" name="id" value="{ct['id']}">
<input type="hidden" name="domain" value="{nxt}"><button class="btn blue sm" type="submit">{nxt_label}</button></form>"""
                if P["submit"]:
                    ct_ops += f"""<form class="inline" method="post" action="/admin/rejudge_contest" onsubmit="return confirm('用当前数据重测本赛全部提交？')">
<input type="hidden" name="cid" value="{ct['id']}"><button class="btn orange sm" type="submit">重测本赛</button></form>"""
                if P["contest"]:
                    ct_ops += f"""<form class="inline" method="post" action="/admin/delete_contest" onsubmit="return confirm('删除比赛 #{ct['id']}？相关提交会保留并转为普通提交。')">
<input type="hidden" name="cid" value="{ct['id']}"><button class="btn red sm" type="submit">删除</button></form>"""
                ct_rows += f"""<tr><td>{ct['id']}</td><td><a href="/contest/{ct['id']}">{esc(ct['title'])}</a></td>
<td class="meta">{esc(ct['nickname'] or ct['owner_uid'])}</td><td>{self.domain_badge(cur_dom)}</td>
<td class="btnline">{ct_ops}</td></tr>"""
            user_rows = ""
            user_list, user_pager = self.paginate(
                c.execute("SELECT * FROM users ORDER BY uid").fetchall(), key="upage")
            for u in user_list:
                muted = bool(u["is_muted"])
                cheater = bool(u["is_cheater"])
                credit = int(u["credit"] if u["credit"] is not None else 100)
                mute_tag = ""
                if muted:
                    until = (u["mute_until"] or "").strip()
                    mute_tag = (f' <span class="tstat t-rejected">禁言{"至 " + esc(until) if until else "（永久）"}</span>')
                cheat_tag = ""
                if cheater:
                    cheat_tag = (f' <span class="cheat-tag">作弊者 · 棕名</span>'
                                 f' <span class="meta">{esc(u["cheat_reason"] or "")}</span>')
                credit_cls = "credit-low" if credit < 100 else "credit-num"
                credit_html = (f'<b class="{credit_cls}">{credit}</b>'
                               f' <span class="meta">/ 100</span>')
                if u["is_banned"]:
                    st = '<span class="banned">已封禁</span>' + ("（申请注销）" if u["self_banned"] else "（管理员封禁）")
                    act = (f'<form class="inline" method="post" action="/admin/unban_user">'
                           f'<input type="hidden" name="uid" value="{u["uid"]}">'
                           f'<button class="btn sm" type="submit">解封</button></form>')
                elif u["is_admin"] or u["uid"] == 1:
                    st, act = "正常", '<span class="meta">不可封禁/禁言/处罚/改名/重置密码</span>'
                else:
                    st = "普通用户" + (" · 有管理权限" if core.has_any_perm(dict(u)) else "")
                    act = ""
                    if P["user"]:
                        act = (f'<form class="inline" method="post" action="/admin/ban_user" '
                               f'onsubmit="return confirm(\'封禁 UID {u["uid"]}？该用户会被立即踢下线且无法登录。\')">'
                               f'<input type="hidden" name="uid" value="{u["uid"]}">'
                               f'<button class="btn red sm" type="submit">封禁</button></form>')
                        if muted:
                            act += (f'<form class="inline" method="post" action="/admin/unmute_user">'
                                    f'<input type="hidden" name="uid" value="{u["uid"]}">'
                                    f'<button class="btn sm" type="submit">解除禁言</button></form>')
                        else:
                            act += (f'<form class="inline" method="post" action="/admin/mute_user">'
                                    f'<input type="hidden" name="uid" value="{u["uid"]}">'
                                    f'<input type="hidden" name="reason" value="">'
                                    f'<select name="days" style="width:auto;display:inline-block;padding:4px 6px">'
                                    f'<option value="1">1 天</option><option value="7" selected>7 天</option>'
                                    f'<option value="30">30 天</option><option value="0">永久</option></select>'
                                    f'<button class="btn orange sm" type="submit" '
                                    f'onclick="var r=prompt(\'禁言原因（可留空）：\',\'\'); if(r===null){{return false;}} '
                                    f'this.form.reason.value=r; return true;">禁言</button></form>')
                    else:
                        act = '<span class="meta">无权限</span>'
                # 处罚（作弊者棕名 + 扣信用分）/ 撤销处罚
                if P["user"] and not (u["is_admin"] or u["uid"] == 1):
                    if cheater:
                        act += (f'<form class="inline" method="post" action="/admin/unpunish_user" '
                                f'onsubmit="return confirm(\'撤销对 UID {u["uid"]} 的处罚？棕名会移除，信用分恢复满分（历史处罚记录保留）。\')">'
                                f'<input type="hidden" name="uid" value="{u["uid"]}">'
                                f'<button class="btn sm" type="submit">撤销处罚</button></form>')
                    else:
                        act += (f'<form class="inline" method="post" action="/admin/punish_user" '
                                f'onsubmit="return confirm(\'处罚 UID {u["uid"]}？会标记为作弊者（棕名）并扣除信用分。\')">'
                                f'<input type="hidden" name="uid" value="{u["uid"]}">'
                                f'<select name="delta" style="width:auto;display:inline-block;padding:4px 6px">'
                                f'<option value="10">扣 10 分</option><option value="20" selected>扣 20 分</option>'
                                f'<option value="50">扣 50 分</option><option value="100">扣至 0</option></select>'
                                f'<input type="hidden" name="reason" value="">'
                                f'<button class="btn red sm" type="submit" '
                                f'onclick="var r=prompt(\'处罚原因（会记录并通知本人）：\',\'\'); if(r===null){{return false;}} '
                                f'this.form.reason.value=r; return true;">处罚</button></form>')
                chk = ('<td><input type="checkbox" form="bulkUsers" name="uids" value="%d"></td>' % u["uid"]
                       if not (u["is_admin"] or u["uid"] == 1) else "<td></td>")
                # 账号维护：改名 / 重置密码（拥有「用户」权限即可，但超级管理员 UID 1 不可动）
                acct = ""
                if P["user"] and u["uid"] != core.ADMIN_UID:
                    # 改名：点按钮弹窗输入新用户名（不占表格宽度），取消则不提交
                    acct += (f'<form class="inline" method="post" action="/admin/rename_user">'
                             f'<input type="hidden" name="uid" value="{u["uid"]}">'
                             f'<input type="hidden" name="username" value="">'
                             f'<button class="btn grey sm" type="submit" '
                             f'onclick="var v=prompt(\'把 UID {u["uid"]} 改名为（2~32 个字符，可用中文；不能含 / : * ? < > |）：\','
                             f'\'{esc(u["username"])}\'); if(v===null){{return false;}} '
                             f'this.form.username.value=v.trim(); '
                             f'return confirm(\'确认改名为 \'+v.trim()+\'？该账号会保持登录状态，下次可用新用户名或 UID 登录，且不受用户 30 天改名限制。\');">改名</button></form>')
                    acct += (f'<form class="inline" method="post" action="/admin/reset_password" '
                             f'onsubmit="return confirm(\'为 UID {u["uid"]} 生成 12 位随机新密码？该用户会被强制下线。\')">'
                             f'<input type="hidden" name="uid" value="{u["uid"]}">'
                             f'<input type="hidden" name="length" value="12">'
                             f'<button class="btn orange sm" type="submit">重置密码</button></form>')
                user_rows += f"""<tr>{chk}<td>{u['uid']}</td><td>{self.shown(u)}</td><td>{esc(u['nickname'])}</td>
<td>{st}{mute_tag}{cheat_tag}</td><td>{credit_html}</td><td class="meta">{u['created_at']}</td><td class="btnline">{acct}{act}</td></tr>"""
            rejudge_card = ""
            if P["submit"]:
                rejudge_card = f"""<div class="card"><h2>批量重测</h2>
<p class="meta">更换题目测试数据后，用当前数据重新评测历史提交。任务在后台执行，刷新本页查看进度。</p>
<form method="post" action="/admin/rejudge_all" class="row" style="align-items:end">
<div><label>范围</label><select name="kind"><option value="problem">按题目编号</option><option value="contest">按比赛编号</option></select></div>
<div><label>编号</label><input name="target" type="number" min="1" required placeholder="题目或比赛 ID"></div>
<div style="flex:0 0 auto"><button class="btn orange" type="submit" onclick="return confirm('开始批量重测？可能耗时较久。')">开始重测</button></div>
</form></div>"""
            prob_card = (f"""<div class="card"><h2>题目管理</h2><table><tr><th>ID</th><th>标题</th><th>出题人</th><th>域</th><th>操作</th></tr>
{prob_rows or '<tr><td colspan="5">暂无题目</td></tr>'}</table>{prob_pager}</div>""" if P["problem"] else "")
            ct_card = (f"""<div class="card"><h2>比赛管理</h2><table><tr><th>ID</th><th>名称</th><th>举办者</th><th>域</th><th>操作</th></tr>
{ct_rows or '<tr><td colspan="5">暂无比赛</td></tr>'}</table>{ct_pager}</div>""" if P["contest"] else "")
            lists_card = ""
            if P["problem"]:
                lrows = ""
                l_list, l_pager = self.paginate(core.list_lists(viewer=user), key="lpage", per_page=30)
                for l_ in l_list:
                    lrows += f"""<tr><td>{l_['id']}</td>
<td><a href="/list/{l_['id']}">{esc(l_['title'])}</a></td>
<td class="meta">{esc(l_['owner_name'] or l_['owner_uid'])}</td><td>{l_['n_items']}</td>
<td>{self.domain_badge(l_['domain'])}</td>
<td><form class="inline" method="post" action="/list/{l_['id']}/delete"
 onsubmit="return confirm('删除题单 #{l_['id']}？只删题单，不删题目本身。')">
<input type="hidden" name="back" value="/manage?tab=problems">
<button class="btn red sm" type="submit">删除</button></form></td></tr>"""
                lists_card = f"""<div class="card"><h2>题单管理</h2>
<p class="meta">全站题单（含隐藏）。可以进题单查看内容，也可以直接删除；删除不会影响题目本身。</p>
<table><tr><th>ID</th><th>标题</th><th>创建者</th><th>题目数</th><th>域</th><th>操作</th></tr>
{lrows or '<tr><td colspan="6">暂无题单</td></tr>'}</table>{l_pager}</div>"""
            user_card = (f"""<div class="card"><h2>用户管理</h2>
<p class="meta">每行可直接「改名」（用户目录会一起改名，历史提交/专栏/讨论署名同步更新）或「重置密码」
（生成随机串并在下一页显示一次，该用户会被强制下线，适合用户忘记密码时使用）。</p>
<form id="bulkUsers" method="post" action="/admin/bulk_user" class="row" style="align-items:end;margin-bottom:10px"
  onsubmit="return confirm('对勾选的用户执行批量操作？「彻底删除」不可恢复。')">
<div><label>批量操作</label><select name="action">
<option value="ban">批量封禁</option><option value="unban">批量解封</option>
{'<option value="delete">彻底删除（含全部内容）</option>' if is_super else ''}</select></div>
<div style="flex:0 0 auto"><button class="btn red" type="submit">执行</button></div>
</form>
<table><tr><th></th><th>UID</th><th>用户名</th><th>昵称</th><th>状态</th><th>信用分</th><th>注册时间</th><th>操作</th></tr>
{user_rows}</table>{user_pager}</div>""" if P["user"] else "")
            discuss_card = ""
            if P["discuss"]:
                drows = ""
                d_list, d_pager = self.paginate(
                    c.execute("SELECT d.*,u.username FROM discussions d LEFT JOIN users u ON d.uid=u.uid "
                              "ORDER BY d.id DESC").fetchall(), key="dpage")
                for d in d_list:
                    label = ("题目 #%d" % d["problem_id"]) if d["board"] == "problem" else ("公告" if d["board"] == "notice" else "学术")
                    drows += f"""<tr><td><input type="checkbox" form="bulkDisc" name="ids" value="{d['id']}"></td>
<td>{d['id']}</td><td>{label}</td><td><a href="/discuss/{d['id']}">{esc(d['title'])}</a></td>
<td class="meta">{esc(d['username'] or d['uid'])}</td><td>
<form class="inline" method="post" action="/discuss/{d['id']}/delete" onsubmit="return confirm('删除该讨论？')">
<button class="btn red sm" type="submit">删除</button></form></td></tr>"""
                discuss_card = f"""<div class="card"><h2>讨论管理</h2>
<form id="bulkDisc" method="post" action="/admin/bulk_delete" class="row" style="align-items:end;margin-bottom:10px"
  onsubmit="return confirm('删除勾选的讨论（含全部回复）？不可恢复。')">
<input type="hidden" name="kind" value="discussion"><input type="hidden" name="back" value="/manage">
<div style="flex:0 0 auto"><button class="btn red" type="submit">批量删除勾选的讨论</button></div></form>
<table><tr><th></th><th>ID</th><th>版块</th><th>标题</th><th>作者</th><th>操作</th></tr>
{drows or '<tr><td colspan="6">暂无讨论</td></tr>'}</table>{d_pager}</div>"""

            ticket_card = ""
            if P["ticket"]:
                trows = ""
                t_list, t_pager = self.paginate(
                    core.list_tickets(uid=user["uid"], is_admin=True), key="tpage", per_page=30)
                for t in t_list:
                    label = core.TICKET_TYPE_LABELS.get(t["kind"], t["kind"])
                    st = t["status"] or "open"
                    rel = (f' <span class="meta">题目 #{t["problem_id"]}</span>' if t["problem_id"]
                           else (f' <span class="meta">比赛 #{t["contest_id"]}</span>' if t["contest_id"] else ""))
                    trows += f"""<tr><td><input type="checkbox" form="bulkTick" name="ids" value="{t['id']}"></td>
<td>{t['id']}</td><td>{esc(label)}</td>
<td><a href="/ticket/{t['id']}">{esc(t['title'])}</a>{rel}</td>
<td class="meta">{esc(t['username'])}</td>
<td><span class="tstat {core.ticket_status_badge(st)}">{esc(core.ticket_status_label(st))}</span></td>
<td>{t['replies']}</td>
<td><form class="inline" method="post" action="/admin/delete_ticket"
  onsubmit="return confirm('删除工单 #{t['id']}？工单与其全部回复都会被删除。')">
<input type="hidden" name="tid" value="{t['id']}"><input type="hidden" name="back" value="/manage">
<button class="btn red sm" type="submit">删除</button></form></td></tr>"""
                ticket_card = f"""<div class="card"><h2>工单管理（含用户管理）</h2>
<p class="meta">处理全部工单、修改工单状态；拥有此权限同时可封禁/解封、禁言/解除禁言；也可以直接删除无意义工单。</p>
<form id="bulkTick" method="post" action="/admin/bulk_delete" class="row" style="align-items:end;margin-bottom:10px"
  onsubmit="return confirm('删除勾选的工单（含回复）？不可恢复。')">
<input type="hidden" name="kind" value="ticket"><input type="hidden" name="back" value="/manage">
<div style="flex:0 0 auto"><button class="btn red" type="submit">批量删除勾选的工单</button></div></form>
<table><tr><th></th><th>ID</th><th>类型</th><th>标题</th><th>发起人</th><th>状态</th><th>回复</th><th>操作</th></tr>
{trows or '<tr><td colspan="8">暂无工单</td></tr>'}</table>{t_pager}</div>"""

            solution_card = ""
            if P["solution"]:
                srows = ""
                pend = core.list_pending_articles()
                for a in pend[:10]:
                    atid = core.article_open_audit_ticket(a["id"])
                    goto = (f'<a href="/ticket/{atid}">去工单 #{atid} 处理</a>' if atid
                            else '<span class="meta">作者还没提交审核工单</span>')
                    srows += (f'<div class="audit-item"><h3><a href="/article/{a["id"]}">{esc(a["title"])}</a></h3>'
                              f'<p class="meta">题目 #{a["problem_id"]} · {self.shown(a)} · {esc(a["created_at"])}</p>'
                              f'<p class="meta">{goto}</p></div>')
                solution_card = f"""<div class="card"><h2>专栏 / 题解审核</h2>
<p class="meta">审核统一走<b>工单</b>：作者在文章页点「申请审核」生成工单，管理员在工单里「通过 / 驳回」，
作者会收到站内通知，不会漏也不会乱。当前待审核 {len(pend)} 篇。</p>
{srows or '<p class="meta">暂无待审核内容</p>'}
<p class="meta" style="margin-top:8px"><a href="/tickets?kind=article">查看全部审核工单 →</a></p></div>"""

            # 权限分配（仅超级管理员）
            perm_card = ""
            if is_super:
                prows = ""
                q_list, q_pager = self.paginate(
                    c.execute("SELECT * FROM users ORDER BY uid").fetchall(), key="qpage")
                for u in q_list:
                    if u["uid"] == 1:
                        continue
                    perms = core.get_perms(u["uid"])
                    checks = "".join(
                        f'<label style="display:inline-block;margin-right:12px"><input type="checkbox" '
                        f'name="p_{k}" value="1" {"checked" if perms.get(k) else ""}> {esc(lbl)}</label>'
                        for k, lbl, _ in core.PERMISSIONS)
                    prows += f"""<div class="post-item"><b>UID {u['uid']} · {esc(u['username'])}</b>
<form method="post" action="/admin/set_perms" style="margin-top:6px">
<input type="hidden" name="uid" value="{u['uid']}">{checks}
<button class="btn sm" type="submit" style="margin-left:10px">保存权限</button></form></div>"""
                perm_card = f"""<div class="card"><h2>权限分配（仅超级管理员）</h2>
<p class="meta">勾选即授予对应管理权限；超级管理员 UID 1 恒有全部权限，不可修改。</p>
{prows or '<p class="meta">暂无其他用户</p>'}{q_pager}</div>"""

            rating_card = ""
            if P["contest"]:
                rrows = ""
                for r in c.execute(
                    "SELECT contest_id,contest_title,COUNT(*) AS n,MAX(id) AS mid "
                    "FROM rating_history GROUP BY contest_id ORDER BY mid DESC LIMIT 8"
                ).fetchall():
                    rrows += (f'<tr><td>{r["contest_id"]}</td>'
                              f'<td><a href="/contest/{r["contest_id"]}?tab=rank">'
                              f'{esc(r["contest_title"])}</a></td><td>{r["n"]} 人</td></tr>')
                rating_card = (f'<div class="card"><h2>Rating 自动结算</h2>'
                               f'<p class="meta">计入 Rating 的比赛结束后由系统自动结算，无需人工审批；'
                               f'服务重启时也会自动补结算，每场只结算一次。以下为最近已结算的比赛。</p>'
                               + (f'<table><tr><th>ID</th><th>比赛</th><th>结算人数</th></tr>{rrows}</table>'
                                  if rrows else '<p class="meta">暂无结算记录。</p>') + '</div>')

            punish_card = ""
            if P["user"]:
                prs = ""
                for r in c.execute(
                    "SELECT p.*,u.username FROM punishments p LEFT JOIN users u ON p.uid=u.uid "
                    "ORDER BY p.id DESC LIMIT 10").fetchall():
                    act_lbl = "处罚" if r["action"] == "punish" else "撤销处罚"
                    prs += (f'<tr><td>{r["id"]}</td>'
                            f'<td>{self.shown({"uid": r["uid"], "username": r["username"] or ("UID " + str(r["uid"]))})}</td>'
                            f'<td>{act_lbl}</td><td>{r["credit_before"]} → {r["credit_after"]}</td>'
                            f'<td class="meta">{esc(r["reason"] or "")}</td>'
                            f'<td class="meta">{esc(r["created_at"])}</td></tr>')
                punish_card = f"""<div class="card"><h2>处罚记录</h2>
<p class="meta">最近 10 条处罚 / 撤销记录。<b>处罚</b>会把用户标记为作弊者（<span class="name-cheater">棕名</span>）、扣除信用分、基础信用估值归零并发送站内通知；<b>撤销处罚</b>会移除棕名并把信用分恢复满分（历史记录与累计次数保留作审计）。</p>
<table><tr><th>ID</th><th>用户</th><th>操作</th><th>信用分</th><th>原因</th><th>时间</th></tr>
{prs or '<tr><td colspan="6">暂无处罚记录</td></tr>'}</table></div>"""

            si = core.sandbox_info()
            if si.get("enabled"):
                sb_state = ('<b class="ok">已启用</b> — 后端 <code>%s</code>（%s）：编译与运行都在独立 '
                            'namespace 里，看不到 OJ 源码/数据库、无网络、无特权（no_new_privs），'
                            'sudo / setuid 提权全部失效。%s'
                            % (esc(si.get("backend", "")), esc(si.get("bwrap", "")),
                               'seccomp 执行器已启用，拦截一切 fork/clone。'
                               if si.get("runner") else
                               '未编译 seccomp 执行器（toolchain/ojruns），仅靠采样监控进程。'))
            else:
                sb_state = ('<b class="err">未启用</b> — 当前为 <code>%s</code>，提交代码将直接运行。'
                            'Linux 下请安装 bubblewrap（<code>sudo apt install -y bubblewrap</code>）后重启服务。'
                            % esc(si.get("backend", "")))
            an_rows = ""
            for a in core.sandbox_anomalies(8):
                an_rows += (f'<tr><td class="meta">{esc(str(a.get("ts", "")))}</td>'
                            f'<td>{esc(str(a.get("label", "")))}</td>'
                            f'<td>#{a.get("sid", 0)}</td>'
                            f'<td>{a.get("uid", 0)} · {esc(str(a.get("username", "")))}</td>'
                            f'<td class="meta">{esc(str(a.get("detail", ""))[:90])}</td></tr>')
            an_html = ('<h3>最近沙箱异常</h3>'
                       '<p class="meta">运行中一旦发现提权尝试、评测程序拉起额外进程、容器被终止、'
                       '启动失败或残留进程，都会记到 <code>data/sandbox_anomalies.log</code>'
                       '（含时间/提交号/uid/用户名），该次评测直接判 RE。</p>'
                       + (f'<table><tr><th>时间</th><th>类型</th><th>提交</th><th>用户</th><th>详情</th></tr>'
                          f'{an_rows}</table>' if an_rows else '<p class="meta">暂无异常记录。</p>'))
            judge_card = ""
            if P["submit"]:
                running = core.running_judges()
                run_rows = "".join(
                    f'<tr><td>#{sid}</td><td class="meta">{n} 个容器</td><td>'
                    f'<form class="inline" method="post" action="/admin/judge_stop">'
                    f'<input type="hidden" name="sid" value="{sid}">'
                    f'<button class="btn red sm" type="submit">停止</button></form></td></tr>'
                    for sid, n in sorted(running.items()))
                gp = core.judge_globally_paused()
                paused_probs = c.execute(
                    "SELECT id,title FROM problems WHERE COALESCE(judge_paused,0)=1 ORDER BY id").fetchall()
                paused_cts = c.execute(
                    "SELECT id,title FROM contests WHERE COALESCE(judge_paused,0)=1 ORDER BY id").fetchall()
                paused_rows = ""
                for r_ in paused_probs:
                    paused_rows += (f'<tr><td>题目 #{r_["id"]}</td><td>{esc(r_["title"])}</td><td>'
                                    f'<form class="inline" method="post" action="/admin/judge_pause">'
                                    f'<input type="hidden" name="scope" value="problem">'
                                    f'<input type="hidden" name="target" value="{r_["id"]}">'
                                    f'<input type="hidden" name="on" value="0">'
                                    f'<button class="btn sm" type="submit">恢复</button></form></td></tr>')
                for r_ in paused_cts:
                    paused_rows += (f'<tr><td>比赛 #{r_["id"]}</td><td>{esc(r_["title"])}</td><td>'
                                    f'<form class="inline" method="post" action="/admin/judge_pause">'
                                    f'<input type="hidden" name="scope" value="contest">'
                                    f'<input type="hidden" name="target" value="{r_["id"]}">'
                                    f'<input type="hidden" name="on" value="0">'
                                    f'<button class="btn sm" type="submit">恢复</button></form></td></tr>')
                judge_card = f"""<div class="card"><h2>评测控制</h2>
<p class="meta">评测压力大时可以暂停接收新提交（全站 / 单题 / 单场比赛），并强制停掉正在跑的评测。
被停止的提交记为 <span class="st CANCELLED">已中止</span>，不给分、不计入通过。</p>
<div class="rulebox" style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
<b>全站：</b>{'<span class="st CANCELLED">已暂停</span>' if gp else '<span class="st AC">正常</span>'}
<form class="inline" method="post" action="/admin/judge_pause">
<input type="hidden" name="scope" value="global"><input type="hidden" name="on" value="{'0' if gp else '1'}">
<button class="btn sm" type="submit">{'恢复全站评测' if gp else '暂停全站评测'}</button></form>
<span class="meta">｜ 正在评测：{len(running)} 个提交</span>
<form class="inline" method="post" action="/admin/judge_stop"
      onsubmit="return confirm('强制停止所有正在运行的评测？')">
<button class="btn red sm" type="submit">强制停止全部</button></form></div>
<form method="post" action="/admin/judge_pause" class="row" style="align-items:end;margin-top:10px">
<div><label>范围</label><select name="scope"><option value="problem">按题目</option><option value="contest">按比赛</option></select></div>
<div><label>编号</label><input name="target" type="number" min="1" required placeholder="题目 / 比赛 ID"></div>
<div><label>操作</label><select name="on"><option value="1">暂停评测</option><option value="0">恢复评测</option></select></div>
<div style="flex:0 0 auto"><button class="btn sm" type="submit">执行</button></div>
</form>
{f'<table style="margin-top:10px"><tr><th>对象</th><th>名称</th><th>操作</th></tr>{paused_rows}</table>' if paused_rows else '<p class="meta" style="margin-top:8px">当前没有按题/按比赛暂停的对象。</p>'}
{f'<table style="margin-top:10px"><tr><th>正在评测的提交</th><th>容器</th><th>操作</th></tr>{run_rows}</table>' if run_rows else ''}
</div>"""

            sandbox_card = (f'<div class="card"><h2>评测沙箱</h2>'
                            f'<p class="meta">{sb_state}</p>'
                            f'<form method="post" action="/admin/sandbox_test" style="display:inline">'
                            f'<button class="btn sm" type="submit">运行沙箱自检</button></form> '
                            f'<form method="post" action="/admin/sandbox_bench" style="display:inline">'
                            f'<button class="btn sm" type="submit">测量容器启动开销</button></form>'
                            f'{an_html}</div>')

            ip_card = ""
            if is_super:
                bans = core.list_ip_bans()
                ban_rows = "".join(
                    f'<tr><td><code>{esc(b["ip"])}</code></td><td class="meta">{esc(b["reason"])}</td>'
                    f'<td class="meta">{esc(b["created_at"])}</td>'
                    f'<td><form class="inline" method="post" action="/admin/ip_unban">'
                    f'<input type="hidden" name="ip" value="{esc(b["ip"])}">'
                    f'<button class="btn sm" type="submit">解封</button></form></td></tr>' for b in bans)
                ip_rows = ""
                for r_ in core.users_with_ip()[:100]:
                    ip_rows += (f'<tr><td><code>{esc(r_["last_ip"])}</code></td><td>{r_["n"]}</td>'
                                f'<td class="meta">{esc(r_["names"] or "")}</td>'
                                f'<td class="meta">{esc(r_["last_at"] or "")}</td>'
                                f'<td><form class="inline" method="post" action="/admin/ip_ban">'
                                f'<input type="hidden" name="ip" value="{esc(r_["last_ip"])}">'
                                f'<input name="reason" placeholder="原因" style="width:110px;display:inline-block;padding:4px 6px">'
                                f'<button class="btn red sm" type="submit">封禁此 IP</button></form></td></tr>')
                ip_card = f"""<div class="card"><h2>登录 IP / IP 封禁（仅超级管理员）</h2>
<p class="meta">显示每个用户最后一次登录的 IP，并按 IP 聚合账号（方便发现同 IP 小号）。被封禁的 IP 将无法访问本站（含登录、注册与提交）。
IP 来自 Cloudflare 隧道 → nginx 还原的真实地址；用户重新登录后才会刷新记录。</p>
<form method="post" action="/admin/ip_ban" class="row" style="align-items:end;margin-bottom:12px">
<div><label>手动封禁 IP</label><input name="ip" placeholder="如 1.2.3.4" required></div>
<div><label>原因</label><input name="reason" placeholder="可选"></div>
<div style="flex:0 0 auto"><button class="btn red" type="submit">封禁</button></div></form>
<h3>最近登录 IP</h3>
<table><tr><th>IP</th><th>账号数</th><th>账号</th><th>最近登录</th><th>操作</th></tr>
{ip_rows or '<tr><td colspan="5">暂无记录（用户重新登录后才会记录）</td></tr>'}</table>
<h3>已封禁 IP</h3>
<table><tr><th>IP</th><th>原因</th><th>时间</th><th>操作</th></tr>
{ban_rows or '<tr><td colspan="4">暂无</td></tr>'}</table></div>"""

            # ---------- 选项卡（按功能分组，和题目页一样）----------
            tab_sel = (self.params().get("tab") or "").strip()
            st_site = site_stats()
            n_ct = c.execute("SELECT COUNT(*) FROM contests").fetchone()[0]
            n_disc = c.execute("SELECT COUNT(*) FROM discussions").fetchone()[0]
            n_art = c.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
            # 只数真正待处理的 open/processing；'done' 也是已完成，不能算待处理
            tk_ph = ",".join("?" for _ in core.TICKET_OPEN_STATUSES)
            n_tk = c.execute(
                f"SELECT COUNT(*) FROM tickets WHERE COALESCE(status,'open') IN ({tk_ph})",
                core.TICKET_OPEN_STATUSES).fetchone()[0]
            rules = """<div class="warnbox">删除题目会连带删除该题的所有提交记录与文件，且不可恢复；建议先拍快照。封禁（含注销）只打标记并清除该用户会话，<b>不删除任何信息</b>；非管理员看到的署名统一为「封禁用户」，UID 永久保留不复用，可随时解封恢复。
<b>禁言</b>只是禁止其发布讨论与普通工单（仍可提交权限变更工单申请解除，且同时只能有一个处理中的工单），不影响浏览、提交与评测。
<b>处罚</b>用于标记作弊者：用户名全站显示为棕名、扣除信用分（0~100）、咕值中的基础信用项归零，并记录与通知本人；可多次处罚叠加扣分，也可撤销（解除棕名、信用分恢复满分，历史记录保留）。超级管理员与管理员账号不可被处罚。拥有任一管理权限的用户全站署名显示为<span class="name-admin">紫名</span>。</div>"""
            overview = f"""<div class="card"><h2>站点概况</h2>
<div class="head-stats"><div><b>{st_site['users']}</b>用户</div><div><b>{st_site['problems']}</b>题目</div>
<div><b>{n_ct}</b>比赛</div><div><b>{st_site['submissions']}</b>提交</div>
<div><b>{n_disc}</b>讨论</div><div><b>{n_art}</b>专栏</div><div><b>{n_tk}</b>待处理工单</div></div>
<p class="meta">管理功能已按类别拆到上面的选项卡，点标签切换即可；每个操作完成后会自动回到你所在的选项卡。</p></div>{rules}"""

            panels = [("overview", "概览", job_html + overview)]
            if prob_card or lists_card:
                panels.append(("problems", "题目&题单管理", prob_card + lists_card))
            if ct_card or rating_card:
                panels.append(("contests", "比赛", ct_card + rating_card))
            if discuss_card:
                panels.append(("discuss", "讨论", discuss_card))
            if solution_card:
                panels.append(("articles", "专栏", solution_card))
            if ticket_card:
                panels.append(("tickets", f"工单（{n_tk}）" if n_tk else "工单", ticket_card))
            if user_card:
                panels.append(("users", "用户", user_card + punish_card))
            judge_html = rejudge_card + judge_card + (sandbox_card if is_super else "")
            if judge_html.strip():
                panels.append(("judge", "评测", judge_html))
            if perm_card:
                panels.append(("perms", "权限", perm_card))
            if ip_card:
                panels.append(("security", "安全", ip_card))
            if is_super:                    # 数据导入只对超管开放（整站覆写，风险最高）
                panels.append(("import", "数据导入", import_card_html(self._qget("job"))))

            keys = [x[0] for x in panels]
            if tab_sel not in keys:
                tab_sel = keys[0]
            tab_bar = '<div class="tabs">' + "".join(
                f'<a class="tab {"sel" if k == tab_sel else ""}" href="/manage?tab={k}">{lbl}</a>'
                for k, lbl, _ in panels) + "</div>"
            current_html = next(h for k, _, h in panels if k == tab_sel)
            body = f"""<h1>管理面板</h1>{flash}{tab_bar}{current_html}"""
            poll = """<script>
setInterval(function(){
  var box=document.getElementById('jobbox'); if(!box) return;
  fetch('/admin/rejudge_status').then(function(r){return r.json()}).then(function(j){
    box.innerHTML='<b>批量重测 · '+(j.running?'运行中':'已完成')+'</b> — '+j.label+
      '<div>进度 '+j.done+'/'+j.total+' · 成功 '+j.ok+' · 失败 '+j.failed+'</div>';
  }).catch(function(){});
},2000);
/* 所有 POST 表单自动带上当前 tab，操作完还留在本选项卡 */
(function(){
  var tab = new URLSearchParams(location.search).get('tab') || 'overview';
  document.querySelectorAll('form').forEach(function(f){
    if((f.getAttribute('method')||'').toLowerCase() !== 'post'){ return; }
    if(f.querySelector('input[name="tab"]')){ return; }
    var i = document.createElement('input');
    i.type='hidden'; i.name='tab'; i.value=tab;
    f.appendChild(i);
  });
})();
</script>"""
            conn.close()
            return self.send(200, page("管理", body, user, "manage",
                                       extra_script=poll + (CHUNK_UPLOAD_JS if is_super else "")))

        conn.close()
        self.send(404, page("404", "<div class='card'><h1>页面不存在</h1></div>", user))

    def _token(self):
        for part in self.headers.get("Cookie", "").split(";"):
            if part.strip().startswith("oj_token="):
                return part.strip().split("=", 1)[1]
        return ""

    def _contest_running(self, c, pid):
        """题目是否处于进行中的比赛：返回 (bool, contest_id)"""
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for ct in c.execute("SELECT id,start_time,end_time,problem_ids FROM contests").fetchall():
            if str(pid) in [x.strip() for x in ct["problem_ids"].split(",")]:
                if ct["start_time"] <= now <= ct["end_time"]:
                    return True, ct["id"]
        return False, 0

    def _rank_html(self, c, cid, ct=None, user=None, vp_mode=False):
        """按赛制渲染排行榜：IOI/OI/乐多/AtCoder/CF/IOI严格 的分数榜，
        ICPC 的「过题数 + 罚时」榜，含封榜、Hack 加减分与题目满分折算。"""
        conn = c.connection
        if ct is None:
            ct = conn.execute("SELECT * FROM contests WHERE id=?", (cid,)).fetchone()
        if ct is None:
            return "<p class='meta'>比赛不存在</p>"
        st = core.contest_standings(conn, ct, user, vp_mode=vp_mode)
        tips = ""
        if vp_mode:
            tips = ("<div class='vpbox'>VP（虚拟参赛）成绩单独统计：以你开始 VP 的时刻作为比赛开始，"
                    "时长与正式比赛相同；<b>不计入正式排行榜</b>，也不能参与 Hack。</div>")
        if st["hidden"]:
            return (f"<div class='warnbox'>{esc(st['note'])}。"
                    f"本赛制在比赛进行中不公开排行榜，赛后统一展示；管理权限可随时查看。</div>")
        if st["frozen"]:
            tips += f"<div class='warnbox'>{esc(st['note'])}。封榜后的提交暂不显示，比赛结束后自动解冻。</div>"
        if not st["rows"]:
            return tips + ("<p class='meta'>暂无 VP 记录</p>" if vp_mode
                           else "<p class='meta'>暂无成绩记录</p>")
        rule, pids, letters, scores = st["rule"], st["pids"], st["letters"], st["scores"]
        icpc = rule == "icpc"
        show_penalty = rule in ("icpc", "atcoder", "codeforces")
        show_hack = st["hack_enabled"] and not vp_mode
        rdeltas = {}
        if not vp_mode and st["settings"].get("rated") and st["settings"].get("rating_done"):
            rdeltas = core.contest_rating_deltas(conn, cid)
        show_rating = bool(rdeltas)
        heads = ["<th>名次</th>", '<th style="text-align:left">选手</th>']
        heads.append("<th>过题</th>" if icpc else "<th>总分</th>")
        if show_penalty:
            heads.append("<th>罚时</th>")
        for pid in pids:
            sub = (f' <span class="meta">#{pid} · {scores[pid]}分</span>' if not icpc
                   else f' <span class="meta">#{pid}</span>')
            heads.append(f"<th>{letters[pid]}{sub}</th>")
        if show_hack:
            heads.append("<th>Hack</th>")
        if show_rating:
            heads.append("<th>Rating</th>")
        trs = ""
        for r in st["rows"]:
            me = " class='me'" if user and r["uid"] == user["uid"] else ""
            tds = [f'<td class="rank">{r["rank"]}</td>',
                   f'<td class="who">{self.shown({"uid": r["uid"], "username": r["username"]})}</td>',
                   f'<td><b>{r["solved"] if icpc else r["total"]}</b></td>']
            if show_penalty:
                tds.append(f'<td>{r["penalty"]}</td>')
            for pid in pids:
                cell = r["cells"].get(pid, {})
                cls = cell.get("cls", "cell-none")
                txt = esc(cell.get("text", "—"))
                if cell.get("pending"):
                    cls, txt = "cell-pending", txt + " ?"
                tds.append(f'<td class="{cls}">{txt}</td>')
            if show_hack:
                h = r["hack"]
                htxt = ("+" + str(h)) if h > 0 else (str(h) if h < 0 else "—")
                hcls = "hack-ok" if h > 0 else "hack-fail" if h < 0 else ""
                tds.append(f'<td class="{hcls}">{htxt}</td>')
            if show_rating:
                d = rdeltas.get(r["uid"])
                if d:
                    cls = "rt-up" if d["delta"] > 0 else ("rt-down" if d["delta"] < 0 else "meta")
                    txt = ("+" + str(d["delta"])) if d["delta"] > 0 else str(d["delta"])
                    tds.append(f'<td class="{cls}">{txt}</td>')
                else:
                    tds.append('<td class="meta">—</td>')
            trs += f"<tr{me}>{''.join(tds)}</tr>"
        return (tips + f'<div class="board-wrap"><table class="board">'
                f'<tr>{"".join(heads)}</tr>{trs}</table></div>'
                f'<p class="meta" style="margin-top:10px">'
                f'{esc(core.RULE_DESC[rule])}'
                f'{" · 同分并列" if rule not in ("icpc", "atcoder", "codeforces") else ""}'
                f'</p>')

    def _vp_panel(self, c, cid, ct, user):
        """VP（虚拟参赛）：比赛结束后以「现在」为起点重打一场，单独统计。"""
        conn = c.connection
        phase = core.contest_phase(ct)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        mins = core.contest_duration_minutes(ct)
        n_vp = conn.execute("SELECT COUNT(*) FROM vp_sessions WHERE contest_id=?", (cid,)).fetchone()[0]
        parts = ['<div class="card"><h2>VP 虚拟参赛</h2>',
                 f'<div class="rulebox">比赛结束后可以开始 VP：从点击开始的那一刻重新计时 {mins} 分钟，'
                 f'这段时间内的提交会单独记入 VP 榜单，<b>不影响正式成绩</b>，也不会被 Hack。'
                 f'每场每人一次，可随时「重置 VP」清空本次 VP 的提交重新开始。'
                 f'当前已有 {n_vp} 人次参与 VP。</div>']
        if not user:
            parts.append('<div class="warnbox">登录后即可开始 VP。</div></div>')
            return "".join(parts)
        act = core.active_vp(conn, cid, user["uid"])
        last = core.get_vp(conn, cid, user["uid"])
        if act:
            left = core._minutes_between(now, act["end_at"])
            parts.append(
                f'<div class="vpbox"><b>VP 进行中</b> · 开始于 {esc(act["start_at"])} · '
                f'剩余约 {left} 分钟（截止 {esc(act["end_at"])}）。'
                f'<br><a href="/contest/{cid}?tab=problems">前往题目列表 →</a></div>'
                f'<div class="btnline">'
                f'<form class="inline" method="post" action="/contest/{cid}/vp">'
                f'<input type="hidden" name="action" value="stop">'
                f'<button class="btn grey sm" type="submit">提前结束 VP</button></form>'
                f'<form class="inline" method="post" action="/contest/{cid}/vp" '
                f'onsubmit="return confirm(\'重置会删除本次 VP 产生的提交记录，确定吗？\')">'
                f'<input type="hidden" name="action" value="reset">'
                f'<button class="btn orange sm" type="submit">重置 VP</button></form></div>')
        elif last:
            parts.append(
                f'<div class="warnbox">你已完成本场 VP：{esc(last["start_at"])} ~ {esc(last["end_at"])}，'
                f'成绩见下方 VP 榜单。如需重打，可重置（会清空本次 VP 的提交）。</div>'
                f'<form method="post" action="/contest/{cid}/vp" '
                f'onsubmit="return confirm(\'重置会删除本次 VP 产生的提交记录，确定吗？\')">'
                f'<input type="hidden" name="action" value="reset">'
                f'<button class="btn orange sm" type="submit">重置并重新开始 VP</button></form>')
        elif phase != "ended":
            parts.append(f'<div class="warnbox">比赛尚未结束（当前：{phase}），结束后才能开始 VP。</div>')
        else:
            parts.append(
                f'<form method="post" action="/contest/{cid}/vp">'
                f'<input type="hidden" name="action" value="start">'
                f'<button class="btn" type="submit">开始 VP（{mins} 分钟）</button></form>')
        parts.append('</div>')
        return "".join(parts)

    def _hack_panel(self, c, cid, ct, user):
        conn = c.connection
        s = core.contest_settings(ct)
        ok, why = core.contest_hack_available(ct, user)
        can_manage = core.has_perm(user, "contest")
        parts = []
        parts.append(
            f'<div class="rulebox"><b>Hack 规则（参照 Codeforces）</b><br>'
            f'选手可在结果页「锁定」自己的通过提交（锁题后该题不能再提交）；'
            f'比赛结束或管理员开放 Hack 阶段后，全部通过提交自动锁定。'
            f'只有已锁定的提交可被 Hack：查看其代码并提供一组输入，'
            f'系统用该题另一条已通过的提交作为标准答案：'
            f'若目标代码在该输入上运行出错或输出不符 → <span class="hack-ok">Hack 成功</span>，'
            f'发起者 +{s["hack_success_score"]} 分、目标提交作废；'
            f'若输出正确 → <span class="hack-fail">Hack 失败</span>，'
            f'发起者 -{s["hack_fail_penalty"]} 分。不能 Hack 自己的提交，'
            f'同一人对同一提交只能 Hack 一次，输入不超过 4KB。</div>')
        if can_manage:
            state = "已开放" if s["hack_open"] else "未开放"
            parts.append(
                f'<div class="card"><h3>Hack 阶段（管理）</h3>'
                f'<p class="meta">当前：{state}。开放后无需等待比赛结束即可 Hack。</p>'
                f'<form class="inline" method="post" action="/contest/{cid}/hack_open">'
                f'<input type="hidden" name="value" value="{0 if s["hack_open"] else 1}">'
                f'<button class="btn blue sm" type="submit">'
                f'{"关闭" if s["hack_open"] else "开放"} Hack 阶段</button></form></div>')
        if not user:
            parts.append('<div class="warnbox">请先登录后再发起 Hack。</div>')
        elif not ok:
            parts.append(f'<div class="warnbox">{esc(why)}</div>')

        targets = core.contest_hack_targets(conn, ct)
        rows = ""
        for t in targets:
            mine = bool(user and t["uid"] == user["uid"])
            badge = (' <span class="meta">（我的提交 · 已锁定）</span>' if mine else
                     ' <span class="meta">已锁定</span>')
            rows += (f'<div class="hack-item"><h3>提交 #{t["id"]} · 题目 #{t["problem_id"]} · '
                     f'{self.shown({"uid": t["uid"], "username": t["username"]})}{badge}</h3>'
                     f'<p class="meta">{esc(t["created_at"])} · '
                     f'<a href="/result/{t["id"]}">查看代码 →</a></p>'
                     + ('' if mine or not (user and ok) else
                        f'<form method="post" action="/contest/{cid}/hack" style="margin-top:8px">'
                        f'<input type="hidden" name="sid" value="{t["id"]}">'
                        f'<label>Hack 输入（stdin）</label>'
                        f'<textarea class="hack-input" name="input_data" rows="3" '
                        f'placeholder="输入一组能让该代码出错的数据"></textarea>'
                        f'<div style="margin-top:8px"><button class="btn red sm" type="submit">'
                        f'发起 Hack</button></div></form>') + '</div>')
        empty_targets = '<p class="meta">暂无可被 Hack 的提交</p>'
        parts.append('<div class="card"><h2>可 Hack 的提交（本赛已通过且未作废）</h2>'
                     + (rows or empty_targets) + '</div>')

        hacks = core.list_hacks(conn, cid)
        hrows = ""
        for h in hacks:
            cls = {"success": "hack-ok", "fail": "hack-fail"}.get(h["verdict"], "hack-invalid")
            label = {"success": "成功", "fail": "失败", "invalid": "无效"}.get(h["verdict"], h["verdict"])
            dtxt = (("+" + str(h["delta"])) if h["delta"] > 0 else str(h["delta"]))
            hrows += (f'<tr><td>#{h["id"]}</td><td>{esc(h["hacker_name"])}</td>'
                      f'<td><a href="/result/{h["sid"]}">#{h["sid"]}</a></td>'
                      f'<td>题目 #{h["problem_id"]}</td><td class="{cls}">{label}</td>'
                      f'<td>{esc(dtxt)}</td><td class="meta">{esc(h["created_at"])}</td></tr>')
        parts.append('<div class="card"><h2>Hack 记录</h2><div class="board-wrap"><table>'
                     '<tr><th>ID</th><th>发起者</th><th>目标提交</th><th>题目</th>'
                     '<th>结果</th><th>分数</th><th>时间</th></tr>'
                     + (hrows or '<tr><td colspan="7">暂无 Hack 记录</td></tr>')
                     + '</table></div></div>')
        return "".join(parts)

    # ===================== POST 路由 =====================
    def route_post(self, path):
        user = self.current_user()

        # ===================== 数据导入（仅超管）：上传快照包 → 后台整体覆写 data/ =====================
        if path == "/admin/import_data":
            if not user:
                return self.send(403, page("请先登录",
                    '<div class="card"><h1>请先登录</h1><p><a href="/login">去登录</a></p></div>', None))
            if user["uid"] != 1:
                return self.send(403, page("403",
                    '<div class="card"><h1>无权限</h1><p>只有超级管理员可以导入数据。</p></div>', user))
            p = self.params()
            back = ('<div class="card"><a class="btn grey" href="/manage?tab=import">'
                    '返回数据导入</a></div>')
            if core.IMPORT_FLAG.is_set():
                return self.send(409, page("正在导入",
                    '<div class="err">已有一个导入任务在进行，请等它结束后再试。</div>' + back, user))
            word = (p.get("confirm", "") or "").strip()
            if word != IMPORT_CONFIRM_WORD:
                return self.send(400, page("导入未开始",
                    f'<div class="err">确认口令不正确：请输入「{IMPORT_CONFIRM_WORD}」四个字。</div>'
                    + back, user))
            src, err = None, ""
            tok = (p.get("upload_token", "") or "").strip()
            if tok:
                # 大包走分片上传：文件已经在 run/uploads/<token>.part，直接拿来用（不读内存）
                src, err = self._take_upload_file(tok, user["uid"])
            else:
                blob = (getattr(self, "_upload_files", None) or {}).get("datafile") or []
                if not blob or not blob[0]:
                    err = "请选择要导入的 .zip 数据快照包"
                else:
                    try:
                        upload_dir().mkdir(parents=True, exist_ok=True)
                        dest = upload_dir() / f"import_{secrets.token_urlsafe(10)}.zip"
                        dest.write_bytes(blob[0])
                        src = dest
                    except OSError as e:
                        err = f"服务器无法保存上传文件：{e}"
            if not src:
                return self.send(400, page("导入未开始",
                    f'<div class="err">{esc(err or "上传内容无效")}</div>' + back, user))
            now = time.time()
            with _IMPORT_JOBS_LOCK:
                for k in [k for k, v in _IMPORT_JOBS.items()
                          if now - v.get("started", now) > 86400]:
                    _IMPORT_JOBS.pop(k, None)
                job_id = secrets.token_urlsafe(12)
                _IMPORT_JOBS[job_id] = {"state": "running", "text": "准备中…", "pct": 0,
                                        "started": now, "result": None}
            core.IMPORT_FLAG.set()          # 立刻挡住其它请求，避免换库过程中读写半套数据
            try:
                if getattr(core, "_sandbox", None) is not None:
                    core._sandbox.kill_jobs()       # 正在跑的评测先停掉（记为已中止）
            except Exception:
                pass
            threading.Thread(target=_run_import_job, args=(job_id, Path(src)),
                             daemon=True).start()
            return self.send(303, "", headers=[("Location", f"/manage?tab=import&job={job_id}")])

        # ===================== 分片上传（大 zip 穿越 Cloudflare 单请求上限） =====================
        if path in ("/upload/begin", "/upload/chunk", "/upload/finish", "/upload/abort"):
            if not user:
                return self._json({"ok": False, "msg": "请先登录后再上传"}, 403)
            if path == "/upload/begin":
                p = self.params()
                try:
                    total = int(p.get("total", 0) or 0)
                except ValueError:
                    total = 0
                if total <= 0:
                    return self._json({"ok": False, "msg": "文件大小无效"})
                if total > MAX_UPLOAD_BYTES:
                    return self._json({"ok": False,
                                       "msg": f"文件 {total / 1048576:.1f} MB 超过上限 {MAX_UPLOAD_MB} MB"})
                purge_uploads()
                with _UPLOAD_LOCK:
                    mine = [t for t, r in _UPLOADS.items() if r["uid"] == user["uid"]]
                    for old in mine[UPLOAD_MAX_ACTIVE - 1:]:
                        rec = _UPLOADS.pop(old, None)
                        if rec:
                            try:
                                os.unlink(rec["path"])
                            except OSError:
                                pass
                    token = secrets.token_urlsafe(18)
                    dest = upload_dir() / f"{token}.part"
                    rec = {"uid": user["uid"], "path": str(dest), "total": total,
                           "got": 0, "chunks": 0, "ts": time.time()}
                    _UPLOADS[token] = rec
                try:
                    dest.write_bytes(b"")
                except OSError as e:
                    with _UPLOAD_LOCK:
                        _UPLOADS.pop(token, None)
                    return self._json({"ok": False, "msg": f"服务器无法写入临时文件：{e}"})
                return self._json({"ok": True, "token": token, "chunk": CHUNK_SIZE})
            if path == "/upload/chunk":
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                token = (q.get("token") or [""])[0]
                try:
                    idx = int((q.get("index") or ["0"])[0] or 0)
                except ValueError:
                    idx = -1
                self.params()                       # 读掉 body（二进制内容留在 _raw_body）
                body = getattr(self, "_raw_body", b"") or b""
                if not body:
                    return self._json({"ok": False, "msg": "空分片"})
                with _UPLOAD_LOCK:
                    rec = _UPLOADS.get(token)
                    if not rec or rec["uid"] != user["uid"]:
                        return self._json({"ok": False, "msg": "上传凭证无效或已过期"})
                    if rec["chunks"] > 0 and idx == rec["chunks"] - 1:
                        # 浏览器重试：这一片其实已经收过了（上一次响应在路上丢了），
                        # 直接回成功，避免"分片顺序错误"卡死。
                        return self._json({"ok": True, "got": rec["got"],
                                           "chunks": rec["chunks"], "dup": True})
                    if idx != rec["chunks"]:
                        return self._json({"ok": False,
                                           "msg": f"分片顺序错误（期望 {rec['chunks']}，收到 {idx}）"})
                    if rec["got"] + len(body) > rec["total"]:
                        return self._json({"ok": False, "msg": "分片总大小超出申报的文件大小"})
                try:
                    with open(rec["path"], "ab") as f:
                        f.write(body)
                except OSError as e:
                    try:
                        os.truncate(rec["path"], rec["got"])   # 回滚半截写入
                    except OSError:
                        pass
                    return self._json({"ok": False, "msg": f"写入失败：{e}"})
                with _UPLOAD_LOCK:
                    rec["got"] += len(body)
                    rec["chunks"] += 1
                    rec["ts"] = time.time()
                    got, chunks = rec["got"], rec["chunks"]
                return self._json({"ok": True, "got": got, "chunks": chunks})
            if path == "/upload/finish":
                p = self.params()
                token = p.get("token", "") or self._qget("token")
                with _UPLOAD_LOCK:
                    rec = _UPLOADS.get(token)
                    if not rec or rec["uid"] != user["uid"]:
                        return self._json({"ok": False, "msg": "上传凭证无效或已过期"})
                    if rec["got"] != rec["total"]:
                        return self._json({"ok": False,
                                           "msg": f"上传不完整（{rec['got']}/{rec['total']} 字节）"})
                    rec["ts"] = time.time()
                return self._json({"ok": True, "token": token, "size": rec["total"]})
            # /upload/abort
            p = self.params()
            token = p.get("token", "") or self._qget("token")
            with _UPLOAD_LOCK:
                rec = _UPLOADS.pop(token, None) if token else None
            if rec and rec["uid"] == user["uid"]:
                try:
                    os.unlink(rec["path"])
                except OSError:
                    pass
            return self._json({"ok": True})

        # ===================== 题单 POST =====================
        if path == "/list/new":
            if self.need_login(user):
                return
            p = self.params()
            lid, err = core.create_list(user["uid"], user["username"], p.get("title", ""),
                                        p.get("description", ""), p.get("domain", "public"))
            if not lid:
                return self.send(200, page("创建失败", f"<div class='err'>{esc(err)}</div>"
                                           "<div class='card'><a href='/list/new'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/list/{lid}")])

        m = re.fullmatch(r"/list/(\d+)/(edit|delete|add_problem|remove_problem|reorder)", path)
        if m:
            lid, act = int(m.group(1)), m.group(2)
            l = core.get_list(lid)
            if not l:
                return self.send(404, page("404", "<div class='card'>题单不存在</div>", user))
            if self.need_login(user):
                return
            is_owner = (user["uid"] == l["owner_uid"] or core.has_perm(user, "problem"))
            p = self.params()
            if not is_owner:
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            if act == "edit":
                ok, err = core.update_list(lid, p.get("title", ""), p.get("description", ""),
                                           p.get("domain", "public"))
                if not ok:
                    return self.send(200, page("保存失败", f"<div class='err'>{esc(err)}</div>"
                                               f"<div class='card'><a href='/list/{lid}/edit?tab=basic'>返回</a></div>", user))
                return self.send(303, "", headers=[("Location",
                                 f"/list/{lid}/edit?tab=basic&msg=" + urllib.parse.quote("基本信息已保存"))])
            if act == "delete":
                core.delete_list(lid)
                back = (p.get("back") or "/lists").strip()
                if not back.startswith("/"):
                    back = "/lists"
                sep = "&" if "?" in back else "?"
                return self.send(303, "", headers=[("Location", back + sep + "msg=" +
                                                   urllib.parse.quote("题单已删除"))])
            if act == "reorder":
                order = [x.strip() for x in (p.get("order", "") or "").split(",") if x.strip()]
                n = core.reorder_list_items(lid, order)
                return self.send(303, "", headers=[("Location",
                                 f"/list/{lid}/edit?tab=arrange&msg=" +
                                 urllib.parse.quote(f"顺序已保存（{n} 道题）"))])
            if act == "add_problem":
                raw = (p.get("problem_id", "") or "").strip()
                if not re.fullmatch(r"\d+", raw):
                    return self.send(303, "", headers=[("Location",
                                     f"/list/{lid}/edit?tab=arrange&err=" +
                                     urllib.parse.quote("请输入合法的题号"))])
                pid = int(raw)
                if not self.visible(user, "problem", pid):
                    return self.hidden_404(user, "题目")
                limit = None if core.has_perm(user, "problem") else core.MAX_LIST_ITEMS
                ok, err = core.add_list_problem(lid, pid, p.get("note", ""), limit=limit)
                if not ok:
                    return self.send(303, "", headers=[("Location",
                                     f"/list/{lid}/edit?tab=arrange&err=" + urllib.parse.quote(err))])
                dest = (f"/list/{lid}?tab=problems" if p.get("tab") == "problems"
                        else f"/list/{lid}/edit?tab=arrange")
                sep = "&" if "?" in dest else "?"
                return self.send(303, "", headers=[("Location", dest + sep + "msg=" +
                                                   urllib.parse.quote(f"已添加题目 #{pid}"))])
            # remove_problem
            raw = (p.get("problem_id", "") or "").strip()
            if raw.isdigit():
                core.remove_list_problem(lid, int(raw))
            dest = (f"/list/{lid}?tab=problems" if p.get("tab") == "problems"
                    else f"/list/{lid}/edit?tab=arrange")
            sep = "&" if "?" in dest else "?"
            return self.send(303, "", headers=[("Location", dest + sep + "msg=" +
                                               urllib.parse.quote("已从题单移除"))])

        # ===================== 账号设置 POST =====================            return self.send(303, "", headers=[("Location", f"/list/{lid}")])

        # ===================== 账号设置 POST =====================
        if path == "/settings/profile":
            if self.need_login(user):
                return
            ok, err = core.set_nickname(user["uid"], self.params().get("nickname", ""))
            msg = "昵称已保存" if ok else err
            key = "msg" if ok else "err"
            return self.send(303, "", headers=[("Location", f"/settings?{key}=" +
                                               urllib.parse.quote(msg))])

        if path == "/settings/username":
            if self.need_login(user):
                return
            p = self.params()
            ok, msg = core.rename_self(user["uid"], p.get("username", "").strip(),
                                       p.get("password", ""))
            key = "msg" if ok else "err"
            return self.send(303, "", headers=[("Location", f"/settings?{key}=" +
                                               urllib.parse.quote(msg))])

        if path == "/settings/password":
            if self.need_login(user):
                return
            p = self.params()
            new, confirm = p.get("new_password", ""), p.get("confirm_password", "")
            if new != confirm:
                return self.send(303, "", headers=[("Location", "/settings?err=" +
                                                   urllib.parse.quote("两次输入的新密码不一致"))])
            ok, err = core.change_password(user["uid"], p.get("old_password", ""), new)
            if not ok:
                return self.send(303, "", headers=[("Location", "/settings?err=" +
                                                   urllib.parse.quote(err))])
            token = core.create_session(user["uid"])
            return self.send(303, "", headers=[
                ("Location", "/settings?msg=" + urllib.parse.quote("密码已修改，其它设备已强制下线")),
                ("Set-Cookie", f"oj_token={token}; Path=/; HttpOnly")])

        # ===================== 题单加入 =====================
        m = re.fullmatch(r"/problem/(\d+)/add_to_list", path)
        if m:
            pid = int(m.group(1))
            if self.need_login(user):
                return
            p = self.params()
            lid = int(p.get("list_id", 0) or 0)
            l = core.get_list(lid)
            if not l or not (user["uid"] == l["owner_uid"] or core.has_perm(user, "problem")):
                return self.send(403, page("403", "<div class='card'>无权修改该题单</div>", user))
            if not self.visible(user, "problem", pid):
                return self.hidden_404(user, "题目")
            limit = None if core.has_perm(user, "problem") else core.MAX_LIST_ITEMS
            ok, err = core.add_list_problem(lid, pid, limit=limit)
            if not ok:
                return self.send(303, "", headers=[("Location", f"/list/{lid}?err=" +
                                                   urllib.parse.quote(err))])
            return self.send(303, "", headers=[("Location", f"/list/{lid}?tab=problems&msg=" +
                                               urllib.parse.quote(f"已加入题单：#{pid}"))])

        # ===================== 专栏文章 POST =====================
        if path == "/articles/new":
            if self.need_login(user):
                return
            p = self.params()
            cat = p.get("category", "personal")
            pid_chk = int(p.get("problem_id", "0") or 0)
            if cat == "solution" and pid_chk > 0 and not core.problem_allow_solution(pid_chk):
                return self.send(200, page("发布失败",
                    "<div class='err'>这道题没有开放题解通道，不能提交题解。</div>"
                    "<div class='card'><a href='/articles/new'>返回</a></div>", user))
            dom = p.get("domain", "public") if core.has_any_perm(user) else "public"
            aid, err = core.create_article(user["uid"], user["username"],
                                           cat, p.get("problem_id", "0"),
                                           p.get("title", ""), p.get("content", ""), domain=dom)
            if not aid:
                return self.send(200, page("发布失败", f"<div class='err'>{esc(err)}</div>"
                                           "<div class='card'><a href='/articles/new'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/article/{aid}")])

        m = re.fullmatch(r"/article/(\d+)/edit", path)
        if m:
            aid = int(m.group(1))
            a = core.get_article(aid)
            if not a:
                return self.send(404, page("404", "<div class='card'>文章不存在</div>", user))
            if self.need_login(user):
                return
            if user["uid"] != a["uid"] and not core.has_any_perm(user):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            p = self.params()
            dom = p.get("domain") if core.has_any_perm(user) else None
            ok, err = core.update_article(aid, p.get("category", "personal"), p.get("problem_id", "0"),
                                          p.get("title", ""), p.get("content", ""), domain=dom)
            if not ok:
                return self.send(200, page("保存失败", f"<div class='err'>{esc(err)}</div>"
                                           f"<div class='card'><a href='/article/{aid}/edit'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/article/{aid}")])

        m = re.fullmatch(r"/article/(\d+)/request_audit", path)
        if m:
            aid = int(m.group(1))
            if self.need_login(user):
                return
            tid, err = core.request_article_audit(aid, user)
            if not tid:
                a = core.get_article(aid)
                back = f"/article/{aid}" if a else "/articles"
                return self.send(200, page("无法申请审核",
                    f"<div class='err'>{esc(err)}</div><div class='card'><a href='{back}'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/ticket/{tid}")])

        m = re.fullmatch(r"/article/(\d+)/delete", path)
        if m:
            aid = int(m.group(1))
            a = core.get_article(aid)
            if not a:
                return self.send(404, page("404", "<div class='card'>文章不存在</div>", user))
            if self.need_login(user):
                return
            if user["uid"] != a["uid"] and not core.has_any_perm(user):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            core.delete_article(aid)
            return self.send(303, "", headers=[("Location", "/articles")])

        # ===================== 工单 POST =====================
        if path == "/tickets/new":
            if self.need_login(user):
                return
            p = self.params()
            # 「专栏/题解审核」工单只能由文章页的「申请审核」按钮生成（带文章编号），
            # 不允许在新建工单里手填类型，避免伪造审核单。
            if p.get("kind", "") == "article":
                return self.send(200, page("提交失败",
                    "<div class='err'>专栏审核工单请在文章页点「申请审核」发起。</div>"
                    "<div class='card'><a href='/articles'>去专栏</a></div>", user))
            tid, err = core.create_ticket(user["uid"], user["username"],
                                          p.get("kind", "consult"), p.get("title", ""), p.get("content", ""),
                                          p.get("problem_id", "0"), p.get("contest_id", "0"),
                                          p.get("perm_target", ""), p.get("perm_action", ""),
                                          p.get("improve_item", ""), mute_days=p.get("mute_days", "7"))
            if not tid:
                return self.send(200, page("提交失败", f"<div class='err'>{esc(err)}</div>"
                                           "<div class='card'><a href='/tickets/new'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/ticket/{tid}")])

        m = re.fullmatch(r"/ticket/(\d+)/reply", path)
        if m:
            tid = int(m.group(1))
            t = core.get_ticket(tid)
            if not t or not core.can_see_ticket(t, user["uid"] if user else None,
                                                core.can_manage_tickets(user)):
                return self.send(404, page("404", "<div class='card'>工单不存在</div>", user))
            if self.need_login(user):
                return
            p = self.params()
            ok, err = core.add_ticket_reply(tid, user["uid"], user["username"], p.get("content", ""),
                                            is_admin=core.can_manage_tickets(user))
            if not ok:
                return self.send(200, page("回复失败", f"<div class='err'>{esc(err)}</div>"
                                           f"<div class='card'><a href='/ticket/{tid}'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/ticket/{tid}")])

        m = re.fullmatch(r"/ticket/(\d+)/status", path)
        if m:
            if not core.can_manage_tickets(user):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            tid = int(m.group(1))
            p = self.params()
            core.set_ticket_status(tid, p.get("status", "open"), actor=user, note=p.get("note", ""))
            return self.send(303, "", headers=[("Location", f"/ticket/{tid}")])

        m = re.fullmatch(r"/ticket/(\d+)/article_audit", path)
        if m:
            if not core.can_manage_tickets(user):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            tid = int(m.group(1))
            t = core.get_ticket(tid)
            if not t or t["kind"] != "article":
                return self.send(404, page("404", "<div class='card'>工单不存在</div>", user))
            aid = int(t["article_id"] or 0)
            p = self.params()
            status = p.get("status", "")
            note = p.get("note", "")
            ok, err, info = core.audit_article_by_ticket(tid, aid, status, user, note)
            if not ok:
                return self.send(200, page("处理失败", f"<div class='err'>{esc(err)}</div>"
                                           f"<div class='card'><a href='/ticket/{tid}'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/ticket/{tid}")])

        m = re.fullmatch(r"/ticket/(\d+)/approve_perm", path)
        if m:
            if not core.can_manage_tickets(user):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            tid = int(m.group(1))
            ok, msg = core.approve_perm_ticket(tid, user)
            if not ok:
                return self.send(200, page("处理失败", f"<div class='err'>{esc(msg)}</div>"
                                           f"<div class='card'><a href='/ticket/{tid}'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/ticket/{tid}")])

        m = re.fullmatch(r"/ticket/(\d+)/make_public", path)
        if m:
            if not core.can_manage_tickets(user):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            tid = int(m.group(1))
            p = self.params()
            cid = int(p.get("contest_id", "0") or 0)
            if cid:
                conn = core.db()
                conn.execute("UPDATE contests SET domain='public' WHERE id=?", (cid,))
                conn.commit()
                conn.close()
                core.add_ticket_reply(tid, user["uid"], user["username"],
                                      f"已通过申请，比赛 #{cid} 已设为公开。", is_admin=True)
                core.set_ticket_status(tid, "done", actor=user, note=f"比赛 #{cid} 已设为公开")
            return self.send(303, "", headers=[("Location", f"/ticket/{tid}")])

        m = re.fullmatch(r"/ticket/(\d+)/approve_deactivate", path)
        if m:
            if not core.has_perm(user, "user"):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            tid = int(m.group(1))
            t = core.get_ticket(tid)
            if not t or t["kind"] != "deactivate":
                return self.send(404, page("404", "<div class='card'>工单不存在</div>", user))
            # 工单由本人发起，等价于自主注销；只打标记，不删除任何数据
            ok, msg = core.ban_user(t["uid"], by_uid=t["uid"], self_ban=True)
            if ok:
                core.add_ticket_reply(tid, user["uid"], user["username"],
                                      "注销申请已批准：账号已封禁，所有信息完整保留，UID 不复用；管理员可随时解封恢复。",
                                      is_admin=True)
                core.set_ticket_status(tid, "done", actor=user, note="注销申请已批准")
            else:
                core.add_ticket_reply(tid, user["uid"], user["username"],
                                      f"处理失败：{msg}", is_admin=True)
            return self.send(303, "", headers=[("Location", f"/ticket/{tid}")])

        # ---------- 讨论区 ----------
        if path == "/discuss/new":
            if self.need_login(user):
                return
            if core.is_muted(user):
                return self.send(200, page("已被禁言",
                                           f"<div class='err'>你当前处于禁言状态（{esc(core.mute_left_text(user))}），"
                                           f"无法发布讨论。</div><div class='card'>"
                                           f"<a href='/tickets/new?kind=perm'>提交权限变更工单申请解除 →</a></div>", user))
            p = self.params()
            new_id, err = core.create_post(user["uid"], user["username"], p.get("board", ""),
                                           p.get("problem_id", "0"), p.get("title", ""), p.get("content", ""),
                                           is_admin=core.has_perm(user, "discuss"))
            if not new_id:
                return self.send(200, page("发表失败", f"<div class='err'>{esc(err)}</div>"
                                           "<div class='card'><a href='/discuss/new'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/discuss/{new_id}")])

        m = re.fullmatch(r"/discuss/(\d+)/reply", path)
        if m:
            if self.need_login(user):
                return
            if core.is_muted(user):
                return self.send(200, page("已被禁言",
                                           f"<div class='err'>你当前处于禁言状态（{esc(core.mute_left_text(user))}），"
                                           f"无法回复讨论。</div><div class='card'>"
                                           f"<a href='/tickets/new?kind=perm'>提交权限变更工单申请解除 →</a></div>", user))
            pid = int(m.group(1))
            post = core.get_post(pid)
            if not post:
                return self.send(404, page("404", "<div class='card'>讨论不存在</div>", user))
            if post["board"] == "problem" and not self.visible(user, "problem", post["problem_id"]):
                return self.hidden_404(user, "讨论")
            p = self.params()
            ok, err = core.add_reply(pid, user["uid"], user["username"], p.get("content", ""))
            if not ok:
                return self.send(200, page("回复失败", f"<div class='err'>{esc(err)}</div>"
                                           f"<div class='card'><a href='/discuss/{pid}'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/discuss/{pid}")])

        m = re.fullmatch(r"/discuss/(\d+)/delete", path)
        if m:
            if not core.has_perm(user, "discuss"):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            core.delete_post(int(m.group(1)), actor_uid=user["uid"], actor_name=user["username"])
            return self.send(303, "", headers=[("Location", "/discuss")])

        if path == "/notifications/read_all":
            if user:
                core.mark_notifications_read(user["uid"])
            return self.send(303, "", headers=[("Location", "/notifications")])

        if path == "/login":
            p = self.params()
            u = core.check_login(p.get("username", ""), p.get("password", ""))
            if not u:
                return self.send(200, page("登录", "<div class='err'>用户名 / UID 或密码错误</div><div class='card'><a href='/login'>返回登录</a></div>", None))
            core.record_login(u["uid"], self.client_ip(), self.headers.get("User-Agent", ""))
            token = core.create_session(u["uid"])
            return self.send(303, "", headers=[("Location", "/"), ("Set-Cookie", f"oj_token={token}; Path=/; HttpOnly")])

        if path == "/register":
            p = self.params()
            uid, err = core.register_user(p.get("username", "").strip(), p.get("password", ""), p.get("nickname", "").strip())
            if not uid:
                return self.send(200, page("注册", f"<div class='err'>{esc(err)}</div><div class='card'><a href='/register'>返回注册</a></div>", None))
            core.record_login(uid, self.client_ip(), self.headers.get("User-Agent", ""))
            token = core.create_session(uid)
            return self.send(303, "", headers=[("Location", "/"), ("Set-Cookie", f"oj_token={token}; Path=/; HttpOnly")])

        if path == "/api/run":
            if self.is_public() and not user:
                return self.send(403, json.dumps({"output": "公网模式需登录后自测"}),
                                 "application/json; charset=utf-8")
            if core.judge_globally_paused():
                return self.send(200, json.dumps({"output": "站点已暂停评测，请稍后再试"},
                                                 ensure_ascii=False),
                                 "application/json; charset=utf-8")
            p = self.params()
            code, lang = p.get("code", ""), p.get("language", p.get("lang", "cpp14"))
            safe, reason = core.check_code_safety(code, lang)
            if not safe:
                return self.send(200, json.dumps({"output": reason}, ensure_ascii=False), "application/json; charset=utf-8")
            inp = p.get("input", "")
            import tempfile as _tf, shutil as _sh, subprocess as _sp
            wd = Path(_tf.mkdtemp(prefix="run_", dir=str(core.RUN_DIR)))
            _job = {"sid": 0, "uid": (user or {}).get("uid", 0),
                    "username": (user or {}).get("username", ""), "kind": "selftest"}
            try:
                ok, msg, run_cmd = core.compile_code(lang, code, wd, job=_job)
                if not ok:
                    _pre = "沙箱异常:\n" if msg.startswith(core.SB_ERR_PREFIX) else "编译错误:\n"
                    return self.send(200, json.dumps({"output": _pre + msg}, ensure_ascii=False), "application/json; charset=utf-8")
                # 快速自测同样进沙箱，避免绕过评测用自测口子提权/读服务器数据
                r = core._sb_run(run_cmd, workdir=wd, stdin_data=inp.encode("utf-8"),
                                 timeout=5, mem_bytes=256 * core.MB,
                                 cpu_seconds=6, writable=True, job=_job, phase="run")
                if getattr(r, "anomalies", None):
                    return self.send(200, json.dumps(
                        {"output": core._sandbox_reject(r.anomalies).detail},
                        ensure_ascii=False), "application/json; charset=utf-8")
                out = core._decode_console(r.stdout)
                if getattr(r, "truncated", False):
                    out += "\n[输出超过 128MB，已截断]"
                if r.stderr:
                    out += "\n[stderr]\n" + core._decode_console(r.stderr)
            except _sp.TimeoutExpired as e:
                _an = getattr(e, "anomalies", None)
                out = core._sandbox_reject(_an).detail if _an else "运行超时（5s）"
            except Exception as e:
                out = "运行错误: " + str(e)
            finally:
                _sh.rmtree(wd, ignore_errors=True)
            return self.send(200, json.dumps({"output": out}, ensure_ascii=False), "application/json; charset=utf-8")

        if path == "/submit":
            if self.need_login(user):
                return
            if self.is_public() and SUBMIT_MIN_GAP > 0:
                conn = core.db()
                last = conn.execute("SELECT created_at FROM submissions WHERE uid=? ORDER BY id DESC LIMIT 1",
                                    (user["uid"],)).fetchone()
                conn.close()
                if last:
                    try:
                        gap = (datetime.now() - datetime.strptime(last["created_at"], "%Y-%m-%d %H:%M:%S")).total_seconds()
                        if gap < SUBMIT_MIN_GAP:
                            return self.send(429, page("提交过快",
                                f"<div class='err'>提交过于频繁，请 {int(SUBMIT_MIN_GAP-gap)+1} 秒后再试</div>", user))
                    except ValueError:
                        pass
            p = self.params()
            pid = int(p.get("problem_id", 0))
            if not self.visible(user, "problem", pid):
                return self.hidden_404(user, "题目")
            chk_cid = int(p.get("contest_id", 0) or 0)
            if chk_cid and not self.visible(user, "contest", chk_cid):
                return self.hidden_404(user, "比赛")
            lang = p.get("language", p.get("lang", "cpp14"))
            code = p.get("code", "")
            conn = core.db()
            c = conn.cursor()
            got = core.read_problem_text(pid)     # 只读配置；测试数据评测时逐个读盘
            if not got or not code.strip():
                conn.close()
                return self.send(400, page("错误", "<div class='card'>题目不存在或代码为空</div>", user))
            cfg = got[2]
            cases = core.get_cases_for_judge(pid, lazy=True)
            if not cases:
                # 只有样例、没有正式测试点：不产生"空评测 AC"的假记录
                conn.close()
                return self.send(400, page("无法评测",
                    '<div class="err">本题还没有测试数据，暂时无法提交评测。</div>'
                    f'<div class="card"><a class="btn grey sm" href="/problem/{pid}">返回题目</a></div>',
                    user, "problems"))
            contest_id = int(p.get("contest_id", 0) or 0)
            vp_sid = 0
            if contest_id:
                ctrow = c.execute("SELECT start_time,end_time FROM contests WHERE id=?", (contest_id,)).fetchone()
                if ctrow:
                    now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    # 赛前/赛后不再产生比赛提交（赛后提交锁定，Hack 阶段榜单固定），转为普通练习提交；
                    # 但比赛结束后处于 VP 窗口内的提交，记在 VP 名下（单独榜单，不影响正式成绩）
                    if not (ctrow["start_time"] <= now_s <= ctrow["end_time"]):
                        vp = core.active_vp(conn, contest_id, user["uid"], now_s)
                        if vp:
                            vp_sid = vp["id"]
                        else:
                            contest_id = 0
            if contest_id and not vp_sid:
                locked = c.execute("""SELECT 1 FROM submissions WHERE contest_id=? AND uid=?
                    AND problem_id=? AND COALESCE(locked,0)=1 LIMIT 1""",
                    (contest_id, user["uid"], pid)).fetchone()
                if locked:
                    conn.close()
                    return self.send(200, page("提交被拒绝",
                        '<div class="err">该题已锁题，本场比赛内不能再提交。</div>'
                        f'<div class="card"><a href="/problem/{pid}?contest={contest_id}">返回题目</a></div>',
                        user, "problems"))
            blocked = core.judge_block_reason(pid, contest_id)
            if blocked:
                conn.close()
                return self.send(200, page("评测已暂停",
                    f'<div class="err">{esc(blocked)}</div>'
                    f'<div class="card"><p class="meta">评测恢复后可以重新提交，本次不会产生提交记录。</p>'
                    f'<a class="btn grey sm" href="/problem/{pid}">返回题目</a></div>',
                    user, "problems"))
            cur = c.execute("""INSERT INTO submissions (uid,username,problem_id,contest_id,language,status,vp)
                VALUES (?,?,?,?,?,'PENDING',?)""", (user["uid"], user["username"], pid, contest_id, lang, vp_sid))
            sid = cur.lastrowid
            conn.commit()
            conn.close()
            result = core.judge(code, lang, cases, cfg.get("scoring", "average"),
                                job={"sid": sid, "uid": user["uid"], "username": user["username"]})
            conn = core.db()
            conn.execute("UPDATE submissions SET status=?,score=?,runtime=?,detail=? WHERE id=?",
                         (result.status, result.score, result.runtime, result.detail, sid))
            conn.commit()
            conn.close()
            core.save_submission_files(user["uid"], user["username"], sid, code, lang, result)
            return self.send(303, "", headers=[("Location", f"/result/{sid}")])

        m = re.fullmatch(r"/problem/(\d+)/edit", path)
        if m:
            pid = int(m.group(1))
            got = core.read_problem_text(pid)     # 只读题面：测试数据可能几十 MB，不能在这里加载
            if not got:
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            if not self.visible(user, "problem", pid):
                return self.hidden_404(user, "题目")
            if not user or (not core.has_perm(user, "problem") and user["uid"] != got[0].get("owner_uid", 0)):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            p = self.params()
            tags_str = core.normalize_tag_string(",".join(getattr(self, "_multi", {}).get("tags", [])))
            meta = {"title": p.get("title", "").strip(), "difficulty": core.normalize_difficulty(p.get("difficulty", "入门")),
                    "tags": tags_str}
            st = {"description": p.get("description", ""), "input_desc": p.get("input_desc", ""),
                  "output_desc": p.get("output_desc", ""), "data_range": p.get("data_range", ""),
                  "background": p.get("background", "")}
            cfg = {"time_limit": int(p.get("time_limit", 1000) or 1000),
                   "memory_limit": int(float(p.get("memory_limit", 256) or 256) * core.MB)}
            # 多组样例：整份替换（空行忽略），正式测试点一个不动（只按文件名平移序号）
            m_in = getattr(self, "_multi", {}).get("sample_in")
            m_out = getattr(self, "_multi", {}).get("sample_out")
            core.update_problem(pid, meta=meta, statement=st, config=cfg)
            if m_in is not None or m_out is not None:
                m_in, m_out = (m_in or [""]), (m_out or [""])
                new_samples = []
                for i in range(max(len(m_in), len(m_out))):
                    si = m_in[i] if i < len(m_in) else ""
                    so = m_out[i] if i < len(m_out) else ""
                    if si.strip() or so.strip():
                        new_samples.append((si, so))
                core.replace_samples(pid, new_samples, time_limit=cfg["time_limit"],
                                     memory_limit=cfg["memory_limit"])
            if core.has_perm(user, "problem") and "domain" in p:
                core.set_problem_domain(pid, p.get("domain", "public"))
            core.set_problem_allow_solution(pid, "allow_solution" in p)
            return self.send(303, "", headers=[("Location", f"/problem/{pid}")])

        m = re.fullmatch(r"/problem/(\d+)/data/(\d+)", path)
        if m:
            pid, idx = int(m.group(1)), int(m.group(2))
            got = core.read_problem_text(pid)
            if not got:
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            if not self.visible(user, "problem", pid):
                return self.hidden_404(user, "题目")
            if not user or (not core.has_perm(user, "problem") and user["uid"] != got[0].get("owner_uid", 0)):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            p = self.params()
            _, cfg = core._load_case_cfg(pid)
            if cfg and idx < len(cfg):
                old = cfg[idx]
                # 只写提交上来的字段：超大文件在页面上是预览（没有 textarea），
                # 这里的 input/output 就是 None，绝不会用预览把真文件覆盖掉
                tl = p.get("time_limit") or old.get("time_limit", 1000)
                ml = p.get("memory_limit")
                ml = int(float(ml) * core.MB) if ml else old.get("memory_limit", 256 * core.MB)
                sc = p.get("score")
                core.update_case(pid, idx,
                                 input_text=p.get("input"),
                                 output_text=p.get("output"),
                                 time_limit=int(tl),
                                 memory_limit=int(ml),
                                 score=0 if sc in (None, "") else int(sc))
            return self.send(303, "", headers=[("Location", f"/problem/{pid}/data")])

        m = re.fullmatch(r"/problem/(\d+)/data/add", path)
        if m:
            pid = int(m.group(1))
            got = core.read_problem_text(pid)
            if not got:
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            if not self.visible(user, "problem", pid):
                return self.hidden_404(user, "题目")
            if not user or (not core.has_perm(user, "problem") and user["uid"] != got[0].get("owner_uid", 0)):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            p = self.params()
            cfg = got[2]
            _, tcfg = core._load_case_cfg(pid)
            core.insert_case(pid, len(tcfg or []), p.get("input", ""), p.get("output", ""),
                             is_sample=0,
                             time_limit=cfg.get("time_limit", 1000),
                             memory_limit=cfg.get("memory_limit", 256 * core.MB))
            return self.send(303, "", headers=[("Location", f"/problem/{pid}/data")])

        # 题目创建后仍可上传 zip：覆盖全部正式测试点，样例保留
        m = re.fullmatch(r"/problem/(\d+)/data/upload", path)
        if m:
            pid = int(m.group(1))
            got = core.read_problem_text(pid)
            if not got:
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            if not self.visible(user, "problem", pid):
                return self.hidden_404(user, "题目")
            if not user or (not core.has_perm(user, "problem") and user["uid"] != got[0].get("owner_uid", 0)):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            meta, st, cfg = got
            p = self.params()                   # 读完 body（分片上传时只有一个 token 字段）
            zip_data = b""
            tok = p.get("upload_token", "")
            if tok:
                zip_data, up_err = self._take_upload(tok, user["uid"])
                if up_err:
                    return self._data_msg(pid, "上传失败：" + up_err)
            else:
                zip_data = self._parse_upload() or b""
            if not zip_data:
                return self._data_msg(pid, "没有收到 zip 文件，请重新选择")
            tl = int(cfg.get("time_limit", 1000) or 1000)
            ml = int(cfg.get("memory_limit", 256 * core.MB) or 256 * core.MB)
            n_samples = core.sample_count(pid)
            # 流式解压落盘：1GB 级别的数据包也不会把内存打满（样例文件原地保留）
            n_tests, err = core.import_zip_cases(
                pid, zip_data, time_limit=tl, memory_limit=ml,
                scoring=cfg.get("scoring", "average"),
                is_admin=core.has_perm(user, "problem"))
            if err:
                return self._data_msg(pid, "上传失败：" + err)
            return self._data_msg(pid, f"已用压缩包覆盖 {n_tests} 个测试点（保留 {n_samples} 组样例）")

        m = re.fullmatch(r"/problem/(\d+)/data/add_sample", path)
        if m:
            pid = int(m.group(1))
            got = core.read_problem_text(pid)
            if not got:
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            if not self.visible(user, "problem", pid):
                return self.hidden_404(user, "题目")
            if not user or (not core.has_perm(user, "problem") and user["uid"] != got[0].get("owner_uid", 0)):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            cfg = got[2]
            p = self.params()
            ip, op = p.get("input", ""), p.get("output", "")
            if not (ip.strip() or op.strip()):
                return self._data_msg(pid, "样例内容为空，没有添加")
            # 插在最后一个样例之后，正式测试点整体后移（只改名，不读内容）
            core.insert_case(pid, core.sample_count(pid), ip, op, is_sample=1,
                             time_limit=cfg.get("time_limit", 1000),
                             memory_limit=cfg.get("memory_limit", 256 * core.MB))
            return self._data_msg(pid, "已添加一组样例")

        m = re.fullmatch(r"/problem/(\d+)/data/(\d+)/delete", path)
        if m:
            pid, idx = int(m.group(1)), int(m.group(2))
            got = core.read_problem_text(pid)
            if not got:
                return self.send(404, page("404", "<div class='card'>题目不存在</div>", user))
            if not self.visible(user, "problem", pid):
                return self.hidden_404(user, "题目")
            if not user or (not core.has_perm(user, "problem") and user["uid"] != got[0].get("owner_uid", 0)):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            if core.delete_case(pid, idx, only_sample=True):
                return self._data_msg(pid, "已删除该样例")
            return self._data_msg(pid, "只能删除样例（测试点请直接覆盖上传）")

        if path == "/create_problem":
            if self.need_login(user):
                return
            ok, msg = core.quota_check(user["uid"], "problem")
            if not ok:
                return self.send(403, page("403", f"<div class='err'>{esc(msg)}</div>", user))
            p = self.params()
            title = p.get("title", "").strip()
            if not title:
                return self.send(400, page("错误", "<div class='card'>标题不能为空</div>", user))
            tags_str = core.normalize_tag_string(",".join(getattr(self, "_multi", {}).get("tags", [])))
            # 数据包来源：优先用分片上传拼好的临时文件（浏览器把大 zip 切块传上来），
            # 否则读常规 multipart 单请求上传
            zip_data = b""
            tok = p.get("upload_token", "")
            if tok:
                zip_data, up_err = self._take_upload(tok, user["uid"])
                if up_err:
                    return self.send(400, page("错误", f"<div class='err'>{esc(up_err)}</div>"
                                                         "<div class='card'><a href='/create_problem'>返回重试</a></div>", user))
            elif "multipart/form-data" in self.headers.get("Content-Type", ""):
                zip_data = self._parse_upload() or b""
            tl = int(p.get("time_limit", 1000) or 1000)
            ml = int(float(p.get("memory_limit", 256) or 256) * core.MB)
            scoring = p.get("scoring", "average")
            # 校验限额（普通用户）；zip 里的测试点数量/总量在下面流式导入时再校验
            if not core.has_perm(user, "problem"):
                if tl > 60000:
                    return self.send(400, page("错误", "<div class='err'>单测试点时限不得超过 60s</div>", user))
                if ml > core.GB:
                    return self.send(400, page("错误", "<div class='err'>空间限制不得超过 1GiB</div>", user))
            conn = core.db()
            c = conn.cursor()
            is_admin = core.has_perm(user, "problem")
            owner_uid = user["uid"]
            if is_admin:
                raw_provider = (p.get("provider", "") or "").strip()
                if raw_provider:
                    if raw_provider.isdigit():
                        prow = c.execute("SELECT uid FROM users WHERE uid=?", (int(raw_provider),)).fetchone()
                    else:
                        prow = c.execute("SELECT uid FROM users WHERE username=?", (raw_provider,)).fetchone()
                    if not prow:
                        conn.close()
                        return self.send(400, page("错误",
                            f"<div class='err'>题目提供者不存在：{esc(raw_provider)}</div>"
                            "<div class='card'><a href='/create_problem'>返回重试</a></div>", user))
                    owner_uid = prow["uid"]
            dom = core.normalize_domain(p.get("domain", "public")) if is_admin else "public"
            cur = c.execute("""INSERT INTO problems (owner_uid,title,description,difficulty,tags,time_limit,memory_limit,scoring,domain)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (owner_uid, title, p.get("description", ""), core.normalize_difficulty(p.get("difficulty", "入门")),
                 tags_str, tl, ml, scoring, dom))
            pid = cur.lastrowid
            conn.commit()
            conn.close()
            # 写独立文件夹：样例（支持多组），正式数据从 zip 流式导入
            samples = []
            m_in = getattr(self, "_multi", {}).get("sample_in") or [p.get("sample_in", "")]
            m_out = getattr(self, "_multi", {}).get("sample_out") or [p.get("sample_out", "")]
            for i in range(max(len(m_in), len(m_out))):
                si = m_in[i] if i < len(m_in) else ""
                so = m_out[i] if i < len(m_out) else ""
                if si.strip() or so.strip():
                    samples.append((si, so, tl, ml, 0, 1))
            meta = {"id": pid, "title": title, "difficulty": core.normalize_difficulty(p.get("difficulty", "入门")),
                    "tags": tags_str, "owner_uid": owner_uid}
            statement = {"description": p.get("description", ""), "input_desc": p.get("input_desc", ""),
                         "output_desc": p.get("output_desc", ""), "data_range": p.get("data_range", ""),
                         "background": p.get("background", ""), "hint": p.get("hint", "")}
            config = {"time_limit": tl, "memory_limit": ml, "scoring": scoring}
            core.set_problem_allow_solution(pid, "allow_solution" in p)
            core.write_problem_files(pid, meta, statement, config, samples)
            if zip_data:
                n_tests, zerr = core.import_zip_cases(
                    pid, zip_data, time_limit=tl, memory_limit=ml, scoring=scoring,
                    is_admin=core.has_perm(user, "problem"))
                if zerr:
                    core.delete_problem(pid)      # 回滚，别留半成品
                    return self.send(400, page("错误", f"<div class='err'>{esc(zerr)}</div>"
                                                       "<div class='card'><a href='/create_problem'>返回重试</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/problem/{pid}")])

        # ===================== 预设标签管理 =====================
        if path == "/tags/add":
            if not core.has_perm(user, "problem"):
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
            p = self.params()
            ok, err = core.add_tag(p.get("name", ""), p.get("color", ""))
            if not ok:
                return self.send(200, page("添加标签失败", f"<div class='err'>{esc(err)}</div>"
                                           "<div class='card'><a href='/tags'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", "/tags")])

        if path == "/tags/delete":
            if not core.has_perm(user, "problem"):
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
            raw = (self.params().get("id", "") or "").strip()
            if raw.isdigit():
                core.delete_tag(int(raw))
            return self.send(303, "", headers=[("Location", "/tags")])

        # ===================== 管理员操作 =====================
        ADMIN_POSTS = ("/admin/delete_problem", "/admin/delete_contest", "/admin/ban_user",
                       "/admin/unban_user", "/admin/rejudge_one", "/admin/rejudge_problem",
                       "/admin/rejudge_contest", "/admin/rejudge_all", "/admin/set_domain",
                       "/admin/set_perms", "/admin/mute_user", "/admin/unmute_user",
                       "/admin/punish_user", "/admin/unpunish_user", "/admin/sandbox_test",
                       "/admin/sandbox_bench", "/admin/judge_pause", "/admin/judge_stop",
                       "/admin/bulk_user", "/admin/bulk_delete", "/admin/delete_ticket",
                       "/admin/rename_user", "/admin/reset_password",
                       "/admin/ip_ban", "/admin/ip_unban")
        if path in ADMIN_POSTS:
            if self.need_login(user):
                return
            # 各操作映射到具体权限
            _NEED = {"/admin/delete_problem": "problem", "/admin/delete_contest": "contest",
                     "/admin/set_domain": None,  # 根据 kind 再判
                     "/admin/ban_user": "user", "/admin/unban_user": "user",
                     "/admin/mute_user": "user", "/admin/unmute_user": "user",
                     "/admin/punish_user": "user", "/admin/unpunish_user": "user",
                     "/admin/rejudge_one": "submit", "/admin/rejudge_problem": "submit",
                     "/admin/rejudge_contest": "submit", "/admin/rejudge_all": "submit",
                     "/admin/set_perms": "SUPER", "/admin/sandbox_test": "SUPER",
                     "/admin/sandbox_bench": "SUPER", "/admin/ip_ban": "SUPER",
                     "/admin/ip_unban": "SUPER",
                     "/admin/judge_pause": "submit", "/admin/judge_stop": "submit",
                     "/admin/bulk_user": None, "/admin/bulk_delete": None,
                     "/admin/rename_user": "user", "/admin/reset_password": "user",
                     "/admin/delete_ticket": "ticket"}
            need = _NEED.get(path)
            if need == "SUPER":
                if user["uid"] != 1:
                    return self.send(403, page("403", "<div class='card'><h1>无权限</h1><p>仅超级管理员可分配权限</p></div>", user))
            elif need is None:
                kind_guess = "problem" if path == "/admin/set_domain" else None
                if kind_guess and not core.has_perm(user, kind_guess):
                    return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
            elif need and not core.has_perm(user, need):
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
            p = self.params()
            msg = ""
            # 操作完回到原来的选项卡（表单里由页面脚本自动带上 tab）
            _tb = (p.get("tab") or "").strip()
            MSGBACK = ("/manage?" + (("tab=" + urllib.parse.quote(_tb) + "&") if _tb else "") + "msg=")

            if path == "/admin/set_domain":
                kind = p.get("kind", "")
                if kind not in ("problem", "contest") or not core.has_perm(user, kind):
                    return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))

            if path == "/admin/set_perms":
                uid = int(p.get("uid", 0))
                if uid == 1:
                    return self.send(303, "", headers=[("Location", MSGBACK +
                                                       urllib.parse.quote("超级管理员权限不可修改"))])
                pd = {k: bool(p.get("p_" + k)) for k, _, _ in core.PERMISSIONS}
                core.set_perms(uid, pd)
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote("已更新用户权限"))])

            if path == "/admin/set_domain":
                kind, ident, d = p.get("kind", ""), p.get("id", ""), p.get("domain", "public")
                if kind not in ("problem", "contest") or not str(ident).isdigit():
                    return self.send(303, "", headers=[("Location", MSGBACK +
                                                       urllib.parse.quote("参数不合法"))])
                nd = (core.set_problem_domain(int(ident), d) if kind == "problem"
                      else core.set_contest_domain(int(ident), d))
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote("已设为「" + core.DOMAIN_LABELS[nd] + "」域"))])

            if path == "/admin/judge_pause":
                scope = p.get("scope", "")
                on = str(p.get("on", "0")) == "1"
                try:
                    target = int(p.get("target", 0) or 0)
                except ValueError:
                    target = 0
                if scope == "global":
                    core.set_judge_global_paused(on)
                    msg = "已暂停全站评测" if on else "已恢复全站评测"
                elif scope == "problem" and target:
                    core.set_problem_judge_paused(target, on)
                    msg = "题目 #%d 评测已%s" % (target, "暂停" if on else "恢复")
                elif scope == "contest" and target:
                    core.set_contest_judge_paused(target, on)
                    msg = "比赛 #%d 评测已%s" % (target, "暂停" if on else "恢复")
                else:
                    msg = "参数不正确"
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg))])

            if path == "/admin/judge_stop":
                try:
                    stop_sid = int(p.get("sid", 0) or 0)
                except ValueError:
                    stop_sid = 0
                if stop_sid > 0:
                    killed = core.cancel_judge(stop_sid)
                    msg = "已停止提交 #%d 的评测（结束 %d 个容器）" % (stop_sid, killed)
                else:
                    killed = core.cancel_all_judges()
                    msg = "已停止全部运行中的评测（结束 %d 个容器）" % killed
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg))])

            if path == "/admin/sandbox_test":
                r = core.sandbox_selftest()
                if r.get("ok"):
                    msg = "沙箱自检通过（%s）：容器内看不到 OJ 数据、无网络、无法提权。" % r.get("backend", "")
                else:
                    msg = "沙箱自检未通过：%s" % (r.get("err") or r.get("out") or "未知原因")[:160]
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg))])

            if path == "/admin/sandbox_bench":
                b = core.sandbox_bench(10)
                msg = ("容器启动开销：平均 %sms（最快 %sms / 最慢 %sms，%d 次）。"
                       "每个测试点都是全新容器，整题评完还会再收尾重建一次，"
                       "这个开销可以直接接受。" % (b.get("avg_ms"), b.get("min_ms"),
                                                    b.get("max_ms"), b.get("rounds")))
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg))])

            if path == "/admin/delete_problem":
                ok, msg = core.delete_problem(int(p.get("pid", 0)))
                return self.send(303, "", headers=[("Location", MSGBACK + urllib.parse.quote(msg))])

            if path == "/admin/delete_contest":
                ok, msg = core.delete_contest(int(p.get("cid", 0)))
                return self.send(303, "", headers=[("Location", MSGBACK + urllib.parse.quote(msg))])

            if path == "/admin/ban_user":
                ok, msg = core.ban_user(int(p.get("uid", 0)), by_uid=user["uid"])
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg or "已封禁该用户"))])

            if path == "/admin/unban_user":
                ok, msg = core.unban_user(int(p.get("uid", 0)))
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg or "已解封该用户"))])

            if path == "/admin/rename_user":
                ok, msg = core.admin_rename_user(int(p.get("uid", 0)), p.get("username", ""))
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg))])

            if path == "/admin/reset_password":
                ok, pwd, who = core.admin_reset_password(int(p.get("uid", 0)), p.get("length", "12"))
                if not ok:
                    return self.send(303, "", headers=[("Location", MSGBACK +
                                                       urllib.parse.quote(who))])
                self_note = ('<div class="warnbox">你重置的是自己的密码，当前登录态已失效 —— '
                             '请记住新密码，下一次跳转后需要重新登录。</div>'
                             if user and int(p.get("uid", 0)) == user["uid"] else "")
                body = f"""<div class="card" style="max-width:640px;margin:36px auto">
<h1>密码已重置</h1>{self_note}
<p>用户 <b>{esc(who)}</b>（UID {int(p.get("uid", 0))}）的新密码：</p>
<p><code id="newPw" style="font-size:17px;letter-spacing:.5px;padding:6px 12px">{esc(pwd)}</code></p>
<p class="meta">这条密码只显示这一次，请转告用户并让他尽快到「设置」里改掉；
该用户在其他设备上的登录态已全部失效。</p>
<div class="btnline"><button class="btn" type="button"
 onclick="ojCopyText(document.getElementById('newPw').textContent, this)">复制密码</button>
<a class="btn grey" href="/manage">返回管理面板</a></div></div>"""
                return self.send(200, page("密码已重置", body, user, "manage"))

            if path == "/admin/bulk_user":
                ids = [x.strip() for x in self._multi.get("uids", []) if x.strip().isdigit()]
                action = p.get("action", "ban")
                if not ids:
                    return self.send(303, "", headers=[("Location", MSGBACK +
                                                       urllib.parse.quote("没有选中任何用户"))])
                if action == "delete":
                    if user["uid"] != 1:
                        return self.send(403, page("403", "<div class='card'><h1>无权限</h1>"
                                                   "<p>彻底删除用户仅超级管理员可用</p></div>", user))
                    okn, fail = 0, []
                    for one in ids:
                        good, msg = core.purge_user(int(one))
                        if good:
                            okn += 1
                        else:
                            fail.append(msg)
                    msg = f"已彻底删除 {okn} 个用户及其全部内容"
                    if fail:
                        msg += "；跳过：" + "；".join(fail[:3])
                elif action == "unban":
                    okn = 0
                    for one in ids:
                        good, _ = core.unban_user(int(one))
                        okn += 1 if good else 0
                    msg = f"已解封 {okn} 个用户"
                else:
                    if not core.has_perm(user, "user"):
                        return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
                    okn, fail = core.bulk_ban([int(x) for x in ids], by_uid=user["uid"])
                    msg = f"已封禁 {okn} 个用户"
                    if fail:
                        msg += "；跳过：" + "；".join(fail[:3])
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg))])

            if path == "/admin/bulk_delete":
                kind = p.get("kind", "")
                ids = [x.strip() for x in self._multi.get("ids", []) if x.strip().isdigit()]
                need = {"discussion": "discuss", "ticket": "ticket", "article": "solution",
                        "submission": "submit"}.get(kind)
                if not need:
                    return self.send(303, "", headers=[("Location", MSGBACK +
                                                       urllib.parse.quote("不支持的类型"))])
                if not core.has_perm(user, need):
                    return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
                if not ids:
                    return self.send(303, "", headers=[("Location", MSGBACK +
                                                       urllib.parse.quote("没有选中任何条目"))])
                okn, fail = core.bulk_delete(kind, [int(x) for x in ids],
                                             actor_uid=user["uid"], actor_name=user["username"])
                label = {"discussion": "讨论", "ticket": "工单", "article": "专栏",
                         "submission": "提交"}[kind]
                msg = f"已删除 {okn} 条{label}"
                if fail:
                    msg += "；失败 " + str(len(fail)) + " 条"
                back = p.get("back", "") or "/manage"
                if not back.startswith("/"):
                    back = "/manage"
                if back == "/manage":    # 回管理面板时保留当前选项卡
                    loc = MSGBACK + urllib.parse.quote(msg)
                else:
                    sep = "&" if "?" in back else "?"
                    loc = back + sep + "msg=" + urllib.parse.quote(msg)
                return self.send(303, "", headers=[("Location", loc)])

            if path == "/admin/delete_ticket":
                ok, msg = core.delete_ticket(int(p.get("tid", 0)), actor_name=user["username"])
                back = p.get("back", "") or "/tickets"
                if not back.startswith("/"):
                    back = "/tickets"
                if back == "/manage":
                    loc = MSGBACK + urllib.parse.quote(msg or "已删除工单")
                else:
                    sep = "&" if "?" in back else "?"
                    loc = back + sep + "msg=" + urllib.parse.quote(msg or "已删除工单")
                return self.send(303, "", headers=[("Location", loc)])

            if path == "/admin/ip_ban":
                ip, reason = p.get("ip", "").strip(), p.get("reason", "").strip()
                ok, msg = core.ban_ip(ip, reason, by_uid=user["uid"])
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg))])

            if path == "/admin/ip_unban":
                ok, msg = core.unban_ip(p.get("ip", "").strip())
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg))])

            if path == "/admin/mute_user":
                try:
                    days = int(p.get("days", "0") or 0)
                except ValueError:
                    days = 0
                ok, msg = core.mute_user(int(p.get("uid", 0)), days=days,
                                         reason=p.get("reason", ""), by_uid=user["uid"])
                back = p.get("back", "") or "/manage"
                if not back.startswith("/"):
                    back = "/manage"
                body_msg = msg or ("已禁言" if ok else "操作失败")
                if back == "/manage":
                    loc = MSGBACK + urllib.parse.quote(body_msg)
                else:
                    sep = "&" if "?" in back else "?"
                    loc = back + sep + "msg=" + urllib.parse.quote(body_msg)
                return self.send(303, "", headers=[("Location", loc)])

            if path == "/admin/unmute_user":
                ok, msg = core.unmute_user(int(p.get("uid", 0)), by_uid=user["uid"])
                back = p.get("back", "") or "/manage"
                if not back.startswith("/"):
                    back = "/manage"
                body_msg = msg or "已解除禁言"
                if back == "/manage":
                    loc = MSGBACK + urllib.parse.quote(body_msg)
                else:
                    sep = "&" if "?" in back else "?"
                    loc = back + sep + "msg=" + urllib.parse.quote(body_msg)
                return self.send(303, "", headers=[("Location", loc)])

            if path == "/admin/punish_user":
                ok, msg = core.punish_user(int(p.get("uid", 0)), reason=p.get("reason", ""),
                                           credit_delta=p.get("delta", "20"),
                                           by_uid=user["uid"], by_name=user["username"])
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg or ("已处罚" if ok else "操作失败")))])

            if path == "/admin/unpunish_user":
                ok, msg = core.unpunish_user(int(p.get("uid", 0)), by_uid=user["uid"],
                                             by_name=user["username"])
                return self.send(303, "", headers=[("Location", MSGBACK +
                                                   urllib.parse.quote(msg or ("已撤销处罚" if ok else "操作失败")))])

            if path == "/admin/rejudge_one":
                ok, status, msg = core.rejudge_one(int(p.get("sid", 0)))
                return self.send(303, "", headers=[("Location", f"/result/{p.get('sid', 0)}")])

            if path in ("/admin/rejudge_problem", "/admin/rejudge_contest", "/admin/rejudge_all"):
                if path == "/admin/rejudge_problem":
                    kind, target = "problem", p.get("pid", "")
                elif path == "/admin/rejudge_contest":
                    kind, target = "contest", p.get("cid", "")
                else:
                    kind, target = p.get("kind", ""), p.get("target", "")
                if kind not in ("problem", "contest") or not str(target).isdigit():
                    return self.send(303, "", headers=[("Location", MSGBACK +
                                                       urllib.parse.quote("参数不合法"))])
                label = ("题目" if kind == "problem" else "比赛") + " #" + str(target)
                n, err = start_rejudge_job(kind, int(target), label)
                msg = err or f"已启动批量重测：{label} 共 {n} 条提交"
                return self.send(303, "", headers=[("Location", MSGBACK + urllib.parse.quote(msg))])

        # ===================== 普通用户：编辑/删除自己的比赛 =====================
        m = re.fullmatch(r"/contest/(\d+)/edit", path)
        if m:
            cid = int(m.group(1))
            if self.need_login(user):
                return
            conn = core.db()
            ct = conn.execute("SELECT owner_uid FROM contests WHERE id=?", (cid,)).fetchone()
            conn.close()
            if not ct:
                return self.send(404, page("404", "<div class='card'>比赛不存在</div>", user))
            if not self.visible(user, "contest", cid):
                return self.hidden_404(user, "比赛")
            if not core.has_perm(user, "contest") and user["uid"] != ct["owner_uid"]:
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
            p = self.params()
            fields = {"title": p.get("title", "").strip(),
                      "description": p.get("description", ""),
                      "start_time": p.get("start_time", ""),
                      "end_time": p.get("end_time", "")}
            fields.update(core.parse_contest_form(p))
            # 每题满分：按当前赛题顺序对齐写入 problem_scores（ICPC 不使用，值仍保留）
            conn2 = core.db()
            cur_ct = conn2.execute("SELECT problem_ids,problem_scores FROM contests WHERE id=?", (cid,)).fetchone()
            conn2.close()
            if cur_ct:
                pids = [x.strip() for x in str(cur_ct["problem_ids"] or "").split(",") if x.strip()]
                old_scores = core.contest_scores_map(cur_ct)
                mp = {}
                for pid in pids:
                    key = "score_" + pid
                    if key in p:
                        try:
                            mp[pid] = max(0, min(100000, int(float(p[key]))))
                        except (ValueError, TypeError):
                            mp[pid] = old_scores.get(pid, 100)
                    else:
                        mp[pid] = old_scores.get(pid, 100)
                fields["problem_scores"] = core.serialize_scores(pids, mp)
            core.update_contest(cid, fields)  # problem_ids 由 add/remove 接口单独维护
            if core.has_perm(user, "contest") and "domain" in p:
                core.set_contest_domain(cid, p.get("domain", "public"))
            return self.send(303, "", headers=[("Location", f"/contest/{cid}")])

        m = re.fullmatch(r"/contest/(\d+)/add_problem", path)
        if m:
            cid = int(m.group(1))
            if self.need_login(user):
                return
            conn = core.db()
            ct = conn.execute("SELECT owner_uid,domain,problem_ids,problem_scores FROM contests WHERE id=?", (cid,)).fetchone()
            conn.close()
            if not ct:
                return self.send(404, page("404", "<div class='card'>比赛不存在</div>", user))
            if not core.can_see_row(user, ct, "contest"):
                return self.hidden_404(user, "比赛")
            is_admin = core.has_perm(user, "contest")
            if not is_admin and user["uid"] != ct["owner_uid"]:
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
            raw = (self.params().get("problem_id", "") or "").strip()
            err = ""
            if not re.fullmatch(r"\d+", raw):
                err = "只能输入题号（数字）"
            else:
                pid = int(raw)
                conn = core.db()
                pp = conn.execute("SELECT id,domain FROM problems WHERE id=?", (pid,)).fetchone()
                conn.close()
                chosen = [x.strip() for x in ct["problem_ids"].split(",") if x.strip()]
                if not pp or not core.can_see_row(user, pp, "problem"):
                    err = "题目不存在或不可见"
                elif str(pid) in chosen:
                    err = "该题目已在赛题列表中"
                elif not is_admin and len(chosen) >= MAX_CONTEST_PROBLEMS:
                    err = f"普通用户最多添加 {MAX_CONTEST_PROBLEMS} 道赛题"
                else:
                    chosen.append(str(pid))
                    mp = core.contest_scores_map(ct)
                    mp[str(pid)] = 100
                    new_scores = core.serialize_scores(chosen, mp)
                    conn = core.db()
                    conn.execute("UPDATE contests SET problem_ids=?, problem_scores=? WHERE id=?",
                                 (",".join(chosen), new_scores, cid))
                    conn.commit()
                    conn.close()
                    return self.send(303, "", headers=[("Location", f"/contest/{cid}/edit")])
            return self.send(200, page("添加赛题失败", f"<div class='err'>{esc(err)}</div>"
                                       f"<div class='card'><a href='/contest/{cid}/edit'>返回编辑</a></div>", user))

        m = re.fullmatch(r"/contest/(\d+)/remove_problem", path)
        if m:
            cid = int(m.group(1))
            if self.need_login(user):
                return
            conn = core.db()
            ct = conn.execute("SELECT owner_uid,domain,problem_ids,problem_scores FROM contests WHERE id=?", (cid,)).fetchone()
            conn.close()
            if not ct:
                return self.send(404, page("404", "<div class='card'>比赛不存在</div>", user))
            if not core.can_see_row(user, ct, "contest"):
                return self.hidden_404(user, "比赛")
            is_admin = core.has_perm(user, "contest")
            if not is_admin and user["uid"] != ct["owner_uid"]:
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
            p = self.params()  # POST body 只能读一次，后续都用同一个 dict
            raw = (p.get("problem_id", "") or "").strip()
            if re.fullmatch(r"\d+", raw):
                drop = str(int(raw))
                chosen = [x.strip() for x in ct["problem_ids"].split(",") if x.strip() and x.strip() != drop]
                mp = core.contest_scores_map(ct)
                new_scores = core.serialize_scores(chosen, mp)
                conn = core.db()
                conn.execute("UPDATE contests SET problem_ids=?, problem_scores=? WHERE id=?",
                             (",".join(chosen), new_scores, cid))
                conn.commit()
                conn.close()
            back = (p.get("back", "") or "").strip()
            dest = f"/contest/{cid}?tab=problems" if back == "detail" else f"/contest/{cid}/edit"
            return self.send(303, "", headers=[("Location", dest)])

        m = re.fullmatch(r"/contest/(\d+)/delete", path)
        if m:
            cid = int(m.group(1))
            if self.need_login(user):
                return
            conn = core.db()
            ct = conn.execute("SELECT owner_uid,domain FROM contests WHERE id=?", (cid,)).fetchone()
            conn.close()
            if not ct:
                return self.send(404, page("404", "<div class='card'>比赛不存在</div>", user))
            if not core.can_see_row(user, ct, "contest"):
                return self.hidden_404(user, "比赛")
            if not core.has_perm(user, "contest") and user["uid"] != ct["owner_uid"]:
                return self.send(403, page("403", "<div class='card'><h1>无权限</h1></div>", user))
            core.delete_contest(cid)
            return self.send(303, "", headers=[("Location", "/contests")])

        m = re.fullmatch(r"/contest/(\d+)/vp", path)
        if m:
            cid = int(m.group(1))
            if self.need_login(user):
                return
            conn = core.db()
            ct = conn.execute("SELECT * FROM contests WHERE id=?", (cid,)).fetchone()
            if not ct or not core.can_see_row(user, ct, "contest"):
                conn.close()
                return self.hidden_404(user, "比赛")
            act = self.params().get("action", "start")
            ok = True
            if act == "stop":
                core.stop_vp(conn, cid, user["uid"])
                msg = "已结束本次 VP"
            elif act == "reset":
                sid, err = core.reset_vp(conn, ct, user)
                ok = bool(sid)
                msg = err or "已重置并重新开始 VP"
            else:
                sid, err = core.start_vp(conn, ct, user)
                ok = bool(sid)
                msg = err or "VP 已开始，计时 %d 分钟" % core.contest_duration_minutes(ct)
            conn.close()
            key = "msg" if ok else "err"
            return self.send(303, "", headers=[("Location", f"/contest/{cid}?tab=vp&{key}=" +
                                               urllib.parse.quote(msg))])

        m = re.fullmatch(r"/contest/(\d+)/rate", path)
        if m:
            cid = int(m.group(1))
            if self.need_login(user):
                return
            # 兼容旧链接：不再需要人工审批，仅触发一次系统自动结算（幂等）
            done = core.auto_settle_ratings()
            msg = ("已自动完成本场 Rating 结算" if cid in done
                   else "Rating 由系统在比赛结束后自动结算，无需手动操作")
            return self.send(303, "", headers=[("Location", f"/contest/{cid}?tab=rank&msg=" +
                                               urllib.parse.quote(msg))])

        m = re.fullmatch(r"/contest/(\d+)/hack_open", path)
        if m:
            cid = int(m.group(1))
            if self.need_login(user):
                return
            if not core.has_perm(user, "contest"):
                return self.send(403, page("403", "<div class='card'>无权限</div>", user))
            conn = core.db()
            ct = conn.execute("SELECT domain FROM contests WHERE id=?", (cid,)).fetchone()
            conn.close()
            if not ct:
                return self.send(404, page("404", "<div class='card'>比赛不存在</div>", user))
            if not core.can_see_row(user, ct, "contest"):
                return self.hidden_404(user, "比赛")
            p = self.params()
            core.set_hack_open(cid, str(p.get("value", "0")) == "1")
            return self.send(303, "", headers=[("Location", f"/contest/{cid}?tab=hack")])

        m = re.fullmatch(r"/contest/(\d+)/hack", path)
        if m:
            cid = int(m.group(1))
            if self.need_login(user):
                return
            conn = core.db()
            ct = conn.execute("SELECT * FROM contests WHERE id=?", (cid,)).fetchone()
            if not ct:
                conn.close()
                return self.send(404, page("404", "<div class='card'>比赛不存在</div>", user))
            if not core.can_see_row(user, ct, "contest"):
                conn.close()
                return self.hidden_404(user, "比赛")
            p = self.params()
            try:
                sid = int(p.get("sid", 0) or 0)
            except (ValueError, TypeError):
                sid = 0
            ok, verdict, msg, delta = core.perform_hack(
                conn, ct, user, sid, p.get("input_data", ""))
            conn.close()
            if ok and verdict == "success":
                box, extra = "flash", f"（+{delta} 分）"
            elif ok:
                box, extra = "err", f"（{delta} 分）"
            else:
                box, extra = "warnbox", ""
            body = (f'<div class="{box}">{esc(msg)}{esc(extra)}</div>'
                    f'<div class="card"><a href="/contest/{cid}?tab=hack">← 返回 Hack 页</a></div>')
            return self.send(200, page("Hack 结果", body, user, "contests"))

        m = re.fullmatch(r"/result/(\d+)/lock", path)
        if m:
            sid = int(m.group(1))
            if self.need_login(user):
                return
            conn = core.db()
            ok, msg = core.lock_submission(conn, sid, user["uid"],
                                           core.has_perm(user, "contest"))
            conn.close()
            flash = (f'<div class="flash">{esc(msg)}</div>' if ok
                     else f'<div class="err">{esc(msg)}</div>')
            return self.send(200, page("锁题", flash +
                                       f'<div class="card"><a href="/result/{sid}">← 返回评测结果</a></div>',
                                       user, "submissions"))

        m = re.fullmatch(r"/user/(\d+)/home", path)
        if m:
            uid = int(m.group(1))
            if self.need_login(user):
                return
            if user["uid"] != uid:
                return self.send(403, page("403", "<div class='card'>无权限编辑他人主页</div>", user))
            p = self.params()
            core.set_home_text(uid, p.get("home_text", ""))
            return self.send(303, "", headers=[("Location", f"/user/{uid}?tab=home")])

        # ===================== 普通用户：申请注销（发工单，不直接封禁） =====================
        if path == "/user/deactivate":
            if self.need_login(user):
                return
            p = self.params()
            if user.get("is_admin"):
                return self.send(403, page("403", "<div class='card'>管理员账号不可注销</div>", user))
            if p.get("confirm_name", "").strip() != user["username"]:
                return self.send(200, page("提交失败", "<div class='err'>用户名不匹配</div>"
                                          "<div class='card'><a href='/user/" + str(user["uid"]) + "'>返回</a></div>", user))
            # 已有未关闭的注销申请时不重复提交，直接跳到该工单
            conn = core.db()
            dup = conn.execute("SELECT id FROM tickets WHERE uid=? AND kind='deactivate' "
                               "AND status NOT IN ('done','closed','rejected')",
                               (user["uid"],)).fetchone()
            conn.close()
            if dup:
                return self.send(303, "", headers=[("Location", f"/ticket/{dup['id']}")])
            reason = (p.get("reason", "") or "").strip() or "本人申请注销账号，请管理员处理。"
            tid, err = core.create_ticket(user["uid"], user["username"], "deactivate",
                                          f"申请注销账号 · UID {user['uid']}", reason)
            if not tid:
                return self.send(200, page("提交失败", f"<div class='err'>{esc(err)}</div>"
                                          "<div class='card'><a href='/user/" + str(user["uid"]) + "'>返回</a></div>", user))
            return self.send(303, "", headers=[("Location", f"/ticket/{tid}")])

        if path == "/create_contest":
            if self.need_login(user):
                return
            ok, msg = core.quota_check(user["uid"], "contest")
            if not ok:
                return self.send(403, page("403", f"<div class='err'>{esc(msg)}</div>", user))
            p = self.params()
            title = p.get("title", "").strip()
            if not title:
                return self.send(400, page("错误", "<div class='card'>比赛名称不能为空</div>", user))
            conn = core.db()
            dom = core.normalize_domain(p.get("domain", "hidden")) if core.has_perm(user, "contest") else "hidden"
            rs = core.parse_contest_form(p)
            cur = conn.execute("""INSERT INTO contests
                (owner_uid,title,description,start_time,end_time,problem_ids,domain,rule,
                 freeze_time,penalty_min,leduo_decay,leduo_floor,cf_submit_penalty,
                 cf_time_penalty,cf_min_ratio,hack_enabled,hack_success_score,hack_fail_penalty,rated)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (user["uid"], title, p.get("description", ""),
                 core.normalize_contest_time(p.get("start_time", "2026-01-01 00:00:00")),
                 core.normalize_contest_time(p.get("end_time", "2099-12-31 23:59:59")),
                 "", dom, rs["rule"],
                 rs["freeze_time"], rs["penalty_min"], rs["leduo_decay"], rs["leduo_floor"],
                 rs["cf_submit_penalty"], rs["cf_time_penalty"], rs["cf_min_ratio"],
                 rs["hack_enabled"], rs["hack_success_score"], rs["hack_fail_penalty"], rs["rated"]))
            cid = cur.lastrowid
            conn.commit()
            conn.close()
            return self.send(303, "", headers=[("Location", f"/contest/{cid}/edit")])

        self.send(404, page("404", "<div class='card'>页面不存在</div>", user))

    def _qget(self, name, default=""):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        return (q.get(name) or [default])[0]

    def _json(self, obj, status=200):
        return self.send(status, json.dumps(obj, ensure_ascii=False),
                         "application/json; charset=utf-8")

    def _take_upload(self, token, uid):
        """取走分片上传拼好的文件：校验归属与大小，读完即删。返回 (bytes, err)。"""
        token = str(token or "")
        if not token:
            return None, ""
        with _UPLOAD_LOCK:
            rec = _UPLOADS.get(token)
            if not rec or rec["uid"] != uid:
                return None, "上传凭证无效或已过期，请重新上传"
            if rec["got"] != rec["total"]:
                return None, f"上传未完成（{rec['got']}/{rec['total']} 字节），请重新上传"
            _UPLOADS.pop(token, None)
        try:
            data = Path(rec["path"]).read_bytes()
        except OSError as e:
            return None, f"读取上传内容失败：{e}"
        finally:
            try:
                os.unlink(rec["path"])
            except OSError:
                pass
        return data, ""

    def _take_upload_file(self, token, uid):
        """取走分片上传拼好的文件，返回路径而不是 bytes。

        数据快照包动辄几百 MB，读进内存会直接把进程撑爆；导入逻辑按文件流式解压。
        """
        token = str(token or "")
        if not token:
            return None, "缺少上传凭证"
        with _UPLOAD_LOCK:
            rec = _UPLOADS.get(token)
            if not rec or rec["uid"] != uid:
                return None, "上传凭证无效或已过期，请重新上传"
            if rec["got"] != rec["total"]:
                return None, f"上传未完成（{rec['got']}/{rec['total']} 字节），请重新上传"
            _UPLOADS.pop(token, None)
        path = Path(rec["path"])
        if not path.is_file():
            return None, "上传的临时文件已不存在，请重新上传"
        return path, ""

    def _import_wait_page(self):
        return self.send(503, _IMPORT_WAIT_HTML,
                         headers=[("Retry-After", "4"), ("Cache-Control", "no-store")])

    def _data_msg(self, pid, msg):
        """测试数据页的小提示：带 msg 跳回，由页面顶部的 flash 显示。"""
        return self.send(303, "", headers=[("Location",
                        f"/problem/{pid}/data?msg=" + urllib.parse.quote(str(msg)))])

    def _parse_upload(self, prefer="datafile"):
        """取 multipart 里上传的文件字节（params 已把文件部分留成原始 bytes）。"""
        files = getattr(self, "_upload_files", None) or {}
        if prefer and files.get(prefer):
            return files[prefer][0]
        for v in files.values():
            if v:
                return v[0]
        # 兜底：老路径（例如某些自定义 POST 没有走 multipart 分支）
        try:
            ct = self.headers.get("Content-Type", "")
            m = re.search(r"boundary=(.+)", ct)
            if not m:
                return None
            boundary = m.group(1).strip('"').encode("utf-8")
            body = getattr(self, "_raw_body", b"")
            for part in body.split(b"--" + boundary):
                if b"filename=" in part and b"\r\n\r\n" in part:
                    data = part.split(b"\r\n\r\n", 1)[1]
                    if data.endswith(b"\r\n"):
                        data = data[:-2]
                    return data
        except Exception:
            pass
        return None


def main():
    core.init_db()
    core.seed_demo()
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
    if not _si.get("enabled") and os.name == "posix":
        print("[sandbox] 警告：未启用沙箱，提交代码将直接运行（apt install -y bubblewrap 后重启）",
              flush=True)
    # 服务（重新）启动时先补结算一次，覆盖停机期间结束的计分比赛
    _auto_rating_tick()
    _stale = core.fail_stale_pending()
    if _stale:
        print("[judge] 已把 %d 条上次中断的「评测中」记录标记为已中止" % _stale, flush=True)
    threading.Thread(target=_rating_daemon, args=(60,), daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"hywOJ v2 running on http://0.0.0.0:{PORT}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
