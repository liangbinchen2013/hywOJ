import { db, setting } from '../db.js';
import { nowStr } from '../util.js';
import { register, login as doLogin, publicUser, listUsers, updateProfile, setHidePurple, changePassword, notifications, unreadNotifications, markNotificationsRead, registrationOpen, banUser, muteUser, punish, revokePunish, NOTIF_EXCLUDE_SQL } from '../core/users.js';
import { createSession, deleteSession, cookieHeader, clientIp, ipBanned, currentUser, hasPerm, manageGuard, userLevel, userNameClass, userTag } from '../auth.js';
import { listTags, listTagsWithCount, addTag, updateTag, deleteTag } from '../core/problems.js';
import { ratingRanking } from '../core/contests.js';
import { autoSettleRatings } from '../core/contests.js';
import { ok, fail, needLogin, needPerm, parseId } from './router.js';
import { unreadCount, conversations, setPmOff } from '../core/messages.js';
import { globalSearch } from '../core/search.js';
import { resolveQuickLink } from '../core/links.js';
import { getCheckin, doCheckin } from '../core/checkins.js';

export function registerCoreRoutes(r) {
  // 名人名言类型：saying=金句（默认），meme=梗。
  const normalizeQuoteKind = k => (k === 'meme' ? 'meme' : 'saying');
  r.get('/api/search', ctx => ok(globalSearch(ctx.user, ctx.query.q)));
  r.get('/api/site', ctx => {
    const counts = {
      users: db.prepare('SELECT COUNT(*) n FROM users').get().n,
      problems: db.prepare("SELECT COUNT(*) n FROM problems WHERE domain='public'").get().n,
      submissions: db.prepare('SELECT COUNT(*) n FROM submissions').get().n,
      contests: db.prepare('SELECT COUNT(*) n FROM contests').get().n,
    };
    const quotes = db.prepare('SELECT text,author,kind FROM quotes').all().map(q => ({ ...q, kind: normalizeQuoteKind(q.kind) }));
    const pick = arr => (arr.length ? arr[Math.floor(Math.random() * arr.length)] : null);
    const quote = pick(quotes) || { text: '路漫漫其修远兮，吾将上下而求索。', author: '屈原', kind: 'saying' };
    // 前端按主题里的名言偏好选择对应类型，未配置该类型时回退到任意一条。
    const quotes_by_kind = {
      saying: pick(quotes.filter(q => q.kind === 'saying')),
      meme: pick(quotes.filter(q => q.kind === 'meme')),
    };
    const links = db.prepare('SELECT title,url FROM links ORDER BY sort_order,id').all();
    let announcements = [];
    try { announcements = JSON.parse(setting('site_announcements', '[]') || '[]'); } catch { announcements = []; }
    if (!Array.isArray(announcements)) announcements = [];
    announcements = announcements.filter(a => a && a.text).slice(0, 50).map(a => ({ text: String(a.text), url: String(a.url || '') }));
    return ok({ counts, quote, quotes_by_kind, links, announcements, registration_open: registrationOpen(), paint_enabled: setting('paint_enabled', '0') === '1', me: ctx.user ? publicUser(ctx.user) : null,
      unread_messages: ctx.user ? unreadCount(ctx.user.uid) : 0,
      unread_notifications: ctx.user ? db.prepare(`SELECT COUNT(*) n FROM notifications WHERE uid=? AND is_read=0 AND ${NOTIF_EXCLUDE_SQL}`).get(ctx.user.uid).n : 0 });
  });

  r.post('/api/auth/register', ctx => {
    if (ipBanned(ctx.ip)) fail('当前 IP 已被封禁，无法注册', 403);
    const uid = register(ctx.body.username, ctx.body.password, ctx.body.nickname, ctx.ip);
    const u = db.prepare('SELECT * FROM users WHERE uid=?').get(uid);
    const token = createSession(uid);
    return ok({ uid, me: publicUser(u) }, { setCookie: cookieHeader(token, false, ctx.secure), status: 201 });
  });

  r.post('/api/auth/login', ctx => {
    const u = doLogin(ctx.body.username, ctx.body.password, ctx.ip, ctx.ua);
    // IP 封禁用于挡住普通账号；管理员/高级管理/超管仍可登录，避免管理入口被误封。
    if (ipBanned(ctx.ip) && userLevel(u) === 'user') fail('当前 IP 已被封禁，只能浏览首页', 403);
    const token = createSession(u.uid);
    return ok({ me: publicUser(u) }, { setCookie: cookieHeader(token, false, ctx.secure) });
  });

  r.post('/api/auth/logout', ctx => {
    const token = ctx.cookies.oj_token;
    if (token) deleteSession(token);
    return ok({ ok: true }, { setCookie: cookieHeader('', true) });
  });

  r.get('/api/me', ctx => ok({ me: ctx.user ? publicUser(ctx.user) : null }));
  r.get('/api/checkin', ctx => ctx.user ? ok(getCheckin(ctx.user.uid)) : ok({ checked_in: false, streak: 0, max_streak: 0, total: 0, last_date: '' }));
  r.post('/api/checkin', ctx => ok(doCheckin(needLogin(ctx).uid)));
  r.put('/api/me', ctx => { const u = needLogin(ctx); return ok({ me: updateProfile(u.uid, ctx.body) }); });
  r.post('/api/me/password', ctx => { const u = needLogin(ctx); changePassword(u.uid, ctx.body.old_password, ctx.body.new_password); return ok({ ok: true }); });
  r.post('/api/me/hide-purple', ctx => { const u = needLogin(ctx); return ok({ ok: true, me: setHidePurple(u.uid, ctx.body?.hide_purple) }); });
  r.post('/api/me/pm', ctx => { const u = needLogin(ctx); const message = setPmOff(u.uid, ctx.body.pm_off === true || ctx.body.pm_off === 1 || ctx.body.pm_off === '1'); return ok({ ok: true, message, me: publicUser({ ...u, pm_off: ctx.body.pm_off ? 1 : 0 }) }); });

  r.get('/api/users', ctx => ok(listUsers({ q: ctx.query.q, page: ctx.query.page, size: 20 })));
  // Batch lookup for @mentions: returns display info used to colour/link usernames.
  r.get('/api/users/lookup', ctx => {
    const names = [...new Set(String(ctx.query.names || '').split(',').map(s => s.trim()).filter(Boolean))].slice(0, 50);
    if (!names.length) return ok({ users: [] });
    const ph = names.map(() => '?').join(',');
    const rows = db.prepare(`SELECT uid,username,nickname,rating,guzhi,is_admin,is_senior,is_cheater,perm_mask,perm_problem,perm_contest,perm_discuss,perm_user,perm_ticket,perm_solution,perm_rejudge,perm_submit,perm_backup,perm_grant,hide_purple,tag FROM users WHERE username IN (${ph})`).all(...names);
    return ok({ users: rows.map(u => ({ uid: u.uid, username: u.username, nickname: u.nickname || u.username, rating: u.rating ?? 1500, level: userLevel(u), name_class: userNameClass(u), tag: userTag(u) })) });
  });
  r.get('/api/users/:uid', ctx => {
    const u = db.prepare('SELECT * FROM users WHERE uid=?').get(parseId(ctx, 'uid'));
    if (!u) fail('用户不存在', 404);
    const stats = {
      submissions: db.prepare('SELECT COUNT(*) n FROM submissions WHERE uid=?').get(u.uid).n,
      accepted: db.prepare("SELECT COUNT(*) n FROM submissions WHERE uid=? AND status='AC'").get(u.uid).n,
      problems: db.prepare('SELECT COUNT(*) n FROM problems WHERE owner_uid=?').get(u.uid).n,
      articles: db.prepare('SELECT COUNT(*) n FROM articles WHERE uid=?').get(u.uid).n,
    };
    const recent = db.prepare('SELECT id,problem_id,status,score,created_at FROM submissions WHERE uid=? ORDER BY id DESC LIMIT 10').all(u.uid);
    return ok({ user: publicUser(u), stats, recent });
  });

  r.get('/api/notifications', ctx => {
    const u = needLogin(ctx);
    return ok(notifications(u.uid, { page: ctx.query.page, size: 30, unreadOnly: ctx.query.unread === '1' }));
  });
  r.get('/api/notifications/unread', ctx => ok({ count: ctx.user ? unreadNotifications(ctx.user.uid) : 0 }));
  r.post('/api/notifications/read', ctx => { const u = needLogin(ctx); markNotificationsRead(u.uid, ctx.body.id); return ok({ ok: true }); });

  // ?counts=1 附带「被多少道题使用」（标签管理页用）
  r.get('/api/tags', ctx => ok({ tags: ctx.query.counts ? listTagsWithCount() : listTags() }));
  r.post('/api/tags', ctx => { needPerm(ctx, 'problem'); return ok({ id: addTag(ctx.body.name, ctx.body.color) }, { status: 201 }); });
  r.put('/api/tags/:id', ctx => { needPerm(ctx, 'problem'); updateTag(parseId(ctx), ctx.body); return ok({ ok: true }); });
  r.del('/api/tags/:id', ctx => { needPerm(ctx, 'problem'); deleteTag(parseId(ctx)); return ok({ ok: true }); });

  r.get('/api/rating', ctx => ok({ rows: ratingRanking(parseInt(ctx.query.limit || '100', 10)) }));
  r.get('/api/quotes', ctx => ok({ quotes: db.prepare('SELECT id,text,author,kind,created_at FROM quotes ORDER BY id').all().map(q => ({ ...q, kind: normalizeQuoteKind(q.kind) })) }));
  r.post('/api/quotes', ctx => {
    needPerm(ctx, 'problem');
    const text = String(ctx.body.text || '').slice(0, 1000);
    if (!text.trim()) fail('名言内容不能为空', 400);
    const info = db.prepare('INSERT INTO quotes(text,author,kind,created_by,created_at) VALUES(?,?,?,?,?)').run(
      text, String(ctx.body.author || '').slice(0, 100), normalizeQuoteKind(ctx.body.kind), ctx.user.uid, nowStr());
    return ok({ id: Number(info.lastInsertRowid) }, { status: 201 });
  });
  r.put('/api/quotes/:id', ctx => {
    needPerm(ctx, 'problem');
    const id = parseId(ctx);
    const q = db.prepare('SELECT * FROM quotes WHERE id=?').get(id);
    if (!q) fail('名言不存在', 404);
    const text = ctx.body.text === undefined ? q.text : String(ctx.body.text || '').slice(0, 1000);
    if (!text.trim()) fail('名言内容不能为空', 400);
    const author = ctx.body.author === undefined ? q.author : String(ctx.body.author || '').slice(0, 100);
    const kind = ctx.body.kind === undefined ? normalizeQuoteKind(q.kind) : normalizeQuoteKind(ctx.body.kind);
    db.prepare('UPDATE quotes SET text=?,author=?,kind=? WHERE id=?').run(text, author, kind, id);
    return ok({ ok: true, quote: { ...q, text, author, kind } });
  });
  r.del('/api/quotes/:id', ctx => { needPerm(ctx, 'problem'); db.prepare('DELETE FROM quotes WHERE id=?').run(parseId(ctx)); return ok({ ok: true }); });

  // Inline site links ?[type](id): resolve a target's display title for the Markdown renderer.
  r.get('/api/quicklink', ctx => {
    const item = resolveQuickLink(ctx.query.type, ctx.query.id);
    return item ? ok(item) : ok({ missing: true });
  });

  r.get('/api/messages/unread', ctx => ctx.user ? ok({ count: unreadCount(ctx.user.uid) }) : ok({ count: 0 }));
  r.get('/api/messages/conversations', ctx => { const u = needLogin(ctx); return ok({ conversations: conversations(u.uid) }); });
}
