# -*- coding: utf-8 -*-
"""hywOJ 核心子模块：评测引擎：沙箱调用、编译运行、排队与强制停止。

由原 oj_core.py 按功能拆分；对外接口由 oj_core.py 统一再导出，行为不变。
"""
from .common import *
from .common import _decode_console, _sandbox, _norm_text
from .problems import *

import contextlib

# ---------- 评测 ----------


class JudgeResult:
    def __init__(self, status, score=0, runtime=0, detail=""):
        self.status, self.score, self.runtime, self.detail = status, score, runtime, detail

    def to_dict(self):
        return {"status": self.status, "score": self.score, "runtime": self.runtime, "detail": self.detail}


def _norm(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.strip().split("\n")).strip()


SB_ERR_PREFIX = "沙箱异常："


class _RunFallback:
    """无沙箱环境（Windows 开发机）下模拟 RunResult 的最小对象。"""

    def __init__(self, cp):
        self.returncode = cp.returncode
        self.stdout = cp.stdout or b""
        self.stderr = cp.stderr or b""
        self.anomalies = []
        self.elapsed = 0.0
        self.extra = {}
        self.truncated = False


# ---------- 并发闸门：正常评测优先，重测任务只吃空闲的核 ----------
# 正常评测（选手提交的实时评测）最多同时跑「核数一半」个容器；单份提交内部已经按测试点
# 并行，多份提交同时进来时靠闸门兜住，避免把 VM 拖垮（并发过高会撞 RLIMIT_NPROC / 内存，
# 表现为 bwrap 报 Resource temporarily unavailable）。
_CORES = max(1, int(os.cpu_count() or 2))
_BASE_SLOTS = max(1, min(16, _CORES // 2))     # 正常评测的并发上限（也是单份提交的 worker 上限）
_EXTRA_SLOTS = 1 if _CORES >= 3 else 0         # 有重测任务时额外允许的并发（“多开一个核”）


class _SlotPool:
    """评测并发闸门：正常评测优先，重测任务低优先级。

    两类占用者：
    - normal（选手提交的实时评测）：永远能占到 base 个并发，不受重测影响；
    - rejudge（管理员重测）：只能占 normal 没用掉的额度，且只要还有重测任务在排队/运行，
      总额度就额外 +1（核数 < 3 时不额外开）。

    于是 8 核时：单份提交用 4 个核；插入重测后总额度 5（评测仍 4 核 + 重测 1 核）；
    某个测试点先跑完腾出来的核会立刻被重测用上，直到评测再次需要它们为止。
    """

    def __init__(self, base, extra):
        self.base = max(1, int(base))
        self.extra = max(0, int(extra))
        self._cv = threading.Condition()
        self.normal_active = 0      # 正在跑的 normal 容器数
        self.rejudge_active = 0     # 正在跑的 rejudge 容器数
        self.rejudge_waiting = 0    # 卡在闸门前的 rejudge 容器数

    def _capacity(self):
        """当前允许的容器总数（有重测任务时才加开额外核）。"""
        return self.base + (self.extra if (self.rejudge_active or self.rejudge_waiting) else 0)

    def _sleep(self, deadline):
        """等一次唤醒；超时返回 False（表示这一轮没抢到）。"""
        if deadline is None:
            self._cv.wait()
            return True
        remain = deadline - time.monotonic()
        if remain <= 0:
            return False
        self._cv.wait(remain)
        return True

    def acquire(self, rejudge=False, timeout=None):
        """申请一个并发额度，成功返回 True；timeout 秒内抢不到返回 False。"""
        deadline = None if timeout is None else (time.monotonic() + float(timeout))
        with self._cv:
            if rejudge:
                self.rejudge_waiting += 1
                try:
                    while self.normal_active + self.rejudge_active >= self._capacity():
                        if not self._sleep(deadline):
                            return False
                finally:
                    self.rejudge_waiting -= 1
                self.rejudge_active += 1
            else:
                while self.normal_active >= self.base:
                    if not self._sleep(deadline):
                        return False
                self.normal_active += 1
            return True

    def release(self, rejudge=False):
        with self._cv:
            if rejudge:
                self.rejudge_active = max(0, self.rejudge_active - 1)
            else:
                self.normal_active = max(0, self.normal_active - 1)
            self._cv.notify_all()

    @contextlib.contextmanager
    def hold(self, rejudge=False):
        self.acquire(rejudge)
        try:
            yield
        finally:
            self.release(rejudge)

    def stats(self):
        with self._cv:
            return {"base": self.base, "extra": self.extra,
                    "capacity": self._capacity(), "normal": self.normal_active,
                    "rejudge": self.rejudge_active, "rejudge_waiting": self.rejudge_waiting,
                    "cores": _CORES}


_SLOT_POOL = _SlotPool(_BASE_SLOTS, _EXTRA_SLOTS)


def slot_stats():
    """评测并发额度现状（管理面板 / 排障用）。"""
    return _SLOT_POOL.stats()


def _sb_run(cmd, *, workdir, stdin_data=b"", timeout=10.0, mem_bytes=0,
            writable=False, cpu_seconds=15, job=None, phase="run", monitor=True):
    """统一执行入口：编译与运行都走沙箱。

    安全默认是 fail-closed：沙箱不可用（Windows 开发机 / 未安装 bwrap / 模块缺失）
    时**拒绝执行**，返回一个 126 的“沙箱不可用”结果，绝不退化为裸 subprocess。
    只有本地开发机显式设置 HYWOJ_ALLOW_UNSANDBOXED=1 时才允许无沙箱运行（会有醒目的
    启动日志），生产环境必须保持默认。
    返回对象带 `.anomalies`（沙箱异常列表），命中即应判 RE。
    """
    enabled = bool(_sandbox is not None and getattr(_sandbox, "ENABLED", False))
    allow_raw = bool(_sandbox is not None and getattr(_sandbox, "ALLOW_UNSANDBOXED", False))

    if not enabled and not allow_raw:
        class _Blocked:
            returncode = 126
            stdout = b""
            stderr = (SB_ERR_PREFIX + "沙箱不可用，已拒绝评测（部署机请安装 bubblewrap；"
                      "本地开发可临时设置 HYWOJ_ALLOW_UNSANDBOXED=1）").encode("utf-8")
            anomalies = []
            truncated = False
            elapsed = 0.0
            extra = {}
            memory_peak = 0
            memory_exceeded = False
            cpu_ms = 0
        return _Blocked()

    with _SLOT_POOL.hold(bool((job or {}).get("rejudge"))):   # 排队时间不算进运行时间（见 r.elapsed）
        if enabled:
            return _sandbox.run(cmd, workdir=workdir, stdin_data=stdin_data, timeout=timeout,
                                mem_bytes=mem_bytes, writable=writable, cpu_seconds=cpu_seconds,
                                job=job, phase=phase, monitor=monitor)
        t0 = time.time()
        r = subprocess.run(cmd, input=stdin_data if stdin_data else None,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout, cwd=str(workdir),
                           preexec_fn=_limits_preexec(mem_bytes))
        out = _RunFallback(r)
        out.elapsed = time.time() - t0
        return out


def sandbox_info():
    """评测沙箱状态（管理面板展示用）。"""
    if _sandbox is None:
        return {"enabled": False, "backend": "模块缺失", "bwrap": ""}
    return dict(_sandbox.info())


def sandbox_selftest():
    """跑一次沙箱自检：能否编译/运行，且看不到宿主 OJ 数据。"""
    if _sandbox is None:
        return {"ok": False, "err": "沙箱模块缺失", "enabled": False, "backend": "缺失"}
    guard = [str(DB_PATH), str(PROBLEMS_DIR), str(USERS_DIR),
             str(BASE / "oj_server.py"), str(BASE / "oj_core.py")]
    return _sandbox.selftest(forbidden=guard)


def sandbox_anomalies(limit=20):
    """最近的沙箱异常记录（管理面板展示用）。"""
    if _sandbox is None:
        return []
    return _sandbox.read_anomalies(limit=limit)


def sandbox_bench(rounds=10):
    """测量容器启动开销，用于确认「每题重建沙箱」的成本。"""
    if _sandbox is None:
        return {"rounds": 0, "avg_ms": 0, "min_ms": 0, "max_ms": 0}
    return _sandbox.bench(rounds=rounds)


def _sandbox_session_end(job, workdir):
    """整题评测结束后收尾：清理残留进程并确认沙箱可继续使用。"""
    if _sandbox is None or not getattr(_sandbox, "ENABLED", False):
        return {"ms": 0, "killed": [], "anomalies": []}
    try:
        return _sandbox.session_end(job, workdir)
    except Exception as e:
        return {"ms": 0, "killed": [], "anomalies": [
            _sandbox.log_anomaly("reset_failed", job, "reset", str(e))]}


def _sandbox_reject(anomalies):
    """把沙箱异常转成 RE 结果（detail 为纯文本，结果页直接展示）。"""
    labels = []
    for a in anomalies:
        lb = (a or {}).get("label") or (a or {}).get("kind") or "未知异常"
        if lb not in labels:
            labels.append(lb)
    text = (SB_ERR_PREFIX + "、".join(labels) +
            "。本次评测已判为 RE，异常已记录到 data/sandbox_anomalies.log，"
            "请联系管理员复核（非你的代码问题）。")
    return JudgeResult("RE", 0, 0, text)


_SIG_NOTES = {
    4: "非法指令（SIGILL）",
    6: "进程中止（SIGABRT，常见于 std::bad_alloc / assert 失败）",
    8: "算术异常（SIGFPE，如除以 0）",
    9: "进程被强制终止（SIGKILL）",
    11: "段错误（SIGSEGV，常见于数组越界 / 空指针 / 递归爆栈）",
    25: "写入文件超过大小限制（SIGXFSZ）",
}


def _rc_note(rc):
    """把退出码翻译成选手能看懂的一句话（RE 时展示）。"""
    try:
        rc = int(rc)
    except (TypeError, ValueError):
        return ""
    sig = -rc if rc < 0 else (rc - 128 if rc > 128 else 0)
    if sig and sig in _SIG_NOTES:
        return "程序异常终止：" + _SIG_NOTES[sig]
    if sig:
        return "程序被信号 %d 终止" % sig
    if rc:
        return "程序以非零退出码 %d 结束" % rc
    return ""


def _mle_text(peak=0, limit=0):
    """MLE 的展示文案。"""
    text = "内存超限（MLE）"
    if limit:
        text += "：题目内存限制 %d MB" % int(limit / MB)
    if peak:
        text += "，实际峰值约 %d MB" % int(peak / MB)
    return text + "。请检查数组/容器是否开得过大、递归是否过深、是否读入了超大数据。"


def compile_code(lang, code, workdir, job=None):
    if lang == "python3":
        src = workdir / "main.py"
        src.write_text(code, encoding="utf-8")
        return True, "", [PY_EXE, str(src)]
    if lang == "cpp14":
        src, exe = workdir / "main.cpp", workdir / "main.exe"
        src.write_text(code, encoding="utf-8")
        cmd = [CPP_COMPILER, "-std=c++14", "-O2", "-o", str(exe), str(src)]
    elif lang == "plusc":
        src, exe = workdir / "main.cqq", workdir / "main.exe"
        src.write_text(code, encoding="utf-8")
        cmd = [CQQ_COMPILER, "-DONLINE_JUDGE=hywoi", "-O2", "-w", "-o", str(exe), str(src)]
    else:
        return False, "未知语言", []
    try:
        # 编译也在沙箱里做：只挂题目工作目录（可写）+ 只读系统路径，无网络、无特权
        r = _sb_run(cmd, workdir=workdir, timeout=30, writable=True, cpu_seconds=30,
                    job=job, phase="compile", monitor=False)
        if getattr(r, "anomalies", None):
            return False, SB_ERR_PREFIX + "、".join(
                a.get("label", a.get("kind", "")) for a in r.anomalies), []
        if r.returncode != 0:
            return False, _decode_console(r.stderr + r.stdout)[:2000], []
        if not exe.exists():
            return False, "编译未生成可执行文件", []
        return True, "", [str(exe)]
    except subprocess.TimeoutExpired:
        return False, "编译超时", []
    except FileNotFoundError:
        return False, "编译器不存在，请检查配置", []
    except Exception as e:
        return False, str(e), []


def _limits_preexec(mem_bytes):
    """Linux 下给评测子进程加资源硬限制，防止恶意提交耗尽 VM 资源。"""
    if os.name != "posix":
        return None
    import resource

    def set_limits():
        mem = max(64 * MB, min(int(mem_bytes or 0) or (256 * MB), 4 * GB))
        try:
            resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
        except (ValueError, OSError):
            pass
        try:
            resource.setrlimit(resource.RLIMIT_CPU, (10, 11))
        except (ValueError, OSError):
            pass
        try:
            resource.setrlimit(resource.RLIMIT_NPROC, (64, 64))
        except (ValueError, OSError):
            pass
        try:
            resource.setrlimit(resource.RLIMIT_FSIZE, (16 * MB, 16 * MB))
        except (ValueError, OSError):
            pass
    return set_limits


# ---------- 强制停止评测 ----------
_JUDGE_CANCEL = set()
_JUDGE_CANCEL_LOCK = threading.Lock()

STATUS_LABELS = {"AC": "AC", "WA": "WA", "TLE": "TLE", "OLE": "OLE", "MLE": "MLE",
                 "CE": "CE", "RE": "RE", "PENDING": "评测中", "CANCELLED": "已中止",
                 "PAUSED": "已暂停"}


def status_text(st):
    return STATUS_LABELS.get(st or "", st or "")


def cancel_judge(sid):
    """中止某个提交的评测：标记 + 杀掉它正在跑的容器，返回杀掉的进程组数。"""
    sid = int(sid or 0)
    if sid <= 0:
        return 0
    with _JUDGE_CANCEL_LOCK:
        _JUDGE_CANCEL.add(sid)
    return _sandbox.kill_jobs(sid) if _sandbox is not None else 0


def cancel_all_judges():
    """中止所有正在跑的评测（先标记全部活跃提交，再杀全部容器）。"""
    active = _sandbox.active_jobs() if _sandbox is not None else {}
    with _JUDGE_CANCEL_LOCK:
        _JUDGE_CANCEL.update(int(k) for k in active)
    return _sandbox.kill_jobs(None) if _sandbox is not None else 0


def judge_cancelled(sid):
    with _JUDGE_CANCEL_LOCK:
        return int(sid or 0) in _JUDGE_CANCEL


def clear_judge_cancel(sid):
    with _JUDGE_CANCEL_LOCK:
        _JUDGE_CANCEL.discard(int(sid or 0))


def running_judges():
    if _sandbox is None:
        return {}
    return _sandbox.active_jobs()


def fail_stale_pending():
    """服务启动时把上次停机时卡在「评测中」的提交标记为已中止。

    评测是同步跑的，进程一重启这些记录就永远不会再更新，界面上会一直转圈。
    """
    conn = db()
    n = conn.execute("SELECT COUNT(*) FROM submissions WHERE status='PENDING'").fetchone()[0]
    if n:
        conn.execute("UPDATE submissions SET status='CANCELLED', detail=? WHERE status='PENDING'",
                     ("评测进程随服务重启中断（不是代码问题），请重新提交。",))
        conn.commit()
    conn.close()
    return n


def _avail_mem_mb():
    """当前可用内存（MB）。Linux 读 /proc/meminfo，其它平台返回 0（未知）。"""
    try:
        with open("/proc/meminfo", "r", encoding="ascii", errors="ignore") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def judge_workers(rejudge=False):
    """并行评测的 worker 数：默认取系统核数的一半（至少 1、最多 8）。

    单位是**测试点**而不是整份提交：同一份代码的不同测试点会被分到不同 worker，
    各自在独立的沙箱容器里跑，互不影响。可用 HYWOJ_JUDGE_WORKERS 覆盖。

    还要受可用内存约束：一个 worker 在编译期（g++ 一次能吃掉几百 MB 虚拟内存）
    和运行期（题目内存上限）都会真占内存。小内存 VPS 上开满并发会把整机 OOM，
    所以按「每人 600MB」保守估算再压一层。

    rejudge=True 时额外 +1 个 worker：重测可以用上闸门给重测多开的那个核。
    """
    env = os.environ.get("HYWOJ_JUDGE_WORKERS", "").strip()
    if env.isdigit() and int(env) > 0:
        return max(1, min(32, int(env)))
    try:
        n = os.cpu_count() or 2
    except Exception:
        n = 2
    workers = max(1, min(8, n // 2))
    if rejudge:
        workers = min(_BASE_SLOTS + _EXTRA_SLOTS, workers + _EXTRA_SLOTS)
    avail = _avail_mem_mb()
    if avail:
        workers = max(1, min(workers, avail // 600))
    return workers


def judge(code, lang, cases, scoring="average", job=None):
    """评测一份代码。

    job 用于沙箱异常取证：{"sid": 提交号, "uid": 用户 id, "username": 用户名}。
    沙箱出任何问题（提权尝试、多进程、容器被终止、启动失败、残留进程）都直接判 RE，
    异常写进 data/sandbox_anomalies.log。
    """
    job = dict(job or {})
    job["lang"] = job.get("lang") or lang
    _sid = int(job.get("sid") or 0)
    if _sid and judge_cancelled(_sid):
        clear_judge_cancel(_sid)
        return JudgeResult("CANCELLED", 0, 0, "本次评测已被管理员中止。")
    # 代码安全检查：命中禁止项直接 CE，不编译不运行
    safe, reason = check_code_safety(code, lang)
    if not safe:
        return JudgeResult("CE", 0, 0, reason)
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix="judge_", dir=str(RUN_DIR)))
    try:
        ok, msg, run_cmd = compile_code(lang, code, workdir, job=job)
        if not ok:
            # 编译信息里不暴露服务器绝对路径
            # 编译期间被管理员强制停止：编译进程是被我们杀的，不能误判成 CE
            if _sid and judge_cancelled(_sid):
                return JudgeResult("CANCELLED", 0, 0, "本次评测已被管理员中止。")
            msg = str(msg).replace(str(workdir) + os.sep, "").replace(str(workdir), "")
            if msg.startswith(SB_ERR_PREFIX):
                return JudgeResult("RE", 0, 0, msg)   # 沙箱本身出问题 → RE，不是选手的锅
            return JudgeResult("CE", 0, 0, msg)
        if _sid and judge_cancelled(_sid):
            return JudgeResult("CANCELLED", 0, 0, "本次评测已被管理员中止。")
        total_score, max_score, total_runtime = 0, 0, 0
        workers = min(judge_workers(rejudge=bool(job.get("rejudge"))), max(1, len(cases)))
        cancel = threading.Event()
        stop = {}
        stop_lock = threading.Lock()

        def _abort(res):
            """沙箱异常 / OLE：记录首个结论并让还没开始的测试点直接跳过。"""
            with stop_lock:
                stop.setdefault("result", res)
            cancel.set()

        def _load(v):
            """用例内容可能是字符串、bytes 或文件路径（大测试数据惰性读盘）。"""
            if isinstance(v, bytes):
                return v.decode("utf-8", "replace")
            if isinstance(v, str):
                return v
            try:
                return Path(v).read_text(encoding="utf-8", errors="replace")
            except OSError:
                return ""

        def _run_one(idx, case):
            """跑单个测试点：每次都是**全新容器**，容器退出即等价于沙箱重启。"""
            if cancel.is_set() or (_sid and judge_cancelled(_sid)):
                return {"case": idx, "status": "SKIP", "score": 0, "runtime": 0}
            stdin_data = _load(case[0])
            expected = _load(case[1])
            tl = int(case[2]) if len(case) > 2 and case[2] else 1000
            mem = int(case[3]) if len(case) > 3 and case[3] else 256 * MB
            sc = int(case[4]) if len(case) > 4 and case[4] else 0
            # 墙钟上限放宽到 1.5 倍 + 0.5s：并行评测时容器启动与 CPU 抢占会让 wall time
            # 被拉长，真正的 TLE 判定交给 CPU 时间，这里只兜住死循环。
            wall_limit = max(0.5, tl / 1000.0 * 1.5 + 0.5)
            start = time.time()
            try:
                r = _sb_run(run_cmd, workdir=workdir, stdin_data=stdin_data.encode("utf-8"),
                            timeout=wall_limit, mem_bytes=mem,
                            cpu_seconds=int(wall_limit) + 2, job=job, phase="run")
                if _sid and judge_cancelled(_sid):
                    # 被管理员强制停止：容器是被我们杀的，不当作沙箱异常
                    _abort(JudgeResult("CANCELLED", 0, 0, "本次评测已被管理员中止。"))
                    return {"case": idx, "status": "CANCELLED", "score": 0, "runtime": 0}
                if getattr(r, "anomalies", None):
                    _abort(_sandbox_reject(r.anomalies))       # 沙箱异常 → 整份判 RE
                    return {"case": idx, "status": "RE", "score": 0, "runtime": 0}
                if getattr(r, "truncated", False):
                    # 只看 stdout：超过 128MB 判 OLE（不是 RE），stderr 不计
                    _abort(JudgeResult("OLE", 0, 0,
                                       "输出超过 128MB 上限（stdout），判为 OLE。"
                                       "请检查是否有死循环输出或调试打印。"))
                    return {"case": idx, "status": "OLE", "score": 0, "runtime": 0}
                # 运行时间用**CPU 时间**（utime+stime）：并行评测抢 CPU 只会拉长 wall time，
                # 不该因此把正确程序判 TLE。CPU 时间采不到（极短程序）时退回墙钟。
                cpu_ms = int(getattr(r, "cpu_ms", 0) or 0)
                wall_ms = int(float(getattr(r, "elapsed", 0) or 0) * 1000)
                elapsed = cpu_ms if cpu_ms >= 5 else (wall_ms or int((time.time() - start) * 1000))
                mem_peak = int(getattr(r, "memory_peak", 0) or 0)
                if getattr(r, "memory_exceeded", False) or (
                        r.returncode != 0 and mem_peak and mem_peak >= mem * 0.85):
                    # 内存超限：看门狗已杀掉进程，或退出异常且峰值内存逼近限制
                    _abort(JudgeResult("MLE", 0, 0, _mle_text(mem_peak, mem)))
                    return {"case": idx, "status": "MLE", "score": 0, "runtime": elapsed,
                            "memory": mem_peak}
                if cpu_ms and cpu_ms > tl:
                    return {"case": idx, "status": "TLE", "score": 0, "runtime": cpu_ms,
                            "memory": mem_peak}
                if r.returncode != 0:
                    err_txt = _decode_console(r.stderr or b"").strip()[:800]
                    note = _rc_note(r.returncode)
                    if note:
                        err_txt = (err_txt + "\n" + note).strip() if err_txt else note
                    return {"case": idx, "status": "RE", "score": 0, "runtime": elapsed,
                            "memory": mem_peak,
                            "returncode": r.returncode, "stderr": err_txt}
                out = _decode_console(r.stdout)
                if _norm(out) == _norm(expected):
                    return {"case": idx, "status": "AC", "score": sc, "runtime": elapsed,
                            "memory": mem_peak}
                return {"case": idx, "status": "WA", "score": 0, "runtime": elapsed,
                        "memory": mem_peak,
                        "got": out[:300], "expected": expected[:300]}
            except subprocess.TimeoutExpired as e:
                if _sid and judge_cancelled(_sid):
                    _abort(JudgeResult("CANCELLED", 0, 0, "本次评测已被管理员中止。"))
                    return {"case": idx, "status": "CANCELLED", "score": 0, "runtime": 0}
                if getattr(e, "memory_exceeded", False):
                    _abort(JudgeResult("MLE", 0, 0,
                                       _mle_text(getattr(e, "memory_peak", 0), mem)))
                    return {"case": idx, "status": "MLE", "score": 0, "runtime": tl,
                            "memory": int(getattr(e, "memory_peak", 0) or 0)}
                if getattr(e, "anomalies", None):
                    _abort(_sandbox_reject(e.anomalies))
                cpu_ms = int(getattr(e, "cpu_ms", 0) or 0)
                return {"case": idx, "status": "TLE", "score": 0, "runtime": cpu_ms or tl,
                        "memory": int(getattr(e, "memory_peak", 0) or 0)}
            except Exception as e:
                return {"case": idx, "status": "RE", "score": 0, "runtime": 0, "error": str(e)}

        def run_one(idx, case):
            """在结果里补上该测试点的时限 / 空间限制，前端悬浮卡片直接展示。"""
            r = _run_one(idx, case)
            r.setdefault("limit_ms", int(case[2]) if len(case) > 2 and case[2] else 1000)
            r.setdefault("limit_mem", int(case[3]) if len(case) > 3 and case[3] else 256 * MB)
            return r

        if workers <= 1 or len(cases) <= 1:
            results = [run_one(i, c) for i, c in enumerate(cases, 1)]
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers,
                                                       thread_name_prefix="judge") as ex:
                futs = [ex.submit(run_one, i, c) for i, c in enumerate(cases, 1)]
                results = [f.result() for f in futs]
        if stop.get("result") is not None:
            # 沙箱出问题 / 被中止时仍走一次收尾，把残留清掉再返回
            _sandbox_session_end(job, workdir)
            return stop["result"]
        # 整题评完：重启式收尾（清理残留 + 核验），免得影响下一份提交
        rep = _sandbox_session_end(job, workdir)
        if rep.get("anomalies"):
            return _sandbox_reject(rep["anomalies"])
        results = [x for x in results if x.get("status") != "SKIP"] or results
        total_runtime = max([int(x.get("runtime") or 0) for x in results] or [0])
        max_score = sum(int(x.get("score") or 0) for x in results)
        total_score = sum(int(x["score"]) for x in results if x["status"] == "AC")
        # 总状态取第一个非 AC 的测试点（按测试点顺序，保证结果稳定可复现）
        if any(x["status"] != "AC" for x in results):
            status = next(x for x in results if x["status"] != "AC")["status"]
        else:
            status = "AC"
        if scoring == "average" and max_score == 0:
            passed = sum(1 for x in results if x["status"] == "AC")
            total_score = int(100 * passed / len(results)) if results else 0
            max_score = 100
        detail = json.dumps({"results": results, "max_score": max_score}, ensure_ascii=False)
        return JudgeResult(status, total_score, total_runtime, detail)
    finally:
        if _sid:
            clear_judge_cancel(_sid)
        shutil.rmtree(workdir, ignore_errors=True)


def read_submission_code(s):
    """从用户文件夹读取提交源代码"""
    ud = USERS_DIR / f"{s['uid']}_{s['username']}" / "submissions" / str(s["id"])
    if not ud.exists():
        return None
    for f in sorted(ud.glob("code.*")):
        return f.read_text(encoding="utf-8", errors="replace")
    return None


def run_on_input(code, lang, stdin_data, tl_ms=1000, mem_bytes=256 * MB, job=None):
    """用给定输入运行一次提交，返回 (status, 输出/错误信息)。

    与正式评测走同一个 _sb_run（bubblewrap + rlimit + seccomp 执行器）；
    沙箱不可用时 _sb_run 会 fail-closed 拒绝执行，这里返回 RE/CE，绝不裸跑。
    """
    safe, reason = check_code_safety(code, lang)
    if not safe:
        return "CE", reason
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    wd = Path(tempfile.mkdtemp(prefix="hack_", dir=str(RUN_DIR)))
    try:
        ok, msg, run_cmd = compile_code(lang, code, wd, job=job)
        if not ok:
            text = str(msg).replace(str(wd) + os.sep, "").replace(str(wd), "")
            return ("RE" if text.startswith(SB_ERR_PREFIX) else "CE"), text
        try:
            wall = max(0.1, min(10.0, tl_ms / 1000.0))
            r = _sb_run(run_cmd, workdir=wd,
                        stdin_data=stdin_data.encode("utf-8", errors="replace"),
                        timeout=wall, mem_bytes=mem_bytes,
                        cpu_seconds=max(1, int(wall) + 2), job=job,
                        phase="run", monitor=False)
        except subprocess.TimeoutExpired:
            return "TLE", ""
        except Exception as e:
            return "RE", str(e)
        if getattr(r, "anomalies", None):
            return "RE", _sandbox_reject(r.anomalies).detail
        if getattr(r, "truncated", False):
            return "OLE", ""
        if r.returncode != 0:
            return "RE", _decode_console(r.stderr)[:300]
        return "AC", _decode_console(r.stdout)
    finally:
        shutil.rmtree(wd, ignore_errors=True)


