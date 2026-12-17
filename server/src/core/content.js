import { db } from '../db.js';
import { nowStr, intOr, ValueError } from '../util.js';
import { hasPerm, canManage, notify, userRow, manageGuard, userLevel, isSuperUser } from '../auth.js';
import { getPoll, createPoll } from './polls.js';
import { assertNoSensitive } from './sensitive.js';
import { contestHiddenProblemIds } from './contestHide.js';
import { normalizeUserTag } from './users.js';
import { PERM_BITS } from '../permissions.js';

const MENTION_RE = /@([A-Za-z0-9_\-\u4e00-\u9fa5]{2,24})/g;

function notifyMentions(text, kind, title, link, actor) {
  const names = [...new Set(Array.from(String(text || '').matchAll(MENTION_RE), m => m[1]))];
  for (const name of names.slice(0, 30)) {
    const u = db.prepare('SELECT uid FROM users WHERE username=?').get(name);
    if (u) notify(u.uid, kind, title, String(text || '').slice(0, 300), link, actor.uid, actor.username);
  }
}

// ---------- Discussion ----------
export function listDiscussions({ board = '', problemId = 0, page = 1, size = 20 } = {}) {
  const p = Math.max(1, intOr(page, 1)); const s = Math.min(100, Math.max(1, intOr(size, 20)));
  const where = ['1=1']; const args = [];
  if (board) { where.push('board=?'); args.push(board); }
  if (intOr(problemId)) { where.push('problem_id=?'); args.push(intOr(problemId)); }
  const total = db.prepare(`SELECT COUNT(*) n FROM discussions WHERE ${where.join(' AND ')}`).get(...args).n;
  const rows = db.prepare(`SELECT d.*,(SELECT COUNT(*) FROM discussion_replies r WHERE r.post_id=d.id) replies FROM discussions d WHERE ${where.join(' AND ')} ORDER BY d.pinned DESC,d.id DESC LIMIT ? OFFSET ?`).all(...args, s, (p - 1) * s);
  return { total, page: p, size: s, posts: rows };
}

export function getDiscussion(id, { page = 1, size = 50, viewer = 0 } = {}) {
  const post = db.prepare('SELECT * FROM discussions WHERE id=?').get(intOr(id));
  if (!post) throw new ValueError('帖子不存在');
  const p = Math.max(1, intOr(page, 1)); const s = Math.min(100, Math.max(1, intOr(size, 50)));
  const total = db.prepare('SELECT COUNT(*) n FROM discussion_replies WHERE post_id=?').get(post.id).n;
  const replies = db.prepare('SELECT * FROM discussion_replies WHERE post_id=? ORDER BY id LIMIT ? OFFSET ?').all(post.id, s, (p - 1) * s);
  // 投票帖带上投票器数据（选项/票数/我投了什么）。
  const poll = post.poll_id ? getPoll(post.poll_id, viewer) : null;
  return { post, replies, total, page: p, size: s, poll };
}

export function createDiscussion(user, data) {
  const board = ['academic', 'problem', 'notice'].includes(data.board) ? data.board : 'academic';
  const kind = data.kind === 'poll' ? 'poll' : 'text';
  const title = String(data.title || '').trim().slice(0, 200);
  const content = String(data.content || '').trim().slice(0, 100000);
  if (!title) throw new ValueError('标题不能为空');
  if (kind !== 'poll' && !content) throw new ValueError('标题和内容不能为空');
  const pollSpec = kind === 'poll' ? (data.poll && typeof data.poll === 'object' ? data.poll : data) : null;
  assertNoSensitive(user, title, content, pollSpec && Array.isArray(pollSpec.options) ? pollSpec.options : []);
  if (board === 'notice' && !hasPerm(user, 'discuss')) throw new ValueError('只有管理员可以在站务版发帖');
  if (board === 'problem' && !intOr(data.problem_id)) throw new ValueError('题目版必须选择题目');
  const id = db.transaction(() => {
    let pollId = 0;
    if (kind === 'poll') {
      const spec = data.poll && typeof data.poll === 'object' ? data.poll : data;
      pollId = createPoll(user, {
        title: title.slice(0, 120), content: content.slice(0, 5000),
        options: spec.options, multi: spec.multi, ends_at: spec.ends_at,
      });
    }
    const info = db.prepare('INSERT INTO discussions(uid,username,board,problem_id,title,content,kind,poll_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)')
      .run(user.uid, user.username, board, intOr(data.problem_id), title, content, kind, pollId, nowStr());
    return Number(info.lastInsertRowid);
  })();
  notifyMentions(content, 'discussion', `讨论区提及：${title}`, `/discussion/${id}`, user);
  return id;
}

