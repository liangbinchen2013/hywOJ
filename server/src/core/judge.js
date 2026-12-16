import fs from 'node:fs';
import path from 'node:path';
import { db } from '../db.js';
import { BASE, RUN_DIR, DATA, USERS_DIR, JUDGE_WORKERS, LANGS, MB, ALLOW_UNSANDBOXED, SUBMIT_MIN_GAP, PUBLIC_MODE } from '../config.js';
import { nowStr, intOr, ValueError, randomToken } from '../util.js';
import { hasPerm } from '../auth.js';
import { userRow } from '../auth.js';
import { readProblemText, loadCaseCfg, readCase, caseCount } from './problems.js';
import { run as sandboxRun, ENABLED, IS_LINUX, sandboxInfo, sandboxReject, anomalies as sandboxAnomalies, selftest as sandboxSelftest, sessionEnd } from '../sandbox.js';

const cancelSet = new Set();
const RUN_LAST = new Map();
const queue = [];
let running = 0;
const paused = { value: false };
const forced = new Set();

export function normalize(text) {
  return String(text ?? '').replace(/\r\n/g, '\n').replace(/\r/g, '\n')
    .split('\n').map(l => l.replace(/\s+$/, '')).join('\n').trim();
}

export function statusText(s) {
  return ({ AC: '通过', WA: '答案错误', TLE: '时间超限', MLE: '内存超限', OLE: '输出超限', CE: '编译错误', RE: '运行错误', PENDING: '等待评测', JUDGING: '评测中', CANCELLED: '已中止' })[s] || s;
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
    const workers = Math.min(JUDGE_WORKERS, Math.max(1, cases.length));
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
    await Promise.all(Array.from({ length: workers }, runOne));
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

export function submissionView(row, { withCode = false } = {}) {
  if (!row) return null;
  const out = { ...row, status_text: statusText(row.status) };
  if (withCode) {
    const ext = LANGS[row.language]?.ext || 'txt';
    const dirs = fs.existsSync(USERS_DIR) ? fs.readdirSync(USERS_DIR).filter(d => d.startsWith(`${row.uid}_`)) : [];
    for (const d of dirs) {
      const p = path.join(USERS_DIR, d, String(row.id), `code.${ext}`);
      if (fs.existsSync(p)) { out.code = fs.readFileSync(p, 'utf8'); break; }
    }
  }
  try { out.detail_obj = JSON.parse(row.detail || '{}'); } catch { out.detail_obj = {}; }
  return out;
}

export function saveSubmissionCode(row, code) {
  const ext = LANGS[row.language]?.ext || 'txt';
  const dirname = fs.existsSync(USERS_DIR) ? fs.readdirSync(USERS_DIR).find(d => d.startsWith(`${row.uid}_`)) : null;
  const dir = path.join(USERS_DIR, dirname || `${row.uid}_${row.username}`, String(row.id));
  fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(path.join(dir, `code.${ext}`), String(code), 'utf8');
}

export function submit(user, data, ip = '') {
  const uid = Number(user.uid) || 0;
  const pid = intOr(data.problem_id);
  const lang = String(data.language || '');
  const code = String(data.code || '');
  if (!LANGS[lang]) throw new ValueError('不支持的语言');
  if (code.length < 10 || code.length > 64 * 1024) throw new ValueError('代码长度需在 10 ~ 65536 字符之间');
  const p = db.prepare('SELECT * FROM problems WHERE id=?').get(pid);
  if (!p) throw new ValueError('题目不存在');
  const last = RUN_LAST.get(uid) || 0;
  if (Date.now() - last < (PUBLIC_MODE ? SUBMIT_MIN_GAP : 1) * 1000) throw new ValueError('提交过于频繁，请稍后再试');
  RUN_LAST.set(uid, Date.now());
  const contestId = intOr(data.contest_id);
  let vpId = 0;
  if (contestId) {
    const ct = db.prepare('SELECT * FROM contests WHERE id=?').get(contestId);
    if (!ct) throw new ValueError('比赛不存在');
    if (ct.judge_paused) throw new ValueError('本场比赛已暂停评测');
    if (!data.vp) {
      const isMgr = Number(uid) === Number(ct.owner_uid) || !!db.prepare('SELECT 1 FROM contest_managers WHERE contest_id=? AND uid=?').get(contestId, uid);
      if (isMgr) throw new ValueError('你是本场比赛的管理成员，管理组不能参赛');
      const needSignup = intOr(ct.invite_only) || intOr(ct.require_signup);
      if (needSignup && !db.prepare('SELECT 1 FROM contest_signups WHERE contest_id=? AND uid=?').get(contestId, uid)) throw new ValueError('本场比赛需要先报名才能提交代码');
    }
    if (data.vp) {
      const vp = db.prepare("SELECT * FROM vp_sessions WHERE contest_id=? AND uid=? AND status='running'").get(contestId, uid);
      if (!vp) throw new ValueError('请先开始 VP');
      vpId = vp.id;
    } else {
      const now = nowStr();
      if (now < ct.start_time) throw new ValueError('比赛尚未开始');
      if (now > ct.end_time && !(Number(user.uid) === Number(ct.owner_uid) || hasPerm(user, 'contest'))) throw new ValueError('比赛已结束');
    }
  }
  const info = db.prepare('INSERT INTO submissions(uid,username,problem_id,contest_id,language,status,score,created_at,vp) VALUES(?,?,?,?,?,?,?,?,?)')
    .run(uid, user.username, pid, contestId, lang, 'PENDING', 0, nowStr(), vpId || 0);
  const sid = Number(info.lastInsertRowid);
  saveSubmissionCode({ uid, username: user.username, id: sid, language: lang }, code);
  enqueueJob({ sid, code, language: lang, pid, contestId, scoring: p.scoring || 'average', uid, username: user.username });
  return sid;
}

function casesOf(pid) {
  const { cfg } = loadCaseCfg(pid);
  return cfg.filter(t => !t.is_sample).map(t => [
    readCase(pid, t.seq, 'in').text, readCase(pid, t.seq, 'out').text,
    t.time_limit || 1000, t.memory_limit || 256 * MB, t.score || 0,
  ]);
}

export function pump() {
  const limit = Math.max(1, JUDGE_WORKERS);
  while (!paused.value && running < limit && queue.length) {
    const job = queue.shift();
    running++;
    runJob(job).finally(() => { running--; setImmediate(pump); });
  }
}

async function runJob(job) {
  if (cancelSet.has(job.sid)) return;
  db.prepare("UPDATE submissions SET status='JUDGING' WHERE id=?").run(job.sid);
  const cases = job.cases || casesOf(job.pid);
  // normalizeJob guarantees `language`; the inline fallback also protects jobs
  // injected by older callers that still enqueue a raw object.
  const language = String(job.language || job.lang || '');
  try {
    const result = await judgeCode(job.code, language, cases, job.scoring || 'average',
      { sid: job.sid, uid: job.uid, username: job.username, lang: language, rejudge: job.rejudge });
    db.prepare('UPDATE submissions SET status=?,score=?,runtime=?,detail=? WHERE id=?')
      .run(result.status, result.score || 0, result.runtime || 0, result.detail || '', job.sid);
  } catch (e) {
    db.prepare("UPDATE submissions SET status='RE',score=0,detail=? WHERE id=?").run(String(e), job.sid);
  }
}

export function rejudge(sid) {
  const row = db.prepare('SELECT * FROM submissions WHERE id=?').get(intOr(sid));
  if (!row) throw new ValueError('提交记录不存在');
  const p = db.prepare('SELECT * FROM problems WHERE id=?').get(row.problem_id);
  const ext = LANGS[row.language]?.ext || 'txt';
  const dir = fs.existsSync(USERS_DIR) ? fs.readdirSync(USERS_DIR).find(d => d.startsWith(`${row.uid}_`)) : null;
  let code = '';
  if (dir) {
    const cp = path.join(USERS_DIR, dir, String(row.id), `code.${ext}`);
    if (fs.existsSync(cp)) code = fs.readFileSync(cp, 'utf8');
  }
  if (!code) return false;
  db.prepare("UPDATE submissions SET status='PENDING',score=0,detail='' WHERE id=?").run(row.id);
  enqueueJob({ sid: row.id, pid: row.problem_id, code, language: row.language, scoring: p?.scoring || 'average', uid: row.uid, username: row.username, rejudge: true });
  return true;
}

// Delete a submission record and its code directory. Directory removal is
// best-effort: an undeletable folder must never turn "record deleted" into a 500.
export function deleteSubmission(sid, { silent = false } = {}) {
  const row = db.prepare('SELECT * FROM submissions WHERE id=?').get(intOr(sid));
  if (!row) { if (silent) return false; throw new ValueError('提交记录不存在'); }
  // Clear references so foreign keys never dangle after the record is gone.
  db.prepare('UPDATE hacks SET sid=0 WHERE sid=?').run(row.id);
  db.prepare('DELETE FROM submissions WHERE id=?').run(row.id);
  try {
    const dir = fs.existsSync(USERS_DIR) ? fs.readdirSync(USERS_DIR).find(d => d.startsWith(`${row.uid}_`)) : null;
    if (dir) fs.rmSync(path.join(USERS_DIR, dir, String(row.id)), { recursive: true, force: true });
  } catch { /* code directory is an attachment; failure must not fail the request */ }
  return true;
}

export function drain() { pump(); }

// Canonical job shape. Both submit() and rejudge() funnel through here so a
// missing/renamed language field can never silently fall through to Python.
export function normalizeJob(raw = {}) {
  const inner = raw.job && typeof raw.job === 'object' ? raw.job : {};
  return {
    sid: intOr(raw.sid ?? inner.sid),
    code: String(raw.code ?? ''),
    language: String(raw.language || raw.lang || inner.language || inner.lang || ''),
    pid: intOr(raw.pid),
    contestId: intOr(raw.contestId),
    scoring: raw.scoring || 'average',
    uid: intOr(raw.uid ?? inner.uid),
    username: String(raw.username || inner.username || ''),
    rejudge: !!raw.rejudge,
    ...(raw.cases ? { cases: raw.cases } : {}),
  };
}

export function enqueueJob(job) {
  queue.push(normalizeJob(job));
  setImmediate(pump);
}

export function judgeQueueStatus() {
  return { queued: queue.length, running, paused: paused.value, workers: JUDGE_WORKERS, sandbox: sandboxInfo() };
}

export function pauseJudge(on) { paused.value = !!on; return paused.value; }
export function stopAllJudges() {
  for (const sid of queue.map(j => j.sid)) cancelSet.add(sid);
  queue.length = 0;
  for (const sid of cancelSet) db.prepare("UPDATE submissions SET status='CANCELLED',detail='本次评测已被管理员中止。' WHERE id=? AND status IN ('PENDING','JUDGING')").run(sid);
  return cancelSet.size;
}
export function cancelJudge(sid) {
  cancelSet.add(intOr(sid));
  db.prepare("UPDATE submissions SET status='CANCELLED',detail='本次评测已被管理员中止。' WHERE id=? AND status IN ('PENDING','JUDGING')").run(intOr(sid));
  return true;
}

export function failStalePending() {
  const info = db.prepare("UPDATE submissions SET status='CANCELLED',detail='服务重启，评测已中止' WHERE status IN ('PENDING','JUDGING')").run();
  return info.changes;
}

export function sandboxStatus() {
  return { info: sandboxInfo(), checks: sandboxSelftest(), anomalies: sandboxAnomalies(20) };
}
