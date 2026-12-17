import test from 'node:test';
import assert from 'node:assert/strict';
import { initDb, db } from '../src/db.js';
import { Router } from '../src/routes/router.js';
import { registerContestRoutes } from '../src/routes/contests.js';
import { registerTeamRoutes } from '../src/routes/teams.js';
import { createContest, deleteContest } from '../src/core/contests.js';
import { createTeam, addTeamContest } from '../src/core/teams.js';
import { globalSearch } from '../src/core/search.js';

// V06 回归测试：比赛列表/详情/搜索/团队比赛以前直接返回整行，泄露 invite_code。
// 现在公开接口使用白名单且不含邀请码，仅管理组专属接口可见。

initDb();
const router = new Router();
registerContestRoutes(router);
registerTeamRoutes(router);

const tag = `v06test_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
const teamPrefix = `v06t${Date.now().toString(36)}`;
const created = { users: [], contests: [] };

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

function call(url, user = null) {
  const matched = router.match('GET', url.split('?')[0]);
  assert.ok(matched, `路由应存在: ${url}`);
  const q = Object.fromEntries(new URLSearchParams(url.split('?')[1] || ''));
  return matched.handler({ user, params: matched.params, query: q, body: {}, req: {}, res: {} });
}

test.after(() => {
  const teams = db.prepare('SELECT id FROM teams WHERE name LIKE ?').all(`${teamPrefix}%`);
  for (const t of teams) {
    db.prepare('DELETE FROM team_contests WHERE team_id=?').run(t.id);
    db.prepare('DELETE FROM team_members WHERE team_id=?').run(t.id);
    db.prepare('DELETE FROM teams WHERE id=?').run(t.id);
  }
  for (const { cid, owner } of created.contests) {
    try { deleteContest(owner, cid); } catch { /* ignore */ }
    db.prepare('DELETE FROM contests WHERE id=?').run(cid);
  }
  db.prepare('DELETE FROM users WHERE username LIKE ?').run(`${tag}_%`);
});

test('公开比赛接口与搜索、团队比赛列表均不泄露邀请码', () => {
  const owner = makeUser('owner');
  const now = Date.now();
  const cid = createContest(owner, {
    title: `${tag} SecretInvite`, description: 'invite contest',
    start_time: fmt(now - 3600000), end_time: fmt(now + 3600000),
    problem_ids: '999999', rule: 'ioi', invite_only: true,
  });
  created.contests.push({ cid, owner });
  const code = db.prepare('SELECT invite_code FROM contests WHERE id=?').get(cid).invite_code;
  assert.ok(code && code.length >= 4, '应生成邀请码');

  const list = call('/api/contests', null);
  assert.ok(list.json.contests.some(c => c.id === cid));
  assert.equal(JSON.stringify(list.json).includes('invite_code'), false);
  assert.equal(JSON.stringify(list.json).includes(code), false);

  const detail = call(`/api/contests/${cid}`, null);
  assert.equal(detail.json.contest.id, cid);
  assert.equal('invite_code' in detail.json.contest, false);
  assert.equal(JSON.stringify(detail.json).includes(code), false);

  const search = globalSearch(null, 'SecretInvite');
  assert.ok(search.contests.some(c => c.id === cid));
  assert.equal(JSON.stringify(search.contests).includes('invite_code'), false);

  const tid = createTeam(owner, { name: `${teamPrefix}${cid}`, description: 'team' });
  addTeamContest(tid, cid, owner);
  const teamList = call(`/api/teams/${tid}/contests`, null);
  assert.ok(teamList.json.items.some(c => c.id === cid));
  assert.equal(JSON.stringify(teamList.json).includes('invite_code'), false);

  // 管理组专属接口仍可看到邀请码
  const mgr = call(`/api/contests/${cid}/managers`, owner);
  assert.equal(mgr.json.invite_code, code);
});
