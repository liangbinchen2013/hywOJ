import { db } from '../db.js';
import { nowStr, intOr, ValueError } from '../util.js';
import { isSuperUser, hasPerm, notify } from '../auth.js';
import { canViewProblem } from './problems.js';
import { publicContest } from './contests.js';
import { contestHiddenProblemIds } from './contestHide.js';
import { assertNoSensitive } from './sensitive.js';

export const TEAM_NAME_MIN = 2;
export const TEAM_NAME_MAX = 30;
export const TEAM_DESC_MAX = 5000;
export const TEAM_ROLES = ['owner', 'admin', 'member'];
export const TEAM_ROLE_LABELS = { owner: '团长', admin: '管理员', member: '成员' };
export const TEAM_JOIN_MODES = [['open', '开放加入'], ['closed', '仅限邀请/管理员添加']];

function cleanName(name) {
  const n = String(name || '').trim();
  if (!n) throw new ValueError('团队名称不能为空');
  if (n.length < TEAM_NAME_MIN || n.length > TEAM_NAME_MAX) {
    throw new ValueError(`团队名称长度需为 ${TEAM_NAME_MIN}~${TEAM_NAME_MAX} 个字符`);
  }
  if (/[\r\n\t]/.test(n)) throw new ValueError('团队名称不能包含换行或制表符');
  return n;
}

export function teamById(id) {
  return db.prepare(`SELECT t.*,u.username AS owner_name,u.nickname AS owner_nickname
    FROM teams t LEFT JOIN users u ON u.uid=t.owner_uid WHERE t.id=?`).get(intOr(id)) || null;
}

export function teamOfOwner(uid) {
  return db.prepare('SELECT * FROM teams WHERE owner_uid=?').get(intOr(uid)) || null;
}

export function teamMember(teamId, uid) {
  return db.prepare('SELECT * FROM team_members WHERE team_id=? AND uid=?').get(intOr(teamId), intOr(uid)) || null;
}

export function teamRole(teamId, uid) {
  const m = teamMember(teamId, uid);
  return m ? m.role : '';
}

export function teamIsOwner(team, user) {
  return !!(team && user && Number(team.owner_uid) === Number(user.uid || 0));
}

// Owners and team admins may maintain members and linked resources.
export function teamCanManage(team, user) {
  if (!team || !user) return false;
  if (teamIsOwner(team, user)) return true;
  return teamRole(team.id, user.uid) === 'admin';
}

// 团队成员列表只允许返回展示需要的字段。
// 严禁 SELECT u.*：那会把 users 表整行（password_hash、salt、last_ip、last_ua、
// perm_mask、封禁原因等敏感列）一起返回给前端，等同于公开密码哈希。
const TEAM_MEMBER_COLUMNS = 'm.uid AS uid,u.username AS username,u.nickname AS nickname,u.avatar AS avatar';

export function teamMembers(teamId) {
  const rows = db.prepare(`SELECT ${TEAM_MEMBER_COLUMNS},m.role AS team_role,m.joined_at AS joined_at
    FROM team_members m LEFT JOIN users u ON u.uid=m.uid WHERE m.team_id=?
    ORDER BY CASE m.role WHEN 'owner' THEN 0 WHEN 'admin' THEN 1 ELSE 2 END, m.id`).all(intOr(teamId));
  // 白名单序列化：即使以后 users 表新增字段，也不会再被带出去。
  return rows.map(r => ({
    uid: r.uid,
    username: r.username || '',
    nickname: r.nickname || r.username || '',
    avatar: r.avatar || '',
    team_role: r.team_role || 'member',
    joined_at: r.joined_at || '',
  }));
}

export function teamCounts(teamId) {
  const t = intOr(teamId);
  const c = (table, col) => db.prepare(`SELECT COUNT(*) n FROM ${table} WHERE ${col}=?`).get(t).n;
  return {
    members: c('team_members', 'team_id'),
    problems: c('team_problems', 'team_id'),
    lists: c('team_lists', 'team_id'),
    contests: c('team_contests', 'team_id'),
  };
}

export function listTeams({ page = 1, size = 20 } = {}) {
  const p = Math.max(1, intOr(page, 1)); const s = Math.min(100, Math.max(1, intOr(size, 20)));
  const total = db.prepare('SELECT COUNT(*) n FROM teams').get().n;
  const rows = db.prepare(`SELECT t.*,u.username AS owner_name,u.nickname AS owner_nickname,
      (SELECT COUNT(*) FROM team_members m WHERE m.team_id=t.id) AS members,
      (SELECT COUNT(*) FROM team_problems p WHERE p.team_id=t.id) AS problems,
      (SELECT COUNT(*) FROM team_lists l WHERE l.team_id=t.id) AS lists,
      (SELECT COUNT(*) FROM team_contests ct WHERE ct.team_id=t.id) AS contests
    FROM teams t LEFT JOIN users u ON u.uid=t.owner_uid ORDER BY t.id DESC LIMIT ? OFFSET ?`).all(s, (p - 1) * s);
  return { total, page: p, size: s, teams: rows };
}

