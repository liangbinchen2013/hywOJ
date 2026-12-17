import { db } from '../db.js';
import { nowStr, intOr, ValueError } from '../util.js';
import { hasPerm, hasAnyPerm, isSuperUser, userRow, notify } from '../auth.js';
import { assertNoSensitive } from './sensitive.js';
import { canViewProblem } from './problems.js';

export const CONTEST_RULES = [
  ['ioi', 'IOI', '实时出分、实时排行榜；每题取历史最高分，按总分排名。'],
  ['oi', 'OI', '赛时不出分、不显示榜单，赛后统一公布；每题以最后一次提交为准。'],
  ['icpc', 'ICPC', '通过/未通过，按过题数降序、罚时升序排名，支持封榜。'],
  ['leduo', '乐多', '多次提交按比例递减得分，取折算后最高分。'],
  ['atcoder', 'AtCoder', '实时出分；同分按罚时（最后通过时刻＋错误罚时）升序。'],
  ['codeforces', 'Codeforces', '分值随时间和错误提交递减并设保底比例，支持 Hack。'],
  ['ioi_strict', 'IOI（严格）', '按每个测试点在历次提交中的最大得分之和计分，赛时关闭榜单。'],
];
export const RULE_KEYS = CONTEST_RULES.map(r => r[0]);
export const RULE_LABELS = Object.fromEntries(CONTEST_RULES.map(r => [r[0], r[1]]));

