import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { initDb, db } from '../src/db.js';
import { Router } from '../src/routes/router.js';
import { registerContestRoutes } from '../src/routes/contests.js';
import { createProblem, deleteProblem, problemDir } from '../src/core/problems.js';
import { createContest, deleteContest, startVp } from '../src/core/contests.js';

// V07 回归测试：榜单接口以前直接信任 ?full=1 / ?vp=1，匿名即可绕过隐藏/封榜。
// 现在 full 仅管理组可用；普通用户的 vp 只能看自己的 VP 提交并沿用隐藏规则。

initDb();
const router = new Router();
registerContestRoutes(router);

const tag = `v07test_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
const created = { users: [], problems: [], contests: [], submissions: [] };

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
  const pid = createProblem(owner, { title: `${tag} p`, description: 'desc' });
  db.prepare("UPDATE problems SET domain='public' WHERE id=?").run(pid);
  created.problems.push({ pid, owner });
  return pid;
}

function makeContest(owner, pid, rule) {
  const now = Date.now();
  const cid = createContest(owner, {
    title: `${tag} ${rule}`, description: 'desc',
    start_time: fmt(now - 3600000), end_time: fmt(now + 3600000),
    problem_ids: String(pid), rule,
  });
  created.contests.push({ cid, owner });
  return db.prepare('SELECT * FROM contests WHERE id=?').get(cid);
}

function makeSub(uid, username, pid, cid, { status = 'AC', score = 100, detail = '', vp = 0 } = {}) {
  const info = db.prepare(`INSERT INTO submissions(uid,username,problem_id,contest_id,language,status,score,detail,created_at,vp)
    VALUES(?,?,?,?,?,?,?,?,?,?)`).run(uid, username, pid, cid, 'python3', status, score, detail, fmt(Date.now()), vp);
  const sid = Number(info.lastInsertRowid);
  created.submissions.push(sid);
  return sid;
}

function call(url, user = null) {
  const [path, qs = ''] = url.split('?');
  const matched = router.match('GET', path);
  assert.ok(matched, `路由应存在: ${url}`);
  const query = Object.fromEntries(new URLSearchParams(qs));
  return matched.handler({ user, params: matched.params, query, body: {}, req: {}, res: {} });
}

test.after(() => {
  const cids = created.contests.map(c => c.cid);
  if (cids.length) {
    const marks = cids.map(() => '?').join(',');
    db.prepare(`DELETE FROM hacks WHERE contest_id IN (${marks})`).run(...cids);
    db.prepare(`DELETE FROM vp_sessions WHERE contest_id IN (${marks})`).run(...cids);
  }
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
  db.prepare('DELETE FROM users WHERE username LIKE ?').run(`${tag}_%`);
});

test('OI 隐藏榜单不受 full/vp 查询参数绕过，管理组仍可看完整榜', () => {
  const owner = makeUser('owner');
  const victim = makeUser('victim');
  const pid = makeProblem(owner);
  const ct = makeContest(owner, pid, 'oi');
  makeSub(victim.uid, victim.username, pid, ct.id, { status: 'AC', score: 100 });

  for (const qs of ['', '?full=1', '?vp=1', '?full=1&vp=1']) {
    const anon = call(`/api/contests/${ct.id}/standings${qs}`, null).json;
    assert.equal(anon.hidden, true, `匿名 ${qs} 不应看到榜单`);
    assert.equal(anon.rows.length, 0);
    const user = call(`/api/contests/${ct.id}/standings${qs}`, victim).json;
    assert.equal(user.hidden, true, `普通用户 ${qs} 不应看到榜单`);
    assert.equal(user.rows.length, 0);
  }

  const mgr = call(`/api/contests/${ct.id}/standings?full=1`, owner).json;
  assert.equal(mgr.mode, 'full');
  assert.equal(mgr.rows.length, 1);
  assert.equal(mgr.rows[0].uid, victim.uid);
});

test('普通用户的 VP 榜单只包含自己的 VP 提交', () => {
  const owner = makeUser('owner2');
  const victim = makeUser('victim2');
  const other = makeUser('other2');
  const pid = makeProblem(owner);
  const ct = makeContest(owner, pid, 'ioi');
  // 正式榜：victim 有一条 30 分的普通提交
  makeSub(victim.uid, victim.username, pid, ct.id, { status: 'WA', score: 30, detail: '{"score":30}' });

  const vpVictim = startVp(ct, victim);
  const vpOther = startVp(ct, other);
  makeSub(victim.uid, victim.username, pid, ct.id, { status: 'AC', score: 100, vp: vpVictim });
  makeSub(other.uid, other.username, pid, ct.id, { status: 'AC', score: 100, vp: vpOther });

  const normal = call(`/api/contests/${ct.id}/standings`, victim).json;
  assert.equal(normal.rows.length, 1);
  assert.equal(normal.rows[0].uid, victim.uid);
  assert.equal(normal.rows[0].total, 30);

  const vpBoard = call(`/api/contests/${ct.id}/standings?vp=1`, victim).json;
  assert.equal(vpBoard.rows.length, 1, 'VP 榜不应出现其他用户的 VP 提交');
  assert.equal(vpBoard.rows[0].uid, victim.uid);
  assert.equal(vpBoard.rows[0].total, 100);
});
