import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { initDb, db } from '../src/db.js';
import { Router } from '../src/routes/router.js';
import { registerContestRoutes } from '../src/routes/contests.js';
import { createProblem, deleteProblem, problemDir } from '../src/core/problems.js';
import { createContest, deleteContest } from '../src/core/contests.js';
import { saveSubmissionCode } from '../src/core/judge.js';
import { USERS_DIR } from '../src/config.js';

// V04 回归测试：Hack 以前不检查阶段/hack_open/报名/目标归属，还直接执行请求里的任意代码。
// 现在只接受输入数据，校验资格后运行目标与标准提交，请求者附带的 code 必须被忽略。

initDb();
const router = new Router();
registerContestRoutes(router);

const tag = `v04test_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
const created = { users: [], problems: [], contests: [], submissions: [], marker: '' };

function fmt(ms) {
  const d = new Date(ms);
  const p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function makeUser(name) {
  const info = db.prepare(`INSERT INTO users(username,nickname,salt,password_hash,perm_mask,is_admin)
    VALUES(?,?,?,?,?,?)`).run(`${tag}_${name}`, name, 'salt', 'hash', 0, 0);
  const u = db.prepare('SELECT * FROM users WHERE uid=?').get(Number(info.lastInsertRowid));
  created.users.push(u.uid);
  return u;
}

function makeProblem(owner) {
  const pid = createProblem(owner, {
    title: `${tag} problem`, description: 'desc',
    time_limit: 1000, memory_limit: 256 * 1024 * 1024,
  });
  db.prepare("UPDATE problems SET domain='public' WHERE id=?").run(pid);
  created.problems.push({ pid, owner });
  return pid;
}

function makeContest(owner, pid, overrides = {}) {
  const now = Date.now();
  const cid = createContest(owner, {
    title: `${tag} contest`, description: 'desc',
    start_time: fmt(now - 3600000), end_time: fmt(now + 3600000),
    problem_ids: String(pid), rule: 'codeforces', hack_enabled: true, ...overrides,
  });
  created.contests.push({ cid, owner });
  return db.prepare('SELECT * FROM contests WHERE id=?').get(cid);
}

function makeSub(uid, username, pid, cid, code) {
  const info = db.prepare(`INSERT INTO submissions(uid,username,problem_id,contest_id,language,status,score,created_at,vp)
    VALUES(?,?,?,?,?,?,?,?,?)`).run(uid, username, pid, cid, 'python3', 'AC', 100, fmt(Date.now()), 0);
  const sid = Number(info.lastInsertRowid);
  created.submissions.push(sid);
  const row = db.prepare('SELECT * FROM submissions WHERE id=?').get(sid);
  saveSubmissionCode(row, code);
  return row;
}

function call(user, cid, body) {
  const matched = router.match('POST', `/api/contests/${cid}/hack`);
  assert.ok(matched, 'Hack 路由应存在');
  return matched.handler({ user, params: matched.params, query: {}, body, req: {}, res: {} });
}

test.after(() => {
  db.prepare("DELETE FROM hacks WHERE contest_id IN (SELECT id FROM contests WHERE title LIKE ?)").run(`${tag}%`);
  for (const sid of created.submissions) db.prepare('DELETE FROM submissions WHERE id=?').run(sid);
  for (const { cid, owner } of created.contests) {
    try { deleteContest(owner, cid); } catch { /* ignore */ }
    db.prepare('DELETE FROM contests WHERE id=?').run(cid);
  }
  for (const { pid, owner } of created.problems) {
    try { deleteProblem(owner, pid); } catch { /* ignore */ }
    db.prepare('DELETE FROM problems WHERE id=?').run(pid);
    try { fs.rmSync(problemDir(pid), { recursive: true, force: true }); } catch { /* ignore */ }
  }
  for (const uid of created.users) {
    if (fs.existsSync(USERS_DIR)) for (const d of fs.readdirSync(USERS_DIR)) if (d.startsWith(`${uid}_`)) {
      try { fs.rmSync(path.join(USERS_DIR, d), { recursive: true, force: true }); } catch { /* ignore */ }
    }
    db.prepare('DELETE FROM users WHERE uid=?').run(uid);
  }
  if (created.marker) { try { fs.rmSync(created.marker, { force: true }); } catch { /* ignore */ } }
});

test('未开放 Hack、比赛结束或未报名时拒绝执行，且不执行请求中的代码', async () => {
  const owner = makeUser('owner');
  const victim = makeUser('victim');
  const hacker = makeUser('hacker');
  const pid = makeProblem(owner);
  const ct = makeContest(owner, pid, { hack_open: false, require_signup: false });
  const target = makeSub(victim.uid, victim.username, pid, ct.id, 'print("target")\n');

  const marker = path.join(os.tmpdir(), `${tag}_pwn.txt`);
  created.marker = marker;
  const malicious = [
    'from pathlib import Path',
    `Path(${JSON.stringify(marker)}).write_text("PWNED", encoding="utf-8")`,
    'print("hijacked")',
  ].join('\n');

  // hack_open = 0
  await assert.rejects(call(hacker, ct.id, { sid: target.id, input: '1\n', code: malicious }), e => e.status === 403);
  assert.equal(fs.existsSync(marker), false, '未开放 Hack 时不应执行请求代码');

  // 开放但未报名
  db.prepare("UPDATE contests SET hack_open=1, require_signup=1 WHERE id=?").run(ct.id);
  await assert.rejects(call(hacker, ct.id, { sid: target.id, input: '1\n', code: malicious }), e => e.status === 403);
  assert.equal(fs.existsSync(marker), false, '未报名时不应执行请求代码');

  // 已报名但比赛已结束
  db.prepare("UPDATE contests SET require_signup=0, end_time=? WHERE id=?").run(fmt(Date.now() - 1000), ct.id);
  await assert.rejects(call(hacker, ct.id, { sid: target.id, input: '1\n', code: malicious }), e => e.status === 403);
  assert.equal(fs.existsSync(marker), false, '比赛结束后不应执行请求代码');
});

test('合法 Hack 只运行目标与标准提交并正确判定，忽略请求者代码', async () => {
  const owner = makeUser('owner2');
  const victim = makeUser('victim2');
  const jury = makeUser('jury2');
  const hacker = makeUser('hacker2');
  const pid = makeProblem(owner);
  const ct = makeContest(owner, pid, { hack_open: true, require_signup: false });
  db.prepare('UPDATE contests SET hack_open=1 WHERE id=?').run(ct.id);
  const target = makeSub(victim.uid, victim.username, pid, ct.id, 'print("wrong")\n');
  const juryRow = makeSub(jury.uid, jury.username, pid, ct.id, 'print("right")\n');

  const marker = path.join(os.tmpdir(), `${tag}_pwn2.txt`);
  const malicious = [
    'from pathlib import Path',
    `Path(${JSON.stringify(marker)}).write_text("PWNED", encoding="utf-8")`,
    'print("hijacked")',
  ].join('\n');

  const res = await call(hacker, ct.id, { sid: target.id, input: '1\n', code: malicious });
  assert.equal(res.json.verdict, 'success');
  assert.equal(fs.existsSync(marker), false, 'Hack 不应执行请求者提供的代码');
  assert.equal(db.prepare('SELECT hacked FROM submissions WHERE id=?').get(target.id).hacked, 1);
  const h = db.prepare('SELECT * FROM hacks WHERE sid=?').get(target.id);
  assert.equal(h.verdict, 'success');
  assert.equal(h.jury_status, 'AC');
  assert.equal(h.target_status, 'AC');
  assert.ok(juryRow.id);
});
