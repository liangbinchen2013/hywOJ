# -*- coding: utf-8 -*-
"""hywOJ 评测沙箱

正式提交（core.judge）与半屏 IDE 快速自测（/api/run）里的**每一次**编译与运行，
都通过本模块统一关进 Linux 沙箱，不再直接 subprocess 裸跑。目标：

  * 提交的代码看不到 OJ 源码、数据库、其它用户数据（只把题目工作目录挂进容器）
  * 拿不到任何特权：独立 user namespace + no_new_privs + 丢弃 capabilities，
    setuid/sudo 之类全部失效，不存在「强制提权」路径
  * 无网络（独立 network namespace）
  * 独立 PID namespace：程序退出/超时后其 fork 出来的进程一并被内核回收
  * 资源硬限制：地址空间、CPU、进程数、单文件大小（rlimit 由父进程设定后继承）

除隔离之外，本模块还负责**异常取证**：运行期间采样沙箱内的进程树，一旦发现
提权尝试（执行 setuid 程序）、评测程序自行拉起额外进程、容器被强行终止、
容器没能正常启动、评测结束后仍有残留进程，都会写入 `data/sandbox_anomalies.log`
（含时间、提交号、uid、用户名），并把该次评测直接判为 RE。

实现后端是 bubblewrap（bwrap，Flatpak 同款，Kali/Debian 一条 apt 即可安装）。
在 Windows 宿主机（仅做开发中转/测试）上自动退化为直接运行 + rlimit，
因为真正对外服务的是 Linux 虚拟机。
"""
import json, os, shutil, signal, subprocess, threading, time
from pathlib import Path

IS_LINUX = (os.name == "posix")
BWRAP = shutil.which("bwrap") if IS_LINUX else None

# Windows 上没有 SIGKILL/SIGSYS 这几个常量（开发机只做语法/流程测试），
# 用 getattr 兜底，避免在非 Linux 主机上因为读常量而抛 AttributeError。
SIGKILL = getattr(signal, "SIGKILL", 9)
SIGTERM = getattr(signal, "SIGTERM", 15)
SIGSYS = getattr(signal, "SIGSYS", 31)

# 沙箱是否真正可用（对外展示 / 自检用）
ENABLED = bool(IS_LINUX and BWRAP)
BACKEND = "bubblewrap" if ENABLED else ("none-posix" if IS_LINUX else "none-windows")
# 安全默认：沙箱不可用时拒绝一切评测（fail-closed）。
# 只有本地开发机在显式设置 HYWOJ_ALLOW_UNSANDBOXED=1 时才允许裸跑；
# 生产环境永远不要设置这个变量。
ALLOW_UNSANDBOXED = os.environ.get("HYWOJ_ALLOW_UNSANDBOXED", "0").strip().lower() in (
    "1", "on", "yes", "true")

# 容器内工作目录的挂载点
BOX = "/box"

# 允许以只读方式进入沙箱的宿主路径（只挂可执行环境，绝不挂 /home、/root、/etc/shadow）
_RO_PATHS = (
    "/usr", "/bin", "/sbin", "/lib", "/lib64", "/usr/local",
    "/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d",
    "/etc/alternatives", "/etc/localtime", "/etc/python3", "/etc/python3.11",
    "/etc/fonts",
)

# 额外只读挂载（例如站内 ++C 编译器所在目录），由 oj_core 在启动时登记。
# 宿主目录不会以原路径出现，而是挂到容器内的 /opt/xtoolN，避免暴露站内目录结构。
_EXTRA_RO = []   # [(宿主目录, 容器内目录), ...]

# 容器内正常情况下的进程数：bwrap 自身 + bwrap 的 namespace init(pid 1) + 被评测程序
# （实测 bwrap 0.8 的结构是 bwrap → bwrap(pid 1) → 程序，共 3 个）
EXPECTED_PROCS = 3
# 进程树采样间隔（秒）：越小越灵敏，代价是 /proc 读取更频繁
SAMPLE_INTERVAL = 0.004
# 「侧通道」进程树采样：默认**关闭**以提升性能（每个测试点要读几百次 /proc，
# 并行评测时开销成倍放大）。fork/clone 已由 toolchain/ojruns 的 seccomp 规则直接
# 拦成 SIGSYS，不依赖采样也能发现；需要深度取证时用 HYWOJ_SANDBOX_SIDECHANNEL=1 打开。
SIDE_CHANNEL = os.environ.get("HYWOJ_SANDBOX_SIDECHANNEL", "0").strip().lower() not in (
    "", "0", "off", "false", "no")