export function replyDiscussion(user, id, content) {
  const text = String(content || '').trim().slice(0, 100000);
  if (!text) throw new ValueError('回复内容不能为空');
  assertNoSensitive(user, text);
  const post = db.prepare('SELECT * FROM discussions WHERE id=?').get(intOr(id));
  if (!post) throw new ValueError('帖子不存在');
  if (post.board === 'notice' && !hasPerm(user, 'discuss')) throw new ValueError('站务帖只有管理员可以回复');
  const info = db.prepare('INSERT INTO discussion_replies(post_id,uid,username,content,created_at) VALUES(?,?,?,?,?)')
    .run(post.id, user.uid, user.username, text, nowStr());
  notify(post.uid, 'discussion', `你的帖子有新回复：${post.title}`, text.slice(0, 200), `/discussion/${post.id}`, user.uid, user.username);
  notifyMentions(text, 'discussion', `讨论区提及：${post.title}`, `/discussion/${post.id}`, user);
  return Number(info.lastInsertRowid);
}

export function pinDiscussion(user, id, on) {
  if (!hasPerm(user, 'discuss')) throw new ValueError('只有讨论管理员可以置顶');
  db.prepare('UPDATE discussions SET pinned=?,pinned_at=? WHERE id=?').run(on ? 1 : 0, on ? nowStr() : '', intOr(id));
  return true;
}

export function moveDiscussion(user, id, board, problemId = 0) {
  if (!hasPerm(user, 'discuss')) throw new ValueError('只有讨论管理员可以改版');
  if (!['academic', 'problem', 'notice'].includes(board)) throw new ValueError('无效板块');
  if (board === 'problem' && !intOr(problemId)) throw new ValueError('题目版必须填题号');
  db.prepare('UPDATE discussions SET board=?,problem_id=? WHERE id=?').run(board, intOr(problemId), intOr(id));
  return true;
}

export function deleteDiscussion(user, id) {
  const post = db.prepare('SELECT * FROM discussions WHERE id=?').get(intOr(id));
  if (!post) throw new ValueError('帖子不存在');
  const ok = Number(post.uid) === Number(user.uid) || hasPerm(user, 'discuss');
  if (!ok) throw new ValueError('没有权限删除该帖');
  if (post.board === 'notice' && Number(post.uid) !== Number(user.uid) && !canManage(user, post.uid) && Number(user.uid) !== 1) throw new ValueError('站务帖受管理链约束');
  db.transaction(() => {
    if (post.poll_id) {
      db.prepare('DELETE FROM poll_votes WHERE poll_id=?').run(post.poll_id);
      db.prepare('DELETE FROM poll_options WHERE poll_id=?').run(post.poll_id);
      db.prepare('DELETE FROM polls WHERE id=?').run(post.poll_id);
    }
    db.prepare('DELETE FROM discussion_replies WHERE post_id=?').run(post.id);
    db.prepare('DELETE FROM discussions WHERE id=?').run(post.id);
  })();
  return true;
}

export function deleteReply(user, id) {
  const r = db.prepare('SELECT * FROM discussion_replies WHERE id=?').get(intOr(id));
  if (!r) throw new ValueError('评论不存在');
  const mine = Number(r.uid) === Number(user.uid);
  if (mine || isSuperUser(user)) {
    db.prepare('DELETE FROM discussion_replies WHERE id=?').run(r.id);
    return true;
  }
  // Senior admins and superadmins bypass the management chain for replies.
  const level = userLevel(user);
  if (level === 'senior' && hasPerm(user, 'discuss')) {
    db.prepare('DELETE FROM discussion_replies WHERE id=?').run(r.id);
    return true;
  }
  if (hasPerm(user, 'discuss') && canManage(user, r.uid)) {
    db.prepare('DELETE FROM discussion_replies WHERE id=?').run(r.id);
    return true;
  }
  throw new ValueError('没有权限删除该评论');
}

