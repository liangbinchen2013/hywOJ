# -*- coding: utf-8 -*-
"""hywOJ Web 子模块：页面资产：CSS/JS、图标、布局与 page()。

由原 oj_server.py 按页面资产 / 路由 / 上传 / 基础 Handler 拆分，行为不变。
"""

import os, sys, json, html, urllib.parse, re, time, threading, secrets, shutil
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import datetime

import oj_core as core

from .state import *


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


# ---------- Markdown 实时预览 ----------
# 站内所有「支持 Markdown」的输入框都会带 data-md-preview 属性。这段脚本给每个这样的
# textarea 挂一个「预览 / 收起预览」按钮，把原文 POST 到 /md_preview 拿回渲染好的 HTML。
# 渲染在后端复用 core.md_render，所以预览效果和发布后一模一样（含 LaTeX、代码块、表格）。
# 同样必须用 raw 字符串，理由见上面的 CM_SETUP_JS。
MD_PREVIEW_JS = r"""<script>
(function(){
  function renderMath(root, tries){
    if(typeof window.renderMathInElement === 'function'){
      try{
        window.renderMathInElement(root,{throwOnError:false,delimiters:[
          {left:'$$',right:'$$',display:true},{left:'$',right:'$',display:false}
        ]});
      }catch(e){}
      return;
    }
    tries = (tries || 0) + 1;
    if(tries <= 25){ setTimeout(function(){ renderMath(root, tries); }, 200); }
  }

  function paint(el){
    var st = el._ojPv;
    if(!st){ return; }
    var val = el.value == null ? '' : String(el.value);
    if(st.done && st.lastVal === val){ return; }
    st.lastVal = val;
    st.status.textContent = '渲染中…';
    fetch('/md_preview', {
      method: 'POST',
      credentials: 'same-origin',
      headers: {'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8'},
      body: 'text=' + encodeURIComponent(val)
    }).then(function(r){
      return r.text().then(function(t){
        var j = null;
        try{ j = JSON.parse(t); }catch(e){}
        return {status: r.status, data: j};
      });
    }).then(function(res){
      var j = res.data;
      if(!j || !j.ok){
        st.done = false;
        st.lastVal = null;
        st.status.textContent = (j && j.msg) ? j.msg : ('预览失败（HTTP ' + res.status + '）');
        return;
      }
      st.html.innerHTML = (j.html && j.html.trim()) ? j.html : '<p class="meta">（还没有内容）</p>';
      st.status.textContent = j.cut
        ? ('内容过长，只预览前 ' + j.limit + ' 个字符')
        : '预览效果与发布后一致';
      st.done = true;
      renderMath(st.html, 0);
    }).catch(function(){
      st.done = false;
      st.lastVal = null;
      st.status.textContent = '预览失败：网络错误';
    });
  }

  function queue(el){
    var st = el._ojPv;
    if(!st || !st.open){ return; }
    if(st.timer){ clearTimeout(st.timer); }
    st.timer = setTimeout(function(){ st.timer = null; paint(el); }, 600);
  }

  function toggle(el){
    var st = el._ojPv;
    if(!st){ return; }
    st.open = !st.open;
    st.body.hidden = !st.open;
    st.btn.textContent = st.open ? '收起预览' : '预览';
    st.btn.className = 'md-pv-toggle' + (st.open ? ' on' : '');
    st.btn.setAttribute('aria-expanded', st.open ? 'true' : 'false');
    if(st.open){
      st.lastVal = null;          /* 打开时强制刷新一次 */
      paint(el);
    }
  }

  function build(el){
    if(el._ojPv || el.tagName !== 'TEXTAREA'){ return el._ojPv || null; }
    var wrap = document.createElement('div');
    wrap.className = 'md-pv';
    var bar = document.createElement('div');
    bar.className = 'md-pv-bar';
    var btn = document.createElement('button');
    btn.type = 'button';                  /* 千万别提交表单 */
    btn.className = 'md-pv-toggle';
    btn.textContent = '预览';
    btn.setAttribute('aria-expanded', 'false');
    var status = document.createElement('span');
    status.className = 'md-pv-status';
    status.setAttribute('aria-live', 'polite');
    bar.appendChild(btn);
    bar.appendChild(status);
    var body = document.createElement('div');
    body.className = 'md-pv-body';
    body.hidden = true;
    var html = document.createElement('div');
    html.className = 'desc md-body md-pv-html';
    body.appendChild(html);
    wrap.appendChild(bar);
    wrap.appendChild(body);
    el.parentNode.insertBefore(wrap, el.nextSibling);
    el._ojPv = {wrap: wrap, btn: btn, status: status, body: body, html: html,
                open: false, done: false, lastVal: null, timer: null};
    btn.addEventListener('click', function(e){ e.preventDefault(); toggle(el); });
    el.addEventListener('input', function(){ queue(el); });
    el.addEventListener('change', function(){ queue(el); });
    return el._ojPv;
  }

  function initAll(){
    var list = document.querySelectorAll('textarea[data-md-preview]');
    for(var i = 0; i < list.length; i++){ build(list[i]); }
  }

  window.ojMdPreviewInit = initAll;
  if(document.readyState === 'loading'){
    document.addEventListener('DOMContentLoaded', initAll);
  } else {
    initAll();
  }
})();
</script>"""


