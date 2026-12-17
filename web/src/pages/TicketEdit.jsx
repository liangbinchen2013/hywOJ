import React, { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { get, post, put } from '../api.js';
import { useApp } from '../context.jsx';
import { Card, MdEditor, LoadError } from '../components/Common.jsx';
import { TICKET_KINDS as KINDS } from '../tickets.js';

// 独立页面：/tickets/new 新建工单，/ticket/:id/edit 修改工单（新标签页打开）。
export default function TicketEdit() {
  const { id } = useParams();
  const isNew = !id;
  const nav = useNavigate();
  const { me, toast } = useApp();
  const [form, setForm] = useState(isNew
    ? { kind: 'other', title: '', content: '', tag_item: '', problem_id: '', article_id: '' }
    : null);
  const [permDefs, setPermDefs] = useState([]);
  const [permSel, setPermSel] = useState({});
  const [loadError, setLoadError] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!isNew) return;
    get('/me/permissions')
      .then(d => setPermDefs((d.permissions || []).filter(p => p.key !== 'superadmin')))
      .catch(() => {});
  }, [isNew]);

  const load = () => {
    if (isNew) return;
    setLoadError(null);
    get(`/tickets/${id}`).then(r => {
      if (!r.can_author_edit) {
        setForm(null);
        setLoadError(new Error(Number(me?.uid) === Number(r.ticket?.uid) ? '本工单今天已修改过，明天可再次修改' : '只有发布者可以修改本工单'));
        return;
      }
      setForm({ title: r.ticket.title || '', content: r.ticket.content || '' });
    }).catch(e => { setForm(null); setLoadError(e); });
  };
  useEffect(() => { load(); }, [id]);

  if (!isNew && loadError) return <Card><LoadError error={loadError} onRetry={load} /></Card>;
  if (!form) return <Card>{me ? '加载中…' : '请先登录后再提交工单'}</Card>;

  const setF = (k, v) => setForm(f => ({ ...f, [k]: v }));

  async function save() {
    if (!form.title.trim()) return toast('请填写工单标题', 'error');
    if (!isNew && !form.content.trim()) return toast('请填写工单内容', 'error');
    setBusy(true);
    try {
      if (isNew) {
        if (!form.content.trim()) return toast('请填写工单内容', 'error');
        const payload = { ...form };
        if (form.kind === 'permission') {
          const items = Object.entries(permSel)
            .filter(([, action]) => action === 'grant' || action === 'revoke')
            .map(([target, action]) => ({ target, action }));
          if (!items.length) return toast('请至少选择一项要申请或解除的权限', 'error');
          payload.perm_items = items;
        }
        if (form.kind === 'tag') {
          if (!form.tag_item.trim()) return toast('请填写要申请的标签', 'error');
          payload.tag_item = form.tag_item.trim();
        }
        const r = await post('/tickets', payload);
        toast('工单已提交', 'success');
        nav(`/ticket/${r.id}`);
      } else {
        await put(`/tickets/${id}`, { title: form.title, content: form.content });
        toast('工单已修改', 'success');
        nav(`/ticket/${id}`);
      }
    } catch (e) { toast(e.message, 'error'); }
    finally { setBusy(false); }
  }

  return <div className="wide-page">
    <div className="page-head">
      <div>
        <h1>{isNew ? '新建工单' : `修改工单 #${id}`}</h1>
        <p className="meta">{isNew ? '说明问题与期望处理方式，管理员会尽快回复。' : <>每张工单每天只能修改一次；这里只修改标题和正文，类型与关联项保持不变。<Link to={`/ticket/${id}`}>返回工单</Link></>}</p>
      </div>
      <div className="row">
        <button className="btn" onClick={() => nav(isNew ? '/tickets' : `/ticket/${id}`)}>取消</button>
        <button className="btn primary" onClick={save} disabled={busy}>{busy ? '提交中…' : isNew ? '提交工单' : '保存修改'}</button>
      </div>
    </div>

    <Card title={isNew ? '工单内容' : '修改内容'}>
      {isNew && <label className="field"><span>类型</span>
        <select className="select" value={form.kind} onChange={e => setF('kind', e.target.value)}>
          {KINDS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
        </select></label>}
      <label className="field"><span>标题</span>
        <input className="input" maxLength={200} value={form.title} onChange={e => setF('title', e.target.value)} /></label>
      <label className="field"><span>内容</span>
        <MdEditor value={form.content} onChange={v => setF('content', v)} minHeight={260} /></label>
      {isNew && form.kind === 'permission' && <div className="field">
        <span>申请权限</span>
        <p className="meta" style={{ margin: '0 0 8px' }}>选择要申请授予或解除的权限项，管理员审批后会自动执行对应变更。</p>
        {permDefs.length ? <div className="grid cols-2" style={{ gap: 8 }}>
          {permDefs.map(p => <div key={p.key} className="row" style={{ gap: 8, alignItems: 'center', padding: '7px 9px', border: '1px solid var(--border)', borderRadius: 8 }}>
            <span style={{ minWidth: 108 }}>{p.name}{p.super_only ? <span className="meta">（仅超管可批）</span> : null}</span>
            <select className="select" style={{ width: 112 }} value={permSel[p.key] || ''}
              onChange={e => setPermSel(prev => ({ ...prev, [p.key]: e.target.value }))}>
              <option value="">不申请</option>
              <option value="grant">申请授予</option>
              <option value="revoke">申请解除</option>
            </select>
            <span className="meta" style={{ flex: 1, minWidth: 0 }}>{p.desc}</span>
          </div>)}
        </div> : <span className="meta">正在加载权限项…</span>}
      </div>}
      {isNew && form.kind === 'tag' && <label className="field">
        <span>申请的标签</span>
        <input className="input" maxLength={24} value={form.tag_item} onChange={e => setF('tag_item', e.target.value)}
          placeholder="最多 4 个汉字或 6 个英文字母，例如：青风" />
        <span className="meta">管理员通过后，标签会显示在你的用户名后方，颜色与用户名颜色一致。</span>
      </label>}
      {isNew && ['problem', 'problem_improve', 'publish', 'contest'].includes(form.kind) && <label className="field">
        <span>{form.kind === 'contest' ? '比赛 ID' : '题目 ID'}</span>
        <input className="input" value={form.problem_id} onChange={e => setF('problem_id', e.target.value)} /></label>}
      {isNew && form.kind === 'article' && <label className="field"><span>文章 ID</span>
        <input className="input" value={form.article_id} onChange={e => setF('article_id', e.target.value)} /></label>}
    </Card>
  </div>;
}