// Notice-board posts can be edited by senior/super admins only.
export function canEditPost(user, post) {
  if (!user || !post || post.board !== 'notice') return false;
  return ['senior', 'super'].includes(userLevel(user));
}

export function updatePost(user, id, data) {
  const post = db.prepare('SELECT * FROM discussions WHERE id=?').get(intOr(id));
  if (!post) throw new ValueError('帖子不存在');
  if (!canEditPost(user, post)) throw new ValueError('只有高级管理或超级管理员可以修改站务版帖子');
  const title = String(data.title || '').trim().slice(0, 200);
  const content = String(data.content || '').trim().slice(0, 100000);
  if (!title || !content) throw new ValueError('标题和内容不能为空');
  assertNoSensitive(user, title, content);
  db.prepare('UPDATE discussions SET title=?,content=? WHERE id=?').run(title, content, post.id);
  return true;
}

// ---------- Columns ----------
export function listArticles({ category = '', q = '', page = 1, size = 20, includeHidden = false, user = null } = {}) {
  const p = Math.max(1, intOr(page, 1)); const s = Math.min(100, Math.max(1, intOr(size, 20)));
  const where = ["COALESCE(audit_status,'') IN ('','approved')"]; const args = [];
  if (!includeHidden) where.push("domain='public'");
  if (category) { where.push('category=?'); args.push(category); }
  if (q) { where.push('(title LIKE ? OR content LIKE ?)'); args.push(`%${q}%`, `%${q}%`); }
  // 比赛进行中（含 VP）：题解列表里也不展示涉及赛题的文章。
  const hiddenIds = contestHiddenProblemIds(user);
  if (hiddenIds.size && !(user && hasPerm(user, 'problem'))) {
    const ids = [...hiddenIds];
    where.push(`NOT (category='solution' AND problem_id IN (${ids.map(() => '?').join(',')}))`);
    args.push(...ids);
  }
  const total = db.prepare(`SELECT COUNT(*) n FROM articles WHERE ${where.join(' AND ')}`).get(...args).n;
  const rows = db.prepare(`SELECT id,uid,username,category,problem_id,title,substr(content,1,500) preview,views,created_at,updated_at,domain,audit_status FROM articles WHERE ${where.join(' AND ')} ORDER BY id DESC LIMIT ? OFFSET ?`).all(...args, s, (p - 1) * s);
  return { total, page: p, size: s, articles: rows };
}

// 个人主页「专栏」：某用户可见的文章列表（未通过审核/私有仅作者与有权限者可见）。
export function listUserArticles(uid, viewer = null) {
  const target = intOr(uid);
  const self = !!viewer && Number(viewer.uid) === target;
  const mgr = !!viewer && (hasPerm(viewer, 'solution') || hasPerm(viewer, 'discuss'));
  const hidden = contestHiddenProblemIds(viewer);
  const rows = db.prepare(`SELECT id,title,category,problem_id,views,audit_status,domain,created_at
    FROM articles WHERE uid=? ORDER BY id DESC`).all(target);
  return rows.filter(a => {
    if (self || mgr) return true;
    if (!['', 'approved'].includes(String(a.audit_status || ''))) return false;
    if (a.domain === 'private') return false;
    if (a.category === 'solution' && intOr(a.problem_id) && hidden.has(Number(a.problem_id))) return false;
    return true;
  }).slice(0, 100);
}

export function getArticle(id, user, { raw = false } = {}) {
  const a = db.prepare('SELECT * FROM articles WHERE id=?').get(intOr(id));
  if (!a) throw new ValueError('文章不存在');
  const owner = user && Number(user.uid) === Number(a.uid);
  const mgr = user && (hasPerm(user, 'solution'));
  if (!owner && !mgr && a.audit_status === 'pending') throw new ValueError('文章审核中');
  if (!owner && !mgr && a.domain === 'private') throw new ValueError('文章不可见');
  if (!raw) db.prepare('UPDATE articles SET views=views+1 WHERE id=?').run(a.id);
  return a;
}

