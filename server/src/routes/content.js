import { ok, fail, needLogin, needPerm, parseId } from './router.js';
import {
  listDiscussions, getDiscussion, createDiscussion, replyDiscussion, pinDiscussion,
  moveDiscussion, deleteDiscussion, deleteReply, updatePost,
  listArticles, getArticle, createArticle, updateArticle, deleteArticle, auditArticle,
  listTickets, getTicket, createTicket, replyTicket, setTicketStatus, closeTicketTree, deleteTicket,
  ticketAuthorEditAvailable, updateTicketByAuthor,
  linkChildTicket, unlinkChildTicket,
  listProblemLists, getProblemList, createProblemList,
} from '../core/content.js';
import { hasPerm } from '../auth.js';
import { db } from '../db.js';
import { intOr } from '../util.js';
import { contestSolutionBlock } from '../core/contestHide.js';

export function registerContentRoutes(r) {
  // Discussion
  r.get('/api/discussions', ctx => ok(listDiscussions({
    board: ctx.query.board, problemId: ctx.query.problem_id, page: ctx.query.page,
    size: ctx.query.preview === '1' ? 10 : 20,
  })));
  r.get('/api/discussions/:id', ctx => ok(getDiscussion(parseId(ctx, 'id'), { page: ctx.query.page, size: 50, viewer: ctx.user ? ctx.user.uid : 0 })));
  r.post('/api/discussions', ctx => { const u = needLogin(ctx); return ok({ id: createDiscussion(u, ctx.body) }, { status: 201 }); });
  r.post('/api/discussions/:id/reply', ctx => { const u = needLogin(ctx); return ok({ id: replyDiscussion(u, parseId(ctx, 'id'), ctx.body.content) }, { status: 201 }); });
  r.post('/api/discussions/:id/pin', ctx => { needPerm(ctx, 'discuss'); pinDiscussion(ctx.user, parseId(ctx, 'id'), ctx.body.pinned !== false); return ok({ ok: true }); });
  r.post('/api/discussions/:id/move', ctx => { needPerm(ctx, 'discuss'); moveDiscussion(ctx.user, parseId(ctx, 'id'), ctx.body.board, ctx.body.problem_id); return ok({ ok: true }); });
  r.del('/api/discussions/:id', ctx => { const u = needLogin(ctx); deleteDiscussion(u, parseId(ctx, 'id')); return ok({ ok: true }); });
  r.put('/api/discussions/:id', ctx => { const u = needLogin(ctx); updatePost(u, parseId(ctx, 'id'), ctx.body); return ok({ ok: true }); });
  r.del('/api/replies/:id', ctx => { const u = needLogin(ctx); deleteReply(u, parseId(ctx, 'id')); return ok({ ok: true }); });

  // Columns
  r.get('/api/articles', ctx => {
    const u = ctx.user;
    const mgr = u && (Number(u.uid) === 1 || hasPerm(u, 'solution'));
    return ok(listArticles({ category: ctx.query.category, q: ctx.query.q, page: ctx.query.page, size: 20, includeHidden: !!ctx.query.all && !!mgr, user: u }));
  });
  r.get('/api/articles/:id', async ctx => {
    const id = parseId(ctx, 'id');
    const a = db.prepare('SELECT category,problem_id FROM articles WHERE id=?').get(id);
    if (a && a.category === 'solution' && a.problem_id) {
      const [blocked, reason] = contestSolutionBlock(a.problem_id, ctx.user, intOr(ctx.query.contest_id));
      if (blocked) fail(reason, 403);
    }
    return ok({ article: getArticle(id, ctx.user, { raw: ctx.query.raw === '1' }) });
  });
  r.post('/api/articles', ctx => { const u = needLogin(ctx); return ok({ id: createArticle(u, ctx.body) }, { status: 201 }); });
  r.put('/api/articles/:id', ctx => { const u = needLogin(ctx); updateArticle(u, parseId(ctx, 'id'), ctx.body); return ok({ ok: true }); });
  r.del('/api/articles/:id', ctx => { const u = needLogin(ctx); deleteArticle(u, parseId(ctx, 'id')); return ok({ ok: true }); });
  r.post('/api/articles/:id/audit', ctx => {
    needPerm(ctx, 'solution');
    auditArticle(ctx.user, parseId(ctx, 'id'), ctx.body.approve !== false, ctx.body.note);
    return ok({ ok: true });
  });

  // Tickets
  r.get('/api/tickets', ctx => { const u = needLogin(ctx); return ok(listTickets(u, { status: ctx.query.status, page: ctx.query.page, size: 20, mine: ctx.query.mine === '1' })); });
  r.get('/api/tickets/:id', ctx => {
    const u = needLogin(ctx); const d = getTicket(u, parseId(ctx, 'id'), { page: ctx.query.page, size: 50 });
    d.can_author_edit = Number(u.uid) === Number(d.ticket.uid) && ticketAuthorEditAvailable(d.ticket);
    return ok(d);
  });
  r.post('/api/tickets', ctx => { const u = needLogin(ctx); return ok({ id: createTicket(u, ctx.body) }, { status: 201 }); });
  r.put('/api/tickets/:id', ctx => { const u = needLogin(ctx); updateTicketByAuthor(u, parseId(ctx, 'id'), ctx.body); return ok({ ok: true }); });
  r.post('/api/tickets/:id/reply', ctx => { const u = needLogin(ctx); replyTicket(u, parseId(ctx, 'id'), ctx.body.content); return ok({ ok: true }); });
  r.post('/api/tickets/:id/status', ctx => { needPerm(ctx, 'ticket'); setTicketStatus(ctx.user, parseId(ctx, 'id'), ctx.body.status, ctx.body.note); return ok({ ok: true }); });
  r.post('/api/tickets/:id/close', ctx => { needPerm(ctx, 'ticket'); closeTicketTree(ctx.user, parseId(ctx, 'id'), ctx.body.note); return ok({ ok: true }); });
  // Mother/child tickets: the owner or a ticket admin may link their own tickets.
  r.post('/api/tickets/:id/link-child', ctx => {
    const u = needLogin(ctx);
    const t = db.prepare('SELECT uid FROM tickets WHERE id=?').get(parseId(ctx, 'id'));
    if (!t) fail('工单不存在', 404);
    if (!(hasPerm(u, 'ticket') || Number(u.uid) === Number(t.uid))) fail('无权限关联子工单', 403);
    linkChildTicket(u, parseId(ctx, 'id'), ctx.body.child_id);
    return ok({ ok: true });
  });
  r.post('/api/tickets/:id/unlink-child', ctx => {
    const u = needLogin(ctx);
    const t = db.prepare('SELECT uid FROM tickets WHERE id=?').get(parseId(ctx, 'id'));
    if (!t) fail('工单不存在', 404);
    if (!(hasPerm(u, 'ticket') || Number(u.uid) === Number(t.uid))) fail('无权限解除关联', 403);
    unlinkChildTicket(u, parseId(ctx, 'id'), ctx.body.child_id);
    return ok({ ok: true });
  });
  r.del('/api/tickets/:id', ctx => { const u = needLogin(ctx); deleteTicket(u, parseId(ctx, 'id')); return ok({ ok: true }); });

  // Problem lists
  r.get('/api/problem-lists', ctx => ok(listProblemLists(ctx.user, { page: ctx.query.page, size: 50 })));
  r.get('/api/problem-lists/:id', ctx => ok(getProblemList(ctx.user, parseId(ctx, 'id'))));
  r.post('/api/problem-lists', ctx => { const u = needLogin(ctx); return ok({ id: createProblemList(u, ctx.body) }, { status: 201 }); });
}