export function normalizeRule(v) { const s = String(v || '').trim().toLowerCase(); return RULE_KEYS.includes(s) ? s : 'ioi'; }
export function parseDt(s) {
  const t = String(s || '').trim();
  if (!t) return null;
  const d = new Date(t.replace(' ', 'T'));
  return Number.isNaN(d.getTime()) ? null : d;
}
export function normalizeTime(s) { const d = parseDt(s); if (!d) return String(s || '').trim(); const p = n => String(n).padStart(2, '0'); return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`; }
export function minutesBetween(a, b) { const x = parseDt(a), y = parseDt(b); return x && y ? Math.max(0, Math.floor((y - x) / 60000)) : 0; }
// ---------- Contest managers: owners, contest-perm admins, and per-contest managers ----------
export function isContestManager(cid, uid) {
  cid = intOr(cid); uid = intOr(uid);
  if (cid <= 0 || uid <= 0) return false;
  return !!db.prepare('SELECT 1 FROM contest_managers WHERE contest_id=? AND uid=?').get(cid, uid);
}

// Management view for a contest: super/contest-perm admins, owner, and contest managers.
export function isContestManagerView(user, ct) {
  if (!user) return false;
  if (isSuperUser(user) || hasPerm(user, 'contest')) return true;
  if (ct && Number(user.uid) === Number(ct.owner_uid)) return true;
  return ct ? isContestManager(ct.id, user.uid) : false;
}

// ---------- Signup / invite-only contest ----------
// Invite codes are 4 random lowercase letters.
export function genInviteCode(length = 4) {
  const chars = 'abcdefghijklmnopqrstuvwxyz';
  let out = '';
  for (let i = 0; i < length; i++) out += chars[Math.floor(Math.random() * chars.length)];
  return out;
}

export function ensureInviteCode(cid) {
  cid = intOr(cid);
  if (cid <= 0) return '';
  const ct = db.prepare('SELECT invite_only,invite_code FROM contests WHERE id=?').get(cid);
  if (!ct) return '';
  const code = String(ct.invite_code || '').trim();
  if (code) return code;
  const next = genInviteCode();
  db.prepare('UPDATE contests SET invite_code=? WHERE id=?').run(next, cid);
  return next;
}

export function regenerateInviteCode(cid) {
  cid = intOr(cid);
  if (cid <= 0) return '';
  const code = genInviteCode();
  db.prepare('UPDATE contests SET invite_code=?,invite_only=1 WHERE id=?').run(code, cid);
  return code;
}

// Whether the contest requires signup before submitting (invite-only always does).
export function contestSignupRequired(ct) {
  if (intOr(ct.invite_only)) return true;
  return !!intOr(ct.require_signup);
}

export function isSignedUp(cid, uid) {
  return !!db.prepare('SELECT 1 FROM contest_signups WHERE contest_id=? AND uid=?').get(intOr(cid), intOr(uid));
}

// Returns [ok, message].
export function signupContest(cid, user, code = '') {
  cid = intOr(cid);
  if (cid <= 0 || !user) return [false, '比赛不存在'];
  const uid = intOr(user.uid);
  const ct = db.prepare('SELECT * FROM contests WHERE id=?').get(cid);
  if (!ct) return [false, '比赛不存在'];
  if (Number(ct.owner_uid) === uid || isContestManager(cid, uid)) return [false, '你是本场比赛的管理成员，不能报名参赛'];
  if (isSignedUp(cid, uid)) return [false, '你已经报名本场比赛了'];
  if (intOr(ct.invite_only)) {
    let want = String(ct.invite_code || '').trim().toLowerCase();
    const got = String(code || '').trim().toLowerCase();
    if (!want) want = ensureInviteCode(cid);
    if (got !== want) return [false, '邀请码不正确，无法报名本场邀请赛'];
  }
  db.prepare('INSERT OR IGNORE INTO contest_signups(contest_id,uid,created_at) VALUES(?,?,?)').run(cid, uid, nowStr());
  return [true, '报名成功，比赛开始后即可参赛'];
}

export function cancelSignup(cid, uid) {
  cid = intOr(cid); uid = intOr(uid);
  const ct = db.prepare('SELECT * FROM contests WHERE id=?').get(cid);
  if (!ct) return [false, '比赛不存在'];
  if (contestPhase(ct) !== 'before') return [false, '比赛已经开始，不能取消报名'];
  db.prepare('DELETE FROM contest_signups WHERE contest_id=? AND uid=?').run(cid, uid);
  return [true, '已取消报名'];
}

export function signupCount(cid) {
  return db.prepare('SELECT COUNT(*) n FROM contest_signups WHERE contest_id=?').get(intOr(cid)).n;
}

export function listSignups(cid, limit = 500) {
  return db.prepare(`SELECT s.uid,s.created_at,u.username,u.rating FROM contest_signups s
    LEFT JOIN users u ON u.uid=s.uid WHERE s.contest_id=? ORDER BY s.id LIMIT ?`).all(intOr(cid), intOr(limit));
}

// ---------- Contest management group ----------
export function listContestManagers(cid) {
  return db.prepare(`SELECT m.uid,m.created_at,u.username,u.rating FROM contest_managers m
    LEFT JOIN users u ON u.uid=m.uid WHERE m.contest_id=? ORDER BY m.id`).all(intOr(cid));
}

// key: username or numeric UID. Returns [ok, message].
export function addContestManager(cid, key, byUid = 0) {
  cid = intOr(cid); key = String(key || '').trim();
  if (cid <= 0) return [false, '比赛不存在'];
  if (!key) return [false, '请填写用户名或 UID'];
  const ct = db.prepare('SELECT owner_uid,title FROM contests WHERE id=?').get(cid);
  if (!ct) return [false, '比赛不存在'];
  const u = /^\d+$/.test(key)
    ? db.prepare('SELECT uid,username FROM users WHERE uid=?').get(intOr(key))
    : db.prepare('SELECT uid,username FROM users WHERE username=?').get(key);
  if (!u) return [false, `用户 ${key} 不存在`];
  if (Number(u.uid) === Number(ct.owner_uid)) return [false, '举办者本来就是管理成员，无需重复添加'];
  if (isContestManager(cid, u.uid)) return [false, `${u.username} 已经是本场管理了`];
  db.transaction(() => {
    db.prepare('INSERT INTO contest_managers(contest_id,uid,by_uid,created_at) VALUES(?,?,?,?)').run(cid, u.uid, intOr(byUid), nowStr());
    // A manager cannot also be a contestant: drop any existing signup.
    db.prepare('DELETE FROM contest_signups WHERE contest_id=? AND uid=?').run(cid, u.uid);
  })();
  notify(u.uid, 'contest', `你被加入比赛《${ct.title || ''}》的管理组`,
    '管理组可以查看选手提交与排行榜、按赛题重测、并把作弊者的成绩改为 -1（自动棕名）。管理组成员不能报名参赛。',
    `/contest/${cid}`, intOr(byUid), '管理员');
  return [true, `已把 ${u.username} 加入管理组`];
}

export function removeContestManager(cid, uid, byUid = 0) {
  cid = intOr(cid); uid = intOr(uid);
  const info = db.prepare('DELETE FROM contest_managers WHERE contest_id=? AND uid=?').run(cid, uid);
  if (!info.changes) return [false, '该用户不在管理组里'];
  notify(uid, 'contest', `你已被移出比赛 #${cid} 的管理组`, '', `/contest/${cid}`, intOr(byUid), '管理员');
  return [true, '已移出管理组'];
}