export function createArticle(user, data) {
  const title = String(data.title || '').trim().slice(0, 200);
  const content = String(data.content || '').trim().slice(0, 500000);
  if (!title || !content) throw new ValueError('标题和内容不能为空');
  assertNoSensitive(user, title, content);
  const category = ['solution', 'travel', 'other'].includes(data.category) ? data.category : 'other';
  const solution = category === 'solution' && intOr(data.problem_id);
  const status = solution && !hasPerm(user, 'solution') ? 'pending' : 'approved';
  const info = db.prepare('INSERT INTO articles(uid,username,category,problem_id,title,content,created_at,updated_at,audit_status,domain) VALUES(?,?,?,?,?,?,?,?,?,?)')
    .run(user.uid, user.username, category, intOr(data.problem_id), title, content, nowStr(), nowStr(), status, data.domain === 'private' ? 'private' : 'public');
  if (status === 'pending') notify(1, 'ticket', '新题解待审核', title, `/article/${info.lastInsertRowid}`, user.uid, user.username);
  return Number(info.lastInsertRowid);
}

export function updateArticle(user, id, patch) {
  const a = db.prepare('SELECT * FROM articles WHERE id=?').get(intOr(id));
  if (!a) throw new ValueError('文章不存在');
  if (Number(user.uid) !== Number(a.uid) && !hasPerm(user, 'solution')) throw new ValueError('没有权限');
  const title = patch.title !== undefined ? String(patch.title).trim().slice(0, 200) : a.title;
  const content = patch.content !== undefined ? String(patch.content).trim().slice(0, 500000) : a.content;
  if (!title || !content) throw new ValueError('标题和内容不能为空');
  assertNoSensitive(user, title, content);
  db.prepare('UPDATE articles SET title=?,content=?,updated_at=?,domain=? WHERE id=?')
    .run(title, content, nowStr(), patch.domain !== undefined ? (patch.domain === 'private' ? 'private' : 'public') : a.domain, a.id);
  return true;
}

export function deleteArticle(user, id) {
  const a = db.prepare('SELECT * FROM articles WHERE id=?').get(intOr(id));
  if (!a) throw new ValueError('文章不存在');
  if (Number(user.uid) !== Number(a.uid) && Number(user.uid) !== 1) throw new ValueError('没有权限');
  db.prepare('DELETE FROM articles WHERE id=?').run(a.id);
  return true;
}

export function auditArticle(user, id, approve, note = '') {
  if (!hasPerm(user, 'solution')) throw new ValueError('只有题解审核员可以操作');
  const a = db.prepare('SELECT * FROM articles WHERE id=?').get(intOr(id));
  if (!a) throw new ValueError('文章不存在');
  db.prepare("UPDATE articles SET audit_status=?,audit_uid=?,audit_note=?,audited_at=? WHERE id=?")
    .run(approve ? 'approved' : 'rejected', user.uid, String(note).slice(0, 500), nowStr(), a.id);
  notify(a.uid, 'system', `题解${approve ? '已通过' : '被驳回'}`, String(note).slice(0, 300), `/article/${a.id}`, user.uid, user.username);
  return true;
}

// ---------- Tickets ----------
export function listTickets(user, { status = '', page = 1, size = 20, mine = false } = {}) {
  const p = Math.max(1, intOr(page, 1)); const s = Math.min(100, Math.max(1, intOr(size, 20)));
  const where = ['1=1']; const args = [];
  if (status) { where.push('status=?'); args.push(status); }
  if (mine || !hasPerm(user, 'ticket')) { where.push('uid=?'); args.push(user.uid); }
  const total = db.prepare(`SELECT COUNT(*) n FROM tickets WHERE ${where.join(' AND ')}`).get(...args).n;
  const rows = db.prepare(`SELECT * FROM tickets WHERE ${where.join(' AND ')} ORDER BY id DESC LIMIT ? OFFSET ?`).all(...args, s, (p - 1) * s);
  return { total, page: p, size: s, tickets: rows };
}

