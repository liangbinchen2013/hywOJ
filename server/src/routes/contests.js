import { ok, fail, needLogin, needPerm, parseId } from './router.js';
import { listContests, getContest, createContest, updateContest, deleteContest, standings, contestSettings, contestPhase, contestBoardMode, activeVp, startVp, stopVp, CONTEST_RULES, ratingRanking, isContestManager, isContestManagerView, signupContest, cancelSignup, isSignedUp, signupCount, listSignups, listContestManagers, addContestManager, removeContestManager, setContestCheat, clearContestCheat, ensureInviteCode, regenerateInviteCode, contestSignupRequired, contestProblems, publicContest } from '../core/contests.js';
import { hasPerm, isSuperUser } from '../auth.js';
import { db } from '../db.js';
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
    const targets = db.prepare("SELECT id,uid,username,problem_id,status FROM submissions WHERE contest_id=? AND status='AC' AND locked=1 ORDER BY id DESC LIMIT 200").all(ct.id);
    return ok({ targets });
  });
  r.post('/api/contests/:cid/hack', ctx => {
    const u = needLogin(ctx);
    const ct = getContest(u, parseId(ctx, 'cid'));
    if (!ct.hack_enabled) fail('本场比赛未启用 Hack', 403);
    const sid = parseInt(ctx.body.sid, 10);
    const input = String(ctx.body.input || '').slice(0, 100000);
    if (!sid || !input) fail('请选择目标提交并提供输入数据', 400);
    const target = db.prepare('SELECT * FROM submissions WHERE id=? AND contest_id=?').get(sid, ct.id);
    if (!target) fail('目标提交不存在', 404);
    if (Number(target.uid) === Number(u.uid)) fail('不能 Hack 自己的提交', 400);
    return runOnInputHack(ctx, ct, u, target, input);
  });
}

async function runOnInputHack(ctx, ct, user, target, input) {
  const { runOnInput } = await import('../core/judge.js');
  const code = ctx.body.code || '';
  const result = await runOnInput(code, target.language, input);
  const verdict = result.status === 'AC' || result.status === 'OK' ? 'success' : 'fail';
  const delta = verdict === 'success' ? (ct.hack_success_score || 100) : -(ct.hack_fail_penalty || 50);
  db.prepare('INSERT INTO hacks(contest_id,problem_id,sid,hacker_uid,hacker_name,input_data,verdict,jury_status,target_status,delta,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)')
    .run(ct.id, target.problem_id, target.id, user.uid, user.username, input, verdict, '', '', delta, new Date().toISOString().slice(0, 19).replace('T', ' '));
  return ok({ verdict, delta });
}