// ---------- Cheat marking: force score to -1 and auto-punish (brown name) ----------
export function contestCheatUids(cid) {
  return new Set(db.prepare('SELECT uid FROM contest_cheats WHERE contest_id=?').all(intOr(cid)).map(r => Number(r.uid)));
}

export function clearContestCheat(cid, uid) {
  db.prepare('DELETE FROM contest_cheats WHERE contest_id=? AND uid=?').run(intOr(cid), intOr(uid));
  return [true, '已撤销本场的 -1 成绩'];
}

// Returns [ok, message]. only -1 is supported; repeated marking is idempotent.
export async function setContestCheat(cid, uid, actor) {
  cid = intOr(cid); uid = intOr(uid);
  if (cid <= 0 || uid <= 0) return [false, '参数不合法'];
  const ct = db.prepare('SELECT * FROM contests WHERE id=?').get(cid);
  if (!ct) return [false, '比赛不存在'];
  if (uid === Number(ct.owner_uid)) return [false, '不能给举办者自己记作弊'];
  const u = userRow(uid);
  if (!u) return [false, '用户不存在'];
  if (isSuperUser(u) || hasAnyPerm(u) || Number(u.is_admin)) return [false, '管理员账号不可被标记作弊'];
  if (db.prepare('SELECT 1 FROM contest_cheats WHERE contest_id=? AND uid=?').get(cid, uid)) return [false, `${u.username} 在本场已经是 -1 了`];
  const reason = '比赛作弊';
  let byUid = intOr(actor && actor.uid);
  // A per-contest manager may have no global admin perms; normal punish would be
  // blocked by the management chain, so record the punishment as a system action.
  if (byUid && !(isSuperUser(actor) || hasAnyPerm(actor))) byUid = 0;
  const { punishAsSystem } = await import('./users.js');
  const ok = punishAsSystem(uid, reason, byUid);
  if (!ok) return [false, '标记作弊失败：用户不可处罚'];
  db.prepare('INSERT OR IGNORE INTO contest_cheats(contest_id,uid,score,reason,by_uid,created_at) VALUES(?,?,?,?,?,?)')
    .run(cid, uid, -1, reason, byUid, nowStr());
  notify(uid, 'contest', `你在比赛 #${cid} 被判定作弊，成绩记为 -1`,
    `原因：${reason}。账号已按站规标记为作弊者（棕名）。`, `/contest/${cid}`);
  return [true, `已把 ${u.username} 的本场总分改为 -1，并自动棕名（原因：${reason}）`];
}

// Hack 目标锁定：管理员开放 Hack 阶段（或比赛结束后）自动把本赛 AC 提交视为已锁定。
export function autoLockHackTargets(ct) {
  if (!ct || !Number(ct.hack_enabled)) return;
  if (Number(ct.hack_open) || contestPhase(ct) === 'ended') {
    db.prepare(`UPDATE submissions SET locked=1
      WHERE contest_id=? AND status='AC' AND COALESCE(locked,0)=0 AND COALESCE(vp,0)=0`).run(intOr(ct.id));
  }
}

export function contestPids(ct) { return String(ct.problem_ids || '').split(',').map(s => s.trim()).filter(Boolean); }
// 赛题列表：按比赛里的题号顺序返回可见题目（题目名称/难度/标签），
// 前端题目列表与重测/编辑下拉都按题名展示，不再直接显示题目编号。
export function contestProblems(user, ct) {
  const out = [];
  for (const pid of contestPids(ct)) {
    const p = db.prepare('SELECT id,title,difficulty,tags,domain,owner_uid,time_limit,memory_limit FROM problems WHERE id=?').get(intOr(pid));
    if (!p || !canViewProblem(user, p)) continue;
    out.push(p);
  }
  return out;
}
export function contestScores(ct) {
  const pids = contestPids(ct); const raw = String(ct.problem_scores || '').split(',');
  const out = {};
  pids.forEach((pid, i) => { const n = parseInt(raw[i], 10); out[pid] = Number.isFinite(n) ? Math.max(0, Math.min(100000, n)) : 100; });
  return out;
}
// 公开比赛对象的白名单字段：绝不包含邀请码等管理侧秘密。
// 邀请码只通过 /api/contests/:cid/managers（管理成员）返回。
const CONTEST_PUBLIC_FIELDS = [
  'id', 'owner_uid', 'title', 'description', 'start_time', 'end_time', 'problem_ids',
  'created_at', 'domain', 'rule', 'problem_scores', 'freeze_time', 'penalty_min',
  'leduo_decay', 'leduo_floor', 'cf_submit_penalty', 'cf_time_penalty', 'cf_min_ratio',
  'hack_enabled', 'hack_success_score', 'hack_fail_penalty', 'hack_open',
  'rated', 'rating_done', 'judge_paused', 'invite_only', 'require_signup',
];