export function getTicket(user, id, { page = 1, size = 50 } = {}) {
  const t = db.prepare('SELECT * FROM tickets WHERE id=?').get(intOr(id));
  if (!t) throw new ValueError('工单不存在');
  if (Number(user.uid) !== Number(t.uid) && !hasPerm(user, 'ticket')) throw new ValueError('没有权限查看该工单');
  const p = Math.max(1, intOr(page, 1)); const s = Math.min(100, Math.max(1, intOr(size, 50)));
  const total = db.prepare('SELECT COUNT(*) n FROM ticket_replies WHERE ticket_id=?').get(t.id).n;
  const replies = db.prepare('SELECT * FROM ticket_replies WHERE ticket_id=? ORDER BY id LIMIT ? OFFSET ?').all(t.id, s, (p - 1) * s);
  const children = db.prepare('SELECT id,title,status FROM tickets WHERE parent_id=? ORDER BY id').all(t.id);
  const parent = intOr(t.parent_id) ? db.prepare('SELECT id,title,status FROM tickets WHERE id=?').get(t.parent_id) : null;
  return { ticket: t, replies, children, parent, total, page: p, size: s };
}

// The author may edit title/content of their own ticket once per calendar day.
// Admin status/reply changes do not consume this quota (author_edited_at only).
export function ticketAuthorEditAvailable(t) {
  if (!t) return false;
  const last = String(t.author_edited_at || '').trim();
  return last.slice(0, 10) !== nowStr().slice(0, 10);
}

export function updateTicketByAuthor(user, id, data) {
  const t = db.prepare('SELECT * FROM tickets WHERE id=?').get(intOr(id));
  if (!t) throw new ValueError('工单不存在');
  if (Number(user.uid) !== Number(t.uid)) throw new ValueError('只能修改自己发布的工单');
  const title = String(data.title || '').trim().slice(0, 200);
  const content = String(data.content || '').trim().slice(0, 100000);
  if (!title || !content) throw new ValueError('标题和内容不能为空');
  const info = db.prepare(`UPDATE tickets SET title=?,content=?,author_edited_at=?,updated_at=?
    WHERE id=? AND uid=? AND (COALESCE(author_edited_at,'')='' OR date(author_edited_at)<>date('now','localtime'))`)
    .run(title, content, nowStr(), nowStr(), t.id, user.uid);
  if (!info.changes) throw new ValueError('每张工单每天只能修改一次，请明天再来');
  return true;
}

export function createTicket(user, data) {
  const kinds = ['permission', 'perm', 'problem', 'problem_improve', 'contest', 'article', 'publish',
    'article_audit', 'deactivate', 'mute', 'tag', 'other', 'mothers'];
  const kind = kinds.includes(data.kind) ? (data.kind === 'perm' ? 'permission' : data.kind === 'article_audit' ? 'article' : data.kind) : 'other';
  const title = String(data.title || '').trim().slice(0, 200);
  const content = String(data.content || '').trim().slice(0, 100000);
  if (!title || !content) throw new ValueError('标题和内容不能为空');
  let permItems = '';
  let tagItem = '';
  if (kind === 'permission') {
    const day = nowStr().slice(0, 10);
    const n = db.prepare("SELECT COUNT(*) n FROM tickets WHERE uid=? AND kind='permission' AND created_at LIKE ?").get(user.uid, `${day}%`).n;
    if (n >= 1) throw new ValueError('权限变更工单每用户每天只能提交 1 个');
    const raw = Array.isArray(data.perm_items) ? data.perm_items : [];
    const seen = new Set();
    const items = [];
    for (const it of raw) {
      if (!it || typeof it !== 'object') continue;
      const target = String(it.target || '');
      const action = String(it.action || 'grant');
      if (!(target in PERM_BITS) || target === 'superadmin' || !['grant', 'revoke'].includes(action) || seen.has(target)) continue;
      seen.add(target);
      items.push({ target, action });
      if (items.length >= 30) break;
    }
    if (!items.length) throw new ValueError('请至少选择一项要申请或解除的权限');
    permItems = JSON.stringify(items);
  }
  if (kind === 'tag') {
    tagItem = normalizeUserTag(data.tag_item ?? data.tag ?? '');
    if (!tagItem) throw new ValueError('请填写要申请的标签');
    const pending = db.prepare("SELECT 1 FROM tickets WHERE uid=? AND kind='tag' AND status IN ('open','processing') LIMIT 1").get(user.uid);
    if (pending) throw new ValueError('你已有待处理的标签申请工单，请处理完成后再提交');
  }
  const info = db.prepare('INSERT INTO tickets(uid,username,kind,problem_id,contest_id,title,content,status,created_at,updated_at,perm_items,improve_item,tag_item,article_id,mute_days,parent_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)')
    .run(user.uid, user.username, kind, kind === 'contest' ? 0 : intOr(data.problem_id),
      kind === 'contest' ? intOr(data.contest_id || data.problem_id) : intOr(data.contest_id), title, content, 'open', nowStr(), nowStr(),
      permItems, String(data.improve_item || '').slice(0, 100), tagItem, intOr(data.article_id), intOr(data.mute_days), intOr(data.parent_id));
  notify(1, 'ticket', '新工单', title, `/ticket/${info.lastInsertRowid}`, user.uid, user.username);
  notifyMentions(content, 'ticket', `工单提及：${title}`, `/ticket/${info.lastInsertRowid}`, user);
  return Number(info.lastInsertRowid);
}

