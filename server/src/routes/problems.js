import fs from 'node:fs';
import path from 'node:path';
import { db } from '../db.js';
import { ok, fail, needLogin, needPerm, parseId } from './router.js';
import {
  createProblem, updateProblem, deleteProblem, problemView, listProblems,
  canEditProblem, canViewProblem, canDownloadCase, setProblemLock, getCaseView, updateCase, addCase, deleteCase,
  listAttachments, addAttachment, deleteAttachment, attachmentPath, loadCaseCfg, problemDir,
  caseTotalTime, caseCount,
} from '../core/problems.js';
import { hasPerm } from '../auth.js';
import { assertNoSensitive } from '../core/sensitive.js';

function requireEdit(ctx, pid) {
  const p = db.prepare('SELECT * FROM problems WHERE id=?').get(pid);
  if (!p) fail('题目不存在', 404);
  const [o, msg] = canEditProblem(ctx.user, pid, p.owner_uid);
  if (!o) fail(msg, 403);
  return p;
}

// 题目可见性校验：私有题、仅链接题对无权者不可见。
function requireVisible(ctx, pid) {
  const p = db.prepare('SELECT * FROM problems WHERE id=?').get(pid);
  if (!p) fail('题目不存在', 404);
  if (!canViewProblem(ctx.user, p)) fail('题目不可见', 403);
  return p;
}

// Regular users (no problem permission) may not configure a total time limit over 60s.
// Administrators are exempt. totalMs is the sum the problem would have after the edit.
function guardTotalTime(user, pid, totalMs) {
  if (hasPerm(user, 'problem')) return;
  if ((Number(totalMs) || 0) > 60000) {
    fail(`本题测试点总时限合计 ${Math.ceil(totalMs / 1000)}s，超过普通用户 60s 的上限；请减少测试点或降低单点时限`, 400);
  }
}

