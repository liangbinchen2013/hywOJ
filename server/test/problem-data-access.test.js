import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { initDb, db } from '../src/db.js';
import { Router } from '../src/routes/router.js';
import { registerProblemRoutes } from '../src/routes/problems.js';
import { createProblem, deleteProblem, addCase, addAttachment, problemDir } from '../src/core/problems.js';
import { PERM_BITS } from '../src/permissions.js';

// V01 回归测试：GET /api/problems/:pid/data/:seq/:ext 以前只检查题目存在与
// 测试点存在，任何人（甚至匿名访客）都能拖走私有题的输入/输出，
// 拿到答案后直接写死输出即可 AC。
// 现在的规则：
//   1. 题目必须对请求者可见（canViewProblem）；
//   2. 样例测试点随题面公开，可见者都能下载；
//   3. 正式测试点只有出题人与题目管理员能下载。

initDb();

const router = new Router();
registerProblemRoutes(router);

const created = [];
const tag = `v01test_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;

// 进程被强杀（例如运行环境里的 node 原生崩溃）时 after 钩子可能来不及执行，
// 所以开头先按固定前缀清一遍历史脏数据，避免污染开发库。
function purge(prefix) {
  const rows = db.prepare('SELECT id FROM problems WHERE title LIKE ?').all(`${prefix}%`);
  for (const r of rows) {
    db.prepare('DELETE FROM problems WHERE id=?').run(r.id);
    db.prepare('DELETE FROM testcases WHERE problem_id=?').run(r.id);
    try { fs.rmSync(problemDir(r.id), { recursive: true, force: true }); } catch { /* ignore */ }
  }
  db.prepare('DELETE FROM users WHERE username LIKE ?').run(`${prefix}%`);
}

purge('V01TEST ');
purge('v01test_');

function makeUser(name, { admin = false } = {}) {
  const info = db.prepare(`INSERT INTO users(username,nickname,salt,password_hash,perm_mask,is_admin)
    VALUES(?,?,?,?,?,?)`).run(`${tag}_${name}`, name, 'salt', 'hash', admin ? PERM_BITS.problem : 0, 0);
  return db.prepare('SELECT * FROM users WHERE uid=?').get(Number(info.lastInsertRowid));
}

function makeProblem(owner, { domain = '' } = {}) {
  const pid = createProblem(owner, {
    title: `V01TEST ${tag} ${owner.username}`,
    description: 'secret problem',
    sample_in: '1 2',
    sample_out: '3',
    domain,
  });
  // seq 0 是样例，seq 1 是正式测试点（答案数据）。
  addCase(pid, 'SECRET_IN', 'SECRET_OUT');
  created.push({ pid, owner });
  return pid;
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

function denied(url, user = null, status = 403) {
  assert.throws(() => call(url, user), e => e.status === status, `期望 ${status}: ${url}`);
}

test.after(() => {
  for (const { pid, owner } of created) {
    try { deleteProblem(owner, pid); } catch { /* ignore */ }
    // 兜底：即使 deleteProblem 因权限等原因失败，也不能把题目留在库里。
    db.prepare('DELETE FROM problems WHERE id=?').run(pid);
    db.prepare('DELETE FROM testcases WHERE problem_id=?').run(pid);
    try { fs.rmSync(problemDir(pid), { recursive: true, force: true }); } catch { /* ignore */ }
  }
  db.prepare('DELETE FROM users WHERE username LIKE ?').run(`${tag}_%`);
  // 这里不主动 db.close()：较新的 node 版本在进程退出时回收 sqlite 语句会触发原生断言崩溃，
  // 与本用例无关（仓库其它用例同样会偶发），交给进程退出自动关闭更稳。
});

test('匿名访客拿不到私有题的测试数据', () => {
  const owner = makeUser('owner');
  const pid = makeProblem(owner);
  assert.equal(db.prepare('SELECT domain FROM problems WHERE id=?').get(pid).domain, 'private');
  denied(`/api/problems/${pid}/data/1/in`);
  denied(`/api/problems/${pid}/data/1/out`);
  denied(`/api/problems/${pid}/data/0/in`);
});

test('其他普通用户拿不到私有题的测试数据', () => {
  const owner = makeUser('owner2');
  const victim = makeUser('victim');
  const pid = makeProblem(owner);
  denied(`/api/problems/${pid}/data/1/in`, victim);
  denied(`/api/problems/${pid}/data/0/in`, victim);
  // 出题人自己当然可以下载
  const res = call(`/api/problems/${pid}/data/1/in`, owner);
  assert.equal(res.file.path, path.join(problemDir(pid), 'data', '1.in'));
  assert.equal(res.file.filename, '1.in');
});

test('公开题：样例公开，正式测试点仍然只给出题人与题目管理员', () => {
  const admin = makeUser('admin', { admin: true });
  const victim = makeUser('victim2');
  const pid = makeProblem(admin, { domain: 'public' });
  // 匿名可以下载样例
  const sample = call(`/api/problems/${pid}/data/0/in`);
  assert.ok(sample.file.path);
  // 匿名不能下载正式测试点
  denied(`/api/problems/${pid}/data/1/in`);
  denied(`/api/problems/${pid}/data/1/out`);
  // 普通用户不能下载正式测试点
  denied(`/api/problems/${pid}/data/1/in`, victim);
  // 出题人与题目管理员可以下载
  assert.ok(call(`/api/problems/${pid}/data/1/in`, admin).file.path);
});

test('扩展名与测试点序号都必须是真实值', () => {
  const admin = makeUser('admin2', { admin: true });
  const pid = makeProblem(admin, { domain: 'public' });
  denied(`/api/problems/${pid}/data/1/xyz`, admin, 400);
  denied(`/api/problems/${pid}/data/1/`, admin, 404);
  denied(`/api/problems/${pid}/data/99/in`, admin, 404);
  denied(`/api/problems/${pid}/data/abc/in`, admin, 404);
  denied(`/api/problems/${pid}/data/1.5/in`, admin, 404);
});

test('题目不存在时返回 404', () => {
  denied(`/api/problems/999999999/data/1/in`, null, 404);
});

test('私有题的附件列表与下载同样需要可见性校验', () => {
  const owner = makeUser('owner3');
  const victim = makeUser('victim3');
  const pid = makeProblem(owner);
  denied(`/api/problems/${pid}/files`, null);
  denied(`/api/problems/${pid}/files`, victim);
  assert.deepEqual(call(`/api/problems/${pid}/files`, owner).json.files, []);
});


test('私有题附件下载同样需要可见性校验', () => {
  const owner = makeUser('owner4');
  const victim = makeUser('victim4');
  const pid = makeProblem(owner);
  const fid = addAttachment(pid, { originalname: 'secret.txt', data: Buffer.from('TOP_SECRET_ATTACH') }, owner.uid, '');
  denied(`/api/problems/${pid}/files/${fid}/download`, null);
  denied(`/api/problems/${pid}/files/${fid}/download`, victim);
  const res = call(`/api/problems/${pid}/files/${fid}/download`, owner);
  assert.equal(res.file.filename, 'secret.txt');
  assert.equal(fs.readFileSync(res.file.path, 'utf8'), 'TOP_SECRET_ATTACH');
});