export function publicContest(ct) {
  if (!ct) return ct;
  const out = {};
  for (const k of CONTEST_PUBLIC_FIELDS) if (ct[k] !== undefined) out[k] = ct[k];
  // listContests 会附带 owner_name / phase 等展示字段，按需保留。
  if (ct.owner_name !== undefined) out.owner_name = ct.owner_name;
  if (ct.phase !== undefined) out.phase = ct.phase;
  return out;
}

export function contestSettings(ct) {
  const clampF = (v, d, lo, hi) => { const n = Number(v); return Number.isFinite(n) ? Math.max(lo, Math.min(hi, n)) : d; };
  return {
    id: ct.id, title: ct.title, start_time: ct.start_time, end_time: ct.end_time,
    rule: normalizeRule(ct.rule), pids: contestPids(ct), scores: contestScores(ct),
    freeze_time: normalizeTime(ct.freeze_time), penalty_min: Math.max(0, Math.min(600, intOr(ct.penalty_min, 20))),
    leduo_decay: clampF(ct.leduo_decay, 0.95, 0.01, 1), leduo_floor: clampF(ct.leduo_floor, 0.7, 0, 1),
    cf_submit_penalty: Math.max(0, Math.min(10000, intOr(ct.cf_submit_penalty, 50))),
    cf_time_penalty: Math.max(1, Math.min(100000, intOr(ct.cf_time_penalty, 250))),
    cf_min_ratio: clampF(ct.cf_min_ratio, 0.3, 0, 1),
    hack_enabled: !!ct.hack_enabled, hack_success_score: intOr(ct.hack_success_score, 100),
    hack_fail_penalty: intOr(ct.hack_fail_penalty, 50), hack_open: !!ct.hack_open,
    rated: !!ct.rated, rating_done: !!ct.rating_done,
  };
}

export function contestPhase(ct, now = nowStr()) {
  const s = contestSettings(ct); const n = parseDt(now);
  if (!n) return 'ended';
  if (n < parseDt(s.start_time)) return 'before';
  if (n > parseDt(s.end_time)) return 'ended';
  return 'running';
}

export function contestBoardMode(ct, user, now = nowStr()) {
  const s = contestSettings(ct); const phase = contestPhase(ct, now);
  const mgr = isContestManagerView(user, ct);
  if (s.rule === 'oi' || s.rule === 'ioi_strict') return phase === 'ended' || mgr ? ['full', ''] : ['hidden', '赛制规则：赛时不公开榜单'];
  if (phase === 'ended') return ['full', ''];
  if (mgr) return ['full', ''];
  if (s.freeze_time && now >= s.freeze_time) return ['frozen', '榜单已封榜'];
  return ['full', ''];
}

export function effectiveScore(sub, full) {
  if (sub.status === 'AC') return full;
  if (sub.status === 'CE') return 0;
  let score = 0;
  try {
    const d = JSON.parse(sub.detail || '{}');
    if (Number.isFinite(d.score)) score = Number(d.score);
    else if (Array.isArray(d.cases)) score = d.cases.reduce((s, c) => s + (Number(c.score) || 0), 0);
  } catch { /* ignore */ }
  if (score > 0 && score <= 100 && full !== 100) score = Math.round(score * full / 100);
  return Math.max(0, Math.min(full, Math.round(score)));
}

export function strictBest(subs, full) {
  const perCase = new Map();
  for (const sub of subs) {
    let d = {};
    try { d = JSON.parse(sub.detail || '{}'); } catch { /* ignore */ }
    const cases = Array.isArray(d.cases) ? d.cases : [];
    cases.forEach((c, i) => { perCase.set(i, Math.max(perCase.get(i) || 0, Number(c.score) || 0)); });
    if (sub.status === 'AC') cases.forEach((_, i) => perCase.set(i, full / Math.max(1, cases.length)));
  }
  if (!perCase.size) return 0;
  let sum = 0; let i = 0;
  for (const v of perCase.values()) { sum += Math.min(full / perCase.size, v); i++; }
  return Math.min(full, Math.round(sum));
}

