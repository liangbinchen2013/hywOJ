# -*- coding: utf-8 -*-
"""hywOJ 核心子模块：题目与测试数据：zip 解析、题目文件存储、标签、代码安全检查。

由原 oj_core.py 按功能拆分；对外接口由 oj_core.py 统一再导出，行为不变。
"""
from .common import *
from .common import _decode_console, _norm_text

# ---------- zip 测试点解析 ----------
class _ZipTooLarge(Exception):
    """zip 解压体积超限（zip 炸弹防护）。"""


# 测试数据体积上限：0 = 不限制。
#   HYWOJ_CASE_MAX_MB        单个 .in/.out 文件上限（默认 1024 MB = 1 GB）
#   HYWOJ_CASE_TOTAL_MAX_MB  一个 zip 解压后的总量上限（默认 0 = 不限，按磁盘剩余空间）
CASE_MAX_FILE = int(os.environ.get("HYWOJ_CASE_MAX_MB", "1024") or 0) * MB
CASE_MAX_TOTAL = int(os.environ.get("HYWOJ_CASE_TOTAL_MAX_MB", "0") or 0) * MB
CASE_MAX_COUNT = int(os.environ.get("HYWOJ_CASE_MAX_COUNT", "4000") or 0)   # 0 = 不限


def _read_zip_member(zf, info, max_file, budget):
    """分块读取一个 zip 成员，同时限制单文件大小与总解压量。

    zipfile 的 file_size 来自中央目录，可被恶意伪造；这里按实际读出的字节
    逐块扣预算，读到一半超限就中止，避免把虚拟机内存打满。
    max_file / budget[0] 为 0 表示不限制（总解压量交由磁盘剩余空间兜底）。
    """
    buf = bytearray()
    name = Path(info.filename).name
    with zf.open(info) as f:
        while True:
            chunk = f.read(1 << 18)
            if not chunk:
                break
            if max_file and len(buf) + len(chunk) > max_file:
                raise _ZipTooLarge(f"单个文件超过 {max_file // MB} MB：{name}")
            if budget[0] and len(chunk) > budget[0]:
                raise _ZipTooLarge(f"解压后总大小超过 {budget[1] // MB} MB，请拆分测试数据")
            buf += chunk
            if budget[0]:
                budget[0] -= len(chunk)
    return bytes(buf)