export function createTeam(user, data) {
  const uid = intOr(user?.uid);
  if (uid <= 0) throw new ValueError('请先登录');
  const name = cleanName(data.name);
  const description = String(data.description || '').trim();
  if (description.length > TEAM_DESC_MAX) throw new ValueError(`团队简介不能超过 ${TEAM_DESC_MAX} 个字符`);
  assertNoSensitive(user, name, description);
  const joinMode = TEAM_JOIN_MODES.some(([k]) => k === data.join_mode) ? data.join_mode : 'open';
  if (teamOfOwner(uid)) throw new ValueError('每个用户只能创建一个团队');
  try {
    const create = db.transaction(() => {
      const info = db.prepare('INSERT INTO teams(name,description,owner_uid,join_mode) VALUES(?,?,?,?)')
        .run(name, description, uid, joinMode);
      const tid = Number(info.lastInsertRowid);
      db.prepare("INSERT INTO team_members(team_id,uid,role) VALUES(?,?,'owner')").run(tid, uid);
      return tid;
    });
    return create();
  } catch (e) {
    if (String(e.message || '').includes('UNIQUE')) throw new ValueError('团队名称已被使用，请换一个');
    throw e;
  }
}

export function updateTeam(teamId, actor, data) {
  const team = teamById(teamId);
  if (!team) throw new ValueError('团队不存在');
  if (!teamCanManage(team, actor)) throw new ValueError('只有团长或团队管理员可以修改团队资料');
  const name = cleanName(data.name);
  const description = String(data.description || '').trim();
  if (description.length > TEAM_DESC_MAX) throw new ValueError(`团队简介不能超过 ${TEAM_DESC_MAX} 个字符`);
  assertNoSensitive(actor, name, description);
  const joinMode = TEAM_JOIN_MODES.some(([k]) => k === data.join_mode) ? data.join_mode : team.join_mode;
  try {
    db.prepare('UPDATE teams SET name=?,description=?,join_mode=? WHERE id=?')
      .run(name, description, joinMode, intOr(teamId));
  } catch (e) {
    if (String(e.message || '').includes('UNIQUE')) throw new ValueError('团队名称已被使用，请换一个');
    throw e;
  }
  return true;
}

export function joinTeam(teamId, uid) {
  const team = teamById(teamId);
  if (!team) throw new ValueError('团队不存在');
  const u = intOr(uid);
  if (u <= 0) throw new ValueError('请先登录');
  if (teamMember(teamId, u)) throw new ValueError('你已经是该团队成员');
  if (team.join_mode !== 'open') throw new ValueError('该团队未开放自由加入，请联系团长或管理员添加');
  try {
    db.prepare("INSERT INTO team_members(team_id,uid,role) VALUES(?,?,'member')").run(intOr(teamId), u);
  } catch (e) {
    if (String(e.message || '').includes('UNIQUE')) throw new ValueError('你已经是该团队成员');
    throw e;
  }
  return true;
}

export function leaveTeam(teamId, uid) {
  const team = teamById(teamId);
  if (!team) throw new ValueError('团队不存在');
  if (teamIsOwner(team, { uid })) throw new ValueError('团长不能退出团队；如不再使用可以联系管理员处理');
  const info = db.prepare('DELETE FROM team_members WHERE team_id=? AND uid=?').run(intOr(teamId), intOr(uid));
  if (!info.changes) throw new ValueError('你不在该团队中');
  return true;
}

// Owners/admins add members by username or UID (for closed teams).
export function addTeamMember(teamId, actor, identifier) {
  const team = teamById(teamId);
  if (!team) throw new ValueError('团队不存在');
  if (!teamCanManage(team, actor)) throw new ValueError('只有团长或团队管理员可以添加成员');
  const id = String(identifier || '').trim();
  if (!id) throw new ValueError('请输入用户名或 UID');
  const u = db.prepare('SELECT uid,username,is_banned FROM users WHERE username=? OR CAST(uid AS TEXT)=?').get(id, id);
  if (!u) throw new ValueError('找不到该用户');
  if (u.is_banned) throw new ValueError('该用户已被封禁');
  if (teamMember(teamId, u.uid)) throw new ValueError('该用户已经在团队中');
  db.prepare("INSERT INTO team_members(team_id,uid,role) VALUES(?,?,'member')").run(intOr(teamId), u.uid);
  return true;
}