export function standings(ct, user, { forceFull = false, vpMode = false, vpUid = 0 } = {}) {
  const s = contestSettings(ct);
  const now = nowStr();
  const ownVpUid = vpMode ? (Number(vpUid) || 0) : 0;
  let [mode, note] = forceFull ? ['full', ''] : contestBoardMode(ct, user, now);
  const hidden = mode === 'hidden';
  const starts = {};
  const allRows = ownVpUid
    ? (() => {
        const ids = db.prepare('SELECT id FROM vp_sessions WHERE contest_id=? AND uid=?').all(ct.id, ownVpUid).map(r => Number(r.id));
        if (!ids.length) return [];
        return db.prepare(`SELECT * FROM submissions WHERE contest_id=? AND COALESCE(vp,0) IN (${ids.map(() => '?').join(',')}) ORDER BY id`).all(ct.id, ...ids);
      })()
    : db.prepare('SELECT * FROM submissions WHERE contest_id=? AND COALESCE(vp,0)>0 ORDER BY id').all(ct.id)
      .concat(db.prepare('SELECT * FROM submissions WHERE contest_id=? AND COALESCE(vp,0)=0 ORDER BY id').all(ct.id));
  let rows = allRows; const pending = new Set();
  if (vpMode) {
    const sessRows = ownVpUid
      ? db.prepare('SELECT * FROM vp_sessions WHERE contest_id=? AND uid=?').all(ct.id, ownVpUid)
      : db.prepare('SELECT * FROM vp_sessions WHERE contest_id=?').all(ct.id);
    const sess = new Map(sessRows.map(r => [Number(r.id), r]));
    for (const r of allRows) { const ss = sess.get(Number(r.vp) || 0); if (ss && !starts[r.uid]) starts[r.uid] = ss.start_at; }
    if (ownVpUid) {
      // 普通用户的 VP 榜单只含自己的 VP 提交，并沿用同一隐藏/封榜规则。
      if (mode === 'frozen') rows = rows.filter(r => String(r.created_at || '') <= s.freeze_time);
    } else {
      mode = 'full'; note = '';
    }
  } else {
    rows = allRows.filter(r => !r.vp);
    if (mode === 'frozen') {
      rows = rows.filter(r => String(r.created_at || '') <= s.freeze_time);
      for (const r of allRows) if (String(r.created_at || '') > s.freeze_time && !r.vp) pending.add(`${r.uid}:${r.problem_id}`);
    }
  }
  const hackDelta = {};
  if (!vpMode) for (const h of db.prepare("SELECT hacker_uid,delta FROM hacks WHERE contest_id=? AND verdict IN ('success','fail')").all(ct.id)) {
    hackDelta[h.hacker_uid] = (hackDelta[h.hacker_uid] || 0) + (Number(h.delta) || 0);
  }
  const byUser = {}; const names = {};
  for (const r of allRows) names[r.uid] = names[r.uid] || r.username;
  for (const u of db.prepare('SELECT uid,username FROM users').all()) names[u.uid] = names[u.uid] || u.username;
  for (const r of rows) {
    const pid = String(r.problem_id);
    if (!(pid in s.scores) || r.hacked) continue;
    byUser[r.uid] = byUser[r.uid] || {};
    (byUser[r.uid][pid] = byUser[r.uid][pid] || []).push(r);
  }
  // Cheaters marked -1 by the contest management group: forced last place.
  const cheatUids = vpMode ? new Set() : contestCheatUids(ct.id);
  const uids = new Set([...Object.keys(byUser), ...Object.keys(hackDelta), ...cheatUids]);
  const out = [];
  for (const uid of uids) {
    if (cheatUids.has(Number(uid))) {
      out.push({ uid: Number(uid), username: names[uid] || `UID ${uid}`, cells: {}, total: -1, solved: 0, penalty: 0, hack: 0, rank: 0, cheat: true, _key: '\uFFFF' });
      continue;
    }
    const cells = {}; let total = 0, solved = 0, penalty = 0;
    const t0 = starts[uid] || s.start_time;
    for (const pid of s.pids) {
      const subs = byUser[uid]?.[pid] || []; const full = s.scores[pid]; const n = subs.length;
      const acSubs = subs.filter(r => r.status === 'AC');
      const wrongAll = subs.filter(r => !['AC', 'CE'].includes(r.status)).length;
      const cell = { score: 0, text: '—', cls: 'cell-none', tries: n, solved: false, pending: pending.has(`${uid}:${pid}`) };
      if (s.rule === 'icpc') {
        let firstAc = null, wrong = 0;
        for (const r of subs) { if (r.status === 'AC') { firstAc = r; break; } if (r.status !== 'CE') wrong++; }
        if (firstAc) {
          const rel = minutesBetween(t0, firstAc.created_at);
          penalty += rel + s.penalty_min * wrong; solved++;
          Object.assign(cell, { score: 1, text: '+' + (wrong || ''), cls: 'cell-ac', solved: true });
        } else if (n) Object.assign(cell, { text: '-' + n, cls: 'cell-wa' });
      } else if (s.rule === 'oi') {
        if (n) { const v = effectiveScore(subs[n - 1], full); total += v; Object.assign(cell, { score: v, text: String(v), cls: v >= full ? 'cell-ac' : v > 0 ? 'cell-part' : 'cell-wa' }); }
      } else if (s.rule === 'ioi_strict') {
        const v = strictBest(subs, full); total += v;
        Object.assign(cell, { score: v, text: String(v), cls: v >= full ? 'cell-ac' : v > 0 ? 'cell-part' : n ? 'cell-wa' : 'cell-none' });
      } else if (s.rule === 'leduo') {
        let best = 0;
        subs.forEach((r, k) => { const v = effectiveScore(r, full); const f = Math.max(Math.pow(s.leduo_decay, k), s.leduo_floor); best = Math.max(best, Math.round(v * f)); });
        total += best;
        Object.assign(cell, { score: best, text: String(best), cls: best >= full ? 'cell-ac' : best > 0 ? 'cell-part' : n ? 'cell-wa' : 'cell-none' });
      } else if (s.rule === 'atcoder') {
        const best = subs.reduce((m, r) => Math.max(m, effectiveScore(r, full)), 0); total += best;
        Object.assign(cell, { score: best, text: String(best), cls: best >= full ? 'cell-ac' : best > 0 ? 'cell-part' : n ? 'cell-wa' : 'cell-none' });
        if (acSubs.length) penalty = Math.max(penalty, minutesBetween(t0, acSubs[acSubs.length - 1].created_at) + s.penalty_min * wrongAll);
      } else if (s.rule === 'codeforces') {
        if (acSubs.length) {
          const rel = minutesBetween(t0, acSubs[acSubs.length - 1].created_at);
          const raw = full - s.cf_submit_penalty * wrongAll - full * rel / s.cf_time_penalty;
          const v = Math.min(full, Math.max(Math.round(s.cf_min_ratio * full), Math.ceil(raw)));
          total += v; penalty = Math.max(penalty, rel);
          Object.assign(cell, { score: v, text: String(v), cls: v >= full ? 'cell-ac' : 'cell-part' });
        } else if (n) Object.assign(cell, { text: '-' + n, cls: 'cell-wa' });
      } else {
        const best = subs.reduce((m, r) => Math.max(m, effectiveScore(r, full)), 0); total += best;
        Object.assign(cell, { score: best, text: String(best), cls: best >= full ? 'cell-ac' : best > 0 ? 'cell-part' : n ? 'cell-wa' : 'cell-none' });
      }
      cells[pid] = cell;
    }
    const hd = hackDelta[uid] || 0;
    let shownTotal, key;
    if (s.rule === 'icpc') { shownTotal = solved; key = [-solved, penalty, -hd]; }
    else { shownTotal = Math.round(total + hd); key = ['atcoder', 'codeforces'].includes(s.rule) ? [-shownTotal, penalty] : [-shownTotal]; }
    out.push({ uid: Number(uid), username: names[uid] || `UID ${uid}`, cells, total: shownTotal, solved, penalty, hack: hd, _key: JSON.stringify(key) });
  }
  out.sort((a, b) => a._key.localeCompare(b._key) || a.uid - b.uid);
  let prev = null, rank = 0;
  for (let i = 0; i < out.length; i++) { if (out[i]._key !== prev) { rank = i + 1; prev = out[i]._key; } out[i].rank = rank; delete out[i]._key; }
  if (hidden) return { rule: s.rule, pids: s.pids, letters: Object.fromEntries(s.pids.map((p, i) => [p, i < 26 ? String.fromCharCode(65 + i) : String(i + 1)])), scores: s.scores, rows: [], mode, hidden, note, frozen: false, phase: contestPhase(ct, now), settings: s, hack_enabled: s.hack_enabled };
  return { rule: s.rule, pids: s.pids, letters: Object.fromEntries(s.pids.map((p, i) => [p, i < 26 ? String.fromCharCode(65 + i) : String(i + 1)])), scores: s.scores, rows: out, mode, hidden, note, frozen: mode === 'frozen', phase: contestPhase(ct, now), settings: s, hack_enabled: s.hack_enabled };
}