export function replyTicket(user, id, content) {
  const t = db.prepare('SELECT * FROM tickets WHERE id=?').get(intOr(id));
  if (!t) throw new ValueError('工单不存在');
  const admin = hasPerm(user, 'ticket');
  if (!admin && Number(user.uid) !== Number(t.uid)) throw new ValueError('没有权限');
  const text = String(content || '').trim().slice(0, 100000);
  if (!text) throw new ValueError('回复内容不能为空');
  db.prepare('INSERT INTO ticket_replies(ticket_id,uid,username,is_admin,content,created_at) VALUES(?,?,?,?,?,?)')
    .run(t.id, user.uid, user.username, admin ? 1 : 0, text, nowStr());
  // Status sync flows downward only: an admin replying to an open ticket moves
  // that ticket and its children to "processing", but never touches the mother.
  if (admin && t.status === 'open') {
    const subtree = ticketSubtreeIds(db, t.id);
    const ph = subtree.map(() => '?').join(',');
    db.prepare(`UPDATE tickets SET status='processing',updated_at=? WHERE id IN (${ph})`).run(nowStr(), ...subtree);
  } else {
    db.prepare('UPDATE tickets SET updated_at=? WHERE id=?').run(nowStr(), t.id);
  }
  const target = Number(user.uid) === Number(t.uid) ? 1 : t.uid;
  notify(target, 'ticket', `工单有新回复：${t.title}`, text.slice(0, 200), `/ticket/${t.id}`, user.uid, user.username);
  notifyMentions(text, 'ticket', `工单提及：${t.title}`, `/ticket/${t.id}`, user);
  return true;
}

// Tickets form a tree via parent_id. Helpers below resolve the whole family so
// status and closing notes stay in sync across a mother ticket and its children.
function ticketRootId(conn, tid) {
  let cur = intOr(tid); const seen = new Set();
  while (cur && !seen.has(cur)) {
    seen.add(cur);
    const row = conn.prepare('SELECT parent_id FROM tickets WHERE id=?').get(cur);
    if (!row) break;
    const next = intOr(row.parent_id);
    if (!next) break;
    cur = next;
  }
  return cur;
}

function ticketFamilyIds(conn, tid) {
  const root = ticketRootId(conn, tid);
  if (!root) return [];
  const out = [], seen = new Set(), stack = [root];
  while (stack.length) {
    const cur = stack.pop();
    if (seen.has(cur)) continue;
    seen.add(cur); out.push(cur);
    for (const r of conn.prepare('SELECT id FROM tickets WHERE parent_id=?').all(cur)) stack.push(r.id);
  }
  return out;
}

