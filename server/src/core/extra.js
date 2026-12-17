import fs from 'node:fs';
import { difficultyLevelOf, normalizeDifficulty } from '../difficulty.js';
import path from 'node:path';
import { db } from '../db.js';
import { USERS_DIR } from '../config.js';
import { nowStr, intOr, ValueError, verifyPassword } from '../util.js';
import { userRow, hasPerm, manageGuard, notify, permMask, isSuperUser, canManage, setPermMask, isPrivateIp } from '../auth.js';
import { PERM_BITS, ALL_PERM_MASK } from '../permissions.js';
import { validateUsername, validatePassword, banUser, muteUser, normalizeUserTag } from './users.js';
import { createTicket } from './content.js';
import { assertNoSensitive } from './sensitive.js';

const USERNAME_COOLDOWN_DAYS = 30;

// ---------- Users: quotas, rename, deactivation, penalties, bulk UID ----------
export function quotaCheck(uid, kind) {
  const u = userRow(uid);
  if (!u) return [false, '用户不存在'];
  if (isSuperUser(u) || hasPerm(u, kind)) return [true, '管理权限无限制'];
  if (kind === 'problem') {
    const n = db.prepare('SELECT COUNT(*) n FROM problems WHERE owner_uid=?').get(uid).n;
    return [n < 50, `普通用户最多创建 50 道题目（当前 ${n} 道）`];
  }
  if (kind === 'contest') return [true, '创建比赛数量不限制'];
  return [false, '未知类型'];
}

export function renameCooldown(uid) {
  const u = userRow(uid);
  if (!u) return [false, 0, ''];
  const last = String(u.username_changed_at || '');
  if (!last) return [true, 0, ''];
  const dt = new Date(last.replace(' ', 'T'));
  if (Number.isNaN(dt.getTime())) return [true, 0, last];
  const left = USERNAME_COOLDOWN_DAYS * 86400000 - (Date.now() - dt.getTime());
  if (left <= 0) return [true, 0, last];
  return [false, Math.max(1, Math.ceil(left / 86400000)), last];
}

const DENORM_TABLES = [
  ['submissions', 'uid', 'username'], ['articles', 'uid', 'username'],
  ['discussions', 'uid', 'username'], ['discussion_replies', 'uid', 'username'],
  ['tickets', 'uid', 'username'], ['ticket_replies', 'uid', 'username'],
  ['vp_sessions', 'uid', 'username'], ['rating_history', 'uid', 'username'],
];

export function adminRenameUser(actorUid, uid, newUsername, loose = true) {
  uid = intOr(uid);
  const u = userRow(uid);
  if (!u) return [false, '用户不存在'];
  if (uid === 1) return [false, '超级管理员账号不可改名'];
  if (actorUid && !isSuperUser({ uid: actorUid, is_admin: actorUid === 1 ? 1 : userRow(actorUid)?.is_admin })) {
    const [ok, msg] = manageGuard(actorUid, uid, '该用户');
    if (!ok) return [false, msg];
  }
  const name = loose ? String(newUsername || '').trim().slice(0, 24) : validateUsername(newUsername);
  if (!name || name === u.username) return [false, '新用户名无效或与旧名相同'];
  try { assertNoSensitive(actorUid ? userRow(actorUid) : null, name); }
  catch (e) { return [false, e.message]; }
  if (userRowByNameSafe(name)) return [false, '用户名已被占用'];
  const old = u.username;
  const renames = [
    ['problem_lists', 'owner_uid', 'owner_name'],
    ['hacks', 'hacker_uid', 'hacker_name'],
    ['notifications', 'actor_uid', 'actor_name'],
    ...DENORM_TABLES,
  ];
  db.transaction(() => {
    db.prepare('UPDATE users SET username=? WHERE uid=?').run(name, uid);
    for (const [table, uidCol, nameCol] of renames) {
      try { db.prepare(`UPDATE ${table} SET ${nameCol}=? WHERE ${uidCol}=?`).run(name, uid); } catch { /* table may not exist */ }
    }
  })();
  const oldDir = path.join(USERS_DIR, `${uid}_${String(old).replace(/[\\/:*?"<>|]/g, '_')}`);
  const newDir = path.join(USERS_DIR, `${uid}_${name.replace(/[\\/:*?"<>|]/g, '_')}`);
  try { if (oldDir !== newDir && fs.existsSync(oldDir)) fs.renameSync(oldDir, newDir); } catch { /* keep the old directory when it is in use */ }
  return [true, `用户名已改为 ${name}`];
}