export function listContests(user, { page = 1, size = 20 } = {}) {
  const p = Math.max(1, intOr(page, 1)); const s = Math.min(100, Math.max(1, intOr(size, 20)));
  let rows = db.prepare(`SELECT c.*, u.username AS owner_name FROM contests c LEFT JOIN users u ON u.uid=c.owner_uid ORDER BY c.start_time DESC,c.id DESC`).all();
  if (!user || !hasPerm(user, 'contest')) rows = rows.filter(c => (c.domain || 'public') === 'public');
  return { total: rows.length, page: p, size: s, contests: rows.slice((p - 1) * s, p * s).map(c => publicContest({ ...c, phase: contestPhase(c) })) };
}

export function getContest(user, cid) {
  const ct = db.prepare('SELECT * FROM contests WHERE id=?').get(intOr(cid));
  if (!ct) throw new ValueError('比赛不存在');
  if ((ct.domain || 'public') !== 'public' && !(user && (hasPerm(user, 'contest') || Number(user.uid) === Number(ct.owner_uid)))) throw new ValueError('比赛不可见');
  return ct;
}

export function createContest(user, data) {
  const pids = Array.isArray(data.problem_ids) ? data.problem_ids.join(',') : String(data.problem_ids || '').replace(/\s+/g, '');
  const start = normalizeTime(data.start_time); const end = normalizeTime(data.end_time);
  if (!start || !end || !parseDt(start) || !parseDt(end)) throw new ValueError('请填写有效的开始与结束时间');
  assertNoSensitive(user, data.title || '', data.description || '');
  const inviteOnly = data.invite_only ? 1 : 0;
  // Invite-only contests always require signup; a 4-letter code is generated up front.
  const requireSignup = inviteOnly || (data.require_signup ? 1 : 0);
  const inviteCode = inviteOnly ? genInviteCode() : '';
  const info = db.prepare(`INSERT INTO contests(owner_uid,title,description,start_time,end_time,problem_ids,created_at,domain,rule,problem_scores,freeze_time,penalty_min,rated,hack_enabled,hack_success_score,hack_fail_penalty,invite_only,invite_code,require_signup)
    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`).run(
    user.uid, String(data.title || '').trim().slice(0, 200), String(data.description || ''), start, end, pids, nowStr(),
    hasPerm(user, 'contest') && data.domain ? data.domain : 'public', normalizeRule(data.rule),
    String(data.problem_scores || ''), normalizeTime(data.freeze_time || ''), intOr(data.penalty_min, 20),
    data.rated ? 1 : 0, data.hack_enabled ? 1 : 0, intOr(data.hack_success_score, 100), intOr(data.hack_fail_penalty, 50),
    inviteOnly, inviteCode, requireSignup);
  return Number(info.lastInsertRowid);
}

