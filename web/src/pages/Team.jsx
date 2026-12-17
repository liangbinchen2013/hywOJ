import React, { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { get, post } from '../api.js';
import { useApp } from '../context.jsx';
import { Card, Empty, UserLink, LoadError } from '../components/Common.jsx';
import { Markdown } from '../components/Markdown.jsx';
import { appConfirm } from '../alert.js';

const TABS = [['', '首页'], ['members', '成员'], ['problems', '题库'], ['lists', '题单'], ['contests', '比赛']];
const ROLE_LABEL = { owner: '团长', admin: '管理员', member: '成员' };

export default function Team() {
  const { id, tab: paramTab } = useParams();
  const navigate = useNavigate();
  const { me, toast } = useApp();
  const tab = TABS.some(([k]) => k === (paramTab || '')) ? (paramTab || '') : '';

  const [team, setTeam] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [members, setMembers] = useState([]);
  const [membersLocked, setMembersLocked] = useState(false);
  const [items, setItems] = useState([]);
  const [canManage, setCanManage] = useState(false);
  const [pending, setPending] = useState({});
  const [addValue, setAddValue] = useState('');
  const meUid = me?.uid || 0;

  const load = useCallback(async () => {
    setLoadError(null);
    try {
      const base = await get(`/teams/${id}`);
      setTeam(base.team); setCanManage(!!base.team?.can_manage); setLoadError(null);
      const suffix = tab ? `/${tab}` : '';
      if (tab === 'members') {
        // 成员列表需要登录：未登录时只提示一下，不要把整个团队页变成错误页。
        try {
          const d = await get(`/teams/${id}/members`);
          setMembers(d.members || []);
          setMembersLocked(false);
        } catch (e) {
          setMembers([]);
          setMembersLocked(e.status === 401 || e.status === 403);
        }
      } else if (tab) {
        const d = await get(`/teams/${id}${suffix}`); setItems(d.items || []);
        if (tab === 'contests') {
          const statuses = {};
          await Promise.all((d.items || []).filter(c => (c.domain || 'public') !== 'public').map(async c => {
            try { const s = await get(`/teams/${id}/contests/${c.id}/public-status`); statuses[c.id] = s.pending || 0; } catch { /* ignore */ }
          }));
          setPending(statuses);
        }
      }
    } catch (e) { setTeam(null); setLoadError(e); }
  }, [id, tab, toast, meUid]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { setAddValue(''); }, [tab]);

  async function act(path, body, msg) {
    try {
      await post(`/teams/${id}${path}`, body);
      if (msg) toast(msg, 'success');
      load();
    } catch (e) { toast(e.message, 'error'); }
  }

  if (loadError) return <Card title="团队"><LoadError error={loadError} onRetry={load} /></Card>;
  if (!team) return <Card title="团队"><div className="empty">加载中…</div></Card>;

  const timeState = c => {
    const now = new Date().toISOString().slice(0, 19).replace('T', ' ');
    return now < c.start_time ? '未开始' : now > c.end_time ? '已结束' : '进行中';
  };

  return <div className="team-page">
    <div className="tabs">
      {TABS.map(([k, label]) => <Link key={k} className={'tab' + (k === tab ? ' sel' : '')}
        to={`/team/${id}${k ? '/' + k : ''}`}>{label}</Link>)}
    </div>

    {tab === '' && <>
      <Card title={team.name} extra={
        <div className="row wrap" style={{ gap: 8 }}>
          {me && !team.my_role && team.join_mode === 'open' && <button className="btn sm primary" onClick={() => act('/join', {}, '已加入团队')}><i className="fa-solid fa-user-plus" aria-hidden="true" /> 加入团队</button>}
          {me && team.my_role && !team.is_owner && <button className="btn grey sm" onClick={() => act('/leave', {}, '已退出团队')}><i className="fa-solid fa-right-from-bracket" aria-hidden="true" /> 退出团队</button>}
          {canManage && <a className="btn sm" href={`/team/${id}/edit`} target="_blank" rel="noreferrer"><i className="fa-solid fa-gear" aria-hidden="true" /> 团队设置</a>}
        </div>
      }>
        <p className="meta">团长 <UserLink uid={team.owner_uid} name={team.owner_name} /> · 创建于 {team.created_at} · 加入方式：{team.join_mode === 'open' ? '开放加入' : '仅限邀请'}</p>
        <Markdown text={team.description || ''} />
      </Card>
      <Card title="团队概况">
        <div className="team-counts">
          <span>成员 <b>{team.counts.members}</b></span>
          <span>题目 <b>{team.counts.problems}</b></span>
          <span>题单 <b>{team.counts.lists}</b></span>
          <span>比赛 <b>{team.counts.contests}</b></span>
        </div>
      </Card>
    </>}

    {tab === 'members' && <>
      <Card title={`团队成员（${members.length}）`}>
        {membersLocked
          ? <Empty text="登录后查看团队成员" icon="fa-solid fa-user-lock" />
          : <div className="table-wrap"><table className="tbl">
          <thead><tr><th>成员</th><th>角色</th><th>加入时间</th><th>操作</th></tr></thead>
          <tbody>{members.map(m => <tr key={m.uid}>
            <td>{m.username ? <UserLink uid={m.uid} name={m.username} /> : `UID ${m.uid}`}</td>
            <td>{ROLE_LABEL[m.team_role] || m.team_role}</td>
            <td className="meta">{m.joined_at}</td>
            <td><div className="row" style={{ gap: 6 }}>
              {team.is_owner && m.team_role !== 'owner' && <button className="btn sm"
                onClick={() => act(`/members/${m.uid}/role`, { role: m.team_role === 'admin' ? 'member' : 'admin' })}>
                {m.team_role === 'admin' ? '取消管理员' : '设为管理员'}</button>}
              {canManage && m.team_role !== 'owner' && (team.is_owner || m.team_role === 'member') &&
                <button className="btn sm danger" onClick={async () => { if (await appConfirm(`移除成员 ${m.username || m.uid}？`, { title: '移除成员', danger: true, confirmText: '移除' })) act(`/members/${m.uid}/remove`, {}); }}>移除</button>}
            </div></td>
          </tr>)}</tbody>
        </table></div>}
      </Card>
      {canManage && <Card title="添加成员">
        <div className="row inline-form">
          <label className="field" style={{ flex: 3 }}><span>用户名或 UID</span>
            <input className="input" value={addValue} onChange={e => setAddValue(e.target.value)} placeholder="如 alice 或 12" /></label>
          <button className="btn primary" onClick={() => { act('/members/add', { identifier: addValue }, '已添加成员'); setAddValue(''); }}><i className="fa-solid fa-user-plus" aria-hidden="true" /> 添加成员</button>
        </div>
        <p className="meta">适用于关闭自由加入的团队；已封禁用户不能加入。</p>
      </Card>}
    </>}

    {tab === 'problems' && <>
      <Card title={`团队题库（${items.length}）`}>
        {items.length ? <div className="table-wrap"><table className="tbl">
          <thead><tr><th>编号</th><th>题目</th><th>难度</th><th>标签</th><th>操作</th></tr></thead>
          <tbody>{items.map(p => <tr key={p.id}>
            <td className="meta">#{p.id}</td>
            <td><Link to={`/problem/${p.id}`}>{p.title}</Link></td>
            <td className="meta">{p.contest_hidden ? '赛时隐藏' : p.difficulty}</td>
            <td className="meta">{p.contest_hidden ? '—' : p.tags}</td>
            <td>{canManage && <button className="btn sm danger" onClick={async () => { if (await appConfirm(`从团队题库移除题目 #${p.id}？`, { title: '移除题目', danger: true, confirmText: '移除' })) act(`/problems/${p.id}/remove`, {}); }}>移除</button>}</td>
          </tr>)}</tbody>
        </table></div> : <Empty text="暂无题目" />}
      </Card>
      {canManage && <Card title="添加题目">
        <div className="row inline-form">
          <label className="field" style={{ flex: 3 }}><span>题号</span>
            <input className="input" type="number" min="1" value={addValue} onChange={e => setAddValue(e.target.value)} placeholder="如 1001" /></label>
          <button className="btn primary" onClick={() => { act('/problems/add', { problem_id: addValue }, '已加入团队题库'); setAddValue(''); }}><i className="fa-solid fa-plus" aria-hidden="true" /> 加入团队题库</button>
        </div>
      </Card>}
    </>}

    {tab === 'lists' && <>
      <Card title={`团队题单（${items.length}）`}>
        {items.length ? <div className="table-wrap"><table className="tbl">
          <thead><tr><th>编号</th><th>题单</th><th>题数</th><th>操作</th></tr></thead>
          <tbody>{items.map(l => <tr key={l.id}>
            <td className="meta">#{l.id}</td>
            <td>{l.title}</td>
            <td className="meta">{l.problem_count || l.count || 0} 题</td>
            <td>{canManage && <button className="btn sm danger" onClick={async () => { if (await appConfirm(`从团队题单移除题单 #${l.id}？`, { title: '移除题单', danger: true, confirmText: '移除' })) act(`/lists/${l.id}/remove`, {}); }}>移除</button>}</td>
          </tr>)}</tbody>
        </table></div> : <Empty text="暂无题单" />}
      </Card>
      {canManage && <Card title="添加题单">
        <div className="row inline-form">
          <label className="field" style={{ flex: 3 }}><span>题单编号</span>
            <input className="input" type="number" min="1" value={addValue} onChange={e => setAddValue(e.target.value)} placeholder="如 3" /></label>
          <button className="btn primary" onClick={() => { act('/lists/add', { list_id: addValue }, '已加入团队题单'); setAddValue(''); }}><i className="fa-solid fa-plus" aria-hidden="true" /> 加入团队题单</button>
        </div>
      </Card>}
    </>}

    {tab === 'contests' && <>
      <Card title={`团队比赛（${items.length}）`}>
        {items.length ? <div className="table-wrap"><table className="tbl">
          <thead><tr><th>编号</th><th>比赛</th><th>时间</th><th>状态</th><th>操作</th></tr></thead>
          <tbody>{items.map(c => <tr key={c.id}>
            <td className="meta">#{c.id}</td>
            <td><Link to={`/contest/${c.id}`}>{c.title}</Link></td>
            <td className="meta">{c.start_time} ~ {c.end_time}</td>
            <td className="meta">{timeState(c)} {c.domain === 'public' ? '· 公开赛' : ''}</td>
            <td><div className="row" style={{ gap: 6 }}>
              {canManage && c.domain !== 'public' && (pending[c.id]
                ? <Link className="btn sm" to={`/ticket/${pending[c.id]}`}>已申请公开（#{pending[c.id]}）</Link>
                : <button className="btn sm" onClick={() => act(`/contests/${c.id}/apply-public`, {}, '已提交公开申请')}>申请公开赛</button>)}
              {canManage && <button className="btn sm danger" onClick={async () => { if (await appConfirm(`从团队比赛移除比赛 #${c.id}？`, { title: '移除比赛', danger: true, confirmText: '移除' })) act(`/contests/${c.id}/remove`, {}); }}>移除</button>}
            </div></td>
          </tr>)}</tbody>
        </table></div> : <Empty text="暂无比赛" />}
      </Card>
      {canManage && <Card title="添加比赛">
        <div className="row inline-form">
          <label className="field" style={{ flex: 3 }}><span>比赛编号</span>
            <input className="input" type="number" min="1" value={addValue} onChange={e => setAddValue(e.target.value)} placeholder="如 12" /></label>
          <button className="btn primary" onClick={() => { act('/contests/add', { contest_id: addValue }, '已加入团队比赛'); setAddValue(''); }}><i className="fa-solid fa-plus" aria-hidden="true" /> 加入团队比赛</button>
        </div>
      </Card>}
    </>}

  </div>;
}