function userRowByNameSafe(name) {
  return db.prepare('SELECT uid FROM users WHERE username=?').get(String(name || ''));
}

export function renameSelf(uid, newUsername, password) {
  const u = userRow(uid);
  if (!u) return [false, '用户不存在'];
  if (Number(u.uid) === 1) return [false, '超级管理员账号不可改名'];
  if (!verifyPassword(password || '', u.salt, u.password_hash)) return [false, '当前密码不正确'];
  const [ok, days, last] = renameCooldown(uid);
  if (!ok) return [false, `你在 ${String(last).slice(0, 10)} 改过用户名，${days} 天后才能再次修改`];
  const [good, msg] = adminRenameUser(uid, uid, newUsername, false);
  if (!good) return [false, msg];
  db.prepare('UPDATE users SET username_changed_at=? WHERE uid=?').run(nowStr(), uid);
  return [true, msg];
}

export function deactivate(uid, confirmName) {
  const u = userRow(uid);
  if (!u) return [false, '用户不存在'];
  if (Number(u.uid) === 1 || u.is_admin) return [false, '管理员账号不可注销'];
  if (String(confirmName || '').trim() !== u.username) return [false, '用户名不匹配'];
  const dup = db.prepare("SELECT id FROM tickets WHERE uid=? AND kind='deactivate' AND status NOT IN ('done','closed','rejected')").get(uid);
  if (dup) return [true, dup.id];
  return createTicket(uid, u.username, {
    kind: 'deactivate', title: `申请注销账号 · UID ${uid}`,
    content: '本人申请注销账号，请管理员处理。',
  });
}

export function punishments(uid, limit = 20) {
  return db.prepare('SELECT * FROM punishments WHERE uid=? ORDER BY id DESC LIMIT ?').all(intOr(uid), Math.min(100, Math.max(1, intOr(limit, 20))));
}

export function usersWithIp() {
  return db.prepare("SELECT uid,username,last_ip,last_ip_lan,last_login_at FROM users WHERE COALESCE(last_ip,'')<>'' ORDER BY uid").all();
}

// 按最后一次登录 IP 聚合账号（v2 的「登录 IP」页）：同 IP 多账号便于发现小号。
// 内网地址单独标记，避免因为一个出口 IP 和某人相同就一封一片。
export function ipStats(limit = 300) {
  const rows = db.prepare(`SELECT last_ip AS ip, COUNT(*) AS n,
      GROUP_CONCAT(username, ' / ') AS names, GROUP_CONCAT(uid) AS uids,
      MAX(last_login_at) AS last_at, MAX(COALESCE(last_ip_lan,0)) AS lan
    FROM users WHERE COALESCE(last_ip,'')<>'' GROUP BY last_ip
    ORDER BY n DESC, last_at DESC LIMIT ?`).all(Math.min(1000, Math.max(1, intOr(limit, 300))));
  return rows.map(r => ({
    ...r,
    uids: String(r.uids || '').split(',').map(x => Number(x)).filter(n => n > 0),
    lan: !!r.lan || isPrivateIp(r.ip),
  }));
}

export function parseUidSpec(spec) {
  const s = String(spec || '').trim();
  const m = /^(\d+)\s*(?:[-~,]\s*(\d+))?$/.exec(s);
  if (!m) return null;
  const a = parseInt(m[1], 10); const b = m[2] ? parseInt(m[2], 10) : a;
  return b >= a && a > 0 ? [a, b] : null;
}

