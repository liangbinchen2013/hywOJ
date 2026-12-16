import React, { useEffect, useMemo, useState } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { get, post, del } from '../api.js';
import { useApp } from '../context.jsx';
import { Card, Empty, LoadError, DifficultyTag, TagPill, UserLink } from '../components/Common.jsx';
import { Markdown } from '../components/Markdown.jsx';
import { appConfirm } from '../alert.js';

const LIST_TABS = [['desc', '题单简介'], ['problems', '题目列表']];

// List detail (/list/<id>): v2 风格选项卡（简介 / 题目列表）。
// 题单主人或管理员可增删题目、调整顺序、编辑与删除题单。
export default function List() {
  const { id } = useParams();
  const nav = useNavigate();
  const [sp, setSp] = useSearchParams();
  const { me, toast } = useApp();
  const tab = sp.get('tab') === 'problems' ? 'problems' : 'desc';
  const setTab = k => setSp(k === 'desc' ? {} : { tab: k });
  const [data, setData] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [tagColors, setTagColors] = useState({});
  const [newPid, setNewPid] = useState('');
  const [newNote, setNewNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [solved, setSolved] = useState(null);

  const load = () => {
    setLoadError(null);
    return get(`/problem-lists/${id}`).then(r => {
      setData(r); setLoadError(null);
    }).catch(e => { setData(null); setLoadError(e); });
  };

  useEffect(() => { load(); }, [id]);
  useEffect(() => {
    get('/tags').then(r => setTagColors(Object.fromEntries((r.tags || []).map(t => [t.name, t.color])))).catch(() => {});
  }, []);
  useEffect(() => {
    if (!me) { setSolved(null); return; }
    let cancelled = false;
    get('/me/ac-problems').then(r => { if (!cancelled) setSolved(new Set((r.ids || []).map(Number))); }).catch(() => { if (!cancelled) setSolved(null); });
    return () => { cancelled = true; };
  }, [me?.uid]);

  const canManage = useMemo(() => {
    if (!data || !me) return false;
    return Number(data.list.owner_uid) === Number(me.uid) || me.level !== 'user';
  }, [data, me]);

  if (loadError) return <Card><LoadError error={loadError} onRetry={load} /></Card>;
  if (!data) return <Card><div className="empty">加载中…</div></Card>;
  const { list, items } = data;
  const done = solved ? items.filter(it => solved.has(Number(it.problem_id))).length : 0;
  const pct = items.length ? Math.round(done * 100 / items.length) : 0;

  async function addItem() {
    const pid = Number(String(newPid).replace(/^[Pp]/, ''));
    if (!Number.isInteger(pid) || pid <= 0) return toast('请输入题目编号，如 1001', 'error');
    setBusy(true);
    try {
      await post(`/problem-lists/${list.id}/items`, { problem_id: pid, note: newNote.trim() });
      setNewPid(''); setNewNote(''); toast('已加入题单', 'success'); load();
    } catch (e) { toast(e.message, 'error'); }
    finally { setBusy(false); }
  }

  async function removeItem(pid, title) {
    if (!(await appConfirm(`从题单移除「${title || '#' + pid}」？题目本身不会被删除。`, { title: '移除题目', danger: true, confirmText: '移除' }))) return;
    try { await del(`/problem-lists/${list.id}/items/${pid}`); toast('已移除', 'success'); load(); }
    catch (e) { toast(e.message, 'error'); }
  }

  async function move(index, delta) {
    const next = items.map(i => i.problem_id);
    const j = index + delta;
    if (j < 0 || j >= next.length) return;
    [next[index], next[j]] = [next[j], next[index]];
    try { await post(`/problem-lists/${list.id}/order`, { ids: next }); load(); }
    catch (e) { toast(e.message, 'error'); }
  }

  async function removeList() {
    if (!(await appConfirm(`删除题单「${list.title}」？题单内的题目不会被删除。`, { title: '删除题单', danger: true, confirmText: '删除' }))) return;
    try { await del(`/problem-lists/${list.id}`); toast('题单已删除', 'success'); nav('/lists'); }
    catch (e) { toast(e.message, 'error'); }
  }

  return <div className="grid" style={{ gap: 14 }}>
    <div className="tabs" role="tablist">
      <Link className="tab" to="/lists">题单广场</Link>
      {LIST_TABS.map(([k, label]) => <button key={k} type="button" role="tab" aria-selected={tab === k}
        className={`tab${tab === k ? ' sel' : ''}`} onClick={() => setTab(k)}>{label}</button>)}
    </div>

    <Card title={`L${list.id} ${list.title || '无标题题单'}`} extra={<div className="row wrap">
      <span className={`tag ${list.domain === 'public' ? 'green' : 'grey'}`}>{list.domain === 'public' ? '公开' : '私有'}</span>
      {canManage && <>
        <a className="btn sm" href={`/list/${list.id}/edit`} target="_blank" rel="noreferrer">编辑题单</a>
        <button className="btn sm danger" onClick={removeList}>删除</button>
      </>}
    </div>}>
      <div className="meta">
        题单主人 <UserLink uid={list.owner_uid} name={list.owner_name} /> · {items.length} 道题 · 更新于 {list.updated_at || list.created_at}
      </div>
    </Card>

    {tab === 'desc' && <div className="grid cols-2">
      <Card title="题单说明">
        {list.description
          ? <div className="md"><Markdown text={list.description} /></div>
          : <p className="meta" style={{ margin: 0 }}>这份题单还没有简介。</p>}
      </Card>
      <Card title="题单信息">
        <div className="grid" style={{ gap: 10 }}>
          <div><div className="meta">创建者</div><UserLink uid={list.owner_uid} name={list.owner_name} /></div>
          <div><div className="meta">题目数</div>{items.length}</div>
          <div><div className="meta">创建 / 更新时间</div><span className="meta">{list.created_at || '—'} / {list.updated_at || '—'}</span></div>
          {me && items.length > 0 && <div>
            <div className="meta">我的完成度 <b>{done}/{items.length}</b>（{pct}%）</div>
            <div className="prog"><i style={{ width: `${pct}%` }} /></div>
          </div>}
          <div><button className="btn primary sm" onClick={() => setTab('problems')}>查看题目列表 →</button></div>
        </div>
      </Card>
    </div>}

    {tab === 'problems' && <Card title={`题目（${items.length}）`}>
      {canManage && <div className="row wrap" style={{ marginBottom: 12 }}>
        <input className="input" style={{ maxWidth: 170 }} placeholder="题目编号，如 1001" value={newPid}
          onChange={e => setNewPid(e.target.value)} onKeyDown={e => e.key === 'Enter' && addItem()} />
        <input className="input" style={{ maxWidth: 220 }} placeholder="备注（选填）" value={newNote}
          onChange={e => setNewNote(e.target.value)} onKeyDown={e => e.key === 'Enter' && addItem()} />
        <button className="btn primary sm" onClick={addItem} disabled={busy || !newPid.trim()}>加入题目</button>
        <span className="meta">按编号加入；用「上移 / 下移」调整顺序。</span>
      </div>}
      {items.length ? <div className="table-wrap"><table className="tbl">
        <thead><tr><th style={{ width: 56 }}>序</th><th style={{ width: 74 }}>编号</th><th>题目</th>
          <th style={{ width: 130 }}>难度</th><th>标签</th><th style={{ width: 90 }}>出题人</th>
          {canManage && <th style={{ width: 190 }}>操作</th>}</tr></thead>
        <tbody>{items.map((it, i) => <tr key={it.problem_id}>
          <td className="num meta">{i + 1}</td>
          <td className="num meta">P{it.problem_id}</td>
          <td><Link to={`/problem/${it.problem_id}`} style={{ fontWeight: 600 }}>{it.title || '（题目已不存在）'}</Link>
            {it.note && <div className="meta" style={{ marginTop: 2 }}>{it.note}</div>}</td>
          <td>{it.contest_hidden ? <span className="meta">赛时隐藏</span> : <DifficultyTag value={it.difficulty} />}</td>
          <td>{it.contest_hidden ? <span className="meta">—</span> : (it.tags || '').split(/[,，]/).map(s => s.trim()).filter(Boolean).slice(0, 3).map(t => (
            <TagPill key={t} name={t} color={tagColors[t]} />
          ))}</td>
          <td className="meta">{it.owner_name || (it.owner_uid ? `UID ${it.owner_uid}` : '—')}</td>
          {canManage && <td><div className="row wrap">
            <button className="btn sm" disabled={i === 0} onClick={() => move(i, -1)}>↑</button>
            <button className="btn sm" disabled={i === items.length - 1} onClick={() => move(i, 1)}>↓</button>
            <button className="btn sm danger" onClick={() => removeItem(it.problem_id, it.title)}>移除</button>
          </div></td>}
        </tr>)}</tbody>
      </table></div> : <Empty text="题单里还没有题目" />}
    </Card>}
  </div>;
}