export function removeTeamMember(teamId, actor, targetUid) {
  const team = teamById(teamId);
  if (!team) throw new ValueError('团队不存在');
  if (!teamCanManage(team, actor)) throw new ValueError('只有团长或团队管理员可以移除成员');
  const target = teamMember(teamId, targetUid);
  if (!target) throw new ValueError('该用户不在团队中');
  if (target.role === 'owner') throw new ValueError('不能移除团长');
  if (target.role === 'admin' && !teamIsOwner(team, actor)) throw new ValueError('只有团长可以移除团队管理员');
  db.prepare('DELETE FROM team_members WHERE team_id=? AND uid=?').run(intOr(teamId), intOr(targetUid));
  return true;
}

export function setTeamMemberRole(teamId, actor, targetUid, role) {
  const team = teamById(teamId);
  if (!team) throw new ValueError('团队不存在');
  if (!teamIsOwner(team, actor)) throw new ValueError('只有团长可以设置管理员');
  if (!['admin', 'member'].includes(role)) throw new ValueError('未知的团队角色');
  const target = teamMember(teamId, targetUid);
  if (!target) throw new ValueError('该用户不在团队中');
  if (target.role === 'owner') throw new ValueError('不能修改团长的角色');
  db.prepare('UPDATE team_members SET role=? WHERE team_id=? AND uid=?').run(role, intOr(teamId), intOr(targetUid));
  return true;
}

function resourceVisible(user, row, kind) {
  if (!row) return false;
  if (kind === 'problem') return canViewProblem(user, row);
  if (kind === 'contest') {
    const domain = row.domain || 'public';
    return domain === 'public' || !!(user && (isSuperUser(user) || hasPerm(user, 'contest') || Number(user.uid) === Number(row.owner_uid)));
  }
  // problem list: public or owned
  return (row.domain || 'public') === 'public' || !!(user && Number(user.uid) === Number(row.owner_uid));
}

export function listTeamProblems(teamId, viewer) {
  const rows = db.prepare(`SELECT p.*,tp.added_by,tp.added_at FROM team_problems tp
    JOIN problems p ON p.id=tp.problem_id WHERE tp.team_id=? ORDER BY tp.id DESC`).all(intOr(teamId));
  const hidden = contestHiddenProblemIds(viewer);
  return rows.filter(r => resourceVisible(viewer, r, 'problem')).map(r => (
    hidden.has(Number(r.id)) ? { ...r, difficulty: '', tags: '', contest_hidden: true } : r
  ));
}

export function addTeamProblem(teamId, pid, actor) {
  const team = teamById(teamId);
  if (!team) throw new ValueError('团队不存在');
  if (!teamCanManage(team, actor)) throw new ValueError('只有团长或团队管理员可以添加题目');
  const p = db.prepare('SELECT * FROM problems WHERE id=?').get(intOr(pid));
  if (!resourceVisible(actor, p, 'problem')) throw new ValueError('题目不存在或你无权查看');
  try {
    db.prepare('INSERT OR IGNORE INTO team_problems(team_id,problem_id,added_by) VALUES(?,?,?)')
      .run(intOr(teamId), p.id, intOr(actor?.uid));
  } catch (e) {
    if (String(e.message || '').includes('UNIQUE')) throw new ValueError('该题目已经在团队题库中');
    throw e;
  }
  return true;
}

export function removeTeamProblem(teamId, pid, actor) {
  const team = teamById(teamId);
  if (!team) throw new ValueError('团队不存在');
  if (!teamCanManage(team, actor)) throw new ValueError('只有团长或团队管理员可以移除题目');
  const info = db.prepare('DELETE FROM team_problems WHERE team_id=? AND problem_id=?').run(intOr(teamId), intOr(pid));
  if (!info.changes) throw new ValueError('该题目不在团队题库中');
  return true;
}

export function listTeamLists(teamId, viewer) {
  const rows = db.prepare(`SELECT l.*,tl.added_by,tl.added_at,
      (SELECT COUNT(*) FROM problem_list_items i WHERE i.list_id=l.id) AS problem_count
    FROM team_lists tl JOIN problem_lists l ON l.id=tl.list_id WHERE tl.team_id=? ORDER BY tl.id DESC`).all(intOr(teamId));
  return rows.filter(r => resourceVisible(viewer, r, 'list'));
}

export function addTeamList(teamId, lid, actor) {
  const team = teamById(teamId);
  if (!team) throw new ValueError('团队不存在');
  if (!teamCanManage(team, actor)) throw new ValueError('只有团长或团队管理员可以添加题单');
  const row = db.prepare('SELECT * FROM problem_lists WHERE id=?').get(intOr(lid));
  if (!resourceVisible(actor, row, 'list')) throw new ValueError('题单不存在或你无权查看');
  try {
    db.prepare('INSERT OR IGNORE INTO team_lists(team_id,list_id,added_by) VALUES(?,?,?)')
      .run(intOr(teamId), row.id, intOr(actor?.uid));
  } catch (e) {
    if (String(e.message || '').includes('UNIQUE')) throw new ValueError('该题单已经在团队题单中');
    throw e;
  }
  return true;
}

