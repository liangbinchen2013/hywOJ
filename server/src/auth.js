import { db } from './db.js';
import { randomToken, parseCookies, isLanIp, nowStr as nowLocal } from './util.js';
import { SESSION_COOKIE_MAX_AGE } from './config.js';
import {
  PERMISSIONS, PERM_BITS, ALL_PERM_MASK, GRANTABLE_MASK, SUPER_ONLY_MASK,
  LEGACY_COLUMNS, isSuperUser, effectiveMask, hasBit, popcount, permsObject,
} from './permissions.js';

export {
  PERMISSIONS, PERM_BITS, ALL_PERM_MASK, GRANTABLE_MASK, SUPER_ONLY_MASK, isSuperUser,
};
export const SUPER_ONLY_PERMS = ['superadmin', 'backup', 'grant', 'senior'];
export const PERM_KEYS = PERMISSIONS.map(p => p.key);

export function userRow(uid) {
  const n = Number(uid) || 0;
  if (n <= 0) return null;
  return db.prepare('SELECT * FROM users WHERE uid=?').get(n) || null;
}

export function getUserByName(name) {
  return db.prepare('SELECT * FROM users WHERE username=?').get(String(name || '')) || null;
}

export function permMask(user) { return effectiveMask(user); }

export function hasPerm(user, perm) {
  if (!user) return false;
  if (isSuperUser(user)) return true;
  const key = perm === 'user' ? 'ticket' : perm;
  if (hasBit(user, key)) return true;
  // Legacy rule: a senior admin can rejudge if they hold problem, contest, or rejudge permission
  if (key === 'rejudge' && hasBit(user, 'senior') &&
      (hasBit(user, 'problem') || hasBit(user, 'contest') || hasBit(user, 'rejudge'))) return true;
  return false;
}

export function isSenior(user) { return hasBit(user, 'senior'); }

export function hasAnyPerm(user) {
  return (permMask(user) & GRANTABLE_MASK) !== 0;
}

export function userLevel(user) {
  if (!user) return 'user';
  if (isSuperUser(user)) return 'super';
  if (isSenior(user)) return 'senior';
  return hasAnyPerm(user) ? 'admin' : 'user';
}

// 用户名颜色统一按「估值（咕值）」渲染（洛谷风格）：
// 灰 0~99 / 蓝 100~119 / 绿 120~169 / 橙 170~229 / 红 230+；
// 作弊者固定棕名，管理员（超管/高管/任一管理权限）固定紫名。
export function guzhiColorClass(guzhi) {
  const n = Number(guzhi) || 0;
  if (n >= 230) return 'red';
  if (n >= 170) return 'orange';
  if (n >= 120) return 'green';
  if (n >= 100) return 'blue';
  return 'gray';
}

// 「藏紫」：管理员可开启 hide_purple，隐藏紫名与专属标签，改按估值颜色渲染。
export function userNameClass(user) {
  if (!user) return 'gray';
  if (user.is_cheater) return 'brown';
  if (userLevel(user) !== 'user' && !Number(user.hide_purple || 0)) return 'purple';
  return guzhiColorClass(user.guzhi);
}

export function userTag(user) {
  if (!user) return '';
  // 标签对所有拥有它的用户展示；「藏紫」只隐藏紫色管理身份与紫名，不隐藏标签，
  // 标签颜色由 user.name_class 决定（藏紫后自然跟随估值颜色）。
  return user.tag || '';
}

export function permCount(user) { return popcount(permMask(user) & GRANTABLE_MASK); }

export function getPermInfo(user) {
  const mask = permMask(user);
  const stored_mask = (Number(user?.perm_mask) || 0) & ALL_PERM_MASK;
  return {
    uid: Number(user?.uid) || 0, mask, stored_mask,
    perms: permsObject(mask), names: PERMISSIONS.filter(p => mask & p.bit).map(p => p.key),
    level: userLevel(user), superuser: isSuperUser(user),
  };
}

export function manageRank(user) {
  if (!user) return [-1, 0];
  if (isSuperUser(user)) return [99, 9];
  return [permCount(user), isSenior(user) ? 1 : 0];
}

export function manageRankOf(uid) {
  const u = userRow(uid);
  return u ? manageRank(u) : null;
}