export function updateContest(user, cid, patch) {
  const ct = getContest(user, cid);
  if (!(hasPerm(user, 'contest') || Number(user.uid) === Number(ct.owner_uid))) throw new ValueError('只有出题人或比赛管理员可以修改');
  assertNoSensitive(user, patch.title, patch.description);
  const fields = ['title', 'description', 'start_time', 'end_time', 'problem_ids', 'domain', 'rule', 'problem_scores', 'rated', 'freeze_time', 'penalty_min', 'hack_enabled', 'hack_success_score', 'hack_fail_penalty', 'judge_paused', 'hack_open', 'invite_only', 'require_signup'];
  const sets = [], vals = [];
  for (const k of fields) if (patch[k] !== undefined) {
    sets.push(`${k}=?`);
    vals.push(['start_time', 'end_time', 'freeze_time'].includes(k) ? normalizeTime(patch[k]) : ['penalty_min', 'hack_success_score', 'hack_fail_penalty'].includes(k) ? intOr(patch[k]) : ['rated', 'hack_enabled', 'judge_paused', 'hack_open', 'invite_only', 'require_signup'].includes(k) ? (patch[k] ? 1 : 0) : k === 'rule' ? normalizeRule(patch[k]) : Array.isArray(patch[k]) ? patch[k].join(',') : String(patch[k]));
  }
  // Turning on invite-only implies signup is required and guarantees a code exists.
  if (patch.invite_only) {
    sets.push('require_signup=?'); vals.push(1);
    if (!sets.includes('invite_code=?')) { sets.push('invite_code=?'); vals.push(ensureInviteCode(cid)); }
  }
  if (sets.length) db.prepare(`UPDATE contests SET ${sets.join(',')} WHERE id=?`).run(...vals, cid);
  return true;
}

