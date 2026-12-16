import fs from 'node:fs';
import path from 'node:path';
import { db, now } from '../db.js';
import { hashPassword, verifyPassword, nowStr, isLanIp, ValueError, intOr } from '../util.js';
import { USERS_DIR } from '../config.js';
import { userRow, hasPerm, uidBanned, notify, manageGuard, isPrivateIp, permMask, userLevel, getPermInfo, userNameClass, userTag } from '../auth.js';
import { permsObject, SUPERADMIN_BIT, ALL_PERM_MASK } from '../permissions.js';
import { setting } from '../db.js';
import { assertNoSensitive } from './sensitive.js';

export const USERNAME_RE = /^[A-Za-z0-9_.\-]{2,24}$/;
export const PASSWORD_RE = /^[\x21-\x7e]{6,64}$/;

export function validateUsername(name) {
  const n = String(name || '').trim();
  if (!n) throw new ValueError('用户名不能为空');
  if (!USERNAME_RE.test(n)) throw new ValueError('用户名只能包含英文字母、数字、下划线、短横线与点，长度 2~24 位，不能含中文或特殊字符');
  return n;
}

export function validatePassword(pw) {
  const p = String(pw || '');
  if (!PASSWORD_RE.test(p)) throw new ValueError('密码长度为 6~64 位可打印 ASCII 字符，不能包含空格或中文');
  return p;
}

