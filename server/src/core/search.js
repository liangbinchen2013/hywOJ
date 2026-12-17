import { db } from '../db.js';
import { isSuperUser, hasPerm } from '../auth.js';
import { canViewProblem } from './problems.js';
import { publicContest } from './contests.js';
import { contestHiddenProblemIds, articleHiddenInContest } from './contestHide.js';

function articleListable(a, user) {
  const status = a.audit_status || '';
  if (!['', 'approved'].includes(status) && Number(a.uid) !== Number(user?.uid || 0) && !(isSuperUser(user) || hasPerm(user, 'solution'))) return false;
  if ((a.domain || 'public') === 'public') return true;
  return !!(user && (Number(user.uid) === Number(a.uid) || isSuperUser(user) || hasPerm(user, 'solution')));
}

function contestVisible(c, user) {
  const domain = c.domain || 'public';
  return domain === 'public' || !!(user && (isSuperUser(user) || hasPerm(user, 'contest') || Number(user.uid) === Number(c.owner_uid)));
}

// Global search across users, articles, public problems and visible discussions.
export function globalSearch(user, qRaw) {
  const q = String(qRaw || '').trim().slice(0, 80);
  if (!q) return { q: '', users: [], articles: [], problems: [], discussions: [] };
  const kw = `%${q}%`;

  const users = db.prepare(`SELECT uid,username,nickname,rating FROM users
    WHERE username LIKE ? OR nickname LIKE ? OR CAST(uid AS TEXT)=? ORDER BY uid LIMIT 10`).all(kw, kw, q);

  const hiddenIds = contestHiddenProblemIds(user);
  const articles = db.prepare(`SELECT a.*,
      (SELECT COUNT(*) FROM discussion_replies r WHERE r.post_id=a.id) AS dummy
    FROM articles a WHERE title LIKE ? OR content LIKE ? ORDER BY a.id DESC LIMIT 200`)
    .all(kw, kw).filter(a => articleListable(a, user) && !articleHiddenInContest(a, user, hiddenIds)).slice(0, 10)
    .map(({ content, ...a }) => a);

  const qLower = q.toLowerCase();
  const problems = db.prepare(`SELECT * FROM problems
    WHERE (title LIKE ? OR tags LIKE ? OR CAST(id AS TEXT) LIKE ?)
    ORDER BY id DESC LIMIT 200`).all(kw, kw, kw)
    .filter(p => canViewProblem(user, p))
    // 赛时隐藏题：只允许通过题号或标题命中，不能通过标签命中。
    .filter(p => {
      if (!hiddenIds.has(Number(p.id))) return true;
      return String(p.id) === q || String(p.title || '').toLowerCase().includes(qLower);
    })
    .slice(0, 10)
    .map(({ description, input_desc, output_desc, data_range, hint, sample_in, sample_out, ...p }) => {
      if (!hiddenIds.has(Number(p.id))) return p;
      return { ...p, difficulty: '', tags: '', allow_solution: 0, contest_hidden: true };
    });

  let discussions = db.prepare(`SELECT d.*,(SELECT COUNT(*) FROM discussion_replies r WHERE r.post_id=d.id) AS replies
    FROM discussions d WHERE d.title LIKE ? OR d.content LIKE ? ORDER BY d.id DESC LIMIT 300`).all(kw, kw);
  discussions = discussions.filter(d => {
    if (d.board !== 'notice') return true;
    if (Number(user?.uid || 0) === Number(d.uid)) return true;
    return isSuperUser(user) || hasPerm(user, 'discuss');
  }).slice(0, 10).map(({ content, ...d }) => d);

  const contests = db.prepare('SELECT * FROM contests ORDER BY id DESC LIMIT 200').all()
    .filter(c => contestVisible(c, user) && (String(c.title).includes(q) || String(c.description || '').includes(q)))
    .slice(0, 10).map(c => { const { description, problem_ids, ...rest } = publicContest(c); return rest; });

  return { q, users, articles, problems, discussions, contests };
}
