# -*- coding: utf-8 -*-
"""hywOJ 核心子模块：内容：Markdown/高亮、讨论区、专栏题解、工单、题单、练习统计。

由原 oj_core.py 按功能拆分；对外接口由 oj_core.py 统一再导出，行为不变。
"""
from .common import *
from .common import _now_str, _uval, _norm_text
from .users import mute_user, unmute_user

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
    if len(title) > MAX_TITLE_LEN:
        return None, "标题不能超过 %d 个字符" % MAX_TITLE_LEN
    if len(content) > MAX_BODY_LEN:
        return None, "正文不能超过 %d 个字符" % MAX_BODY_LEN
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
    if len(content) > MAX_BODY_LEN:
        return False, "回复不能超过 %d 个字符" % MAX_BODY_LEN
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
    if len(title) > MAX_TITLE_LEN:
        return None, "标题不能超过 %d 个字符" % MAX_TITLE_LEN
    if len(content) > MAX_ARTICLE_LEN:
        return None, "正文不能超过 %d 个字符" % MAX_ARTICLE_LEN
    dom = normalize_domain(domain)
    # 题解默认「审核中」，不再把空状态当成已通过；其它专栏文章仍为未审核（仅链接可见）
    conn = db()
    audit = "pending" if category == "solution" else ""
    cur = conn.execute("""INSERT INTO articles (uid,username,category,problem_id,title,content,audit_status,domain)
        VALUES (?,?,?,?,?,?,?,?)""", (uid, username, category, pid, title, content, audit, dom))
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
    if len(title) > MAX_TITLE_LEN:
        return False, "标题不能超过 %d 个字符" % MAX_TITLE_LEN
    if len(content) > MAX_ARTICLE_LEN:
        return False, "正文不能超过 %d 个字符" % MAX_ARTICLE_LEN
    conn = db()
    # 内容改了就回到待审核：题解不再因为「空状态」被当成已通过
    audit = "pending" if category == "solution" else ""
    conn.execute("""UPDATE articles SET category=?,problem_id=?,title=?,content=?,audit_status=?,
        audit_uid=0,audit_note='',audited_at='',updated_at=datetime('now','localtime') WHERE id=?""",
                 (category, pid, title, content, audit, aid))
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
        AND audit_status='approved'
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
    if int(reviewer.get("uid") or 0) == int(a["uid"]):
        return False, "不能审核自己发布的文章，请由其他审核员处理"
    if not has_perm(reviewer, "solution"):
        return False, "缺少题解审核权限"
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
    if len(title) > MAX_TITLE_LEN:
        return None, "标题不能超过 %d 个字符" % MAX_TITLE_LEN
    if len(content) > MAX_BODY_LEN:
        return None, "正文不能超过 %d 个字符" % MAX_BODY_LEN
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
    mgrs = conn.execute("SELECT uid FROM users WHERE (perm_ticket=1 OR uid=? OR is_admin=1) "
                        "AND is_banned=0 AND uid!=?",
                        (ADMIN_UID, uid)).fetchall()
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
    if len(content) > MAX_BODY_LEN:
        return False, "回复不能超过 %d 个字符" % MAX_BODY_LEN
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
    if int(actor.get("uid") or 0) == int(t["uid"]):
        return False, "不能审批自己提交的权限变更工单，请由其他管理员处理"
    if (t["status"] or "") not in ("open", "processing"):
        return False, "该工单已经处理完毕，不能重复审批"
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
        # 授予/解除管理权限本身也需要资格：超级管理员、持有「分配权限」的人，
        # 或已经拥有该项权限的人。但 backup / grant 两项只有超级管理员能动
        # （否则拿到「分配权限」的人就能自己造一个「备份」权限出来）。
        is_super = int(actor.get("uid") or 0) == 1
        if target in SUPER_ONLY_PERMS and not is_super:
            return False, "「%s」只有超级管理员可以授予或撤销" % dict(PERM_TARGETS)[target]
        if not is_super and not (has_perm(actor, "grant") or has_perm(actor, target)):
            return False, "你没有授予/解除该权限的资格"
        give = (action == "grant")
        cur = get_perms(t["uid"])
        cur[target] = give
        set_perms(t["uid"], cur, actor_uid=actor.get("uid") or 0)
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