export function rankGreater(a, b) {
  if (!a || !b) return false;
  if (a[0] !== b[0]) return a[0] > b[0];
  return a[1] > b[1];
}

export function canManage(actor, targetUid) {
  if (!actor) return false;
  const auid = Number(actor.uid) || 0; const tuid = Number(targetUid) || 0;
  if (auid <= 0 || tuid <= 0 || auid === tuid || tuid === 1) return false;
  const tr = manageRankOf(tuid);
  return tr ? rankGreater(manageRank(actor), tr) : false;
}

export function manageGuard(actorUid, targetUid, what = '该用户') {
  const a = Number(actorUid) || 0;
  if (!a || a === 1) return [true, ''];
  const actor = userRow(a);
  if (!actor) return [false, '操作者账号不存在'];
  if (canManage(actor, targetUid)) return [true, ''];
  return [false, `管理链限制：你只能管理比自己级别低的人，无法操作${what}（UID ${targetUid}）`];
}

// Write the permission mask: sync legacy columns; superadmin-only bits are silently kept for non-superadmins.
export function setPermMask(uid, input, actorUid = 1) {
  const target = userRow(uid);
  if (!target) return [false, '用户不存在'];
  if (Number(target.uid) === 1) return [false, '超级管理员权限不可修改'];
  const actor = userRow(actorUid) || (Number(actorUid) === 1 ? { uid: 1, is_admin: 1 } : null);
  if (!actor) return [false, '操作者账号不存在'];
  if (!isSuperUser(actor)) {
    const [ok, msg] = manageGuard(actorUid, uid, '该用户');
    if (!ok) return [false, msg];
    if (!hasPerm(actor, 'grant')) return [false, '只有拥有「分配权限」的管理员可以调整权限'];
  }
  const current = effectiveMask(target);
  let mask = Number(input) & ALL_PERM_MASK;
  if (!isSuperUser(actor)) mask = (mask & ~SUPER_ONLY_MASK) | (current & SUPER_ONLY_MASK);
  const sets = ['perm_mask=?'];
  const vals = [mask];
  for (const [key, col] of Object.entries(LEGACY_COLUMNS)) {
    sets.push(`${col}=?`);
    vals.push((mask & PERM_BITS[key]) ? 1 : 0);
  }
  sets.push('is_senior=?');
  vals.push((mask & PERM_BITS.senior) ? 1 : 0);
  db.prepare(`UPDATE users SET ${sets.join(',')} WHERE uid=?`).run(...vals, Number(uid));
  return [true, ''];
}

export function currentUser(req) {
  const cookies = parseCookies(req.headers.cookie);
  const token = cookies.oj_token || '';
  if (!token) return null;
  const row = db.prepare(`SELECT u.* FROM sessions s JOIN users u ON u.uid=s.uid WHERE s.token=?`).get(token);
  if (!row) return null;
  const exp = row.expires_at;
  if (exp && new Date(String(exp).replace(' ', 'T')).getTime() < Date.now()) {
    db.prepare('DELETE FROM sessions WHERE token=?').run(token);
    return null;
  }
  return row;
}

export function createSession(uid) {
  const token = randomToken();
  const created = nowLocal();
  const expires = new Date(Date.now() + SESSION_COOKIE_MAX_AGE * 1000);
  const expStr = expires.getFullYear() + '-' + String(expires.getMonth() + 1).padStart(2, '0') + '-' +
    String(expires.getDate()).padStart(2, '0') + ' ' + String(expires.getHours()).padStart(2, '0') + ':' +
    String(expires.getMinutes()).padStart(2, '0') + ':' + String(expires.getSeconds()).padStart(2, '0');
  db.prepare('INSERT INTO sessions(token,uid,created_at,expires_at) VALUES(?,?,?,?)').run(token, uid, created, expStr);
  return token;
}

export function deleteSession(token) {
  if (token) db.prepare('DELETE FROM sessions WHERE token=?').run(token);
}

export function cookieHeader(token, clear = false, secure = false) {
  if (clear) return 'oj_token=; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Path=/; HttpOnly; SameSite=Lax';
  return `oj_token=${token}; Max-Age=${SESSION_COOKIE_MAX_AGE}; Path=/; HttpOnly; SameSite=Lax${secure ? '; Secure' : ''}`;
}

function normalizeIp(ip) {
  let s = String(ip || '').trim();
  if (!s) return '';
  if (s.startsWith('::ffff:')) s = s.slice(7);
  return s;
}