# 进程数上限（内核硬限制）。注意 RLIMIT_NPROC 按**宿主 uid** 统计（不是按命名空间），
# kali 桌面本身就有十几个进程，设太小会让 bwrap 直接建不出命名空间，必须留足余量。
# 进程数上限**按宿主 uid 统计**（不是按 namespace），并行评多个测试点时同一 uid
# 的 bwrap/程序会同时存在，设太小会直接 fork 失败（bwrap: Can't fork for pid 1:
# Resource temporarily unavailable）。真正的 fork 炸弹由 seccomp(ojruns) 与 PID
# namespace 兜住，这里只需要给正常并发留足余量。
RUN_NPROC = 256

# 单次运行最多保留多少 stdout（超出部分丢弃但继续读取），超出即判 OLE
OUTPUT_CAP = 128 * 1024 * 1024
# stderr 不参与 OLE 判定，只留一小段用于展示编译错误 / 运行诊断
STDERR_CAP = 64 * 1024
# /tmp 可写（部分运行时需要），但用 tmpfs 封顶，防止在容器里堆出大文件。
# 放宽到 256MB：有些题解会写临时缓冲，并行评测时也不容易撞上限。
TMPFS_SIZE = int(os.environ.get("HYWOJ_TMPFS_MB", "256")) * 1024 * 1024
# /dev/shm 默认是宿主的共享内存：必须换成容器私有的小 tmpfs，否则能写到宿主上
SHM_SIZE = int(os.environ.get("HYWOJ_SHM_MB", "32")) * 1024 * 1024

ANOMALY_LOG = None            # 由 oj_core 在启动时设为 data/sandbox_anomalies.log
_LOG_LOCK = threading.Lock()

# 正在运行的容器：提交号 → {进程组 pid}。用于「强制停止评测」时精确杀进程组。
_ACTIVE = {}
_ACTIVE_LOCK = threading.Lock()
_KILLED_BY_US = set()         # 被管理员主动杀掉的进程组，不算「沙箱被终止」异常


def register_job(sid, pid):
    sid = int(sid or 0)
    if sid <= 0:
        return
    with _ACTIVE_LOCK:
        _ACTIVE.setdefault(sid, set()).add(int(pid))


def unregister_job(sid, pid):
    sid = int(sid or 0)
    if sid <= 0:
        return
    with _ACTIVE_LOCK:
        group = _ACTIVE.get(sid)
        if group:
            group.discard(int(pid))
            if not group:
                _ACTIVE.pop(sid, None)


def active_jobs():
    """{提交号: 正在跑的容器数}，管理面板展示用。"""
    with _ACTIVE_LOCK:
        return {k: len(v) for k, v in _ACTIVE.items()}


def kill_jobs(sid=None):
    """强制杀掉正在运行的容器（sid 为空则全部）。返回杀掉的进程组数。"""
    with _ACTIVE_LOCK:
        targets = []
        for k, pids in list(_ACTIVE.items()):
            if sid is None or int(k) == int(sid):
                targets.extend(pids)
    killed = 0
    for pid in targets:
        _KILLED_BY_US.add(pid)
        try:
            if hasattr(os, "killpg"):
                os.killpg(pid, SIGKILL)  # 整个会话一起杀（bwrap + 子进程）
            else:
                os.kill(pid, SIGTERM)    # Windows 开发机：TerminateProcess
            killed += 1
        except (OSError, ValueError, AttributeError):
            try:
                os.kill(pid, SIGKILL)
                killed += 1
            except OSError:
                pass
    return killed

# 异常类型 → 面向用户的中文说明
KIND_LABELS = {
    "sandbox_error": "沙箱启动/运行失败",
    "sandbox_killed": "沙箱被强行终止",
    "extra_process": "评测程序创建了额外进程",
    "escalation": "检测到提权尝试（执行 setuid 程序）",
    "leftover": "评测结束后仍有残留进程",
    "reset_failed": "沙箱重置失败",
}
# 这些异常直接让本次评测判 RE
FATAL_KINDS = tuple(KIND_LABELS.keys())


def add_ro(path):
    """把某个宿主目录以只读方式挂进沙箱（容器内改名为 /opt/xtoolN）。"""
    p = os.path.realpath(str(path or ""))
    if not p or not os.path.isdir(p):
        return None
    for host, box in _EXTRA_RO:
        if host == p:
            return box
    box = "/opt/xtool%d" % len(_EXTRA_RO)
    _EXTRA_RO.append((p, box))
    return box


def set_log_path(path):
    """设置异常日志文件（data/sandbox_anomalies.log）。"""
    global ANOMALY_LOG
    ANOMALY_LOG = str(path) if path else None


# ---------- seccomp 执行器（可选）----------
# toolchain/ojruns 会在 exec 目标程序前装一个 seccomp 过滤器，拒绝 fork/clone，
# 于是「创建额外进程」必然触发 SIGSYS，检测不依赖采样、不会漏判。
# 没编译这个可执行文件时自动退回「只采样监控」模式。
BASE_DIR = Path(__file__).resolve().parent