// Subtree rooted at tid: itself plus all descendant tickets, WITHOUT the mother.
// Status sync flows downward only: finishing a mother finishes children, but
// working on a child never changes its mother.
function ticketSubtreeIds(conn, tid) {
  const out = [], seen = new Set(), stack = [intOr(tid)];
  while (stack.length) {
    const cur = stack.pop();
    if (!cur || seen.has(cur)) continue;
    seen.add(cur); out.push(cur);
    for (const r of conn.prepare('SELECT id FROM tickets WHERE parent_id=?').all(cur)) stack.push(r.id);
  }
  return out;
}

export function linkChildTicket(user, parentId, childId) {
  parentId = intOr(parentId); childId = intOr(childId);
  if (parentId <= 0 || childId <= 0) throw new ValueError('请填写有效的工单号');
  if (parentId === childId) throw new ValueError('不能把工单关联到自己');
  const p = db.prepare('SELECT * FROM tickets WHERE id=?').get(parentId);
  const c = db.prepare('SELECT * FROM tickets WHERE id=?').get(childId);
  if (!p || !c) throw new ValueError('工单不存在');
  if (intOr(c.parent_id)) throw new ValueError('该工单已经有母工单，不能重复关联');
  if (ticketRootId(db, parentId) === childId) throw new ValueError('不能把母工单关联到它自己的子工单下');
  db.transaction(() => {
    db.prepare("UPDATE tickets SET parent_id=?,updated_at=? WHERE id=?").run(parentId, nowStr(), childId);
    // Only the child subtree follows the mother's status; the mother's own
    // superiors are untouched.
    const subtree = ticketSubtreeIds(db, parentId);
    const ph = subtree.map(() => '?').join(',');
    db.prepare(`UPDATE tickets SET status=?,updated_at=? WHERE id IN (${ph})`).run(p.status || 'open', nowStr(), ...subtree);
  })();
  const who = user?.username || '管理员';
  const linkBody = `${who} 将两个工单关联为母/子工单：母工单结束时子工单会一起结束，关单留言也会同步到子工单（处理子工单不会自动结束母工单）。`;
  notify(p.uid, 'ticket', `工单 #${p.id} 已与工单 #${childId} 关联`, linkBody, `/ticket/${p.id}`, user?.uid, who);
  notify(c.uid, 'ticket', `工单 #${c.id} 已与工单 #${parentId} 关联`, linkBody, `/ticket/${c.id}`, user?.uid, who);
  return true;
}

export function unlinkChildTicket(user, parentId, childId) {
  parentId = intOr(parentId); childId = intOr(childId);
  const c = db.prepare('SELECT id,parent_id FROM tickets WHERE id=?').get(childId);
  if (!c || intOr(c.parent_id) !== parentId) throw new ValueError('该工单不是当前工单的子工单');
  db.prepare('UPDATE tickets SET parent_id=0,updated_at=? WHERE id=?').run(nowStr(), childId);
  return true;
}

export function setTicketStatus(user, id, status, note = '') {
  if (!hasPerm(user, 'ticket')) throw new ValueError('只有工单管理员可以操作');
  if (!['open', 'processing', 'done', 'rejected', 'closed'].includes(status)) throw new ValueError('无效状态');
  // Status flows downward only: changing a child never changes its mother.
  const ids = ticketSubtreeIds(db, id);
  if (!ids.length) throw new ValueError('工单不存在');
  const ph = ids.map(() => '?').join(',');
  const text = String(note || '').trim().slice(0, 100000);
  db.transaction(() => {
    db.prepare(`UPDATE tickets SET status=?,updated_at=? WHERE id IN (${ph})`).run(status, nowStr(), ...ids);
    // 关闭类状态（完成/驳回/已关闭）可附带一条处理备注，同步写入整棵工单树（与 v2 一致）。
    if (text && ['done', 'rejected', 'closed'].includes(status)) {
      for (const tid of ids) {
        const latest = db.prepare('SELECT content FROM ticket_replies WHERE ticket_id=? ORDER BY id DESC LIMIT 1').get(tid);
        if (latest && latest.content === text) continue;
        db.prepare('INSERT INTO ticket_replies(ticket_id,uid,username,is_admin,content,created_at) VALUES(?,?,?,?,?,?)')
          .run(tid, user.uid, user.username, 1, text, nowStr());
      }
    }
  })();
  return true;
}

