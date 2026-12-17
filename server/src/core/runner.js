// Sandbox-only judging core. No database / site imports here so the standalone
// judge node (server/src/judge-node.js) can run with just Node + bubblewrap +
// the compiler toolchain.
import fs from 'node:fs';
import path from 'node:path';
import { BASE, RUN_DIR, JUDGE_WORKERS, LANGS, MB, ALLOW_UNSANDBOXED } from '../config.js';
import { intOr } from '../util.js';
import { run as sandboxRun, ENABLED, IS_LINUX, sandboxReject, sessionEnd } from '../sandbox.js';

// Submission ids that have been cancelled (by the admin panel). Local and remote
// judges consult this set; judgeCode's finally block clears it after a local run.
export const cancelSet = new Set();

export function normalize(text) {
  return String(text ?? '').replace(/\r\n/g, '\n').replace(/\r/g, '\n')
    .split('\n').map(l => l.replace(/\s+$/, '')).join('\n').trim();
}

export function checkCodeSafety(code, lang) {
  const c = String(code || '');
  if (lang === 'python3' && /(?:^|\n)\s*(?:import\s+os|from\s+os\s+import|__import__\s*\(\s*['"]os)/.test(c)) return [false, '出于安全考虑，提交代码不允许 import os。'];
  return [true, ''];
}

export async function compile(lang, code, workdir, job = {}) {
  const ext = LANGS[lang]?.ext || 'txt';
  const file = path.join(workdir, `main.${ext}`);
  fs.writeFileSync(file, String(code), 'utf8');
  const cpp = process.env.HYWOJ_GPP || (fs.existsSync(path.join('toolchain', 'mingw64', 'bin', 'g++.exe')) ? path.join(BASE, 'toolchain', 'mingw64', 'bin', 'g++.exe') : (process.platform === 'win32' ? 'g++.exe' : 'g++'));
  const py = process.env.HYWOJ_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
  const cqq = process.env.HYWOJ_CQQ || path.join(BASE, 'toolchain', process.platform === 'win32' ? '++g.exe' : '++g');
  if (lang === 'cpp14') {
    const r = await awaitRun([cpp, '-std=c++14', '-O2', '-pipe', file, '-o', path.join(workdir, 'main')], workdir, 20, job, true);
    if (!r.ok) return [false, decode(r.stderr).slice(0, 4000) || '编译失败', null];
    return [true, '', [path.join(workdir, 'main')]];
  }
  if (lang === 'plusc') {
    const r = await awaitRun([cqq, file, '-o', path.join(workdir, 'main')], workdir, 20, job, true);
    if (!r.ok) return [false, decode(r.stderr).slice(0, 4000) || '++C 编译失败', null];
    return [true, '', [path.join(workdir, 'main')]];
  }
  return [true, '', [py, file]];
}

function decode(b) { return Buffer.isBuffer(b) ? b.toString('utf8') : String(b || ''); }

async function awaitRun(cmd, workdir, timeout, job, writable = false) {
  const r = await sandboxRun(cmd, { workdir, timeout, writable, token: String(job.sid || ''), guard: false });
  return { ok: r.returncode === 0 && !r.error, stderr: r.stderr, stdout: r.stdout, ...r };
}

function rcNote(rc) {
  const signals = { 11: 'SIGSEGV（段错误，通常是数组越界或空指针）', 8: 'SIGFPE（浮点异常，通常是除零）', 6: 'SIGABRT（异常终止）', 9: 'SIGKILL（被强制结束）', 31: 'SIGSYS（触发了沙箱的 syscall 拦截，可能尝试创建进程或提权）' };
  return rc > 128 ? signals[rc - 128] || `进程被信号 ${rc - 128} 终止` : '';
}

function mleText(peak, limit) {
  return `运行内存 ${peak ? (peak / MB).toFixed(1) + ' MB' : '超过限制'}，题目上限 ${(limit / MB).toFixed(1)} MB。`;
}

export async function judgeCode(code, lang, cases, scoring = 'average', job = {}) {
  const sid = intOr(job.sid);
  if (sid && cancelSet.has(sid)) return { status: 'CANCELLED', score: 0, runtime: 0, detail: '本次评测已被管理员中止。' };
  const [safe, reason] = checkCodeSafety(code, lang);
  if (!safe) return { status: 'CE', score: 0, runtime: 0, detail: reason };
  if (IS_LINUX && !ENABLED && !ALLOW_UNSANDBOXED) return { status: 'RE', score: 0, runtime: 0, detail: '服务器未启用评测沙箱，评测已被拒绝（fail-closed）。' };
  const workdir = path.join(RUN_DIR, `judge_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`);
  fs.mkdirSync(workdir, { recursive: true });
  try {
    const [ok, msg, runCmd] = await compile(lang, code, workdir, job);
    if (!ok) return { status: sid && cancelSet.has(sid) ? 'CANCELLED' : 'CE', score: 0, runtime: 0, detail: String(msg).split(workdir).join('') };
    if (sid && cancelSet.has(sid)) return { status: 'CANCELLED', score: 0, runtime: 0, detail: '本次评测已被管理员中止。' };
    // 单个提交内部并行跑测试点的数量；远程节点可通过 job.case_workers 避免与作业并发叠加过载。
    const caseWorkers = Math.min(intOr(job.case_workers) || JUDGE_WORKERS, Math.max(1, cases.length));
    let firstAbort = null;
    const results = new Array(cases.length);
    let index = 0;
    const runOne = async () => {
      while (index < cases.length && !firstAbort) {
        const i = index++;
        const c = cases[i];
        const input = String(c[0] ?? ''); const expected = String(c[1] ?? '');
        const tl = intOr(c[2], 1000); const mem = intOr(c[3], 256 * MB); const sc = intOr(c[4], 0);
        const wall = Math.max(0.5, tl / 1000 * 1.5 + 0.5);
        const t0 = Date.now();
        try {
          const r = await sandboxRun(runCmd, { workdir, stdinData: input, timeout: wall, memBytes: mem, token: String(sid || ''), guard: true });
          if (sid && cancelSet.has(sid)) { firstAbort = { status: 'CANCELLED', score: 0, runtime: 0, detail: '本次评测已被管理员中止。' }; return; }
          // wall 超时是正常的 TLE 判定来源，不是沙箱异常；其余异常才中止。
          const timedOut = r.anomalies.some(a => a.kind === 'timeout');
          const fatalAnomalies = r.anomalies.filter(a => a.kind !== 'timeout');
          if (fatalAnomalies.length) { firstAbort = sandboxReject(fatalAnomalies); return; }
          if (r.truncated) { firstAbort = { status: 'OLE', score: 0, runtime: 0, detail: '输出超过 128MB 上限（stdout），判为 OLE。' }; return; }
          const cpu = r.cpu_ms || 0; const wallMs = Date.now() - t0;
          const elapsed = cpu >= 5 ? cpu : (wallMs || Date.now() - t0);
          const peak = r.memory_peak || 0;
          const base = { case: i + 1, runtime: elapsed, memory: peak, limit_ms: tl, limit_mem: mem };
          if (r.memory_exceeded || (r.returncode !== 0 && peak >= mem * 0.85)) {
            results[i] = { ...base, status: 'MLE', score: 0, detail: mleText(peak, mem) };
            continue;
          }
          if (timedOut || cpu > tl) { results[i] = { ...base, status: 'TLE', score: 0 }; continue; }
          if (r.returncode !== 0) {
            const err = decode(r.stderr).trim().slice(0, 800);
            const note = rcNote(r.returncode);
            results[i] = { ...base, status: 'RE', score: 0, stderr: note ? `${err}\n${note}`.trim() : err, returncode: r.returncode };
            continue;
          }
          const out = decode(r.stdout);
          if (normalize(out) === normalize(expected)) results[i] = { ...base, status: 'AC', score: sc };
          else results[i] = { ...base, status: 'WA', score: 0, got: out.slice(0, 300), expected: expected.slice(0, 300) };
        } catch (e) {
          results[i] = { case: i + 1, status: 'RE', score: 0, runtime: 0, limit_ms: tl, limit_mem: mem, error: String(e) };
        }
      }
    };
    await Promise.all(Array.from({ length: caseWorkers }, runOne));
    const rep = sessionEnd(job, workdir);
    if (!firstAbort && rep.anomalies.length) firstAbort = sandboxReject(rep.anomalies);
    if (firstAbort) return firstAbort;
    const clean = results.filter(Boolean);
    const maxScore = clean.reduce((s, x) => s + (Number(x.score) || 0), 0);
    let totalScore = clean.filter(x => x.status === 'AC').reduce((s, x) => s + (Number(x.score) || 0), 0);
    let status = clean.find(x => x.status !== 'AC')?.status || 'AC';
    if (scoring === 'average' && maxScore === 0) {
      totalScore = clean.length ? Math.round(100 * clean.filter(x => x.status === 'AC').length / clean.length) : 0;
    }
    return {
      status, score: totalScore,
      runtime: clean.reduce((m, x) => Math.max(m, Number(x.runtime) || 0), 0),
      detail: JSON.stringify({ results: clean, max_score: maxScore }),
    };
  } finally {
    if (sid) cancelSet.delete(sid);
    try { fs.rmSync(workdir, { recursive: true, force: true }); } catch { /* ignore */ }
  }
}

export async function runOnInput(code, lang, input, { tl = 1000, mem = 256 * MB } = {}) {
  const workdir = path.join(RUN_DIR, `run_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`);
  fs.mkdirSync(workdir, { recursive: true });
  try {
    const [ok, msg, runCmd] = await compile(lang, code, workdir, {});
    if (!ok) return { status: 'CE', output: String(msg).split(workdir).join(''), runtime: 0 };
    const r = await sandboxRun(runCmd, { workdir, stdinData: String(input || ''), timeout: Math.max(0.5, tl / 1000 * 1.5 + 0.5), memBytes: mem, guard: true });
    if (r.memory_exceeded) return { status: 'MLE', output: mleText(r.memory_peak, mem), runtime: r.elapsed };
    if (r.cpu_ms > tl || r.anomalies.some(a => a.kind === 'timeout')) return { status: 'TLE', output: decode(r.stdout).slice(0, 10000), runtime: r.cpu_ms || r.elapsed };
    if (r.returncode !== 0) return { status: 'RE', output: `${decode(r.stdout)}\n${decode(r.stderr)}`.trim().slice(0, 10000), runtime: r.elapsed };
    return { status: 'OK', output: decode(r.stdout).slice(0, 10000), runtime: r.elapsed || r.cpu_ms, memory: r.memory_peak };
  } finally {
    try { fs.rmSync(workdir, { recursive: true, force: true }); } catch { /* ignore */ }
  }
}
