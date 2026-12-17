import fs from 'node:fs';
import path from 'node:path';
import { ok, fail, needLogin, needPerm, parseId } from './router.js';
import { db, setting } from '../db.js';
import { SNAPSHOT_DIR } from '../config.js';
import { nowStr, intOr, ValueError } from '../util.js';
import { hasPerm, isSuperUser, userRow, userNameClass, userTag, userLevel, getPermInfo, PERMISSIONS } from '../auth.js';

// 权限 key → 中文名，管理名单展示用。
const PERM_NAME = Object.fromEntries(PERMISSIONS.map(p => [p.key, p.name]));
import { publicUser } from '../core/users.js';
import {
  renameSelf, adminRenameUser, deactivate, punishments, usersWithIp, uidBulk,
  calcGuzhi, ensureGuzhi, guzhiRank, ratingHistory, userPracticeStats, contestSolutionBlock,
  resetVp, approvePermTicket, approvePublishTicket, approveTagTicket,
  updateProblemList, deleteProblemList, addListItem, removeListItem, reorderListItems,
} from '../core/extra.js';
import {
  jobCreate, jobProgress, jobFinish, jobSnapshot, buildSnapshot, importSnapshot,
  jobBusy, repoInfo, runUpdate, scheduleRestart, renumberSelected, renumberAll, shiftOptions, backupBeforeShift, startRejudgeJob,
  sandboxBench,
} from '../core/maintenance.js';
import { getContest } from '../core/contests.js';
import { auditArticle, listUserArticles } from '../core/content.js';

function superOnly(ctx) {
  if (!isSuperUser(ctx.user)) fail('只有超级管理员可以执行此操作', 403);
}
function ticketPerm(ctx) {
  if (!hasPerm(ctx.user, 'ticket')) fail('没有权限', 403);
}