export function uidBulk(action, spec, actorUid, reason = '', confirm = '') {
  action = ({ '封禁': 'ban', '解封': 'unban', '删除': 'delete' })[action] || action;
  if (!['ban', 'unban', 'delete'].includes(action)) return [false, '未知的操作类型'];
  const rng = parseUidSpec(spec);
  if (!rng) return [false, 'UID 格式不对，示例：12 或 20-40'];
  let [a, b] = rng;
  if (a <= 1 && b >= 1) { if (a === b) return [false, '超级管理员 UID 1 不能被操作']; a = 2; }
  const guard = manageGuard(actorUid, 0, '该用户');
  if (!guard[0]) return guard;
  if (action === 'ban') {
    db.prepare('INSERT INTO uid_bans(start_uid,end_uid,reason,by_uid,created_at) VALUES(?,?,?,?,?)').run(a, b, String(reason).slice(0, 500), actorUid, nowStr());
    db.prepare('UPDATE users SET is_banned=1,banned_at=? WHERE uid BETWEEN ? AND ? AND uid<>1').run(nowStr(), a, b);
    return [true, `已封禁 UID ${a}~${b}`];
  }
  if (action === 'unban') {
    const rows = db.prepare('SELECT uid FROM users WHERE uid BETWEEN ? AND ? AND is_banned=1').all(a, b);
    let n = 0;
    for (const r of rows) {
      if (r.uid === 1) continue;
      const [ok] = banUser(actorUid, r.uid, false);
      if (ok) n++;
    }
    db.prepare('DELETE FROM uid_bans WHERE start_uid<=? AND end_uid>=?').run(b, a);
    return [true, `已解封 ${n} 个账号`];
  }
  if (String(confirm).trim() !== '删除') return [false, '彻底删除需要输入确认口令「删除」'];
  const uids = db.prepare('SELECT uid FROM users WHERE uid BETWEEN ? AND ? AND uid<>1 ORDER BY uid').all(a, b).map(r => r.uid);
  if (!uids.length) return [false, `UID ${a}~${b} 内没有可删除的账号`];
  if (uids.length > 200) return [false, `一次最多删除 200 个账号，请缩小范围`];
  let done = 0;
  for (const uid of uids) {
    const [ok] = manageGuard(actorUid, uid, '该用户');
    if (!ok) continue;
    purgeUser(uid);
    done++;
  }
  return [true, `已彻底删除 ${done} 个账号`];
}

export function purgeUser(uid) {
  const tables = ['notifications', 'submissions', 'private_messages', 'user_blocks', 'problems',
    'articles', 'discussions', 'discussion_replies', 'tickets', 'ticket_replies', 'problem_lists',
    'vp_sessions', 'rating_history', 'sessions', 'punishments'];
  db.transaction(() => {
    for (const t of tables) {
      try { db.prepare(`DELETE FROM ${t} WHERE uid=?`).run(uid); } catch { /* no uid column */ }
    }
    try { db.prepare('DELETE FROM problem_list_items WHERE list_id NOT IN (SELECT id FROM problem_lists)').run(); } catch { /* ignore */ }
    db.prepare('DELETE FROM users WHERE uid=?').run(uid);
  })();
  return true;
}

// ---------- Guzhi / Rating ----------
function diffIndex(d) { return difficultyLevelOf(d); }
function daysSince(s) {
  if (!s) return 0;
  const d = new Date(String(s).replace(' ', 'T'));
  return Number.isNaN(d.getTime()) ? 0 : Math.max(0, (Date.now() - d.getTime()) / 86400000);
}
function decay(value, last, floor = 0.6, halfDays = 180) {
  if (!last || !value) return value;
  const d = daysSince(last);
  if (d <= 30) return value;
  return Math.max(0, Math.round(value * Math.max(floor, Math.pow(0.5, (d - 30) / halfDays))));
}
export function guzhiLevel(total) {
  const levels = [[0, '灰名', 'gz-gray'], [100, '蓝名', 'gz-blue'], [120, '绿名', 'gz-green'], [170, '橙名', 'gz-orange'], [230, '红名', 'gz-red']];
  let cur = levels[0];
  for (const lv of levels) if (total >= lv[0]) cur = lv;
  return { name: cur[1], class: cur[2], min: cur[0] };
}