export function closeTicketTree(user, id, note = '') {
  if (!hasPerm(user, 'ticket')) throw new ValueError('只有工单管理员可以操作');
  const ids = ticketSubtreeIds(db, id);
  if (!ids.length) throw new ValueError('工单不存在');
  const ph = ids.map(() => '?').join(',');
  db.prepare(`UPDATE tickets SET status='closed',updated_at=? WHERE id IN (${ph})`).run(nowStr(), ...ids);
  // The closing note is written to every ticket in the tree (once each) so the
  // same handling message is visible from any node.
  if (note) for (const tid of ids) {
    const latest = db.prepare('SELECT content FROM ticket_replies WHERE ticket_id=? ORDER BY id DESC LIMIT 1').get(tid);
    if (latest && latest.content === note) continue;
    db.prepare('INSERT INTO ticket_replies(ticket_id,uid,username,is_admin,content,created_at) VALUES(?,?,?,?,?,?)')
      .run(tid, user.uid, user.username, 1, String(note).slice(0, 100000), nowStr());
  }
  return true;
}

export function deleteTicket(user, id) {
  const t = db.prepare('SELECT * FROM tickets WHERE id=?').get(intOr(id));
  if (!t) throw new ValueError('工单不存在');
  if (Number(user.uid) !== Number(t.uid) && !hasPerm(user, 'ticket')) throw new ValueError('没有权限');
  db.transaction(() => {
    db.prepare('DELETE FROM ticket_replies WHERE ticket_id=?').run(t.id);
    // Children of a deleted ticket become top-level instead of keeping a dangling parent_id.
    db.prepare('UPDATE tickets SET parent_id=0 WHERE parent_id=?').run(t.id);
    db.prepare('DELETE FROM tickets WHERE id=?').run(t.id);
  })();
  return true;
}

// ---------- Problem sets ----------
export function listProblemLists(user, { page = 1, size = 50 } = {}) {
  const p = Math.max(1, intOr(page, 1)); const s = Math.min(100, Math.max(1, intOr(size, 50)));
  const where = "domain='public' OR owner_uid=?";
  const uid = user?.uid || 0;
  const total = db.prepare(`SELECT COUNT(*) n FROM problem_lists WHERE ${where}`).get(uid).n;
  const rows = db.prepare(`SELECT * FROM problem_lists WHERE ${where} ORDER BY id DESC LIMIT ? OFFSET ?`).all(uid, s, (p - 1) * s);
  return { total, page: p, size: s, lists: rows.map(l => ({ ...l, count: db.prepare('SELECT COUNT(*) n FROM problem_list_items WHERE list_id=?').get(l.id).n })) };
}

export function getProblemList(user, id) {
  const l = db.prepare('SELECT * FROM problem_lists WHERE id=?').get(intOr(id));
  if (!l) throw new ValueError('题单不存在');
  if (l.domain !== 'public' && Number(user?.uid || 0) !== Number(l.owner_uid)) throw new ValueError('题单不可见');
  const hiddenIds = contestHiddenProblemIds(user);
  const items = db.prepare(`SELECT i.*,p.title,p.difficulty,p.tags,p.domain,p.owner_uid,
      (SELECT username FROM users WHERE uid=p.owner_uid) AS owner_name
    FROM problem_list_items i LEFT JOIN problems p ON p.id=i.problem_id
    WHERE i.list_id=? ORDER BY i.sort_order,i.id`).all(l.id).map(it => {
    if (!hiddenIds.has(Number(it.problem_id))) return it;
    return { ...it, difficulty: '', tags: '', contest_hidden: true };
  });
  return { list: l, items };
}

export function createProblemList(user, data) {
  const title = String(data.title || '').trim().slice(0, 200);
  const description = String(data.description || '');
  assertNoSensitive(user, title, description);
  const info = db.prepare('INSERT INTO problem_lists(owner_uid,owner_name,title,description,domain,created_at,updated_at) VALUES(?,?,?,?,?,?,?)')
    .run(user.uid, user.username, title, description, data.domain === 'private' ? 'private' : 'public', nowStr(), nowStr());
  return Number(info.lastInsertRowid);
}