export function registerExtraRoutes(r) {
  // ---------- Personal account ----------
  r.post('/api/me/rename', ctx => {
    const u = needLogin(ctx);
    const [okay, msg] = renameSelf(u.uid, ctx.body.username, ctx.body.password);
    if (!okay) fail(msg, 400);
    return ok({ message: msg, me: publicUser(userRow(u.uid)) });
  });
  r.post('/api/me/deactivate', ctx => {
    const u = needLogin(ctx);
    const res = deactivate(u.uid, ctx.body.confirm_name);
    if (typeof res !== 'number') fail(String(res), 400);
    return ok({ ticket_id: res });
  });
  r.get('/api/me/guzhi', ctx => { const u = needLogin(ctx); return ok(ensureGuzhi(u.uid, ctx.query.force === '1')); });
  r.get('/api/me/rating-history', ctx => { const u = needLogin(ctx); return ok({ rows: ratingHistory(u.uid, intOr(ctx.query.limit, 200)) }); });

  r.get('/api/guzhi', ctx => ok({ rows: guzhiRank(ctx.query.limit) }));
  r.get('/api/users/:uid/guzhi', ctx => ok(ensureGuzhi(parseId(ctx, 'uid'), ctx.query.force === '1')));
  r.get('/api/users/:uid/rating-history', ctx => ok({ rows: ratingHistory(parseId(ctx, 'uid'), intOr(ctx.query.limit, 200)) }));
  r.get('/api/users/:uid/practice', ctx => {
    const uid = parseId(ctx, 'uid');
    const includePassed = !!(ctx.user && (Number(ctx.user.uid) === uid || hasPerm(ctx.user, 'ticket')));
    return ok(userPracticeStats(uid, { days: ctx.query.days || 180, includePassed }));
  });
  r.get('/api/users/:uid/articles', ctx => ok({ articles: listUserArticles(parseId(ctx, 'uid'), ctx.user) }));
  r.get('/api/users/:uid/punishments', ctx => { ticketPerm(ctx); return ok({ rows: punishments(parseId(ctx, 'uid'), ctx.query.limit) }); });
  r.get('/api/users/with-ip', ctx => { needPerm(ctx, 'ticket'); return ok({ rows: usersWithIp() }); });
  // 批量取用户展示信息：头像 + 用户名颜色（按估值渲染），
  // UserLink 全站复用，前端把同一帧里的 uid 合成一次请求。
  r.get('/api/avatars', ctx => {
    const ids = String(ctx.query.uids || '').split(',')
      .map(x => Number(x)).filter(n => Number.isInteger(n) && n > 0).slice(0, 200);
    if (!ids.length) return ok({ users: [] });
    const rows = db.prepare(`SELECT uid,avatar,is_cheater,is_admin,is_senior,perm_mask,perm_problem,perm_contest,perm_discuss,perm_user,perm_ticket,perm_solution,perm_rejudge,perm_submit,perm_backup,perm_grant,is_senior,hide_purple,guzhi,tag FROM users WHERE uid IN (${ids.map(() => '?').join(',')})`).all(...ids);
    return ok({ users: rows.map(r => ({ uid: r.uid, avatar: r.avatar || '', name_class: userNameClass(r), tag: userTag(r) })) });
  });

  // 底栏静态页文案（帮助中心 / 用户协议 / 隐私政策），超管在站点设置里维护。
  r.get('/api/docs', ctx => ok({
    help: setting('doc_help', ''),
    terms: setting('doc_terms', ''),
    privacy: setting('doc_privacy', ''),
  }));

  // 管理名单：所有持管理权限的成员（超管 / 高级管理 / 管理员），带身份与权限项。
  r.get('/api/staff', ctx => {
    const rows = db.prepare(`SELECT uid,username,nickname,avatar,rating,is_admin,is_senior,is_cheater,perm_mask,guzhi,hide_purple,
        perm_problem,perm_contest,perm_discuss,perm_user,perm_ticket,perm_solution,perm_rejudge,perm_submit,perm_backup,perm_grant
      FROM users
      WHERE uid=1 OR is_admin=1 OR is_senior=1 OR COALESCE(perm_mask,0)<>0
         OR COALESCE(perm_problem,0)=1 OR COALESCE(perm_contest,0)=1 OR COALESCE(perm_discuss,0)=1
         OR COALESCE(perm_user,0)=1 OR COALESCE(perm_ticket,0)=1 OR COALESCE(perm_solution,0)=1
         OR COALESCE(perm_rejudge,0)=1 OR COALESCE(perm_submit,0)=1 OR COALESCE(perm_backup,0)=1 OR COALESCE(perm_grant,0)=1`).all();
    const rank = { super: 0, senior: 1, admin: 2 };
    const list = rows.map(u => {
      const level = userLevel(u);
      // 身份列已体现 superadmin / senior，权限列只列具体管理项。
      const keys = getPermInfo(u).names.filter(k => k !== 'superadmin' && k !== 'senior');
      return {
        uid: u.uid, username: u.username, nickname: u.nickname, avatar: u.avatar, rating: u.rating,
        level, name_class: userNameClass(u),
        perm_names: level === 'super' ? [] : keys.map(k => PERM_NAME[k] || k),
      };
    }).filter(u => u.level !== 'user')
      .sort((a, b) => (rank[a.level] ?? 9) - (rank[b.level] ?? 9) || a.uid - b.uid);
    return ok({ rows: list });
  });

  // 陶片（处罚公示）：只给已生效的处罚，备注列取处罚原因 reason。
  r.get('/api/punishments/public', ctx => ok({
    rows: db.prepare(`SELECT p.id,p.action,p.reason,p.created_at,u.uid,u.username,u.nickname,u.avatar
      FROM punishments p JOIN users u ON u.uid=p.uid
      ORDER BY p.id DESC LIMIT 100`).all(),
  }));
  r.post('/api/users/:uid/quota', ctx => { const u = needLogin(ctx); const [okay, msg] = quotaCheck(u.uid, ctx.body.kind); return ok({ ok: okay, message: msg }); });

  // ---------- Admin: account enhancements ----------
  r.post('/api/admin/users/:uid/rename', ctx => {
    needPerm(ctx, 'ticket');
    const [okay, msg] = adminRenameUser(ctx.user.uid, parseId(ctx, 'uid'), ctx.body.username, true);
    if (!okay) fail(msg, 400);
    return ok({ message: msg });
  });
  r.post('/api/admin/users/uid-bulk', ctx => {
    needPerm(ctx, 'ticket');
    const [okay, msg] = uidBulk(ctx.body.action, ctx.body.spec, ctx.user.uid, ctx.body.reason, ctx.body.confirm);
    if (!okay) fail(msg, 400);
    return ok({ message: msg });
  });
  r.post('/api/admin/users/bulk-ban', ctx => {
    needPerm(ctx, 'ticket');
    const ids = Array.isArray(ctx.body.uids) ? ctx.body.uids : [];
    let n = 0;
    for (const uid of ids) {
      if (Number(uid) === 1) continue;
      try { db.prepare('UPDATE users SET is_banned=1,banned_at=? WHERE uid=?').run(nowStr(), intOr(uid)); n++; } catch { /* ignore */ }
    }
    return ok({ count: n });
  });

  // ---------- Ticket approval ----------
  r.post('/api/tickets/:id/approve-perm', ctx => {
    needPerm(ctx, 'ticket');
    const [okay, msg] = approvePermTicket(parseId(ctx, 'id'), ctx.user);
    if (!okay) fail(msg, 400);
    return ok({ message: msg });
  });
  r.post('/api/tickets/:id/approve-tag', ctx => {
    needPerm(ctx, 'ticket');
    const [okay, msg] = approveTagTicket(parseId(ctx, 'id'), ctx.user);
    if (!okay) fail(msg, 400);
    return ok({ message: msg });
  });
  r.post('/api/tickets/:id/approve-publish', ctx => {
    needPerm(ctx, 'problem');
    const [okay, msg] = approvePublishTicket(parseId(ctx, 'id'), ctx.user);
    if (!okay) fail(msg, 400);
    return ok({ message: msg });
  });
  r.post('/api/tickets/:id/approve-article', ctx => {
    needPerm(ctx, 'solution');
    const t = db.prepare('SELECT * FROM tickets WHERE id=?').get(parseId(ctx, 'id'));
    if (!t || !intOr(t.article_id)) fail('工单未指定文章', 400);
    auditArticle(ctx.user, t.article_id, true, ctx.body.note || '');
    db.prepare("UPDATE tickets SET status='done',updated_at=? WHERE id=?").run(nowStr(), t.id);
    return ok({ ok: true });
  });

  // ---------- Problem list maintenance ----------
  r.put('/api/problem-lists/:id', ctx => {
    const u = needLogin(ctx);
    updateProblemList(u, parseId(ctx, 'id'), ctx.body);
    return ok({ ok: true });
  });
  r.del('/api/problem-lists/:id', ctx => {
    const u = needLogin(ctx);
    deleteProblemList(u, parseId(ctx, 'id'));
    return ok({ ok: true });
  });
  r.post('/api/problem-lists/:id/items', ctx => {
    const u = needLogin(ctx);
    addListItem(u, parseId(ctx, 'id'), ctx.body.problem_id, ctx.body.note);
    return ok({ ok: true });
  });
  r.post('/api/problem-lists/:id/order', ctx => {
    const u = needLogin(ctx);
    reorderListItems(u, parseId(ctx, 'id'), ctx.body.ids || []);
    return ok({ ok: true });
  });
  r.del('/api/problem-lists/:id/items/:pid', ctx => {
    const u = needLogin(ctx);
    removeListItem(u, parseId(ctx, 'id'), parseId(ctx, 'pid'));
    return ok({ ok: true });
  });
  r.get('/api/me/ac-problems', ctx => {
    const u = needLogin(ctx);
    return ok({ ids: db.prepare("SELECT DISTINCT problem_id FROM submissions WHERE uid=? AND status='AC'").all(u.uid).map(r => r.problem_id) });
  });

  // ---------- Contest enhancements ----------
  r.post('/api/contests/:cid/vp/reset', ctx => {
    const u = needLogin(ctx);
    const ct = getContest(u, parseId(ctx, 'cid'));
    resetVp(ct, u);
    return ok({ ok: true });
  });
  r.get('/api/contests/:cid/solution-block/:pid', ctx => {
    const u = needLogin(ctx);
    const cid = parseId(ctx, 'cid');
    const [blocked, reason] = contestSolutionBlock(parseId(ctx, 'pid'), u, cid);
    return ok({ blocked, reason });
  });

  // ---------- Markdown preview ----------
  r.post('/api/md-preview', ctx => {
    needLogin(ctx);
    return ok({ html: String(ctx.body.text || '').slice(0, 500000) });
  });

  // ---------- Bulk rejudge jobs ----------
  r.get('/api/admin/rejudge-jobs', ctx => { needPerm(ctx, 'rejudge'); return ok(jobSnapshot(ctx.query.job)); });
  r.post('/api/admin/rejudge-jobs', ctx => {
    needPerm(ctx, 'rejudge');
    const job = jobCreate('rejudge');
    const [okay, result] = startRejudgeJob(ctx.body.kind, ctx.body.target, ctx.body.label, ctx.body.status_filter, job, ctx.body.problem_id || 0);
    if (!okay) { jobFinish(job, 'error', String(result)); fail(String(result), 400); }
    return ok(result, { status: 201 });
  });

  // ---------- Snapshot jobs ----------
  r.get('/api/admin/snapshot-jobs', ctx => { needPerm(ctx, 'backup'); return ok(jobSnapshot(ctx.query.job)); });
  r.post('/api/admin/snapshot-jobs', ctx => {
    needPerm(ctx, 'backup');
    if (jobBusy('snapshot')) fail('已有一个快照任务在进行', 409);
    const job = jobCreate('snapshot');
    setImmediate(async () => {
      try {
        const res = await buildSnapshot(job);
        jobFinish(job, 'done', `快照已生成：${res.name}`, res);
      } catch (e) { jobFinish(job, 'error', '生成快照失败：' + e.message); }
    });
    return ok({ job }, { status: 201 });
  });
  r.post('/api/admin/snapshots/import-upload', ctx => {
    needPerm(ctx, 'backup');
    if (!isSuperUser(ctx.user) && !hasPerm(ctx.user, 'senior')) fail('只有超管或高级管理可以导入快照', 403);
    if (String(ctx.body.password) !== '覆盖导入') fail('口令不正确', 403);
    const source = String(ctx.body.path || ctx.body.server_name || '');
    let fp = source;
    if (ctx.body.server_name) fp = path.join(SNAPSHOT_DIR, path.basename(source));
    if (!fp.startsWith(SNAPSHOT_DIR) && !fp.includes(`${path.sep}uploads${path.sep}`)) fail('只能导入服务器上的快照文件', 400);
    if (!fs.existsSync(fp)) fail('快照文件不存在', 404);
    if (jobBusy('import')) fail('已有一个导入任务在进行', 409);
    const job = jobCreate('import');
    setImmediate(() => {
      try {
        const res = importSnapshot(fp, job, !ctx.body.server_name);
        jobFinish(job, 'done', `导入完成：${res.files} 个文件`, res);
      } catch (e) { jobFinish(job, 'error', '导入失败：' + e.message + '（现有数据保持原样）'); }
    });
    return ok({ job }, { status: 201 });
  });

  // ---------- Service update / restart / ID renumbering ----------
  // 只暴露版本号与是否可更新；仓库地址、分支、工作区状态属于实现细节，不下发给前端。
  r.get('/api/admin/update-info', ctx => {
    needPerm(ctx, 'backup');
    const info = repoInfo();
    return ok({ head: info.head || '', can_update: !info.error, error: info.error ? '当前无法检查更新' : '' });
  });
  r.post('/api/admin/update', ctx => {
    needPerm(ctx, 'backup');
    if (String(ctx.body.password) !== '更新服务') fail('口令不正确', 403);
    if (jobBusy('update')) fail('已有一个更新任务在进行', 409);
    const job = jobCreate('update');
    setImmediate(() => {
      try {
        const res = runUpdate(ctx.body.repo, job);
        jobFinish(job, 'done', res.state === 'uptodate' ? '已是最新版本' : '更新完成，新代码即将生效', res);
      } catch (e) { jobFinish(job, 'error', '更新失败：' + e.message); }
    });
    return ok({ job }, { status: 201 });
  });
  r.get('/api/admin/update-job', ctx => { needPerm(ctx, 'backup'); return ok(jobSnapshot(ctx.query.job)); });
  r.post('/api/admin/restart', ctx => {
    needPerm(ctx, 'backup');
    if (String(ctx.body.password) !== '重启服务') fail('口令不正确', 403);
    scheduleRestart(3);
    return ok({ message: '服务将在几秒后重启' });
  });
  r.get('/api/admin/shift-options', ctx => {
    superOnly(ctx);
    return ok({ options: shiftOptions() });
  });
  r.post('/api/admin/shift-ids', async ctx => {
    superOnly(ctx);
    if (String(ctx.body.password) !== '数据前移') fail('口令不正确', 403);
    // items 缺省时保持旧行为（全部项目）；显式传空数组则拒绝。
    const items = ctx.body.items === undefined ? undefined : ctx.body.items;
    const kinds = items === undefined ? undefined : (Array.isArray(items) ? items : []);
    if (kinds && !kinds.length) fail('请至少选择一项要前移的数据', 400);
    let backup = '';
    try { backup = await backupBeforeShift(); } catch (e) { fail('备份数据库失败：' + e.message, 500); }
    const result = kinds === undefined ? renumberAll() : renumberSelected(kinds);
    try { db.exec('VACUUM'); } catch { /* ignore VACUUM failures */ }
    return ok({ result, backup });
  });
  r.get('/api/admin/sandbox-bench', ctx => { needPerm(ctx, 'rejudge'); return ok(sandboxBench()); });

  // ---------- Permission bit definitions ----------
  r.get('/api/me/permissions', async ctx => {
    needLogin(ctx);
    const { PERMISSIONS, ALL_PERM_MASK, SUPER_ONLY_MASK, permMask } = await import('../auth.js');
    return ok({
      permissions: PERMISSIONS.map(p => ({ key: p.key, bit: p.bit, name: p.name, desc: p.desc, super_only: !!(p.bit & SUPER_ONLY_MASK) })),
      all_mask: ALL_PERM_MASK, my_mask: permMask(ctx.user),
    });
  });
}