def parse_zip(data_bytes, max_total_ms=60000, max_single_mem=GB, is_admin=False):
    """解析 zip 测试数据 → (cases, error)
    cases: [(input, output, time_limit, memory_limit, score), ...]
    支持 1.in/1.out, *.in/*.ans，按编号排序
    """
    max_file = CASE_MAX_FILE   # 单个 .in/.out 上限（0 = 不限）
    max_total = CASE_MAX_TOTAL  # 解压后总量上限（0 = 不限）
    max_count = CASE_MAX_COUNT  # 文件数量上限（0 = 不限）
    tmpdir = Path(tempfile.mkdtemp(prefix="zip_", dir=str(RUN_DIR)))
    try:
        zpath = tmpdir / "data.zip"
        zpath.write_bytes(data_bytes)
        with zipfile.ZipFile(zpath) as zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            if max_count and len(infos) > max_count:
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

    data_bytes 可以是 bytes（小包），也可以是已经落在磁盘上的临时文件路径
    （str / Path，分片上传拼好的 .part）——1GB 级的包必须走路径，否则光读进来就 OOM。

    返回 (测试点数量, 错误信息)
    """
    from_path = isinstance(data_bytes, (str, Path))
    d = problem_dir(pid)
    p, cfg = _load_case_cfg(pid)
    if cfg is None:
        return 0, "题目测试点配置损坏"
    pdir = d / "data"
    pdir.mkdir(parents=True, exist_ok=True)
    nsample = sum(1 for t in cfg if t.get("is_sample"))
    max_file, max_total, max_count = CASE_MAX_FILE, CASE_MAX_TOTAL, CASE_MAX_COUNT
    tmpdir = Path(tempfile.mkdtemp(prefix="zipi_", dir=str(RUN_DIR)))
    try:
        if from_path:
            zpath = Path(data_bytes)
            if not zpath.is_file():
                return 0, "上传的临时文件已不存在，请重新上传"
        else:
            zpath = tmpdir / "data.zip"
            zpath.write_bytes(data_bytes)
            del data_bytes
        with zipfile.ZipFile(zpath) as zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            if max_count and len(infos) > max_count:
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
                            if max_file and written > max_file:
                                return 0, f"单个文件超过 {max_file // MB} MB：{info.filename}"
                            if max_total and total > max_total:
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


# 题面各段的规范顺序：**题目背景在最前**，与题面页展示顺序、洛谷的题面结构一致。
# 以前 statement.md 把「## 题目背景」追加在文件末尾，复制出来的 Markdown 背景就跑到了
# 最下面（页面里却是第一块），复制到别处还得手动搬一次。
STATEMENT_ORDER = (("题目背景", "background"), ("题目描述", "description"),
                   ("输入格式", "input_desc"), ("输出格式", "output_desc"),
                   ("数据范围", "data_range"), ("提示", "hint"))
# 兼容历史标题写法（老文件用 `# 题目描述`，还有「数据范围与提示」「说明/提示」这类别名）
_ST_HEADINGS = {
    "题目背景": "background", "题目描述": "description", "输入格式": "input_desc",
    "输出格式": "output_desc", "数据范围": "data_range", "数据范围与提示": "data_range",
    "说明/提示": "data_range", "提示": "hint",
}


def statement_markdown(st):
    """把题面 dict 拼成 Markdown：题目背景 → 题目描述 → 输入 → 输出 → 数据范围 → 提示。

    「题目描述」即使为空也留标题，保证结构稳定（老版本也一直写这一行）。
    """
    st = st or {}
    parts = []
    for heading, key in STATEMENT_ORDER:
        val = _norm_text(st.get(key, "")).strip()
        if not val and key != "description":
            continue
        parts.append(f"## {heading}\n{val}")
    return "\n\n".join(parts).rstrip() + "\n"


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
    # statement.md 用分隔标记存各段（顺序见 STATEMENT_ORDER）
    (d / "statement.md").write_text(statement_markdown(statement), encoding="utf-8")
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
    """解析 statement.md：按 `## 标题` 切段，**标题顺序任意**。

    老文件把「题目背景」写在最后（历史写法），新文件写在最前；两种都能读，
    也能读 `# 题目描述` 这种一级标题与「数据范围与提示」这类别名。
    """
    statement = {"background": "", "description": "", "input_desc": "",
                 "output_desc": "", "data_range": "", "hint": ""}
    cur = "description"
    buf = []

    def flush():
        txt = "\n".join(buf).strip()
        if txt and not statement.get(cur):
            statement[cur] = txt

    for line in str(st_text or "").splitlines():
        m = re.match(r"^\s{0,3}#{1,3}\s*(.+?)\s*$", line)
        key = _ST_HEADINGS.get(m.group(1).strip()) if m else None
        if key:
            flush()
            cur, buf = key, []
        else:
            buf.append(line)
    flush()
    return statement


def statement_markdown_of(pid):
    """题面 Markdown（「复制 Markdown」用）：无论磁盘上的文件是新顺序还是老顺序，
    都按 STATEMENT_ORDER 重新拼一遍，保证「题目背景」永远在最前。"""
    got = read_problem_text(pid)
    if not got:
        return None
    return statement_markdown(got[1])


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
    (d / "statement.md").write_text(statement_markdown(cur_st), encoding="utf-8")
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
        (r"\b(?:fopen|freopen|open64|creat|unlink|rename)\s*\(|\b(?:basic_)?(?:i|o)?fstream\b",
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
        (r"\b(?:fopen|freopen|creat|unlink|rename)\s*\(|\b(?:basic_)?(?:i|o)?fstream\b", "文件读写"),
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
        (r"\bimport\s+io\b|\bfrom\s+io\s+import\b|\b_?io\s*\.|\bFileIO\b",
         "文件读写（评测只支持标准输入输出）"),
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


def delete_problem(pid):
    """删除题目：数据库记录 + 文件夹 + 该题所有提交，并从比赛中移除该题。

    分值是按位置对齐的字符串，删除赛题时必须同步重建；文章/工单/讨论/题单里的
    引用也要清理，避免删题后分值错位或 ID 复用导致串数据。
    """
    pid = int(pid)
    pid_s = str(pid)
    conn = db()
    p = conn.execute("SELECT id,title,owner_uid FROM problems WHERE id=?", (pid,)).fetchone()
    if not p:
        conn.close()
        return False, "题目不存在"
    subs = conn.execute("SELECT id,uid,username FROM submissions WHERE problem_id=?", (pid,)).fetchall()
    # Hack 记录引用了提交号与题号，必须在删除提交前清掉
    conn.execute("DELETE FROM hacks WHERE problem_id=?", (pid,))
    conn.execute("DELETE FROM hacks WHERE sid IN (SELECT id FROM submissions WHERE problem_id=?)", (pid,))
    conn.execute("DELETE FROM testcases WHERE problem_id=?", (pid,))
    conn.execute("DELETE FROM problems WHERE id=?", (pid,))
    conn.execute("DELETE FROM submissions WHERE problem_id=?", (pid,))
    for ct in conn.execute("SELECT id,problem_ids,problem_scores FROM contests").fetchall():
        ids = [x.strip() for x in str(ct["problem_ids"] or "").split(",") if x.strip()]
        if pid_s not in ids:
            continue
        raw_scores = [x.strip() for x in str(ct["problem_scores"] or "").split(",")]
        mp = {}
        for i, one in enumerate(ids):
            v = raw_scores[i] if i < len(raw_scores) else ""
            try:
                full = max(0, min(100000, int(float(v))))
            except (TypeError, ValueError):
                full = 100
            mp[one] = full
        new_ids = [x for x in ids if x != pid_s]
        new_scores = ",".join(str(mp.get(x, 100)) for x in new_ids)
        conn.execute("UPDATE contests SET problem_ids=?,problem_scores=? WHERE id=?",
                     (",".join(new_ids), new_scores, ct["id"]))
    # 悬空引用：内容保留，但不再指向已删除的题
    conn.execute("UPDATE articles SET problem_id=0 WHERE problem_id=?", (pid,))
    conn.execute("UPDATE tickets SET problem_id=0 WHERE problem_id=?", (pid,))
    conn.execute("UPDATE discussions SET board='academic',problem_id=0 "
                 "WHERE problem_id=? AND board='problem'", (pid,))
    conn.execute("DELETE FROM problem_list_items WHERE problem_id=?", (pid,))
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




# ===================== 题目附件 =====================
# 题面里常需要附带 PDF、大样例包、图片、可执行示例等「不方便塞进 Markdown」的文件。
# 设计取舍：
#   * 文件落在 data/problems/<pid>/attach/ 下，与测试数据（data/）完全隔离，
#     评测只会读 data/，附件不会影响判题，导出数据包时会一起打包。
#   * 磁盘名用随机串（stored），展示名（filename）单独存库：既避免重名覆盖、
#     中文/特殊字符在不同文件系统上的坑，也避免有人通过文件名穿越目录。
#   * 只做下载（Content-Disposition: attachment），不在浏览器里直接解析，
#     所以上传 HTML/SVG 也不会变成存储型 XSS。
ATTACH_SUBDIR = "attach"
# 上限都可调，0 = 不限制。
#   HYWOJ_ATTACH_MAX_MB        单个附件上限（默认 1024 MB = 1 GB）
#   HYWOJ_ATTACH_MAX_COUNT     每题附件个数上限（默认 20）
#   HYWOJ_ATTACH_TOTAL_MAX_MB  每题附件总大小上限（默认 0 = 不限）
ATTACH_MAX_BYTES = int(os.environ.get("HYWOJ_ATTACH_MAX_MB", "1024") or 0) * MB
ATTACH_MAX_COUNT = int(os.environ.get("HYWOJ_ATTACH_MAX_COUNT", "20") or 0)
ATTACH_MAX_TOTAL = int(os.environ.get("HYWOJ_ATTACH_TOTAL_MAX_MB", "0") or 0) * MB  # 0 = 不限
ATTACH_NAME_MAX = 120                      # 展示文件名最大字符数
_WIN_BAD_CHARS = set('<>:"/' + chr(92) + "|?*")
_WIN_RESERVED = ({"con", "prn", "aux", "nul"}
                 | {"com%d" % i for i in range(1, 10)}
                 | {"lpt%d" % i for i in range(1, 10)})


def safe_attach_name(name):
    """把用户给的文件名清理成一个能安全落盘、也能安全显示的展示名。

    只保留 basename（去掉任何路径）、去掉控制字符与 Windows 非法字符、
    去掉首尾的点和空格、避开 Windows 保留名，最后限长（尽量保住扩展名）。
    """
    raw = str(name or "").replace("\\", "/").split("/")[-1]
    raw = "".join(ch for ch in raw if ord(ch) >= 32 and ch not in _WIN_BAD_CHARS)
    raw = raw.strip().strip(".")
    if not raw:
        return "attachment"
    if raw.split(".")[0].strip().lower() in _WIN_RESERVED:
        raw = "_" + raw
    if len(raw) > ATTACH_NAME_MAX:
        stem, dot, ext = raw.rpartition(".")
        if dot and 0 < len(ext) <= 12:
            keep = ATTACH_NAME_MAX - len(ext) - 1
            raw = (stem[:max(1, keep)] + "." + ext)
        else:
            raw = raw[:ATTACH_NAME_MAX]
    return raw or "attachment"


def problem_attach_dir(pid):
    d = problem_dir(int(pid)) / ATTACH_SUBDIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def list_problem_files(pid):
    """某题的全部附件（按上传时间排序），返回 dict 列表。"""
    conn = db()
    try:
        rows = conn.execute(
            "SELECT * FROM problem_files WHERE problem_id=? ORDER BY id", (int(pid),)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_problem_file(pid, fid):
    conn = db()
    try:
        r = conn.execute("SELECT * FROM problem_files WHERE id=? AND problem_id=?",
                         (int(fid), int(pid))).fetchone()
        return dict(r) if r else None
    finally:
        conn.close()


def problem_attach_path(pid, row):
    """附件的磁盘路径；同时校验它确实落在 attach/ 目录内（防穿越）。"""
    base = (problem_dir(int(pid)) / ATTACH_SUBDIR).resolve()
    p = (base / str(row["stored"])).resolve()
    if str(p.parent) != str(base):
        return None
    return p


def _sha256_path(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def add_problem_file(pid, filename, data=None, note="", uid=0, src_path=None):
    """保存一个附件。返回 (ok, msg, row)。

    data 为 bytes；也可以给 src_path（分片上传拼好的临时文件），走流式拷贝，
    这样 1GB 级的附件不会整个读进内存。

    校验：非空、单个 ≤1GB（可调）、个数 ≤20、总量不限（均可调）；磁盘名随机，展示名清理后存库。
    """
    pid = int(pid)
    if src_path is not None:
        try:
            size = os.path.getsize(src_path)
        except OSError as e:
            return False, "读取上传内容失败：%s" % e, None
        if size <= 0:
            return False, "附件内容为空", None
    else:
        if not data:
            return False, "附件内容为空", None
        size = len(data)
    if ATTACH_MAX_BYTES and size > ATTACH_MAX_BYTES:
        return False, "单个附件不能超过 " + human_size(ATTACH_MAX_BYTES), None
    name = safe_attach_name(filename)
    note = _norm_text(str(note or ""))[:200]
    conn = db()
    try:
        n, total = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(size),0) FROM problem_files WHERE problem_id=?",
            (pid,)).fetchone()
        if ATTACH_MAX_COUNT and int(n) >= ATTACH_MAX_COUNT:
            return False, "每道题最多 %d 个附件，请先删除一些再传" % ATTACH_MAX_COUNT, None
        if ATTACH_MAX_TOTAL and int(total) + size > ATTACH_MAX_TOTAL:
            return False, ("本题附件总大小不能超过 %s（已用 %.1f MB）"
                           % (human_size(ATTACH_MAX_TOTAL), total / 1048576.0)), None
        ext = ""
        m = re.search(r"(\.[A-Za-z0-9]{1,12})$", name)
        if m:
            ext = m.group(1).lower()
        d = problem_attach_dir(pid)
        stored = secrets.token_hex(10) + ext
        dest = d / stored
        try:
            if src_path is not None:
                shutil.copyfile(src_path, dest)
                digest = _sha256_path(dest)
            else:
                dest.write_bytes(data)
                digest = hashlib.sha256(data).hexdigest()
        except OSError as e:
            return False, "写入附件失败：%s" % e, None
        cur = conn.execute(
            "INSERT INTO problem_files(problem_id,filename,stored,size,sha256,note,uploaded_by)"
            " VALUES(?,?,?,?,?,?,?)",
            (pid, name, stored, size, digest, note, int(uid or 0)))
        conn.commit()
        row = dict(conn.execute("SELECT * FROM problem_files WHERE id=?",
                                (cur.lastrowid,)).fetchone())
        return True, "已上传附件：%s（%s）" % (name, human_size(size)), row
    except sqlite3.Error as e:
        return False, "保存附件失败：%s" % e, None
    finally:
        conn.close()


def delete_problem_file(pid, fid):
    """删除附件：先删库记录再删文件（文件删失败不影响记录一致性）。"""
    row = get_problem_file(pid, fid)
    if not row:
        return False, "附件不存在"
    conn = db()
    try:
        conn.execute("DELETE FROM problem_files WHERE id=?", (int(fid),))
        conn.commit()
    finally:
        conn.close()
    try:
        p = problem_attach_path(pid, row)
        if p and p.is_file():
            p.unlink()
    except OSError:
        pass
    return True, "已删除附件：%s" % row["filename"]


def bump_attach_download(fid):
    """附件下载计数（失败不影响下载）。"""
    try:
        conn = db()
        conn.execute("UPDATE problem_files SET downloads=COALESCE(downloads,0)+1 WHERE id=?",
                     (int(fid),))
        conn.commit()
        conn.close()
    except sqlite3.Error:
        pass


def human_size(n):
    """把字节数变成 12.3 MB / 987 KB 这样的短文本。"""
    try:
        n = float(n or 0)
    except (TypeError, ValueError):
        n = 0
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0
    return "%.1f GB" % n
