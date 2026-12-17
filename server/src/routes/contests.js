import { ok, fail, needLogin, needPerm, parseId } from './router.js';
import { listContests, getContest, createContest, updateContest, deleteContest, standings, contestSettings, contestPhase, contestBoardMode, activeVp, startVp, stopVp, CONTEST_RULES, ratingRanking, isContestManager, isContestManagerView, signupContest, cancelSignup, isSignedUp, signupCount, listSignups, listContestManagers, addContestManager, removeContestManager, setContestCheat, clearContestCheat, ensureInviteCode, regenerateInviteCode, contestSignupRequired, contestProblems, contestPids, autoLockHackTargets, publicContest } from '../core/contests.js';
import { hasPerm, isSuperUser } from '../auth.js';
import { db } from '../db.js';
import { MB } from '../config.js';
import { nowStr } from '../util.js';
import { contestMetaHidden } from '../core/contestHide.js';

function requireContestManager(ctx, ct) {
  const u = needLogin(ctx);
  if (!isContestManagerView(u, ct)) fail('只有举办者、比赛管理和管理员可以操作', 403);
  return u;
}

export function registerContestRoutes(r) {
  // Page size is server-controlled; the client cannot change it via query.
  r.get('/api/contests', ctx => ok(listContests(ctx.user, {
    page: ctx.query.page, size: ctx.query.preview === '1' ? 6 : 20,
  })));
  r.get('/api/contests/rules', ctx => ok({ rules: CONTEST_RULES.map(([key, label, desc]) => ({ key, label, desc })) }));

  r.post('/api/contests', ctx => {
    const u = needLogin(ctx);
    return ok({ id: createContest(u, ctx.body) }, { status: 201 });
  });

  r.get('/api/contests/:cid', ctx => {
    const ct = getContest(ctx.user, parseId(ctx, 'cid'));
    const s = contestSettings(ct);
    const vp = ctx.user ? activeVp(ct.id, ctx.user.uid) : null;
    const mgr = isContestManagerView(ctx.user, ct);
    const isMgr = isContestManagerView(ctx.user, ct);
    const signed = ctx.user ? isSignedUp(ct.id, ctx.user.uid) : false;
    const signupInfo = {
      required: contestSignupRequired(ct),
      invite_only: !!Number(ct.invite_only || 0),
      signed,
      count: signupCount(ct.id),
      is_manager: !!isMgr,
      can_manage: !!mgr,
    };
    const owner = db.prepare('SELECT username FROM users WHERE uid=?').get(ct.owner_uid);
    // 赛时对选手隐藏难度、算法标签等题面元信息（管理成员仍可见）。
    const hideMeta = contestMetaHidden(ct, ctx.user);
    const problems = contestProblems(ctx.user, ct).map(p => (hideMeta ? { ...p, difficulty: '', tags: '' } : p));
    // 可编辑比赛：比赛管理员（contest 权限）、超管、或举办者本人（与 updateContest 的权限判定一致）。
    const editable = !!(ctx.user && (isSuperUser(ctx.user) || hasPerm(ctx.user, 'contest') || Number(ctx.user.uid) === Number(ct.owner_uid)));
    return ok({
      contest: publicContest(ct), settings: s, problems, owner_name: owner?.username || '', hide_problem_meta: hideMeta,
      phase: contestPhase(ct), vp: vp ? { id: vp.id, start_at: vp.start_at, end_at: vp.end_at } : null,
      editable, signup: signupInfo,
    });
  });

  r.put('/api/contests/:cid', ctx => {
    const u = needLogin(ctx);
    updateContest(u, parseId(ctx, 'cid'), ctx.body);
    return ok({ ok: true });
  });
  r.del('/api/contests/:cid', ctx => { const u = needLogin(ctx); deleteContest(u, parseId(ctx, 'cid')); return ok({ ok: true }); });

  r.get('/api/contests/:cid/standings', ctx => {
    const ct = getContest(ctx.user, parseId(ctx, 'cid'));
    const mgr = isContestManagerView(ctx.user, ct);
    const wantVp = ctx.query.vp === '1';
    const ownVp = wantVp && !mgr && !!ctx.user && !!activeVp(ct.id, ctx.user.uid);
    return ok(standings(ct, ctx.user, {
      // full / 全量 VP 榜单仅管理成员可用；普通用户只能看自己的 VP 提交并沿用隐藏/封榜规则。
      forceFull: mgr && ctx.query.full === '1',
      vpMode: wantVp && (mgr || ownVp),
      vpUid: ownVp ? ctx.user.uid : 0,
    }));
  });

  r.post('/api/contests/:cid/vp/start', ctx => {
    const u = needLogin(ctx);
    const ct = getContest(u, parseId(ctx, 'cid'));
    return ok({ id: startVp(ct, u) }, { status: 201 });
  });
  r.post('/api/contests/:cid/vp/stop', ctx => { const u = needLogin(ctx); stopVp(parseId(ctx, 'cid'), u.uid); return ok({ ok: true }); });

  // ---------- Signup / invite code ----------
  r.post('/api/contests/:cid/signup', ctx => {
    const u = needLogin(ctx);
    const ct = getContest(u, parseId(ctx, 'cid'));
    const [okay, msg] = signupContest(ct.id, u, ctx.body.code);
    if (!okay) fail(msg, 400);
    return ok({ ok: true, message: msg });
  });
  r.post('/api/contests/:cid/unsignup', ctx => {
    const u = needLogin(ctx);
    const ct = getContest(u, parseId(ctx, 'cid'));
    const [okay, msg] = cancelSignup(ct.id, u.uid);
    if (!okay) fail(msg, 400);
    return ok({ ok: true, message: msg });
  });
  r.get('/api/contests/:cid/signups', ctx => {
    const ct = getContest(ctx.user, parseId(ctx, 'cid'));
    requireContestManager(ctx, ct);
    return ok({ signups: listSignups(ct.id), count: signupCount(ct.id) });
  });

  // ---------- Contest management group ----------
  r.get('/api/contests/:cid/managers', ctx => {
    const ct = getContest(ctx.user, parseId(ctx, 'cid'));
    if (!isContestManagerView(ctx.user, ct)) fail('只有管理成员可以查看', 403);
    return ok({ managers: listContestManagers(ct.id), invite_code: String(ct.invite_code || '') });
  });
  r.post('/api/contests/:cid/managers', ctx => {
    const ct = getContest(ctx.user, parseId(ctx, 'cid'));
    const u = requireContestManager(ctx, ct);
    // Only the owner or a global contest admin may add/remove managers.
    if (!(isSuperUser(u) || hasPerm(u, 'contest') || Number(u.uid) === Number(ct.owner_uid))) fail('只有举办者或比赛管理员可以管理管理组', 403);
    const [okay, msg] = addContestManager(ct.id, ctx.body.user || ctx.body.key, u.uid);
    if (!okay) fail(msg, 400);
    return ok({ ok: true, message: msg });
  });
  r.del('/api/contests/:cid/managers/:uid', ctx => {
    const ct = getContest(ctx.user, parseId(ctx, 'cid'));
    const u = requireContestManager(ctx, ct);
    if (!(isSuperUser(u) || hasPerm(u, 'contest') || Number(u.uid) === Number(ct.owner_uid))) fail('只有举办者或比赛管理员可以管理管理组', 403);
    const [okay, msg] = removeContestManager(ct.id, parseId(ctx, 'uid'), u.uid);
    if (!okay) fail(msg, 400);
    return ok({ ok: true, message: msg });
  });
  r.post('/api/contests/:cid/invite-code', ctx => {
    const ct = getContest(ctx.user, parseId(ctx, 'cid'));
    const u = requireContestManager(ctx, ct);
    if (!(isSuperUser(u) || hasPerm(u, 'contest') || Number(u.uid) === Number(ct.owner_uid))) fail('只有举办者或比赛管理员可以重新生成邀请码', 403);
    const code = regenerateInviteCode(ct.id);
    return ok({ code, message: `新的邀请码：${code}（已报名的选手不受影响）` });
  });

  // ---------- Cheat marking (-1) and per-problem rejudge ----------
  r.post('/api/contests/:cid/cheat', async ctx => {
    const ct = getContest(ctx.user, parseId(ctx, 'cid'));
    const u = requireContestManager(ctx, ct);
    const uid = parseInt(ctx.body.user || ctx.body.uid, 10);
    if (!uid) fail('请填写要处理的用户', 400);
    const [okay, msg] = await setContestCheat(ct.id, uid, u);
    if (!okay) fail(msg, 400);
    return ok({ ok: true, message: msg });
  });
  r.post('/api/contests/:cid/clear-cheat', ctx => {
    const ct = getContest(ctx.user, parseId(ctx, 'cid'));
    requireContestManager(ctx, ct);
    clearContestCheat(ct.id, parseInt(ctx.body.user || ctx.body.uid, 10));
    return ok({ ok: true, message: '已撤销本场的 -1 成绩' });
  });
  r.post('/api/contests/:cid/rejudge-problem', async ctx => {
    const ct = getContest(ctx.user, parseId(ctx, 'cid'));
    requireContestManager(ctx, ct);
    const pid = parseInt(ctx.body.problem_id, 10);
    if (!pid) fail('请选择要重测的赛题', 400);
    const m = await import('../core/maintenance.js');
    const label = `比赛 #${ct.id} 赛题 #${pid}（管理组）`;
    const [okay, result] = m.startRejudgeJob('contest', ct.id, label, '', m.jobCreate('rejudge'), pid);
    if (!okay) fail(String(result), 400);
    return ok(result, { status: 201 });
  });

  r.get('/api/contests/:cid/hacks', ctx => {
    const ct = getContest(ctx.user, parseId(ctx, 'cid'));
    return ok({ hacks: db.prepare('SELECT id,problem_id,sid,hacker_uid,hacker_name,verdict,delta,created_at FROM hacks WHERE contest_id=? ORDER BY id DESC LIMIT 200').all(ct.id) });
  });
  r.get('/api/contests/:cid/hack-targets', ctx => {
    const ct = getContest(ctx.user, parseId(ctx, 'cid'));
    if (!ct.hack_enabled) return ok({ targets: [] });
    autoLockHackTargets(ct);
    const targets = db.prepare(`SELECT id,uid,username,problem_id,status FROM submissions
      WHERE contest_id=? AND status='AC' AND COALESCE(locked,0)=1
      AND COALESCE(hacked,0)=0 AND COALESCE(vp,0)=0 ORDER BY id DESC LIMIT 200`).all(ct.id);
    return ok({ targets });
  });
  r.post('/api/contests/:cid/hack', async ctx => {
    const u = needLogin(ctx);
    const ct = getContest(u, parseId(ctx, 'cid'));
    if (!ct.hack_enabled) fail('本场比赛未启用 Hack', 403);
    if (contestPhase(ct) !== 'running') fail('比赛不在进行中，无法进行 Hack', 403);
    if (!Number(ct.hack_open)) fail('Hack 阶段尚未开放', 403);
    if (contestSignupRequired(ct) && !isSignedUp(ct.id, u.uid)) fail('本场比赛需要先报名才能 Hack', 403);
    const sid = parseInt(ctx.body.sid, 10);
    const input = String(ctx.body.input ?? ctx.body.input_data ?? '');
    if (!sid || !input.trim()) fail('请选择目标提交并提供输入数据', 400);
    if (Buffer.byteLength(input, 'utf8') > 4096) fail('Hack 输入不能为空，且不得超过 4KB', 400);
    const target = db.prepare('SELECT * FROM submissions WHERE id=? AND contest_id=?').get(sid, ct.id);
    if (!target) fail('目标提交不存在或不属于本场比赛', 404);
    if (!contestPids(ct).includes(String(target.problem_id))) fail('目标提交的题目不属于本场比赛', 400);
    if (Number(target.uid) === Number(u.uid)) fail('不能 Hack 自己的提交', 400);
    if (target.status !== 'AC') fail('只能 Hack 已通过（AC）的提交', 400);
    if (Number(target.hacked || 0)) fail('该提交已被 Hack 成功', 400);
    if (Number(target.vp || 0)) fail('不能 Hack VP 提交', 400);
    autoLockHackTargets(ct);
    const fresh = db.prepare('SELECT * FROM submissions WHERE id=?').get(target.id);
    if (!Number(fresh?.locked || 0)) fail('该提交尚未锁定，无法 Hack', 400);
    if (db.prepare("SELECT 1 FROM hacks WHERE sid=? AND hacker_uid=? AND verdict!='invalid'").get(sid, u.uid)) {
      fail('你已经对该提交发起过 Hack', 400);
    }
    return performHack(ct, u, fresh, input);
  });
}