export function calcGuzhi(uid, save = true) {
  const u = userRow(uid);
  if (!u) return null;
  let credit = 0;
  if (!u.is_banned) {
    const nSub = db.prepare('SELECT COUNT(*) n FROM submissions WHERE uid=?').get(uid).n;
    credit = 50 + (nSub > 0 && daysSince(u.created_at) >= 3 ? 50 : 0);
    if (u.is_muted || u.muted_at) {
      let penalty = 50;
      if (u.muted_at) {
        const d = Math.min(daysSince(u.muted_at), 365);
        penalty -= 50 * (0.5 * Math.min(d, 90) / 90 + 0.43 * Math.max(0, d - 90) / 275);
      }
      credit = Math.max(0, Math.round(credit - penalty));
    }
    credit = Math.max(0, Math.round(credit * Math.max(0, Math.min(100, intOr(u.credit, 100))) / 100));
  }
  if (u.is_cheater) credit = 0;
  const sol = db.prepare("SELECT COUNT(*) n FROM articles WHERE uid=? AND category='solution' AND COALESCE(audit_status,'approved')='approved'").get(uid).n;
  const arts = db.prepare("SELECT COUNT(*) n FROM articles WHERE uid=? AND category!='solution'").get(uid).n;
  const posts = db.prepare('SELECT COUNT(*) n FROM discussions WHERE uid=?').get(uid).n;
  const replies = db.prepare('SELECT COUNT(*) n FROM discussion_replies WHERE uid=?').get(uid).n;
  const pubCt = db.prepare("SELECT COUNT(*) n FROM contests WHERE owner_uid=? AND domain='public'").get(uid).n;
  const lastContrib = db.prepare(`SELECT MAX(d) d FROM (
    SELECT MAX(created_at) d FROM articles WHERE uid=? UNION ALL
    SELECT MAX(created_at) d FROM discussions WHERE uid=? UNION ALL
    SELECT MAX(created_at) d FROM contests WHERE owner_uid=?)`).get(uid, uid, uid).d;
  const community = decay(Math.min(100, Math.round(18 * sol + 6 * arts + 1.5 * posts + 0.5 * replies + 12 * pubCt)), lastContrib);
  const hs = db.prepare('SELECT rank,created_at FROM rating_history WHERE uid=?').all(uid);
  const contest = decay(Math.min(100, hs.reduce((s, h) => s + Math.max(1, 30 - 5 * (intOr(h.rank, 1) - 1)), 0)),
    hs.map(h => h.created_at).sort().pop() || '', 0.5, 150);
  const ac = db.prepare(`SELECT DISTINCT p.id,p.difficulty FROM submissions s JOIN problems p ON s.problem_id=p.id
    WHERE s.uid=? AND s.status='AC' AND COALESCE(p.domain,'public')='public'`).all(uid);
  const weight = ac.reduce((s, r) => s + 1 + diffIndex(r.difficulty), 0);
  const lastAc = db.prepare("SELECT MAX(created_at) d FROM submissions WHERE uid=? AND status='AC'").get(uid).d;
  const practice = decay(Math.min(100, Math.round(22 * Math.sqrt(weight))), lastAc);
  const views = db.prepare('SELECT COALESCE(SUM(views),0) n FROM articles WHERE uid=?').get(uid).n;
  const top3 = db.prepare('SELECT COUNT(*) n FROM rating_history WHERE uid=? AND rank<=3').get(uid).n;
  const achievement = Math.min(100, Math.round(8 * ac.filter(r => diffIndex(r.difficulty) >= 6).length + Math.min(40, Math.floor(views / 10)) + 10 * top3 + Math.max(0, (intOr(u.rating_max, 1500) - 1500) / 20)));
  const items = { credit, community, contest, practice, achievement: Math.max(0, achievement) };
  for (const k of Object.keys(items)) items[k] = Math.max(0, Math.min(100, Math.round(items[k])));
  const total = Object.values(items).reduce((a, b) => a + b, 0);
  const detail = { uid, items, total, level: guzhiLevel(total), updated_at: nowStr() };
  if (save) db.prepare('UPDATE users SET guzhi=?,guzhi_detail=?,guzhi_updated=? WHERE uid=?').run(total, JSON.stringify(detail), detail.updated_at, uid);
  return detail;
}

export function ensureGuzhi(uid, force = false) {
  const u = userRow(uid);
  if (!u) return null;
  if (!force && u.guzhi_updated && daysSince(u.guzhi_updated) < 7) {
    try { return JSON.parse(u.guzhi_detail); } catch { /* recalculate */ }
  }
  return calcGuzhi(uid, true);
}

let guzhiRefreshTs = 0;
export function guzhiRank(limit = 100) {
  if (Date.now() - guzhiRefreshTs > 3600000) {
    for (const u of db.prepare('SELECT uid FROM users').all()) {
      try { calcGuzhi(u.uid, true); } catch { /* ignore */ }
    }
    guzhiRefreshTs = Date.now();
  }
  return db.prepare('SELECT uid,username,nickname,guzhi,guzhi_detail,guzhi_updated FROM users WHERE is_banned=0 ORDER BY guzhi DESC,uid LIMIT ?').all(Math.min(200, Math.max(1, intOr(limit, 100))))
    .map(u => {
      let detail = null;
      try { detail = JSON.parse(u.guzhi_detail || 'null'); } catch { /* ignore */ }
      return { ...u, guzhi_detail: detail, level: guzhiLevel(intOr(u.guzhi)) };
    });
}

