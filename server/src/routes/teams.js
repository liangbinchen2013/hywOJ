import {
  listTeams, teamById, teamOfOwner, teamMembers, teamCounts, teamRole,
  teamCanManage, teamIsOwner,
  listTeamProblems, listTeamContests, listTeamLists, teamContestPendingTicket,
  createTeam, updateTeam, joinTeam, leaveTeam, addTeamMember, removeTeamMember, setTeamMemberRole,
  addTeamProblem, removeTeamProblem, addTeamList, removeTeamList, addTeamContest, removeTeamContest,
  applyTeamContestPublic, TEAM_ROLES, TEAM_ROLE_LABELS, TEAM_JOIN_MODES,
} from '../core/teams.js';
import { ok, fail, needLogin, parseId } from './router.js';

function teamView(team, user) {
  if (!team) return null;
  return {
    ...team,
    counts: teamCounts(team.id),
    my_role: user ? (teamRole(team.id, user.uid) || (teamIsOwner(team, user) ? 'owner' : '')) : '',
    can_manage: teamCanManage(team, user),
    is_owner: teamIsOwner(team, user),
  };
}

export function registerTeamRoutes(r) {
  r.get('/api/teams', ctx => ok({
    ...listTeams({ page: ctx.query.page, size: 20 }),
    join_modes: TEAM_JOIN_MODES.map(([value, label]) => ({ value, label })),
    my_team: ctx.user ? teamOfOwner(ctx.user.uid) : null,
  }));

  r.post('/api/teams', ctx => {
    const u = needLogin(ctx);
    const id = createTeam(u, ctx.body);
    return ok({ id, item: teamView(teamById(id), u) });
  });

  r.get('/api/teams/my', ctx => {
    const u = needLogin(ctx);
    return ok({ team: teamView(teamOfOwner(u.uid), u) });
  });

  r.get('/api/teams/:id', ctx => {
    const team = teamById(parseId(ctx, 'id'));
    if (!team) fail('团队不存在', 404);
    return ok({ team: teamView(team, ctx.user) });
  });

  r.put('/api/teams/:id', ctx => {
    const u = needLogin(ctx);
    const id = parseId(ctx, 'id');
    updateTeam(id, u, ctx.body);
    return ok({ team: teamView(teamById(id), u) });
  });

  r.post('/api/teams/:id/join', ctx => {
    const u = needLogin(ctx);
    joinTeam(parseId(ctx, 'id'), u.uid);
    return ok({ team: teamView(teamById(parseId(ctx, 'id')), u) });
  });

  r.post('/api/teams/:id/leave', ctx => {
    const u = needLogin(ctx);
    leaveTeam(parseId(ctx, 'id'), u.uid);
    return ok({ ok: true });
  });

  r.get('/api/teams/:id/members', ctx => {
    // 成员列表属于个人信息，登录后才返回（团队是否存在也不对匿名访客透露）。
    needLogin(ctx);
    const team = teamById(parseId(ctx, 'id'));
    if (!team) fail('团队不存在', 404);
    return ok({ members: teamMembers(team.id), roles: TEAM_ROLES, role_labels: TEAM_ROLE_LABELS });
  });

  r.post('/api/teams/:id/members/add', ctx => {
    const u = needLogin(ctx);
    addTeamMember(parseId(ctx, 'id'), u, ctx.body.identifier);
    return ok({ ok: true });
  });

  r.post('/api/teams/:id/members/:uid/remove', ctx => {
    const u = needLogin(ctx);
    removeTeamMember(parseId(ctx, 'id'), u, parseId(ctx, 'uid'));
    return ok({ ok: true });
  });

  r.post('/api/teams/:id/members/:uid/role', ctx => {
    const u = needLogin(ctx);
    setTeamMemberRole(parseId(ctx, 'id'), u, parseId(ctx, 'uid'), ctx.body.role);
    return ok({ ok: true });
  });

  const resourceRoutes = [
    ['problems', 'problem', listTeamProblems, addTeamProblem, removeTeamProblem, 'problem_id'],
    ['lists', 'list', listTeamLists, addTeamList, removeTeamList, 'list_id'],
    ['contests', 'contest', listTeamContests, addTeamContest, removeTeamContest, 'contest_id'],
  ];
  for (const [segment, , listFn, addFn, removeFn, idField] of resourceRoutes) {
    r.get(`/api/teams/:id/${segment}`, ctx => {
      const team = teamById(parseId(ctx, 'id'));
      if (!team) fail('团队不存在', 404);
      return ok({ items: listFn(team.id, ctx.user), can_manage: teamCanManage(team, ctx.user) });
    });
    r.post(`/api/teams/:id/${segment}/add`, ctx => {
      const u = needLogin(ctx);
      addFn(parseId(ctx, 'id'), ctx.body[idField], u);
      return ok({ ok: true });
    });
    r.post(`/api/teams/:id/${segment}/:rid/remove`, ctx => {
      const u = needLogin(ctx);
      removeFn(parseId(ctx, 'id'), parseId(ctx, 'rid'), u);
      return ok({ ok: true });
    });
  }

  r.get('/api/teams/:id/contests/:cid/public-status', ctx => {
    const pending = teamContestPendingTicket(parseId(ctx, 'cid'));
    return ok({ pending: pending ? Number(pending.id) : 0 });
  });

  r.post('/api/teams/:id/contests/:cid/apply-public', ctx => {
    const u = needLogin(ctx);
    const tid = applyTeamContestPublic(parseId(ctx, 'id'), parseId(ctx, 'cid'), u);
    return ok({ ticket_id: tid });
  });
}
