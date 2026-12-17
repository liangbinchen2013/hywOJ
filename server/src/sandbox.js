import { spawn } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { BASE, RUN_DIR, ALLOW_UNSANDBOXED, SANDBOX_LOG } from './config.js';
import { nowStr } from './util.js';

// Optional persistence hook for anomaly records. The main server registers the
// SQLite writer (judge.js), while the standalone judge node runs without a DB.
let anomalySink = null;
export function setAnomalySink(fn) { anomalySink = typeof fn === 'function' ? fn : null; }

function which(cmd) {
  try {
    const r = spawn('where', [cmd], { windowsHide: true });
    let out = '';
    r.stdout.on('data', d => { out += d; });
    return out.trim() ? out.trim().split(/\r?\n/)[0] : null;
  } catch { return null; }
}

export const IS_LINUX = process.platform === 'linux';
const BWRAP_CANDIDATES = ['/usr/bin/bwrap', '/bin/bwrap', '/usr/local/bin/bwrap'];
export const BWRAP = IS_LINUX ? BWRAP_CANDIDATES.find(p => fs.existsSync(p)) || null : null;
export const RUNNER = fs.existsSync(path.join(BASE, 'toolchain', 'ojruns')) ? path.join(BASE, 'toolchain', 'ojruns') : null;
export const ENABLED = !!BWRAP;

export function sandboxInfo() {
  return {
    backend: ENABLED ? 'bubblewrap' : 'none',
    enabled: ENABLED,
    bwrap: BWRAP || '',
    runner: RUNNER || '',
    unsandboxedAllowed: ALLOW_UNSANDBOXED || !IS_LINUX,
    platform: process.platform,
  };
}

// bwrap --size accepts a plain byte count only; suffixes such as "16m" are
// rejected with "--size takes a non-zero number of bytes".
const SHM_SIZE = String(16 * 1024 * 1024);
const TMPFS_SIZE = String(256 * 1024 * 1024);
const RO_PATHS = ['/usr', '/bin', '/sbin', '/lib', '/lib64', '/lib32', '/libx32', '/opt', '/etc/alternatives'];
const BOX = '/box';
// 工具链（ojruns / ++g）在工作目录之外，必须只读挂进容器并改写路径，
// 否则 guard=true 时 bwrap 内 execvp 找不到 ojruns。
const EXTRA_RO = RUNNER ? [[path.dirname(RUNNER), '/hywoj-toolchain']] : [];

export function bwrapArgs(workdir, writable, token, extraEnv = {}) {
  const args = [
    '--unshare-all', '--die-with-parent', '--new-session', '--clearenv',
    '--proc', '/proc', '--dev', '/dev',
    '--size', SHM_SIZE, '--tmpfs', '/dev/shm',
    '--size', TMPFS_SIZE, '--tmpfs', '/tmp',
  ];
  for (const p of RO_PATHS) args.push('--ro-bind-try', p, p);
  for (const [host, box] of EXTRA_RO) args.push('--ro-bind-try', host, box);
  const pathEnv = ['/usr/local/sbin', '/usr/local/bin', '/usr/sbin', '/usr/bin', '/sbin', '/bin', ...EXTRA_RO.map(([, box]) => box)].join(':');
  for (const [k, v] of Object.entries({
    PATH: pathEnv, HOME: '/tmp', TMPDIR: '/tmp', LANG: 'C.UTF-8', LC_ALL: 'C.UTF-8',
    PYTHONDONTWRITEBYTECODE: '1', PYTHONUNBUFFERED: '1', ONLINE_JUDGE: 'hywoj', ...extraEnv,
  })) args.push('--setenv', k, String(v));
  if (token) args.push('--setenv', 'HYWOJ_JOB', token);
  args.push(writable ? '--bind' : '--ro-bind', workdir, BOX, '--chdir', BOX, '--remount-ro', '/');
  return args;
}

function boxPath(p, workdir) {
  const s = String(p);
  if (!s.startsWith('/')) return s;
  const abs = path.resolve(s);
  const rel = path.relative(workdir, abs);
  if (!rel.startsWith('..') && !path.isAbsolute(rel)) return `${BOX}/${rel.replace(/\\/g, '/')}`;
  for (const [host, box] of EXTRA_RO) {
    if (abs === host) return box;
    if (abs.startsWith(host + path.sep)) return box + abs.slice(host.length).replace(/\\/g, '/');
  }
  return s;
}