export function ratingHistory(uid, limit = 200) {
  return db.prepare('SELECT * FROM rating_history WHERE uid=? ORDER BY id DESC LIMIT ?').all(intOr(uid), Math.min(500, Math.max(1, intOr(limit, 200))));
}

// 个人主页「练习」：近 180 天每日 AC 数与已通过题目（后者仅本人 / 有管理权限者可见）。
export function userPracticeStats(uid, { days = 180, includePassed = false } = {}) {
  uid = intOr(uid);
  if (!userRow(uid)) throw new ValueError('用户不存在');
  const n = Math.min(366, Math.max(1, intOr(days, 180)));
  const fmt = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const start = new Date();
  start.setHours(0, 0, 0, 0);
  start.setDate(start.getDate() - (n - 1));
  const since = fmt(start);
  const dailyRows = db.prepare(`SELECT substr(created_at,1,10) d, COUNT(*) n FROM submissions
    WHERE uid=? AND status='AC' AND substr(created_at,1,10)>=? GROUP BY d`).all(uid, since);
  const map = new Map(dailyRows.map(r => [r.d, r.n]));
  const daily = [];
  for (let i = 0; i < n; i++) {
    const d = new Date(start.getFullYear(), start.getMonth(), start.getDate() + i);
    const key = fmt(d);
    daily.push({ date: key, count: map.get(key) || 0 });
  }
  let passed = null;
  if (includePassed) {
    passed = db.prepare(`SELECT DISTINCT p.id,p.title,p.difficulty FROM submissions s
      JOIN problems p ON s.problem_id=p.id WHERE s.uid=? AND s.status='AC' ORDER BY p.id`).all(uid)
      .map(p => ({ ...p, difficulty: normalizeDifficulty(p.difficulty) }))
      .sort((a, b) => difficultyLevelOf(a.difficulty) - difficultyLevelOf(b.difficulty) || a.id - b.id);
  }
  return { daily, passed, days: n, total_ac: daily.reduce((a, b) => a + b.count, 0) };
}

export { contestSolutionBlock } from './contestHide.js';

export function resetVp(ct, user) {
  db.prepare("UPDATE vp_sessions SET status='stopped' WHERE contest_id=? AND uid=? AND status='running'").run(ct.id, user.uid);
  db.prepare('UPDATE submissions SET vp=0 WHERE contest_id=? AND uid=?').run(ct.id, user.uid);
  return true;
}

// ---------- Ticket approval ----------
export function approvePermTicket(tid, actor) {
  const t = db.prepare('SELECT * FROM tickets WHERE id=?').get(intOr(tid));
  if (!t || t.kind !== 'permission') return [false, '工单不存在或不是权限变更工单'];
  if (Number(actor.uid) === Number(t.uid)) return [false, '不能审批自己提交的权限变更工单'];
  if (!['open', 'processing'].includes(t.status)) return [false, '该工单已经处理完毕'];
  const target = userRow(t.uid);
  if (!target) return [false, '申请人不存在'];
  let items = [];
  try { items = JSON.parse(t.perm_items || '[]'); } catch { /* ignore */ }
  if (!items.length) return [false, '工单未指定有效的权限项'];
  const done = [], fails = [];
  const chain = isSuperUser(actor) || canManage(actor, t.uid);
  for (const it of items) {
    const key = String(it.target || '');
    const action = String(it.action || 'grant');
    if (!chain) { fails.push('管理链限制'); break; }
    if (key === 'mute') {
      if (action === 'revoke' || action === 'unmute') {
        muteUser(actor.uid, t.uid, 0, '');
        done.push('已解除禁言');
      } else {
        muteUser(actor.uid, t.uid, Math.max(0, Math.min(30, intOr(t.mute_days, 7))), `本人申请禁言（工单 #${tid}）`);
        done.push('已按本人申请禁言');
      }
      continue;
    }
    if (!(key in PERM_BITS)) { fails.push(`未知权限项 ${key}`); continue; }
    if ((PERM_BITS[key] & (PERM_BITS.backup | PERM_BITS.grant | PERM_BITS.senior)) && !isSuperUser(actor)) {
      fails.push('该项权限只有超级管理员可以授予或撤销'); continue;
    }
    if (!isSuperUser(actor) && !hasPerm(actor, 'grant') && !hasPerm(actor, key)) {
      fails.push('你没有授予/解除该项权限的资格'); continue;
    }
    let mask = permMask(userRow(t.uid));
    mask = action === 'grant' ? (mask | PERM_BITS[key]) : (mask & ~PERM_BITS[key]);
    const [ok, msg] = setPermMask(t.uid, mask, actor.uid);
    if (!ok) { fails.push(msg); continue; }
    done.push(`已${action === 'grant' ? '授予' : '解除'}「${key}」权限`);
    notify(t.uid, 'system', `权限变更：${key} 已${action === 'grant' ? '授予' : '解除'}`, `处理人：${actor.username}`, `/ticket/${tid}`, actor.uid, actor.username);
  }
  if (!done.length) return [false, fails.join('；') || '没有可执行的申请项'];
  const msg = done.join('；') + '。' + (fails.length ? ' 未执行：' + fails.join('；') : '');
  db.prepare('INSERT INTO ticket_replies(ticket_id,uid,username,is_admin,content,created_at) VALUES(?,?,?,1,?,?)').run(tid, actor.uid, actor.username, msg, nowStr());
  db.prepare("UPDATE tickets SET status=?,updated_at=? WHERE id=?").run(fails.length ? 'processing' : 'done', nowStr(), tid);
  return [true, msg];
}