export function deleteContest(user, cid) {
  const ct = getContest(user, cid);
  if (!(hasPerm(user, 'contest') || Number(user.uid) === Number(ct.owner_uid))) throw new ValueError('没有权限');
  db.prepare('DELETE FROM contests WHERE id=?').run(cid);
  return true;
}

export function activeVp(cid, uid) {
  const r = db.prepare("SELECT * FROM vp_sessions WHERE contest_id=? AND uid=? AND status='running' ORDER BY id DESC LIMIT 1").get(cid, uid);
  return r || null;
}

export function startVp(ct, user) {
  if (activeVp(ct.id, user.uid)) throw new ValueError('你已有进行中的 VP');
  const st = nowStr();
  const end = new Date(Date.now() + (parseDt(ct.end_time) - parseDt(ct.start_time))).toISOString().slice(0, 19).replace('T', ' ');
  const info = db.prepare('INSERT INTO vp_sessions(contest_id,uid,username,start_at,end_at,status,created_at) VALUES(?,?,?,?,?,?,?)')
    .run(ct.id, user.uid, user.username, st, end, 'running', st);
  return Number(info.lastInsertRowid);
}

export function stopVp(cid, uid) { db.prepare("UPDATE vp_sessions SET status='stopped' WHERE contest_id=? AND uid=? AND status='running'").run(cid, uid); return true; }

export function ratingTitle(r) {
  if (r >= 3000) return '传奇';
  if (r >= 2400) return 'Grandmaster';
  if (r >= 2100) return 'Master';
  if (r >= 1800) return 'Candidate Master';
  if (r >= 1500) return 'Expert';
  if (r >= 1200) return 'Apprentice';
  return 'Newbie';
}

export function ratingColor(r) {
  if (r >= 3000) return '#ff0000';
  if (r >= 2400) return '#ff2a2a';
  if (r >= 2100) return '#aa33ff';
  if (r >= 1800) return '#7700ff';
  if (r >= 1500) return '#0088ff';
  if (r >= 1200) return '#00aaff';
  return '#808080';
}

export function ratingRanking(limit = 100) {
  return db.prepare('SELECT uid,username,nickname,rating,rating_max FROM users WHERE uid<>1 ORDER BY rating DESC LIMIT ?').all(limit)
    .map((u, i) => ({ ...u, rank: i + 1, title: ratingTitle(u.rating), color: ratingColor(u.rating) }));
}

export function calcRating(ct) {
  const s = contestSettings(ct);
  if (!s.rated || s.rating_done) return 0;
  const board = standings(ct, null, { forceFull: true });
  const users = board.rows.map(r => ({ ...r, old: Number(userRow(r.uid)?.rating || 1500) }));
  if (users.length < 2) return 0;
  const n = users.length;
  users.forEach((u, i) => {
    const seed = Math.pow(2, u.old / 400);
    let sum = 0;
    users.forEach((v, j) => { if (i !== j) sum += 1 / (1 + Math.pow(2, v.old / 400) / seed); });
    const expected = sum / Math.max(1, n - 1);
    const actual = (n - i) / n;
    const delta = Math.round(40 * (actual - expected));
    const nr = Math.max(100, u.old + delta);
    db.prepare('UPDATE users SET rating=?,rating_max=MAX(rating_max,?) WHERE uid=?').run(nr, nr, u.uid);
    db.prepare('INSERT INTO rating_history(uid,username,contest_id,contest_title,rank,old_rating,new_rating,delta,created_at) VALUES(?,?,?,?,?,?,?,?,?)')
      .run(u.uid, u.username, ct.id, ct.title, u.rank, u.old, nr, nr - u.old, nowStr());
  });
  db.prepare('UPDATE contests SET rating_done=1 WHERE id=?').run(ct.id);
  return n;
}

export function autoSettleRatings() {
  const rows = db.prepare("SELECT * FROM contests WHERE rated=1 AND rating_done=0 AND end_time<=?").all(nowStr());
  let n = 0;
  for (const ct of rows) n += calcRating(ct);
  return n;
}