def cm_page_assets(extra_js=""):
    """CodeMirror 页面需要的 (extra_head, extra_script)。"""
    return (CDN_CODEMIRROR_CSS + CM_LIGHT_CSS), (CDN_CODEMIRROR_JS + CM_SETUP_JS + extra_js)

# 测试点方块：气泡默认在方块正上方，碰到窗口边缘时横向平移、上方不够高时翻到下方；
# 触屏没有 hover，点一下方块也能把气泡钉住（再点别处收起）。
CASE_TIP_JS = r"""<script>
(function(){
  var grids = document.querySelectorAll('.case-grid');
  if(!grids.length) return;
  function place(box){
    var tip = box.querySelector('.case-tip');
    if(!tip) return;
    box.classList.remove('tip-below');
    tip.style.marginLeft = '0px';
    var r = tip.getBoundingClientRect(), pad = 8;
    if(r.top < pad && box.getBoundingClientRect().top + box.offsetHeight + 9 + r.height
       < window.innerHeight - pad){
      box.classList.add('tip-below');
      r = tip.getBoundingClientRect();
    }
    var dx = 0;
    if(r.left < pad) dx = pad - r.left;
    else if(r.right > window.innerWidth - pad) dx = (window.innerWidth - pad) - r.right;
    if(dx) tip.style.marginLeft = Math.round(dx) + 'px';
  }
  function close(other){
    document.querySelectorAll('.case-box.open').forEach(function(x){
      if(x !== other) x.classList.remove('open');
    });
  }
  Array.prototype.forEach.call(grids, function(g){
    g.addEventListener('mouseover', function(e){
      var b = e.target.closest('.case-box'); if(b) place(b);
    });
    g.addEventListener('focusin', function(e){
      var b = e.target.closest('.case-box'); if(b) place(b);
    });
    g.addEventListener('click', function(e){
      var b = e.target.closest('.case-box'); if(!b) return;
      var was = b.classList.contains('open');
      close(b);
      if(was){ b.classList.remove('open'); } else { b.classList.add('open'); place(b); }
    });
  });
  document.addEventListener('click', function(e){
    if(!e.target.closest || !e.target.closest('.case-box')) close(null);
  });
})();
</script>"""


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
/* ===== 评测记录：洛谷风格测试点方块，详情靠悬浮气泡，不再用长列表 ===== */
.case-grid{display:flex;flex-wrap:wrap;gap:10px;margin:16px 0 8px}
.case-box{position:relative;width:106px;height:84px;border-radius:7px;color:#fff;outline:none;
  background:#7d8896;
  display:flex;flex-direction:column;align-items:center;justify-content:center;cursor:default;
  box-shadow:0 1px 2px rgba(16,35,63,.18);
  transition:transform .12s ease,box-shadow .12s ease}
.case-box:hover,.case-box:focus-visible{transform:translateY(-2px);z-index:9;
  box-shadow:0 8px 20px rgba(16,35,63,.26)}
.case-box .cb-id{position:absolute;top:5px;left:8px;font-size:11px;font-weight:600;opacity:.9;
  font-variant-numeric:tabular-nums}
.case-box .cb-st{font-size:21px;font-weight:700;letter-spacing:.02em;line-height:1.1;margin-top:11px}
.case-box .cb-meta{font-size:11px;opacity:.92;margin-top:3px;white-space:nowrap;
  font-variant-numeric:tabular-nums}