export function approveTagTicket(tid, actor) {
  const t = db.prepare('SELECT * FROM tickets WHERE id=?').get(intOr(tid));
  if (!t || t.kind !== 'tag') return [false, '工单不存在或不是标签申请工单'];
  if (Number(actor.uid) === Number(t.uid)) return [false, '不能审批自己提交的标签申请工单'];
  if (!['open', 'processing'].includes(t.status)) return [false, '该工单已经处理完毕'];
  if (!(isSuperUser(actor) || hasPerm(actor, 'ticket') || hasPerm(actor, 'grant'))) return [false, '没有权限审批标签申请'];
  let tag = '';
  try { tag = normalizeUserTag(t.tag_item || ''); } catch { /* invalid stored tag */ }
  if (!tag) return [false, '工单未填写有效的标签'];
  const target = userRow(t.uid);
  if (!target) return [false, '申请人不存在'];
  db.prepare('UPDATE users SET tag=? WHERE uid=?').run(tag, t.uid);
  const msg = `已通过标签申请，专属标签「${tag}」已生效。`;
  db.prepare('INSERT INTO ticket_replies(ticket_id,uid,username,is_admin,content,created_at) VALUES(?,?,?,1,?,?)').run(tid, actor.uid, actor.username, msg, nowStr());
  db.prepare("UPDATE tickets SET status='done',updated_at=? WHERE id=?").run(nowStr(), tid);
  notify(t.uid, 'system', '标签申请已通过', `你的专属标签「${tag}」已生效`, `/ticket/${tid}`, actor.uid, actor.username);
  return [true, msg];
}

export function approvePublishTicket(tid, actor) {
  const t = db.prepare('SELECT * FROM tickets WHERE id=?').get(intOr(tid));
  if (!t || t.kind !== 'publish') return [false, '工单不存在或不是「申请进入主题库」工单'];
  if (!['open', 'processing'].includes(t.status)) return [false, '该工单已经处理完毕'];
  const pid = intOr(t.problem_id);
  const p = db.prepare('SELECT * FROM problems WHERE id=?').get(pid);
  if (!p) return [false, '相关题目不存在'];
  if (!(isSuperUser(actor) || hasPerm(actor, 'problem') || Number(actor.uid) === Number(p.owner_uid))) return [false, '没有权限操作该题'];
  db.prepare("UPDATE problems SET domain='public' WHERE id=?").run(pid);
  const msg = `已通过申请，题目 #${pid} 已进入主题库。`;
  db.prepare('INSERT INTO ticket_replies(ticket_id,uid,username,is_admin,content,created_at) VALUES(?,?,?,1,?,?)').run(tid, actor.uid, actor.username, msg, nowStr());
  db.prepare("UPDATE tickets SET status='done',updated_at=? WHERE id=?").run(nowStr(), tid);
  return [true, msg];
}