// 由容器内的 ojruns 设置 rlimit（不再用 preexec_fn）；RLIMIT_CPU 只作兜底，
// 真正的 TLE 由上层按 CPU 时间判定，wall 超时由 sandbox.run 的定时器兜住。
function runnerEnv({ timeout = 10, memBytes = 0 } = {}) {
  const env = {
    HYWOJ_RL_CPU: String(Math.max(2, Math.ceil(Number(timeout) || 0) + 2)),
    HYWOJ_RL_NPROC: '256',
    HYWOJ_RL_FSIZE_MB: String(Math.max(1, TMPFS_SIZE / (1024 * 1024))),
  };
  let mem = Number(memBytes) || 0;
  if (mem > 0) {
    mem = Math.max(64 * 1024 * 1024, Math.min(mem, 4 * 1024 * 1024 * 1024));
    const asMb = (mem + Math.max(64 * 1024 * 1024, mem / 4)) / (1024 * 1024);
    env.HYWOJ_RL_AS_MB = String(Math.min(4096, Math.round(asMb)));
  }
  return env;
}

// 不经 shell 时 bwrap 会用 execvp 按 PATH 找可执行文件；但走 ojruns 时
// ojruns 用的是 execv，必须先把 python3 这类裸命令名解析成绝对路径。
function resolveExe(p) {
  const s = String(p);
  if (!s || s.includes('/') || process.platform !== 'linux') return s;
  for (const dir of ['/usr/local/bin', '/usr/bin', '/bin', '/usr/local/sbin', '/usr/sbin', '/sbin']) {
    const full = path.join(dir, s);
    try { if (fs.statSync(full).isFile()) { fs.accessSync(full, fs.constants.X_OK); return full; } } catch { /* try next */ }
  }
  return s;
}

export function wrap(cmd, workdir, { writable = false, token = '', guard = false, extraEnv = {} } = {}) {
  if (!ENABLED) return cmd.map(String);
  let argv = cmd.map((x, i) => boxPath(i === 0 ? resolveExe(x) : x, workdir));
  if (guard && RUNNER) argv = [boxPath(RUNNER, workdir), ...argv];
  return [BWRAP, ...bwrapArgs(workdir, writable, token, extraEnv), '--', ...argv];
}

function readProc(pid, file) {
  try { return fs.readFileSync(`/proc/${pid}/${file}`, 'utf8'); } catch { return ''; }
}

function procPeakKb(pid) {
  const s = readProc(pid, 'status');
  const m = s.match(/^VmHWM:\s+(\d+)\s+kB/m);
  return m ? Number(m[1]) : 0;
}

function procCpuMs(pid) {
  const s = readProc(pid, 'stat');
  if (!s) return 0;
  const parts = s.slice(s.lastIndexOf(')') + 2).split(/\s+/);
  const utime = Number(parts[11]) || 0; const stime = Number(parts[12]) || 0;
  return Math.round((utime + stime) * 10); // Linux clock ticks are typically 10ms
}

function findDescendants(rootPid) {
  const pids = [rootPid];
  const stat = fs.existsSync('/proc') ? fs.readdirSync('/proc').filter(x => /^\d+$/.test(x)) : [];
  let changed = true;
  while (changed) {
    changed = false;
    for (const p of stat) {
      if (pids.includes(Number(p))) continue;
      const s = readProc(p, 'stat');
      const pos = s.lastIndexOf(')');
      if (pos < 0) continue;
      const ppid = Number(s.slice(pos + 2).split(/\s+/)[1]);
      if (pids.includes(ppid)) { pids.push(Number(p)); changed = true; }
    }
  }
  return pids;
}

function killTree(pid, signal = 'SIGKILL') {
  if (!pid) return;
  for (const p of findDescendants(pid)) {
    try { process.kill(p, signal); } catch { /* ignore */ }
  }
}

