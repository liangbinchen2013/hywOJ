import test from 'node:test';
import assert from 'node:assert/strict';
import { initDb, db } from '../src/db.js';
import { Router } from '../src/routes/router.js';
import { registerTeamRoutes } from '../src/routes/teams.js';
import { createTeam, teamMembers } from '../src/core/teams.js';

// V02 回归测试：GET /api/teams/:id/members 以前是
//   SELECT u.*, m.role AS team_role, m.joined_at FROM team_members m LEFT JOIN users u ...
// 匿名即可访问，还把 users 表整行（password_hash、salt、last_ip、last_ua、
// perm_mask、封禁原因等敏感列）一起返回给前端，等同于公开密码哈希。
// 现在的规则：
//   1. 该接口要求登录，匿名连团队是否存在都拿不到；
//   2. 成员对象只允许出现展示需要的字段。

initDb();

const router = new Router();
registerTeamRoutes(router);

const tag = `v02test_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
// 团队名长度上限 30，单独用一个短前缀。
const teamPrefix = `v02t${Date.now().toString(36)}`;
let teamSeq = 0;
const ALLOWED_MEMBER_KEYS = ['avatar', 'joined_at', 'nickname', 'team_role', 'uid', 'username'];
const FORBIDDEN_MEMBER_KEYS = [
  'password_hash', 'salt', 'perm_mask', 'perm_problem', 'perm_ticket', 'perm_solution',
  'last_ip', 'last_ip_lan', 'last_login_at', 'last_ua', 'is_admin', 'is_senior',
  'mute_reason', 'is_banned', 'banned_at', 'credit', 'rating', 'tag', 'home_text',
];

function makeUser(name) {
  const info = db.prepare(`INSERT INTO users(username,nickname,salt,password_hash,perm_mask,is_admin)
    VALUES(?,?,?,?,?,?)`).run(`${tag}_${name}`, name, 'salt', 'hash', 0, 0);
  return db.prepare('SELECT * FROM users WHERE uid=?').get(Number(info.lastInsertRowid));
}

function makeTeam(owner) {
  const id = createTeam(owner, { name: `${teamPrefix}${teamSeq++}`, description: 'v02 test team' });
  return id;
}

function call(url, user = null, method = 'GET') {
  const matched = router.match(method, url);
  if (!matched) {
    const err = new Error('接口不存在');
    err.status = 404;
    throw err;
  }
  return matched.handler({ user, params: matched.params, query: {}, body: {}, req: {}, res: {} });
}

function denied(url, user, status) {
  assert.throws(() => call(url, user), e => e.status === status, `期望 ${status}: ${url}`);
}

test.after(() => {
  const teams = db.prepare('SELECT id FROM teams WHERE name LIKE ?').all(`${teamPrefix}%`);
  for (const t of teams) {
    db.prepare('DELETE FROM team_members WHERE team_id=?').run(t.id);
    db.prepare('DELETE FROM teams WHERE id=?').run(t.id);
  }
  db.prepare('DELETE FROM users WHERE username LIKE ?').run(`${tag}_%`);
});

test('匿名访客拿不到团队成员列表', () => {
  const owner = makeUser('owner');
  const tid = makeTeam(owner);
  denied(`/api/teams/${tid}/members`, null, 401);
  // 匿名连团队存不存在都不该知道
  denied('/api/teams/999999999/members', null, 401);
});

test('登录后可以拿到成员列表，但只包含展示字段', () => {
  const owner = makeUser('owner2');
  const tid = makeTeam(owner);
  const res = call(`/api/teams/${tid}/members`, owner);
  const members = res.json.members;
  assert.equal(Array.isArray(members), true);
  assert.equal(members.length, 1);
  const m = members[0];
  assert.equal(m.uid, Number(owner.uid));
  assert.equal(m.username, owner.username);
  assert.equal(m.team_role, 'owner');
  assert.deepEqual(Object.keys(m).sort(), ALLOWED_MEMBER_KEYS);
  for (const k of FORBIDDEN_MEMBER_KEYS) {
    assert.equal(Object.prototype.hasOwnProperty.call(m, k), false, `成员对象不应包含 ${k}`);
  }
  // 序列化后的 JSON 里也不该出现哈希或盐
  const text = JSON.stringify(members);
  assert.equal(text.includes('password_hash'), false);
  assert.equal(text.includes('salt'), false);
  assert.equal(text.includes(owner.password_hash), false);
});

test('底层 teamMembers() 同样只返回白名单字段', () => {
  const owner = makeUser('owner3');
  const tid = makeTeam(owner);
  const rows = teamMembers(tid);
  assert.equal(rows.length, 1);
  assert.deepEqual(Object.keys(rows[0]).sort(), ALLOWED_MEMBER_KEYS);
});

test('团队不存在时返回 404', () => {
  const user = makeUser('viewer');
  denied('/api/teams/999999999/members', user, 404);
});