function ipv4ToInt(ip) {
  const parts = String(ip).split('.').map(n => Number(n));
  if (parts.length !== 4 || parts.some(n => !Number.isInteger(n) || n < 0 || n > 255)) return null;
  return (((parts[0] * 256 + parts[1]) * 256 + parts[2]) * 256 + parts[3]) >>> 0;
}

// HYWOJ_TRUST_PROXY：逗号分隔的可信反向代理 IP / IPv4 CIDR（默认空 = 不信任 XFF）。
function trustedProxyRules() {
  return String(process.env.HYWOJ_TRUST_PROXY || '').trim().split(',').map(s => s.trim()).filter(Boolean);
}

export function isTrustedProxy(ip) {
  const s = normalizeIp(ip);
  if (!s) return false;
  for (const rule of trustedProxyRules()) {
    if (rule === s) return true;
    const m = /^([^/]+)\/(\d{1,2})$/.exec(rule);
    if (!m) continue;
    const bits = Number(m[2]);
    if (bits < 0 || bits > 32) continue;
    const target = ipv4ToInt(s);
    const base = ipv4ToInt(m[1]);
    if (target === null || base === null) continue;
    const mask = bits === 0 ? 0 : ((~0 << (32 - bits)) >>> 0);
    if ((target & mask) === (base & mask)) return true;
  }
  return false;
}

export function clientIp(req) {
  const headers = req?.headers || {};
  const socketIp = normalizeIp(req?.socket?.remoteAddress || '');
  if (!socketIp) return '';
  // 只有直接对端属于配置的可信代理时才解析 XFF；否则客户端可任意伪造。
  if (!isTrustedProxy(socketIp)) return socketIp;
  const xff = String(headers['x-forwarded-for'] || '');
  const chain = xff.split(',').map(normalizeIp).filter(Boolean);
  if (chain.length) {
    // 自右向左跳过可信代理，取第一个不可信地址作为真实客户端。
    let addr = socketIp;
    for (let i = chain.length - 1; i >= 0; i--) {
      if (!isTrustedProxy(addr)) break;
      addr = chain[i];
    }
    if (addr) return addr;
  }
  const real = normalizeIp(headers['x-real-ip'] || '');
  return real || socketIp;
}

export function ipBanned(ip) {
  return !!db.prepare('SELECT 1 FROM ip_bans WHERE ip=?').get(String(ip || ''));
}

export function uidBanned(uid) {
  const n = Number(uid) || 0;
  return !!db.prepare('SELECT 1 FROM uid_bans WHERE start_uid<=? AND end_uid>=? LIMIT 1').get(n, n);
}

export function isPrivateIp(ip) {
  const s = String(ip || '').trim().replace(/^::ffff:/, '');
  if (!s) return false;
  if (isLanIp(s)) return true;
  return /^100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\./.test(s) || /^(fd|fe[89ab])/i.test(s);
}

// A notification sink lets the WebSocket hub deliver new notices in real time
// without making this low-level module depend on ws.js (which imports auth.js).
// The hub registers itself at startup; tests can inject a spy instead.
let notifySink = null;
export function setNotifySink(fn) { notifySink = typeof fn === 'function' ? fn : null; }

export function notify(uid, kind, title, body = '', link = '', actorUid = 0, actorName = '') {
  const n = Number(uid) || 0;
  if (n <= 0 || (actorUid && Number(actorUid) === n)) return 0;
  const ts = nowLocal();
  const info = db.prepare('INSERT INTO notifications(uid,kind,title,body,link,actor_uid,actor_name,is_read,created_at) VALUES(?,?,?,?,?,?,?,0,?)')
    .run(n, kind, title, body, link, actorUid || 0, actorName || '', ts);
  const id = Number(info.lastInsertRowid);
  if (notifySink) {
    const unread = db.prepare("SELECT COUNT(*) n FROM notifications WHERE uid=? AND is_read=0 AND kind<>'message'").get(n).n;
    try {
      notifySink(n, 'notification', {
        id, kind, title, body: String(body || '').slice(0, 200), link,
        actor_uid: actorUid || 0, actor_name: actorName || '', created_at: ts, unread,
      });
    } catch { /* A broken socket must never abort the request that created the notice. */ }
  }
  return id;
}