def _find_runner():
    p = BASE_DIR / "toolchain" / ("ojruns.exe" if os.name == "nt" else "ojruns")
    if p.is_file() and os.access(str(p), os.X_OK):
        return str(p)
    return None


RUNNER = _find_runner() if ENABLED else None
if RUNNER:
    add_ro(str(Path(RUNNER).parent))


def info():
    return {"enabled": ENABLED, "backend": BACKEND, "bwrap": BWRAP or "",
            "allow_unsandboxed": ALLOW_UNSANDBOXED,
            "log": ANOMALY_LOG or "", "expected_procs": EXPECTED_PROCS,
            "runner": RUNNER or "", "side_channel": SIDE_CHANNEL,
            "output_cap_mb": OUTPUT_CAP // (1024 * 1024),
            "tmpfs_mb": TMPFS_SIZE // (1024 * 1024)}


# ---------- 异常日志 ----------
def log_anomaly(kind, job=None, phase="run", detail="", extra=None):
    """写一条异常记录（JSONL）并打印到服务日志。

    kind   异常类型（见 KIND_LABELS）
    job    {"sid": 提交号, "uid": 用户 id, "username": 用户名, "lang": 语言}
    phase  compile / run / reset
    """
    rec = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "kind": kind,
        "label": KIND_LABELS.get(kind, kind),
        "phase": phase,
        "sid": int((job or {}).get("sid") or 0),
        "uid": int((job or {}).get("uid") or 0),
        "username": str((job or {}).get("username") or ""),
        "lang": str((job or {}).get("lang") or ""),
        "detail": str(detail)[:500],
    }
    if extra:
        try:
            rec.update({k: v for k, v in extra.items() if v not in (None, "", [], {})})
        except Exception:
            pass
    line = json.dumps(rec, ensure_ascii=False)
    print("[sandbox-anomaly] " + line, flush=True)
    if not ANOMALY_LOG:
        return rec
    try:
        with _LOG_LOCK:
            Path(ANOMALY_LOG).parent.mkdir(parents=True, exist_ok=True)
            with open(ANOMALY_LOG, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except OSError as e:
        print("[sandbox-anomaly] 日志写入失败：%s" % e, flush=True)
    return rec


def read_anomalies(limit=20):
    """读取最近的异常记录（管理面板展示用）。"""
    if not ANOMALY_LOG or not os.path.exists(ANOMALY_LOG):
        return []
    out = []
    try:
        with open(ANOMALY_LOG, "r", encoding="utf-8", errors="replace") as f:
            for line in f.readlines()[-limit:]:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    out.append({"ts": "", "label": "无法解析的记录", "detail": line[:200]})
    except OSError:
        return []
    return list(reversed(out))


# ---------- 进程树监控 ----------
def _exe_of(pid):
    try:
        return os.readlink("/proc/%d/exe" % pid)
    except OSError:
        return ""


def _is_setuid(path):
    try:
        return bool(os.stat(path).st_mode & 0o4000)
    except OSError:
        return False


def _resolve_exe(name):
    """把命令名解析成绝对路径（相对名走 PATH 查找，与容器内一致）。"""
    name = str(name)
    if os.path.isabs(name):
        return name
    return shutil.which(name) or name


def _host_path(exe, workdir):
    """把容器内路径（/box/...、/opt/xtoolN/...）还原成宿主路径。"""
    if not exe:
        return exe
    if exe == BOX or exe.startswith(BOX + "/"):
        return str(workdir) + exe[len(BOX):]
    for host, box in _EXTRA_RO:
        if exe == box or exe.startswith(box + "/"):
            return host + exe[len(box):]
    return exe


def _canon_exe(exe, workdir):
    """规范化可执行文件路径（/usr/bin/python3 与 /usr/bin/python3.11 视为同一个）。"""
    p = _host_path(exe, workdir)
    try:
        return os.path.realpath(p)
    except OSError:
        return p


def _tree(root):
    """返回 root 及其全部后代进程（宿主 PID 视角）。依赖 /proc/<pid>/task/<tid>/children。"""
    out, stack, seen = [], [root], set()
    while stack:
        p = stack.pop()
        if p in seen:
            continue
        seen.add(p)
        out.append(p)
        try:
            tids = os.listdir("/proc/%d/task" % p)
        except OSError:
            continue
        for tid in tids:
            try:
                with open("/proc/%d/task/%s/children" % (p, tid), "r") as f:
                    kids = f.read().split()
            except OSError:
                continue
            for k in kids:
                try:
                    stack.append(int(k))
                except ValueError:
                    pass
    return out


def _watch(root, stop, state, main_exe=""):
    """运行期采样进程树：发现额外进程、执行外部程序与 setuid 提权尝试。"""
    wd = state["workdir"]
    allowed = set()
    if main_exe:
        allowed.add(_canon_exe(main_exe, wd))
    if RUNNER:
        allowed.add(_canon_exe(_box_path(RUNNER, wd), wd))
    while not stop.wait(SAMPLE_INTERVAL):
        tree = _tree(root)
        n = len(tree)
        if n > state["peak"]:
            state["peak"] = n
        if n > EXPECTED_PROCS:
            state["extra"] = state["extra"] or tree[EXPECTED_PROCS:]
        for pid in tree:
            exe = _exe_of(pid)
            if not exe:
                continue
            base = os.path.basename(exe)
            if base == "bwrap" or _canon_exe(exe, wd) in allowed:
                continue                       # bwrap 自身 / 被测程序 / seccomp 执行器
            state["extra_exes"].add(exe)
            if _is_setuid(_host_path(exe, wd)):
                state["escalation"].add(exe)


# ---------- 路径映射 ----------
def _box_path(path, workdir):
    """把工作目录内的宿主路径改写成容器内的 /box/...，工具链目录改写成 /opt/xtoolN/..."""
    try:
        p = os.path.realpath(str(path))
        wd = os.path.realpath(str(workdir))
        if p == wd:
            return BOX
        if p.startswith(wd + os.sep):
            return BOX + p[len(wd):]
        for host, box in _EXTRA_RO:
            if p == host:
                return box
            if p.startswith(host + os.sep):
                return box + p[len(host):]
    except Exception:
        pass
    return str(path)


# ---------- 容器 ----------
def _preexec(mem_bytes, cpu_seconds=15, nproc=64):
    """Linux：给沙箱子进程设 rlimit（编译/运行都生效，防止打爆虚拟机）。"""
    if not IS_LINUX:
        return None
    import resource

    def set_limits():
        mem = int(mem_bytes or 0)
        if mem > 0:
            # 至少 64MB（bwrap 自身也要内存），最多 4GB；额外 +16MB 抵消容器开销，
            # 保证提交程序实际可用的地址空间与题目内存限制基本一致
            mem = max(64 * 1024 * 1024, min(mem, 4 * 1024 * 1024 * 1024)) + 16 * 1024 * 1024
            try:
                resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
            except (ValueError, OSError):
                pass
        cpu = max(1, int(cpu_seconds or 15))
        for res, val in (
            (resource.RLIMIT_CPU, (cpu, cpu + 1)),
            (resource.RLIMIT_NPROC, (int(nproc), int(nproc))),
            (resource.RLIMIT_FSIZE, (TMPFS_SIZE, TMPFS_SIZE)),
            (resource.RLIMIT_CORE, (0, 0)),
        ):
            try:
                resource.setrlimit(res, val)
            except (ValueError, OSError):
                pass
    return set_limits


def _bwrap_args(workdir, writable, token, extra_env=None):
    args = [
        "--unshare-all",          # user/pid/net/ipc/uts/cgroup/mount 全隔离
        "--die-with-parent",      # 父进程（OJ）挂了，容器内进程一起死
        "--new-session",          # 新会话，杜绝 TIOCSTI 之类的终端注入
        "--clearenv",
        "--proc", "/proc",
        "--dev", "/dev",
        "--size", str(SHM_SIZE),     # 共享内存也给容器一份私有的，别落到宿主 /dev/shm
        "--tmpfs", "/dev/shm",
        "--size", str(TMPFS_SIZE),   # 只对紧随其后的 --tmpfs 生效
        "--tmpfs", "/tmp",
    ]
    for p in _RO_PATHS:
        args += ["--ro-bind-try", p, p]
    for host, box in _EXTRA_RO:
        args += ["--ro-bind-try", host, box]
    _path = ":".join(["/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin",
                      "/sbin", "/bin"] + [box for _, box in _EXTRA_RO])
    args += [
        "--setenv", "PATH", _path,
        "--setenv", "HOME", "/tmp",
        "--setenv", "TMPDIR", "/tmp",
        "--setenv", "LANG", "C.UTF-8",
        "--setenv", "LC_ALL", "C.UTF-8",
        "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
        "--setenv", "PYTHONUNBUFFERED", "1",
        "--setenv", "ONLINE_JUDGE", "hywoj",
    ]
    if token:
        args += ["--setenv", "HYWOJ_JOB", token]
    for k, v in (extra_env or {}).items():
        args += ["--setenv", str(k), str(v)]
    # 只有题目工作目录可见：编译时可写，运行时只读（程序无法篡改自己的二进制/题目数据）
    args += ["--bind" if writable else "--ro-bind", str(workdir), BOX]
    args += ["--chdir", BOX]
    # 容器根（bwrap 建的空 tmpfs）设为只读：程序不能往 /etc、/usr 里塞东西，
    # 只能写 /tmp（tmpfs，容量受 rlimit 约束）
    args += ["--remount-ro", "/"]
    return args


def wrap(cmd, workdir, writable=False, token=None, guard=False, extra_env=None):
    """把一条命令包成沙箱内的等价命令（工作目录内的路径改写成 /box/...）。

    guard=True 时在前面加评测执行器（toolchain/ojruns）：由它设 rlimit 并装
    seccomp 拦截 fork/clone。extra_env 会通过 bwrap --setenv 传进容器。
    """
    if not ENABLED:
        return list(cmd)
    argv = [_box_path(x, workdir) if str(x).startswith("/") else str(x) for x in cmd]
    if guard and RUNNER:
        argv = [_box_path(RUNNER, workdir)] + argv
    return [BWRAP] + _bwrap_args(workdir, writable, token, extra_env) + ["--"] + argv


# ---------- 资源采样：内存上限（MLE）+ CPU 时间（TLE）----------
# RLIMIT_AS 只会让 malloc/mmap 失败：C++ 抛 std::bad_alloc（→ SIGABRT）、C 拿到 NULL
# 再解引用（→ SIGSEGV）、Python 抛 MemoryError（→ 退出码 1），从退出状态根本分不清
# 是「内存超限」还是「代码本身 RE」。所以另外用线程每 15ms 读一次 /proc 的 VmHWM
#（峰值物理内存），一旦达到题目内存限制就杀进程组并判 MLE。
#
# 同时读 /proc/<pid>/stat 的 utime+stime 累加 CPU 时间：**TLE 只看 CPU 时间**，
# 这样多个容器并行评测（抢 CPU）时，wall time 被拖长也不会把正确程序误判成 TLE。
# 采样间隔默认 8ms（比旧版 15ms 更不容易漏掉内存峰值），可用环境变量调整。
try:
    MEM_INTERVAL = max(0.002, float(os.environ.get("HYWOJ_MEM_SAMPLE_MS", "8")) / 1000.0)
except ValueError:
    MEM_INTERVAL = 0.008


def _hwm_kb(pid):
    """读某个进程的峰值物理内存（VmHWM，单位 KB）。"""
    try:
        with open("/proc/%d/status" % pid, "rb") as f:
            for line in f:
                if line.startswith(b"VmHWM:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return 0


_TICK_MS = 10.0
try:
    _hz = os.sysconf("SC_CLK_TCK") if IS_LINUX else 100
    if isinstance(_hz, int) and _hz > 0:
        _TICK_MS = 1000.0 / _hz
except (ValueError, OSError, AttributeError):
    pass


def _cpu_ms(pid):
    """读某进程已消耗的 CPU 时间（utime+stime，毫秒）。"""
    try:
        with open("/proc/%d/stat" % pid, "rb") as f:
            data = f.read()
        # 第 2 个字段 comm 可能含空格/括号，从最后一个 ')' 之后开始切
        rest = data[data.rfind(b")") + 2:].split()
        return int((int(rest[11]) + int(rest[12])) * _TICK_MS)
    except (OSError, ValueError, IndexError):
        return 0


def _mem_sampler(root, limit_bytes, stop, state, pgid):
    """资源看门狗：采样内存（超限即杀 → MLE）与 CPU 时间（TLE 判定用）。"""
    while not stop.wait(MEM_INTERVAL):
        peak = 0
        cpu = 0
        for p in _tree(root):
            v = _hwm_kb(p)
            if v > peak:
                peak = v
            c = _cpu_ms(p)
            if c:
                cpu += c          # 树里含 bwrap 自身，开销只有十几毫秒
        if peak > state.get("mem_kb", 0):
            state["mem_kb"] = peak
        if cpu > state.get("cpu_ms", 0):
            state["cpu_ms"] = cpu
        if limit_bytes and peak * 1024 >= limit_bytes:
            state["mem_exceeded"] = True
            _KILLED_BY_US.add(pgid)
            try:
                if IS_LINUX:
                    os.killpg(pgid, SIGKILL)
                else:
                    os.kill(pgid, SIGKILL)
            except OSError:
                pass
            return


class RunResult:
    """subprocess.CompletedProcess 的轻量替代，附带异常取证信息。"""

    def __init__(self, returncode, stdout, stderr, elapsed=0.0, anomalies=None, extra=None,
                 truncated=False, memory_peak=0, memory_exceeded=False, cpu_ms=0):
        self.returncode = returncode
        self.stdout = stdout or b""
        self.stderr = stderr or b""
        self.elapsed = elapsed
        self.anomalies = anomalies or []
        self.extra = extra or {}
        self.truncated = truncated
        self.memory_peak = memory_peak          # 峰值内存（字节）
        self.memory_exceeded = memory_exceeded  # 是否因内存超限被杀（MLE）
        self.cpu_ms = cpu_ms                    # 实际 CPU 时间（毫秒，不含排队/抢占）

    def __repr__(self):
        return "<RunResult rc=%s %.3fs anomalies=%s>" % (self.returncode, self.elapsed,
                                                         [a["kind"] for a in self.anomalies])


class SandboxTimeout(subprocess.TimeoutExpired):
    """超时异常（保留原语义，额外带 anomaly 信息）。"""

    def __init__(self, cmd, timeout, output=None, stderr=None, anomalies=None,
                 memory_peak=0, memory_exceeded=False, cpu_ms=0):
        super().__init__(cmd, timeout, output=output, stderr=stderr)
        self.anomalies = anomalies or []
        self.memory_peak = memory_peak
        self.memory_exceeded = memory_exceeded
        self.cpu_ms = cpu_ms


def run(cmd, *, workdir, stdin_data=b"", timeout=10.0, mem_bytes=0,
        writable=False, capture=True, cpu_seconds=15, job=None, phase="run",
        monitor=True):
    """在沙箱里执行命令。

    返回 RunResult（含 .anomalies）；超时抛 SandboxTimeout（同样含 .anomalies）。
    异常会同时写入 sandbox_anomalies.log（带提交号/uid/用户名）。
    """
    token = "%08x%s" % (int(time.time() * 1000) & 0xFFFFFFFF, os.urandom(4).hex())
    # rlimit 交给容器里的 ojruns 设置，而不是 Python 的 preexec_fn：
    # preexec_fn 在多线程下会把 fork 串行化（每个容器都要抢一次），并行评测几乎拿不到加速。
    use_runner = bool(ENABLED and RUNNER)
    extra_env = None
    pre = None
    if use_runner:
        extra_env = {
            "HYWOJ_RL_CPU": str(max(1, int(cpu_seconds or 15))),
            "HYWOJ_RL_NPROC": str(int(RUN_NPROC)),
            "HYWOJ_RL_FSIZE_MB": str(max(1, TMPFS_SIZE // (1024 * 1024))),
        }
        mem = int(mem_bytes or 0)
        if mem > 0:
            mem = max(64 * 1024 * 1024, min(mem, 4 * 1024 * 1024 * 1024))
            # 地址空间上限比题目内存限制略高：真正的 MLE 由内存看门狗（VmHWM 采样）
            # 在「刚好到限制」时杀掉并判定，RLIMIT_AS 只作为万一采样没赶上的兜底，
            # 否则程序会先拿到 bad_alloc/SIGSEGV，被误判成 RE。
            as_mb = (mem + max(64 * 1024 * 1024, mem // 4)) // (1024 * 1024)
            extra_env["HYWOJ_RL_AS_MB"] = str(min(4096, as_mb))
        if phase == "compile":
            extra_env["HYWOJ_NO_SECCOMP"] = "1"   # 编译器要 fork cc1plus
    else:
        pre = _preexec(mem_bytes, cpu_seconds, RUN_NPROC)
    argv = wrap(cmd, workdir, writable=writable, token=token if ENABLED else None,
                guard=use_runner or (phase != "compile"), extra_env=extra_env)
    main_exe = _box_path(_resolve_exe(cmd[0]), workdir) if ENABLED else str(cmd[0])
    state = {"peak": 0, "extra": [], "extra_exes": set(), "escalation": set(),
             "workdir": workdir, "mem_kb": 0, "mem_exceeded": False}
    start = time.time()
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE if stdin_data else subprocess.DEVNULL,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        stderr=subprocess.PIPE if capture else subprocess.DEVNULL,
        cwd=None if ENABLED else str(workdir),
        preexec_fn=pre,
        start_new_session=True,
    )
    _job_sid = int((job or {}).get("sid") or 0)
    if _job_sid:
        register_job(_job_sid, proc.pid)
    stop = threading.Event()
    watcher = None
    if ENABLED and monitor and SIDE_CHANNEL:
        watcher = threading.Thread(target=_watch, args=(proc.pid, stop, state, main_exe), daemon=True)
        watcher.start()
    # 资源看门狗（内存 MLE + CPU 时间）只在 Linux 沙箱里跑（开发机退化模式用 rlimit 兜底）
    mem_guard = None
    if ENABLED and IS_LINUX:
        mem_guard = threading.Thread(target=_mem_sampler,
                                     args=(proc.pid, int(mem_bytes or 0), stop, state, proc.pid),
                                     daemon=True)
        mem_guard.start()

    timed_out = False
    out = err = b""
    truncated = [False]

    def _drain(pipe, sink, cap, mark=False):
        """读子进程输出，超过 cap 后继续读但丢弃，避免 OJ 侧内存被打爆。

        mark=True（stdout）时超出上限会置 truncated，judge 据此判 OLE；
        stderr 只保留开头一小段用于排错，不计入 OLE。
        """
        n = 0
        try:
            while True:
                chunk = pipe.read(65536)
                if not chunk:
                    break
                if n < cap:
                    keep = chunk[:cap - n]
                    sink.append(keep)
                    n += len(keep)
                    if mark and n >= cap:
                        truncated[0] = True
        except (OSError, ValueError):
            pass

    readers = []
    o_buf, e_buf = [], []
    if capture:
        readers.append(threading.Thread(target=_drain, args=(proc.stdout, o_buf, OUTPUT_CAP, True), daemon=True))
        readers.append(threading.Thread(target=_drain, args=(proc.stderr, e_buf, STDERR_CAP), daemon=True))
        for t in readers:
            t.start()
    try:
        # stdin 一定要放到独立线程里写：大测试点的 stdin 有几十 MB，主线程 write 会被
        # 子进程的读取速度卡住，导致 wait(timeout) 很晚才开始 —— 超时形同虚设，
        # 并行时同一份代码会在不同测试点上忽 TLE 忽 AC（#59 就是这么来的）。
        if stdin_data:
            def _feed():
                try:
                    proc.stdin.write(stdin_data)
                except (BrokenPipeError, OSError):
                    pass
                finally:
                    try:
                        proc.stdin.close()
                    except (AttributeError, OSError):
                        pass
            threading.Thread(target=_feed, daemon=True).start()
        else:
            try:
                proc.stdin.close()
            except (AttributeError, OSError):
                pass
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            if IS_LINUX:
                os.killpg(proc.pid, SIGKILL)   # 整个进程组一起杀，附带 fork 出来的残留
            else:
                proc.kill()
        except (OSError, AttributeError):
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
    finally:
        # 先记墙钟终点：后面 join 读线程 / 清理残留的时间不能算进程序耗时
        wall_end = time.time()
        if _job_sid:
            unregister_job(_job_sid, proc.pid)
        for t in readers:
            t.join(2.0)
        out = b"".join(o_buf)
        err = b"".join(e_buf)
        stop.set()
        if watcher is not None:
            watcher.join(0.3)
        if mem_guard is not None:
            mem_guard.join(0.3)
        # 注意：proc 此时已经被 wait() 回收，/proc/<pid> 不再存在，不能再靠它找残留子进程。
        # 容器内的 PID namespace 随进程退出由内核统一回收；真正的重启式清理在
        # session_end() 里按工作目录扫描。这里不再做无效的“事后 _tree(proc.pid)”。
    elapsed = wall_end - start
    rc = proc.returncode
    err_text = (err or b"").decode("utf-8", "replace")
    anomalies = []

    # 1) 容器自身报错（bwrap 无法建立命名空间、挂载失败等）
    if ENABLED and rc not in (0, None) and "bwrap:" in err_text:
        anomalies.append(log_anomaly("sandbox_error", job, phase,
                                     err_text.strip()[:300], {"returncode": rc}))
    # 2) 容器被强行终止（外部 kill / 关机）。bwrap 会把子进程的信号转成 128+sig 返回，
    #    如果 bwrap 自己被杀则直接是 -sig，两种都算。超时是我们自己杀的不算。
    if (not timed_out) and rc is not None and proc.pid not in _KILLED_BY_US:
        if (rc < 0 and -rc in (SIGKILL, SIGTERM)) or \
                rc in (128 + SIGKILL, 128 + SIGTERM):
            anomalies.append(log_anomaly("sandbox_killed", job, phase,
                                         "沙箱进程被终止（rc=%d）" % rc,
                                         {"returncode": rc}))
    # 3) 评测程序尝试创建额外进程/线程：seccomp 直接拦死，必然 SIGSYS
    if (not timed_out) and rc is not None and (rc == -SIGSYS or rc == 128 + SIGSYS):
        anomalies.append(log_anomaly(
            "extra_process", job, phase,
            "尝试创建子进程/线程（已被 seccomp 拦截）",
            {"returncode": rc, "signal": "SIGSYS", "peak": state["peak"]}))
    # 3b) 评测程序创建额外进程 / 执行了外部程序（采样兜底）
    if state["peak"] > EXPECTED_PROCS or state["extra_exes"]:
        if state["peak"] > EXPECTED_PROCS:
            detail = "峰值进程数 %d（预期 %d）" % (state["peak"], EXPECTED_PROCS)
        else:
            detail = "执行了外部程序"
        anomalies.append(log_anomaly(
            "extra_process", job, phase, detail,
            {"peak": state["peak"], "exes": sorted(state["extra_exes"])[:6]}))
    # 4) 提权尝试：执行了 setuid 程序
    if state["escalation"]:
        anomalies.append(log_anomaly(
            "escalation", job, phase, "执行了 setuid 程序（提权尝试）",
            {"exes": sorted(state["escalation"])[:6]}))
    # 5) 残留进程
    if leftover:
        anomalies.append(log_anomaly("leftover", job, phase,
                                     "评测结束后残留 %d 个进程" % len(leftover),
                                     {"pids": leftover[:8]}))
    _KILLED_BY_US.discard(proc.pid)
    if timed_out:
        raise SandboxTimeout(argv, timeout, output=out, stderr=err, anomalies=anomalies,
                             memory_peak=int(state.get("mem_kb", 0)) * 1024,
                             memory_exceeded=bool(state.get("mem_exceeded")),
                             cpu_ms=int(state.get("cpu_ms", 0)))
    return RunResult(rc, out, err, elapsed, anomalies,
                     {"peak": state["peak"], "token": token}, truncated=truncated[0],
                     memory_peak=int(state.get("mem_kb", 0)) * 1024,
                     memory_exceeded=bool(state.get("mem_exceeded")),
                     cpu_ms=int(state.get("cpu_ms", 0)))


def session_end(job, workdir, threshold_ms=200):
    """一份提交整题评测结束后调用：清理并核验沙箱没有残留，返回耗时信息。

    每个测试点本来就是全新容器，这里再做一次「重启式」收尾：杀掉任何 cwd/root
    位于该工作目录的进程、确认无残留，并记录耗时（用于确认重启成本可接受）。
    """
    t0 = time.time()
    killed, anomalies = [], []
    if IS_LINUX:
        wd = os.path.realpath(str(workdir))
        me = os.getuid()
        try:
            pids = [int(x) for x in os.listdir("/proc") if x.isdigit()]
        except OSError:
            pids = []
        for pid in pids:
            if pid == os.getpid():
                continue
            try:
                st = os.stat("/proc/%d" % pid)
            except OSError:
                continue
            if st.st_uid != me:
                continue
            for link in ("cwd", "root"):
                try:
                    tgt = os.readlink("/proc/%d/%s" % (pid, link))
                except OSError:
                    continue
                if tgt == wd or tgt.startswith(wd + os.sep):
                    killed.append(pid)
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass
                    break
    ms = int((time.time() - t0) * 1000)
    if killed:
        anomalies.append(log_anomaly("leftover", job, "reset",
                                     "整题评测结束后清理到 %d 个残留进程" % len(killed),
                                     {"pids": killed[:8]}))
    if ms > threshold_ms:
        print("[sandbox] 重置耗时 %dms（清理 %d 个进程）" % (ms, len(killed)), flush=True)
    return {"ms": ms, "killed": killed, "anomalies": anomalies}


def selftest(forbidden=()):
    """部署自检：能否在沙箱里跑通一个最小程序，并确认看不到宿主的敏感文件。"""
    import tempfile

    td = Path(tempfile.mkdtemp(prefix="sandboxtest_"))
    try:
        check = ["/home", "/root", "/etc/shadow"] + [str(x) for x in forbidden if x]
        prog = td / "t.py"
        prog.write_text("import os,sys\n"
                        "print('SANDBOX_OK', os.getuid())\n"
                        "print('HOME', os.environ.get('HOME'))\n"
                        "CHECK = " + repr(check) + "\n"
                        "print('VISIBLE', [p for p in CHECK if os.path.exists(p)])\n",
                        encoding="utf-8")
        py = shutil.which("python3") or "/usr/bin/python3"
        r = run([py, "t.py"], workdir=td, timeout=15, mem_bytes=512 * 1024 * 1024,
                job={"sid": 0, "uid": 0, "username": "(selftest)"}, phase="selftest")
        out = (r.stdout or b"").decode("utf-8", "replace")
        err = (r.stderr or b"").decode("utf-8", "replace")
        leaked = [ln for ln in out.splitlines() if ln.startswith("VISIBLE") and "[]" not in ln]
        ok = r.returncode == 0 and "SANDBOX_OK" in out and not leaked and not r.anomalies
        return {"enabled": ENABLED, "backend": BACKEND, "rc": r.returncode,
                "out": out.strip(), "err": err.strip()[:400], "leaked": leaked,
                "anomalies": [a["kind"] for a in r.anomalies], "ok": ok}
    except Exception as e:
        return {"enabled": ENABLED, "backend": BACKEND, "ok": False, "err": str(e)}
    finally:
        shutil.rmtree(td, ignore_errors=True)


def bench(rounds=10):
    """测量容器启动开销（毫秒/次），用于确认「每题重启一次」的成本。"""
    import tempfile

    td = Path(tempfile.mkdtemp(prefix="sandboxbench_"))
    try:
        times = []
        for _ in range(max(1, rounds)):
            t0 = time.time()
            run(["/bin/true"], workdir=td, timeout=10)
            times.append((time.time() - t0) * 1000)
        times.sort()
        return {"rounds": len(times), "avg_ms": round(sum(times) / len(times), 1),
                "min_ms": round(times[0], 1), "max_ms": round(times[-1], 1)}
    finally:
        shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    print(info())
    print(selftest())
    print(bench())