export function createUserDir(uid, username) {
  const safe = String(username).replace(/[\\/:*?"<>|]/g, '_');
  const dir = path.join(USERS_DIR, `${uid}_${safe}`);
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

export function registrationOpen() { return setting('registration', '1') !== '0'; }

export function register(username, password, nickname = '', ip = '') {
  if (!registrationOpen()) throw new ValueError('本站已关闭注册');
  const name = validateUsername(username);
  const pw = validatePassword(password);
  if (db.prepare('SELECT 1 FROM users WHERE username=?').get(name)) throw new ValueError('用户名已存在');
  assertNoSensitive(null, name, nickname);
  const [salt, hashed] = hashPassword(pw);
  const info = db.prepare('INSERT INTO users(username,nickname,salt,password_hash,last_ip,last_ip_lan,last_login_at) VALUES(?,?,?,?,?,?,?)')
    .run(name, nickname || name, salt, hashed, String(ip || ''), isPrivateIp(ip) ? 1 : 0, nowStr());
  const uid = Number(info.lastInsertRowid);
  // The first registered account is the superadmin: only bit 2^0 is set; all admin bits are implied by it.
  if (uid === 1) db.prepare('UPDATE users SET is_admin=1, perm_mask=? WHERE uid=1').run(SUPERADMIN_BIT);
  else if (uidBanned(uid)) {
    db.prepare("UPDATE users SET is_banned=1,banned_at=?,self_banned=0 WHERE uid=?").run(nowStr(), uid);
    throw new ValueError('注册失败：管理员已封禁该 UID 区间');
  }
  db.prepare('INSERT OR IGNORE INTO uid_reserved(uid) VALUES(?)').run(uid);
  createUserDir(uid, name);
  return uid;
}

export function login(ident, password, ip = '', ua = '') {
  const s = String(ident || '').trim();
  let u = db.prepare('SELECT * FROM users WHERE username=?').get(s);
  if (!u) {
    const m = String(s).toLowerCase().replace(/^u(?:id)?\s*[:#\-]?\s*/, '').replace(/^#/, '');
    if (/^\d+$/.test(m)) u = db.prepare('SELECT * FROM users WHERE uid=?').get(Number(m));
  }
  if (!u || !verifyPassword(password, u.salt, u.password_hash)) throw new ValueError('用户名或密码错误');
  if (u.is_banned) throw new ValueError('账号已被封禁，无法登录');
  db.prepare('UPDATE users SET last_ip=?,last_ip_lan=?,last_login_at=?,last_ua=? WHERE uid=?')
    .run(String(ip || ''), isPrivateIp(ip) ? 1 : 0, nowStr(), String(ua || '').slice(0, 500), u.uid);
  return userRow(u.uid);
}

export function publicUser(u) {
  if (!u) return null;
  return {
    uid: u.uid, username: u.username, nickname: u.nickname || u.username,
    avatar: u.avatar || '',
    is_admin: !!u.is_admin, is_senior: !!u.is_senior, is_banned: !!u.is_banned,
    is_muted: !!u.is_muted, credit: u.credit ?? 100, is_cheater: !!u.is_cheater,
    pm_off: !!Number(u.pm_off || 0),
    rating: u.rating ?? 1500, rating_max: u.rating_max ?? 1500,
    guzhi: u.guzhi ?? 0, name_class: userNameClass(u),
    tag: userTag(u), hide_purple: !!Number(u.hide_purple || 0),
    created_at: u.created_at, home_text: u.home_text || '',
    level: userLevel(u),
    perm_mask: permMask(u),
    stored_perm_mask: (Number(u.perm_mask) || 0) & ALL_PERM_MASK,
    perms: permsObject(permMask(u)),
  };
}

export function listUsers({ q = '', page = 1, size = 20 } = {}) {
  const p = Math.max(1, intOr(page, 1)); const s = Math.min(200, Math.max(1, intOr(size, 20)));
  const like = `%${String(q || '').trim()}%`;
  const total = db.prepare('SELECT COUNT(*) n FROM users WHERE username LIKE ? OR nickname LIKE ? OR CAST(uid AS TEXT) LIKE ?').get(like, like, like).n;
  const rows = db.prepare('SELECT * FROM users WHERE username LIKE ? OR nickname LIKE ? OR CAST(uid AS TEXT) LIKE ? ORDER BY uid LIMIT ? OFFSET ?')
    .all(like, like, like, s, (p - 1) * s);
  return { total, page: p, size: s, users: rows.map(publicUser) };
}

const AVATAR_MAX_LEN = 1000;

// Avatars are external image URLs. Only http(s) is accepted so a stored value
// can never become a javascript:/data: XSS payload in an <img src>.
function normalizeAvatar(value) {
  const raw = String(value ?? '').trim();
  if (!raw) return '';
  if (raw.length > AVATAR_MAX_LEN) throw new ValueError(`头像链接不能超过 ${AVATAR_MAX_LEN} 个字符`);
  let url;
  try { url = new URL(raw); }
  catch { throw new ValueError('头像链接格式不正确'); }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') {
    throw new ValueError('头像链接必须以 http:// 或 https:// 开头');
  }
  if (!url.hostname) throw new ValueError('头像链接缺少域名');
  return url.href;
}

// 管理员专属标签：仅中英文，按显示宽度限制（4 个汉字或 6 个英文字母）。
export function normalizeUserTag(raw) {
  const s = String(raw ?? '').trim();
  if (!s) return '';
  if (!/^[A-Za-z\u4e00-\u9fff]+$/.test(s)) throw new ValueError('标签仅支持中文和英文字母');
  let units = 0;
  for (const ch of s) units += /[\u4e00-\u9fff]/.test(ch) ? 3 : 2;
  if (units > 12) throw new ValueError('标签最多 4 个汉字或 6 个英文字母');
  return s;
}

export function updateProfile(uid, patch) {
  const u = userRow(uid);
  if (!u) throw new ValueError('用户不存在');
  const nickname = String(patch.nickname ?? u.nickname).trim().slice(0, 50);
  const homeText = String(patch.home_text ?? u.home_text ?? '').slice(0, 5000);
  const avatar = patch.avatar === undefined ? (u.avatar || '') : normalizeAvatar(patch.avatar);
  const manager = userLevel(u) !== 'user';
  let tag = u.tag || '';
  if (manager) {
    if (patch.tag !== undefined) tag = normalizeUserTag(patch.tag);
  } else if (patch.tag !== undefined && String(patch.tag || '').trim()) {
    throw new ValueError('只有管理成员可以设置专属标签');
  }
  assertNoSensitive(u, nickname, homeText, avatar);
  db.prepare('UPDATE users SET nickname=?,home_text=?,avatar=?,tag=? WHERE uid=?').run(nickname, homeText, avatar, tag, uid);
  return publicUser(userRow(uid));
}

export function setHidePurple(uid, on) {
  const u = userRow(uid);
  if (!u) throw new ValueError('用户不存在');
  const val = userLevel(u) !== 'user' && (on === true || on === 1 || on === '1') ? 1 : 0;
  db.prepare('UPDATE users SET hide_purple=? WHERE uid=?').run(val, uid);
  return publicUser(userRow(uid));
}

export function changePassword(uid, oldPw, newPw) {
  const u = userRow(uid);
  if (!u || !verifyPassword(oldPw, u.salt, u.password_hash)) throw new ValueError('原密码错误');
  const pw = validatePassword(newPw);
  const [salt, hashed] = hashPassword(pw);
  db.prepare('UPDATE users SET salt=?,password_hash=? WHERE uid=?').run(salt, hashed, uid);
  return true;
}

export function banUser(actorUid, uid, on, reason = '') {
  const [ok, msg] = manageGuard(actorUid, uid, '该用户');
  if (!ok) throw new ValueError(msg);
  db.prepare('UPDATE users SET is_banned=?,banned_at=?,self_banned=0 WHERE uid=?').run(on ? 1 : 0, on ? nowStr() : '', intOr(uid));
  if (on) db.prepare('DELETE FROM sessions WHERE uid=?').run(intOr(uid));
  return true;
}

export function muteUser(actorUid, uid, days, reason = '') {
  const [ok, msg] = manageGuard(actorUid, uid, '该用户');
  if (!ok) throw new ValueError(msg);
  const until = days > 0 ? new Date(Date.now() + days * 86400000).toISOString().slice(0, 19).replace('T', ' ') : '';
  db.prepare('UPDATE users SET is_muted=?,muted_at=?,mute_until=?,mute_reason=? WHERE uid=?')
    .run(days ? 1 : 0, days ? nowStr() : '', until, String(reason || '').slice(0, 500), intOr(uid));
  return true;
}

export function punish(actorUid, uid, reason = '') {
  const [ok, msg] = manageGuard(actorUid, uid, '该用户');
  if (!ok) throw new ValueError(msg);
  const u = userRow(uid);
  if (!u) throw new ValueError('用户不存在');
  const before = Number(u.credit || 100);
  const after = Math.max(0, before - 20);
  db.prepare('UPDATE users SET credit=?,is_cheater=1,cheat_reason=?,cheated_at=?,cheat_count=cheat_count+1 WHERE uid=?')
    .run(after, String(reason || '').slice(0, 500), nowStr(), uid);
  db.prepare('INSERT INTO punishments(uid,by_uid,reason,credit_before,credit_after,credit_delta,action,created_at) VALUES(?,?,?,?,?,?,?,?)')
    .run(uid, actorUid, String(reason || '').slice(0, 500), before, after, after - before, 'punish', nowStr());
  return true;
}

// System-originated punishment (e.g. contest cheat by a per-contest manager who has
// no global admin perms). Skips the management chain by design.
export function punishAsSystem(uid, reason = '', byUid = 0) {
  const u = userRow(uid);
  if (!u) return false;
  const before = Number(u.credit || 100);
  const after = Math.max(0, before - 20);
  db.prepare('UPDATE users SET credit=?,is_cheater=1,cheat_reason=?,cheated_at=?,cheat_count=cheat_count+1 WHERE uid=?')
    .run(after, String(reason || '').slice(0, 500), nowStr(), uid);
  db.prepare('INSERT INTO punishments(uid,by_uid,reason,credit_before,credit_after,credit_delta,action,created_at) VALUES(?,?,?,?,?,?,?,?)')
    .run(uid, byUid || 0, String(reason || '').slice(0, 500), before, after, after - before, 'punish', nowStr());
  return true;
}

export function revokePunish(actorUid, uid) {
  const [ok, msg] = manageGuard(actorUid, uid, '该用户');
  if (!ok) throw new ValueError(msg);
  const u = userRow(uid);
  if (!u) throw new ValueError('用户不存在');
  const before = Number(u.credit || 100);
  const after = Math.min(100, before + 20);
  db.prepare('UPDATE users SET credit=?,is_cheater=0,cheat_reason="",cheated_at="" WHERE uid=?').run(after, uid);
  db.prepare('INSERT INTO punishments(uid,by_uid,reason,credit_before,credit_after,credit_delta,action,created_at) VALUES(?,?,?,?,?,?,?,?)')
    .run(uid, actorUid, '撤销处罚', before, after, after - before, 'revoke', nowStr());
  return true;
}

export function isMuted(u) {
  if (!u || !u.is_muted) return false;
  if (!u.mute_until) return true;
  return new Date(String(u.mute_until).replace(' ', 'T')).getTime() > Date.now();
}

// 私信只走私信信封与 /messages，不再作为通知出现在通知中心；
// 历史遗留的 kind='message' 行也在查询层过滤，保持计数与列表一致。
export const NOTIF_EXCLUDE_SQL = "kind<>'message'";

export function notifications(uid, { page = 1, size = 30, unreadOnly = false } = {}) {
  const p = Math.max(1, intOr(page, 1)); const s = Math.min(100, Math.max(1, intOr(size, 30)));
  const where = `uid=? AND ${NOTIF_EXCLUDE_SQL}` + (unreadOnly ? ' AND is_read=0' : '');
  const total = db.prepare(`SELECT COUNT(*) n FROM notifications WHERE ${where}`).get(uid).n;
  const unread = unreadNotifications(uid);
  const rows = db.prepare(`SELECT * FROM notifications WHERE ${where} ORDER BY id DESC LIMIT ? OFFSET ?`).all(uid, s, (p - 1) * s);
  return { total, unread, items: rows };
}

export function unreadNotifications(uid) {
  return db.prepare(`SELECT COUNT(*) n FROM notifications WHERE uid=? AND is_read=0 AND ${NOTIF_EXCLUDE_SQL}`).get(uid).n;
}

export function markNotificationsRead(uid, id = 0) {
  if (id) db.prepare('UPDATE notifications SET is_read=1 WHERE uid=? AND id=?').run(uid, intOr(id));
  else db.prepare('UPDATE notifications SET is_read=1 WHERE uid=?').run(uid);
  return true;
}

export { notify };