export function registerProblemRoutes(r) {
  r.get('/api/problems', ctx => ok(listProblems(ctx.user, {
    q: ctx.query.q, tag: ctx.query.tag, difficulty: ctx.query.difficulty,
    page: ctx.query.page, size: 30, sort: ctx.query.sort, scope: ctx.query.scope, domain: ctx.query.domain,
  })));

  r.post('/api/problems', ctx => {
    const u = needLogin(ctx);
    const n = db.prepare('SELECT COUNT(*) n FROM problems WHERE owner_uid=?').get(u.uid).n;
    if (n >= 50 && !hasPerm(u, 'problem')) fail('普通用户最多创建 50 道题目', 403);
    return ok({ id: createProblem(u, ctx.body) }, { status: 201 });
  });

  r.get('/api/problems/:pid', ctx => ok(problemView(ctx.user, parseId(ctx, 'pid'))));
  r.put('/api/problems/:pid', ctx => {
    const u = needLogin(ctx); const pid = parseId(ctx, 'pid'); requireEdit({ ...ctx, user: u }, pid);
    // A problem-level limit is copied to every test case, so validate cases * new limit.
    if (ctx.body.time_limit !== undefined) guardTotalTime(u, pid, caseCount(pid) * (Number(ctx.body.time_limit) || 0));
    updateProblem(u, pid, ctx.body); return ok({ ok: true });
  });
  r.del('/api/problems/:pid', ctx => { const u = needLogin(ctx); const pid = parseId(ctx, 'pid'); requireEdit({ ...ctx, user: u }, pid); deleteProblem(u, pid); return ok({ ok: true }); });

  r.post('/api/problems/:pid/lock', ctx => {
    needLogin(ctx); const pid = parseId(ctx, 'pid');
    const p = db.prepare('SELECT * FROM problems WHERE id=?').get(pid);
    if (!p) fail('题目不存在', 404);
    if (!(Number(ctx.user.uid) === p.owner_uid || hasPerm(ctx.user, 'problem'))) fail('没有权限', 403);
    const msg = setProblemLock(pid, ctx.body.locked, ctx.user.uid);
    return ok({ locked: !!ctx.body.locked, msg });
  });

  r.get('/api/problems/:pid/cases', ctx => { requireEdit(ctx, parseId(ctx, 'pid')); return ok({ cases: getCaseView(parseId(ctx, 'pid')) }); });
  r.put('/api/problems/:pid/cases/:seq', ctx => {
    const pid = parseId(ctx, 'pid'); requireEdit(ctx, pid);
    // Total after editing one case = sum of all other cases + this case's new limit.
    if (ctx.body.time_limit !== undefined) {
      const seq = parseId(ctx, 'seq');
      const old = loadCaseCfg(pid).cfg.find(t => t.seq === seq);
      const others = caseTotalTime(pid) - (old ? (Number(old.time_limit) || 0) : 0);
      guardTotalTime(ctx.user, pid, others + (Number(ctx.body.time_limit) || 0));
    }
    updateCase(pid, parseId(ctx, 'seq'), ctx.body); return ok({ ok: true });
  });
  r.post('/api/problems/:pid/cases', ctx => {
    const pid = parseId(ctx, 'pid'); requireEdit(ctx, pid);
    const { cfg } = loadCaseCfg(pid);
    const problemTime = Number(db.prepare('SELECT time_limit FROM problems WHERE id=?').get(pid)?.time_limit) || 1000;
    guardTotalTime(ctx.user, pid, caseTotalTime(pid) + problemTime);
    return ok({ seq: addCase(pid, ctx.body.input, ctx.body.output) }, { status: 201 });
  });
  r.del('/api/problems/:pid/cases/:seq', ctx => { const pid = parseId(ctx, 'pid'); requireEdit(ctx, pid); deleteCase(pid, parseId(ctx, 'seq')); return ok({ ok: true }); });

  r.get('/api/problems/:pid/files', ctx => {
    const pid = parseId(ctx, 'pid');
    requireVisible(ctx, pid);
    return ok({ files: listAttachments(pid) });
  });
  r.post('/api/problems/:pid/files', ctx => {
    const pid = parseId(ctx, 'pid'); requireEdit(ctx, pid);
    const file = ctx.file;
    if (!file) fail('请选择文件', 400);
    assertNoSensitive(ctx.user, ctx.body.note, file.originalname);
    return ok({ id: addAttachment(pid, file, ctx.user.uid, ctx.body.note) }, { status: 201 });
  });
  r.del('/api/problems/:pid/files/:fid', ctx => {
    const pid = parseId(ctx, 'pid'); requireEdit(ctx, pid);
    deleteAttachment(pid, parseId(ctx, 'fid'));
    return ok({ ok: true });
  });
  r.get('/api/problems/:pid/files/:fid/download', ctx => {
    const pid = parseId(ctx, 'pid');
    requireVisible(ctx, pid);
    const f = attachmentPath(pid, parseId(ctx, 'fid'));
    if (!f) fail('附件不存在', 404);
    db.prepare('UPDATE problem_files SET downloads=downloads+1 WHERE id=?').run(f.row.id);
    return ok(null, { file: { path: f.path, filename: f.filename } });
  });

  r.get('/api/problems/:pid/data/:seq/:ext', ctx => {
    const pid = parseId(ctx, 'pid');
    const p = requireVisible(ctx, pid);
    // 扩展名只允许 in / out，其余一律拒绝，避免拼出任意文件名。
    const ext = String(ctx.params.ext || '').toLowerCase();
    if (ext !== 'in' && ext !== 'out') fail('文件类型只能是 in 或 out', 400);
    // 测试点序号必须是真实的整数序号。
    const raw = String(ctx.params.seq || '');
    if (!/^\d+$/.test(raw)) fail('测试点不存在', 404);
    const seq = Number(raw);
    const { cfg } = loadCaseCfg(pid);
    const c = cfg[seq];
    if (!c) fail('测试点不存在', 404);
    // 样例随题面公开，正式测试点只给出题人与题目管理员。
    const [allowed, msg] = canDownloadCase(ctx.user, p, c);
    if (!allowed) fail(msg, 403);
    const file = `${seq}.${ext}`;
    const full = path.join(problemDir(pid), 'data', file);
    if (!fs.existsSync(full) || !fs.statSync(full).isFile()) fail('测试数据文件不存在', 404);
    return ok(null, { file: { path: full, filename: file } });
  });
}
