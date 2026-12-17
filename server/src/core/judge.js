import fs from 'node:fs';
import path from 'node:path';
import { db, logSandbox } from '../db.js';
import { USERS_DIR, JUDGE_WORKERS, LANGS, MB, SUBMIT_MIN_GAP, PUBLIC_MODE } from '../config.js';
import { nowStr, intOr, ValueError } from '../util.js';
import { hasPerm, isSuperUser } from '../auth.js';
import { readProblemText, loadCaseCfg, readCase, caseCount, canViewProblem } from './problems.js';
import { sandboxInfo, anomalies as sandboxAnomalies, selftest as sandboxSelftest, setAnomalySink } from '../sandbox.js';
import {
  judgeCode, runOnInput, normalize, checkCodeSafety, compile, cancelSet,
} from './runner.js';
import {
  runRemoteJob, hasEnabledJudgeNodes, remoteJudgeCapacity, remoteJudgeSummary,
  cancelRemoteJob, setJudgeNodesChangeHook,
} from './judgeNodes.js';

export { judgeCode, runOnInput, normalize, checkCodeSafety, compile } from './runner.js';

// 主站进程里把沙箱异常写入 data/sandbox_anomalies.log；独立评测节点不注册该 sink。
setAnomalySink(logSandbox);

const RUN_LAST = new Map();
const queue = [];
let running = 0;
const paused = { value: false };
const forced = new Set();

// 本机实际执行评测的并发闸门（远程回退时不能超过本机 JUDGE_WORKERS）。
let localRunning = 0;
const localWaiters = [];
function acquireLocalSlot() {
  return new Promise(resolve => {
    const grant = () => {
      localRunning++;
      let released = false;
      resolve(() => {
        if (released) return;
        released = true;
        localRunning = Math.max(0, localRunning - 1);
        const next = localWaiters.shift();
        if (next) next();
      });
    };
    if (localRunning < Math.max(1, JUDGE_WORKERS)) grant();
    else localWaiters.push(grant);
  });
}

setJudgeNodesChangeHook(() => setImmediate(pump));

export function statusText(s) {
  return ({ AC: '通过', WA: '答案错误', TLE: '时间超限', MLE: '内存超限', OLE: '输出超限', CE: '编译错误', RE: '运行错误', PENDING: '等待评测', JUDGING: '评测中', CANCELLED: '已中止' })[s] || s;
}

export function readSubmissionCode(row) {
  if (!row) return '';
  const ext = LANGS[row.language]?.ext || 'txt';
  const dirs = fs.existsSync(USERS_DIR) ? fs.readdirSync(USERS_DIR).filter(d => d.startsWith(`${row.uid}_`)) : [];
  for (const d of dirs) {
    const p = path.join(USERS_DIR, d, String(row.id), `code.${ext}`);
    if (fs.existsSync(p)) return fs.readFileSync(p, 'utf8');
  }
  return '';
}

export function submissionView(row, { withCode = false } = {}) {
  if (!row) return null;
  const out = { ...row, status_text: statusText(row.status) };
  if (withCode) {
    const code = readSubmissionCode(row);
    if (code) out.code = code;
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
  if (!canViewProblem(user, p)) throw new ValueError('题目不可见');
  const last = RUN_LAST.get(uid) || 0;
  if (Date.now() - last < (PUBLIC_MODE ? SUBMIT_MIN_GAP : 1) * 1000) throw new ValueError('提交过于频繁，请稍后再试');
  RUN_LAST.set(uid, Date.now());
  const contestId = intOr(data.contest_id);
  let vpId = 0;
  if (contestId) {
    const ct = db.prepare('SELECT * FROM contests WHERE id=?').get(contestId);
    if (!ct) throw new ValueError('比赛不存在');
    const canSeeContest = (ct.domain || 'public') === 'public' ||
      hasPerm(user, 'contest') || isSuperUser(user) || Number(uid) === Number(ct.owner_uid);
    if (!canSeeContest) throw new ValueError('比赛不可见');
    const pids = String(ct.problem_ids || '').split(',').map(s => s.trim()).filter(Boolean);
    if (!pids.includes(String(pid))) throw new ValueError('该题目不属于本场比赛');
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
  // 远程节点有独立的并发额度；本机回退由 acquireLocalSlot 单独限流。
  const limit = Math.max(1, JUDGE_WORKERS) + remoteJudgeCapacity();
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
    let result = null;
    if (hasEnabledJudgeNodes()) {
      // 远程优先：发送前先探测节点健康，异常自动换下一台；全部失败返回 null 回退本机。
      result = await runRemoteJob(job, cases, { isCancelled: () => cancelSet.has(job.sid) });
    }
    if (!result) {
      const release = await acquireLocalSlot();
      try {
        result = await judgeCode(job.code, language, cases, job.scoring || 'average',
          { sid: job.sid, uid: job.uid, username: job.username, lang: language, rejudge: job.rejudge });
      } finally { release(); }
    }
    if (cancelSet.has(job.sid) && result.status !== 'CANCELLED') {
      result = { status: 'CANCELLED', score: 0, runtime: 0, detail: '本次评测已被管理员中止。' };
    }
    db.prepare('UPDATE submissions SET status=?,score=?,runtime=?,detail=? WHERE id=?')
      .run(result.status, result.score || 0, result.runtime || 0, result.detail || '', job.sid);
  } catch (e) {
    db.prepare("UPDATE submissions SET status='RE',score=0,detail=? WHERE id=?").run(String(e), job.sid);
  } finally {
    if (job.sid) cancelSet.delete(job.sid);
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
  return {
    queued: queue.length, running, paused: paused.value, workers: JUDGE_WORKERS,
    sandbox: sandboxInfo(), remote: remoteJudgeSummary(),
  };
}

export function pauseJudge(on) { paused.value = !!on; if (!paused.value) setImmediate(pump); return paused.value; }
export function stopAllJudges() {
  for (const sid of queue.map(j => j.sid)) cancelSet.add(sid);
  queue.length = 0;
  for (const sid of cancelSet) {
    cancelRemoteJob(sid);
    db.prepare("UPDATE submissions SET status='CANCELLED',detail='本次评测已被管理员中止。' WHERE id=? AND status IN ('PENDING','JUDGING')").run(sid);
  }
  return cancelSet.size;
}
export function cancelJudge(sid) {
  const id = intOr(sid);
  cancelSet.add(id);
  cancelRemoteJob(id);
  db.prepare("UPDATE submissions SET status='CANCELLED',detail='本次评测已被管理员中止。' WHERE id=? AND status IN ('PENDING','JUDGING')").run(id);
  return true;
}

export function failStalePending() {
  const info = db.prepare("UPDATE submissions SET status='CANCELLED',detail='服务重启，评测已中止' WHERE status IN ('PENDING','JUDGING')").run();
  return info.changes;
}

export function sandboxStatus() {
  return { info: sandboxInfo(), checks: sandboxSelftest(), anomalies: sandboxAnomalies(20) };
}