async function performHack(ct, user, target, input) {
  const { runOnInput, readSubmissionCode, normalize } = await import('../core/judge.js');
  const prow = db.prepare('SELECT id,owner_uid,time_limit,memory_limit FROM problems WHERE id=?').get(target.problem_id);
  const ownerUid = Number(prow?.owner_uid || 0);
  // 标准答案：同题其他未被 Hack 的 AC 提交，优先出题人，其次最早的一条。
  const candidates = db.prepare(`SELECT * FROM submissions
    WHERE problem_id=? AND status='AC' AND COALESCE(hacked,0)=0 AND id<>? ORDER BY id`).all(target.problem_id, target.id);
  const jury = candidates.find(r => Number(r.uid) === ownerUid) || candidates[0];
  if (!jury) fail('该题暂无可作为标准答案的通过提交，无法 Hack', 400);
  const targetCode = readSubmissionCode(target);
  const juryCode = readSubmissionCode(jury);
  if (!targetCode || !juryCode) fail('提交源代码缺失，无法 Hack', 400);
  const tl = Math.max(200, Math.min(10000, Number(prow?.time_limit) || 1000));
  const mem = Math.max(64 * MB, Math.min(1024 * MB, Number(prow?.memory_limit) || 256 * MB));
  const opts = { tl, mem };
  const js = await runOnInput(juryCode, jury.language, input, opts);
  if (js.status !== 'OK') fail('标准程序在该输入上运行失败，请改用合法输入', 400);
  const ts = await runOnInput(targetCode, target.language, input, opts);
  const success = ts.status !== 'OK' || normalize(ts.output) !== normalize(js.output);
  const verdict = success ? 'success' : 'fail';
  const delta = success ? (Number(ct.hack_success_score) || 100) : -(Number(ct.hack_fail_penalty) || 50);
  if (success) db.prepare('UPDATE submissions SET hacked=1 WHERE id=?').run(target.id);
  const juryStatus = js.status === 'OK' ? 'AC' : js.status;
  const targetStatus = ts.status === 'OK' ? 'AC' : ts.status;
  db.prepare(`INSERT INTO hacks(contest_id,problem_id,sid,hacker_uid,hacker_name,input_data,verdict,jury_status,target_status,delta,created_at)
    VALUES(?,?,?,?,?,?,?,?,?,?,?)`)
    .run(ct.id, target.problem_id, target.id, user.uid, user.username, input, verdict, juryStatus, targetStatus, delta, nowStr());
  return ok({ verdict, delta });
}