export function removeTeamList(teamId, lid, actor) {
  const team = teamById(teamId);
  if (!team) throw new ValueError('团队不存在');
  if (!teamCanManage(team, actor)) throw new ValueError('只有团长或团队管理员可以移除题单');
  const info = db.prepare('DELETE FROM team_lists WHERE team_id=? AND list_id=?').run(intOr(teamId), intOr(lid));
  if (!info.changes) throw new ValueError('该题单不在团队题单中');
  return true;
}

export function listTeamContests(teamId, viewer) {
  const rows = db.prepare(`SELECT ct.*,tc.added_by,tc.added_at FROM team_contests tc
    JOIN contests ct ON ct.id=tc.contest_id WHERE tc.team_id=? ORDER BY tc.id DESC`).all(intOr(teamId));
  return rows.filter(r => resourceVisible(viewer, r, 'contest'))
    .map(r => ({ ...publicContest(r), added_by: r.added_by, added_at: r.added_at }));
}

export function addTeamContest(teamId, cid, actor) {
  const team = teamById(teamId);
  if (!team) throw new ValueError('团队不存在');
  if (!teamCanManage(team, actor)) throw new ValueError('只有团长或团队管理员可以添加比赛');
  const row = db.prepare('SELECT * FROM contests WHERE id=?').get(intOr(cid));
  if (!resourceVisible(actor, row, 'contest')) throw new ValueError('比赛不存在或你无权查看');
  try {
    db.prepare('INSERT OR IGNORE INTO team_contests(team_id,contest_id,added_by) VALUES(?,?,?)')
      .run(intOr(teamId), row.id, intOr(actor?.uid));
  } catch (e) {
    if (String(e.message || '').includes('UNIQUE')) throw new ValueError('该比赛已经在团队比赛中');
    throw e;
  }
  return true;
}

export function removeTeamContest(teamId, cid, actor) {
  const team = teamById(teamId);
  if (!team) throw new ValueError('团队不存在');
  if (!teamCanManage(team, actor)) throw new ValueError('只有团长或团队管理员可以移除比赛');
  const info = db.prepare('DELETE FROM team_contests WHERE team_id=? AND contest_id=?').run(intOr(teamId), intOr(cid));
  if (!info.changes) throw new ValueError('该比赛不在团队比赛中');
  return true;
}

export function teamContestPendingTicket(contestId) {
  return db.prepare(`SELECT id,status,created_at FROM tickets
    WHERE kind='contest' AND contest_id=? AND status IN ('open','processing')
    ORDER BY id DESC LIMIT 1`).get(intOr(contestId)) || null;
}

// A team contest can be promoted to a public contest through a ticket.
export function applyTeamContestPublic(teamId, contestId, actor) {
  const team = teamById(teamId);
  if (!team) throw new ValueError('团队不存在');
  if (!teamCanManage(team, actor)) throw new ValueError('只有团长或团队管理员可以申请公开团队比赛');
  const rel = db.prepare('SELECT 1 FROM team_contests WHERE team_id=? AND contest_id=?').get(intOr(teamId), intOr(contestId));
  const ct = db.prepare('SELECT * FROM contests WHERE id=?').get(intOr(contestId));
  if (!rel) throw new ValueError('该比赛不在团队比赛中');
  if (!resourceVisible(actor, ct, 'contest')) throw new ValueError('比赛不存在或你无权查看');
  if ((ct.domain || 'public') === 'public') throw new ValueError('该比赛已经是公开比赛');
  const pending = teamContestPendingTicket(contestId);
  if (pending) throw new ValueError(`已提交过公开申请（工单 #${pending.id}），请等待管理员处理`);
  const title = `申请将团队比赛《${ct.title || ('#' + ct.id)}》设为公开赛`;
  const content = `团队：${team.name}（团队 #${team.id}）\n\n比赛：#${ct.id}《${ct.title}》\n\n希望将该团队比赛设为公开赛，进入公开比赛列表。`;
  const info = db.prepare(`INSERT INTO tickets(uid,username,kind,contest_id,title,content,status,created_at,updated_at)
    VALUES(?,?, 'contest',?,?,?,'open',?,?)`).run(actor.uid, actor.username, ct.id, title, content, nowStr(), nowStr());
  notify(team.owner_uid, 'ticket', '团队比赛公开申请已提交', title, `/ticket/${info.lastInsertRowid}`, actor.uid, actor.username);
  return Number(info.lastInsertRowid);
}