// ---------- Problem set items ----------
export function updateProblemList(actor, id, patch) {
  const l = db.prepare('SELECT * FROM problem_lists WHERE id=?').get(intOr(id));
  if (!l) throw new ValueError('题单不存在');
  if (Number(l.owner_uid) !== Number(actor.uid) && !hasPerm(actor, 'problem') && !isSuperUser(actor)) throw new ValueError('没有权限');
  assertNoSensitive(actor, patch.title ?? l.title, patch.description ?? l.description);
  db.prepare('UPDATE problem_lists SET title=?,description=?,domain=?,updated_at=? WHERE id=?')
    .run(String(patch.title ?? l.title).trim().slice(0, 200) || l.title, String(patch.description ?? l.description).slice(0, 5000),
      patch.domain === 'private' ? 'private' : 'public', nowStr(), l.id);
  return true;
}

export function deleteProblemList(actor, id) {
  const l = db.prepare('SELECT * FROM problem_lists WHERE id=?').get(intOr(id));
  if (!l) throw new ValueError('题单不存在');
  if (Number(l.owner_uid) !== Number(actor.uid) && !hasPerm(actor, 'problem') && !isSuperUser(actor)) throw new ValueError('没有权限');
  db.transaction(() => {
    db.prepare('DELETE FROM problem_list_items WHERE list_id=?').run(l.id);
    db.prepare('DELETE FROM problem_lists WHERE id=?').run(l.id);
  })();
  return true;
}

export function addListItem(actor, id, pid, note = '') {
  const l = db.prepare('SELECT * FROM problem_lists WHERE id=?').get(intOr(id));
  if (!l) throw new ValueError('题单不存在');
  if (Number(l.owner_uid) !== Number(actor.uid) && !hasPerm(actor, 'problem') && !isSuperUser(actor)) throw new ValueError('没有权限');
  const pidN = intOr(pid);
  if (!db.prepare('SELECT 1 FROM problems WHERE id=?').get(pidN)) throw new ValueError('题目不存在');
  assertNoSensitive(actor, note);
  const max = db.prepare('SELECT COALESCE(MAX(sort_order),0) n FROM problem_list_items WHERE list_id=?').get(l.id).n;
  db.prepare('INSERT OR IGNORE INTO problem_list_items(list_id,problem_id,note,sort_order) VALUES(?,?,?,?)').run(l.id, pidN, String(note).slice(0, 500), max + 1);
  return true;
}

export function removeListItem(actor, id, pid) {
  const l = db.prepare('SELECT * FROM problem_lists WHERE id=?').get(intOr(id));
  if (!l) throw new ValueError('题单不存在');
  if (Number(l.owner_uid) !== Number(actor.uid) && !hasPerm(actor, 'problem') && !isSuperUser(actor)) throw new ValueError('没有权限');
  db.prepare('DELETE FROM problem_list_items WHERE list_id=? AND problem_id=?').run(l.id, intOr(pid));
  return true;
}

// Rewrite sort_order for a list's items in the given id order (only its own problems).
export function reorderListItems(actor, id, ids = []) {
  const l = db.prepare('SELECT * FROM problem_lists WHERE id=?').get(intOr(id));
  if (!l) throw new ValueError('题单不存在');
  if (Number(l.owner_uid) !== Number(actor.uid) && !hasPerm(actor, 'problem') && !isSuperUser(actor)) throw new ValueError('没有权限');
  const own = new Set(db.prepare('SELECT problem_id FROM problem_list_items WHERE list_id=?').all(l.id).map(r => r.problem_id));
  const order = (Array.isArray(ids) ? ids : []).map(intOr).filter(pid => own.has(pid));
  const upd = db.prepare('UPDATE problem_list_items SET sort_order=? WHERE list_id=? AND problem_id=?');
  db.transaction(() => {
    order.forEach((pid, i) => upd.run(i + 1, l.id, pid));
    db.prepare('UPDATE problem_lists SET updated_at=? WHERE id=?').run(nowStr(), l.id);
  })();
  return true;
}

export function userAcPids(uid) {
  return db.prepare("SELECT DISTINCT problem_id FROM submissions WHERE uid=? AND status='AC'").all(uid).map(r => r.problem_id);
}
export function userTriedPids(uid) {
  return db.prepare('SELECT DISTINCT problem_id FROM submissions WHERE uid=?').all(uid).map(r => r.problem_id);
}