export function run(cmd, options = {}) {
  const {
    workdir, stdinData = '', timeout = 10, memBytes = 0, token = '',
    writable = false, guard = false, extraEnv = {}, maxOutput = 128 * 1024 * 1024,
  } = options;
  const mergedEnv = guard && RUNNER ? { ...runnerEnv({ timeout, memBytes }), ...extraEnv } : extraEnv;
  const argv = wrap(cmd, workdir, { writable, token, guard, extraEnv: mergedEnv });
  const start = Date.now();
  const result = {
    returncode: -1, stdout: Buffer.alloc(0), stderr: Buffer.alloc(0),
    elapsed: 0, cpu_ms: 0, memory_peak: 0, memory_exceeded: false,
    anomalies: [], truncated: false, error: '',
  };
  return new Promise(resolve => {
    let child;
    try {
      child = spawn(argv[0], argv.slice(1), {
        cwd: workdir, windowsHide: true,
        stdio: ['pipe', 'pipe', 'pipe'],
        detached: IS_LINUX,
        env: { ...process.env, PYTHONUNBUFFERED: '1' },
      });
    } catch (e) {
      result.error = String(e);
      resolve(result);
      return;
    }
    let outLen = 0, errLen = 0;
    child.stdout.on('data', d => {
      outLen += d.length;
      if (outLen <= maxOutput) result.stdout = Buffer.concat([result.stdout, d]);
      else result.truncated = true;
    });
    child.stderr.on('data', d => {
      errLen += d.length;
      if (errLen <= 1024 * 1024) result.stderr = Buffer.concat([result.stderr, d]);
    });
    let done = false;
    let timer = null; let sampler = null;
    const finish = () => {
      if (done) return;
      done = true;
      if (timer) clearTimeout(timer);
      if (sampler) clearInterval(sampler);
      if (!ENABLED && IS_LINUX && child.pid) {
        try { process.kill(child.pid, 'SIGKILL'); } catch { /* ignore */ }
      }
      result.elapsed = Date.now() - start;
      resolve(result);
    };
    timer = setTimeout(() => {
      result.anomalies.push({ kind: 'timeout', detail: `运行超过 ${timeout}s` });
      killTree(child.pid);
      finish();
    }, Math.max(100, timeout * 1000));
    if (IS_LINUX && child.pid) {
      sampler = setInterval(() => {
        const pids = findDescendants(child.pid);
        let peak = 0; let cpu = 0;
        for (const pid of pids) { peak = Math.max(peak, procPeakKb(pid)); cpu += procCpuMs(pid); }
        result.memory_peak = Math.max(result.memory_peak, peak * 1024);
        result.cpu_ms = Math.max(result.cpu_ms, cpu);
        if (memBytes > 0 && peak * 1024 >= memBytes) {
          result.memory_exceeded = true;
          killTree(child.pid);
          finish();
        }
      }, 8);
      sampler.unref?.();
    }
    child.on('error', e => { result.error = String(e); finish(); });
    child.on('close', code => { result.returncode = code ?? -1; finish(); });
    try { child.stdin.write(String(stdinData)); child.stdin.end(); } catch { /* ignore */ }
  });
}

export function logAnomaly(kind, job = {}, phase = 'run', detail = '', extra = {}) {
  const rec = { kind, phase, detail, sid: job.sid || 0, uid: job.uid || 0, username: job.username || '', lang: job.lang || '', ...extra };
  resultLog.push(rec);
  if (anomalySink) { try { anomalySink(rec); } catch { /* ignore */ } }
}

const resultLog = [];
export function anomalies(limit = 20) {
  try {
    if (!fs.existsSync(SANDBOX_LOG)) return resultLog.slice(-limit).reverse();
    return fs.readFileSync(SANDBOX_LOG, 'utf8').trim().split('\n').filter(Boolean).slice(-limit).map(l => {
      try { return JSON.parse(l); } catch { return { text: l }; }
    }).reverse();
  } catch { return []; }
}

export function sessionEnd(job, workdir, thresholdMs = 200) {
  const start = Date.now();
  const lingering = [];
  if (IS_LINUX && job?.sid) {
    const flag = path.join(RUN_DIR, `sandbox_${job.sid}`);
    if (fs.existsSync(flag)) lingering.push(flag);
  }
  return { anomalies: lingering.map(x => ({ kind: 'leftover', detail: x })), ms: Date.now() - start };
}

export function selftest() {
  const checks = [];
  checks.push({ name: 'Node.js', ok: true, detail: process.version });
  checks.push({ name: 'bubblewrap', ok: ENABLED, detail: BWRAP || '未安装（Linux 上 apt install bubblewrap）' });
  checks.push({ name: 'ojruns', ok: !!RUNNER, detail: RUNNER || '未编译（toolchain/build_cqq.sh）' });
  return checks;
}

export function sandboxReject(anomaliesList) {
  const first = anomaliesList?.[0] || { kind: 'unknown', detail: '' };
  return {
    status: 'RE', score: 0, runtime: 0,
    detail: `沙箱异常：${first.kind} ${first.detail || ''}`.trim(),
  };
}
