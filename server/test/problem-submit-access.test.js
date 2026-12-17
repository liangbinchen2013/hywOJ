import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { initDb, db } from '../src/db.js';
import { submit } from '../src/core/judge.js';
import { createProblem, deleteProblem, problemDir } from '../src/core/problems.js';
import { createContest, deleteContest } from '../src/core/contests.js';

// V11 回归测试：提交接口以前只检查题目存在，私有题不可见也能提交；
// 比赛模式也不校验题目是否属于该比赛。现在必须在入队前拒绝。

initDb();

const tag = `v11test_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
const createdProblems = [];
const createdContests = [];

function makeUser(name) {
  const info = db.prepare(`INSERT INTO users(username,nickname,salt,password_hash,perm_mask,is_admin)
    VALUES(?,?,?,?,?,?)`).run(`${tag}_${name}`, name, 'salt', 'hash', 0, 0);
  return db.prepare('SELECT * FROM users WHERE uid=?').get(Number(info.lastInsertRowid));
}

function makeProblem(owner, domain = 'private') {
  const pid = createProblem(owner, {
    title: `${tag} problem`,
    description: 'secret',
    domain,
    time_limit: 1000,
    memory_limit: 256 * 1024 * 1024,
  });
  if (domain !== 'private') db.prepare('UPDATE problems SET domain=? WHERE id=?').run(domain, pid);
  createdProblems.push({ pid, owner });
  return pid;
}

function sub(user, data) {
  return submit(user, { language: 'python3', code: 'print("ok")\n# 10', ...data });
}

test.after(() => {
  for (const { pid, owner } of createdProblems) {
    try { deleteProblem(owner, pid); } catch { /* ignore */ }
    db.prepare('DELETE FROM problems WHERE id=?').run(pid);
    try { fs.rmSync(problemDir(pid), { recursive: true, force: true }); } catch { /* ignore */ }
  }
  for (const { cid, owner } of createdContests) {
    try { deleteContest(owner, cid); } catch { /* ignore */ }
    db.prepare('DELETE FROM contests WHERE id=?').run(cid);
  }
  db.prepare("DELETE FROM submissions WHERE username LIKE ?").run(`${tag}_%`);
  db.prepare('DELETE FROM users WHERE username LIKE ?').run(`${tag}_%`);
});

test('私有题对不可见用户拒绝提交', () => {
  const owner = makeUser('owner');
  const victim = makeUser('victim');
  const pid = makeProblem(owner, 'private');
  assert.throws(() => sub(victim, { problem_id: pid }), /题目不可见/);
});

test('比赛不可见或题目不属于比赛时拒绝提交', () => {
  const owner = makeUser('cowner');
  const victim = makeUser('cuser');
  const victim2 = makeUser('cuser2');
  const p1 = makeProblem(owner, 'public');
  const p2 = makeProblem(owner, 'public');
  const now = Date.now();
  const fmt = ms => {
    const d = new Date(ms);
    const p = n => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  };
  const cid = createContest(owner, {
    title: `${tag} contest`, description: 'desc',
    start_time: fmt(now - 3600000), end_time: fmt(now + 3600000),
    problem_ids: String(p1), domain: 'private', rule: 'ioi',
  });
  createdContests.push({ cid, owner });
  db.prepare("UPDATE contests SET domain='private' WHERE id=?").run(cid);

  // 隐藏比赛不可见
  assert.throws(() => sub(victim, { problem_id: p1, contest_id: cid }), /比赛不可见/);

  // 公开比赛但题目不在赛题列表中
  db.prepare("UPDATE contests SET domain='public' WHERE id=?").run(cid);
  assert.throws(() => sub(victim2, { problem_id: p2, contest_id: cid }), /该题目不属于本场比赛/);
});