.case-box.c-AC{background:#2f9e44}
.case-box.c-WA{background:#e03131}
.case-box.c-TLE{background:#3b4a7d}
.case-box.c-MLE{background:#0b7285}
.case-box.c-RE{background:#8e3ba8}
.case-box.c-CE{background:#6b7280}
.case-box.c-OLE{background:#b26a00}
.case-box.c-SKIP,.case-box.c-CANCELLED,.case-box.c-PENDING{background:#7d8896}
.case-tip{position:absolute;left:50%;bottom:calc(100% + 9px);width:max-content;max-width:300px;
  padding:9px 12px;border-radius:8px;background:#10233f;color:#e8eef6;font-size:12px;line-height:1.65;
  text-align:left;white-space:normal;opacity:0;visibility:hidden;pointer-events:none;z-index:60;
  transform:translateX(-50%) translateY(3px);box-shadow:0 12px 28px rgba(16,35,63,.3);
  transition:opacity .12s ease,transform .12s ease}
.case-tip:after{content:"";position:absolute;left:50%;top:100%;margin-left:-5px;
  border:5px solid transparent;border-top-color:#10233f}
.case-box:hover .case-tip,.case-box:focus-visible .case-tip,.case-box.open .case-tip{
  opacity:1;visibility:visible;transform:translateX(-50%) translateY(0)}
/* 方块太靠页面上沿时气泡翻到下方 */
.case-box.tip-below .case-tip{bottom:auto;top:calc(100% + 9px);transform:translateX(-50%) translateY(-3px)}
.case-box.tip-below:hover .case-tip,.case-box.tip-below:focus-visible .case-tip,
.case-box.tip-below.open .case-tip{transform:translateX(-50%) translateY(0)}
.case-box.tip-below .case-tip:after{top:auto;bottom:100%;border-top-color:transparent;
  border-bottom-color:#10233f}
.case-tip .ct-t{display:block;font-size:13px;font-weight:700;color:#fff;margin-bottom:3px}
.case-tip .ct-row{color:#b9c6d6}
.case-tip .ct-row b{color:#fff;font-variant-numeric:tabular-nums}
.case-tip code{background:rgba(255,255,255,.14);border:0;color:#fff;padding:1px 5px}
.case-tip pre{margin:6px 0 0;padding:6px 8px;max-height:150px;overflow:auto;font-size:11px;
  background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.14);color:#f1f5f9;
  white-space:pre-wrap;overflow-wrap:anywhere}
@media(max-width:560px){.case-box{width:calc(33.333% - 7px);height:76px}
  .case-tip{max-width:240px}}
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
/* Markdown 实时预览：输入框下方的操作条 + 渲染面板（面板内用 .desc md-body，样式与正文一致） */
.md-pv{margin:6px 0 2px}
.md-pv-bar{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.md-pv-toggle{width:auto;background:#f1f5fa;color:#2f6db5;border:1px solid rgba(47,109,181,.22);
  border-radius:5px;padding:4px 13px;font-size:13px;line-height:1.5;cursor:pointer;font-family:inherit}
.md-pv-toggle:hover{background:#e4eefb}
.md-pv-toggle.on{background:#2f6db5;border-color:#2f6db5;color:#fff}
.md-pv-status{color:#64748b;font-size:12.5px}
.md-pv-body{margin-top:8px;border:1px dashed rgba(47,109,181,.30);border-radius:8px;
  background:#fbfdff;padding:2px 16px;max-height:520px;overflow:auto}
.md-pv-body[hidden]{display:none}
.md-pv-html{min-height:16px;word-break:break-word}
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
.rj-task{padding:6px 0;border-top:1px dashed rgba(47,109,181,.20);font-size:13px}
.rj-task:first-child{border-top:none;padding-top:0}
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
/* 行内徽标：只能用在 <span> 上，别把块级的 .err / .flash 套进正文（padding 会把行高撑破） */
.rule-badge.danger{background:#fdecee;color:#b3253f;border-color:rgba(208,48,80,.30)}
.rule-badge.ok{background:#e8f7ee;color:#1f7a45;border-color:rgba(77,210,122,.38)}
.rule-badge.busy{background:#fff4e2;color:#a35c06;border-color:rgba(194,118,11,.30)}
/* 危险提示块：整块淡红底 + 深红竖条，标题用行内徽标，正文正常流动 */
.rulebox.danger{background:#fdf4f5;border-left-color:#c0392b;color:#4a2028}
.rulebox.danger b{color:#8f1f2f}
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
    // 上传用途：数据导入（整站快照）不限大小，其余（题目数据 / 附件）按上限卡
    var act = form.getAttribute('action') || '';
    var kind = (act.indexOf('/admin/import_data') >= 0) ? 'import' : 'data';
    say(form, '准备上传 ' + mb(f.size) + '…');
    try {
      var r = await fetch('/upload/begin', {method:'POST', credentials:'same-origin',
        headers:{'Content-Type':'application/x-www-form-urlencoded'},
        body:'total=' + encodeURIComponent(f.size) + '&kind=' + encodeURIComponent(kind)});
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
      // 分片上传没有 multipart 头，把原始文件名单独带上（附件等功能要用）
      var fname = document.createElement('input');
      fname.type = 'hidden'; fname.name = 'upload_name'; fname.value = (f.name || '');
      form.appendChild(fname);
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
          // 优先取约定名 datafile，其它表单（如题目附件）用第一个 file 输入
          var fi = form.querySelector('input[type=file][name=datafile]')
                   || form.querySelector('input[type=file]');
          var picked = fi && fi.files && fi.files.length && fi.files[0].size > 0;
          if (!picked) {                                  // 没选文件：按普通表单走
            if (!ask(form)) { ev.preventDefault(); }
            return;
          }
          // 统一走分片：再小的文件也切片上传，避免「小文件直传」和「大文件分片」
          // 两套路径的边界问题（也绕开 Cloudflare 对单请求体积的限制）。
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

# 内联 CSS 外链成 /static/app.css?v=<内容哈希>：那 20 多 KB 样式表每页重发太浪费，
# 外链后浏览器按「一年 + immutable」缓存，整站只下载一次；CSS 改动会让版本号变化。
CSS_VERSION = hashlib.blake2b(CSS.encode("utf-8"), digest_size=8).hexdigest()[:12]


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
                 '<a href="/messages">私信</a><a href="/notifications">通知</a>'
                 '<a href="/settings">设置</a></div>' % user["uid"])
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
        account.append(("/messages", "私信", "messages", "msg",
                        core.unread_message_count(user["uid"])))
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
<link rel="stylesheet" href="/static/app.css?v=%s"></head><body class="%s">
<header><button class="menu-btn" onclick="document.body.classList.toggle('nav-open')"
  aria-label="菜单"><svg width="18" height="18" viewBox="0 0 24 24" fill="none"
  stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M3 6h18M3 12h18M3 18h18"/></svg>
</button><a class="brand" href="/">hyw<span>OJ</span></a>
<form class="topsearch" action="/problems" method="get">
<input name="q" placeholder="搜索题目 / 编号 / 标签" aria-label="搜索">
</form>%s</header>
<div class="%s">%s<main class="main">%s</main>%s</div>%s%s%s%s
<script>
document.addEventListener('click',function(e){
  if(e.target.closest('.side')||e.target.closest('.menu-btn')) return;
  document.body.classList.remove('nav-open');
});
document.addEventListener('submit',function(e){
  var f=e.target;
  if(f&&f.dataset&&f.dataset.confirm&&!window.confirm(f.dataset.confirm)){e.preventDefault();}
});
document.addEventListener('click',function(e){
  var b=e.target.closest('[data-rename-uid]');
  if(!b||!b.form) return;
  var v=window.prompt('把 UID '+b.dataset.renameUid+' 改名为（2~32 个字符，可用中文；不能含 / : * ? < > |）：',b.dataset.renameName||'');
  if(v===null){e.preventDefault();return;}
  v=v.trim();
  if(!window.confirm('确认改名为 '+v+'？该账号会保持登录状态，下次可用新用户名或 UID 登录，且不受用户 30 天改名限制。')){e.preventDefault();return;}
  if(b.form.username) b.form.username.value=v;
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
</script></body></html>""" % (esc(title), CDN_KATEX_CSS, extra_head, CSS_VERSION, body_class, user_html,
                              shell_cls, side, body, rail_html, CDN_KATEX_JS, CQQ_SCRIPT,
                              MD_PREVIEW_JS, extra_script)
def redirect(loc):
    return ("", [("Location", loc)])


class RequestTooLarge(Exception):
    """请求体超限：params() 里已直接回过 413 页面，上层只需安静收尾。"""


