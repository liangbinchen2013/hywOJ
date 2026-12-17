import React, { useCallback, useEffect, useState, Suspense } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { get, put, post } from '../api.js';
import { useApp } from '../context.jsx';
import { Card, StatusTag, LoadError, Avatar, UserTag, updateUserMeta, DifficultyTag, Empty, Loading } from '../components/Common.jsx';
import { difficultyOf } from '../difficulty.js';

const LazyMarkdown = React.lazy(() => import('../components/Markdown.jsx').then(m => ({ default: m.Markdown })));
const PROFILE_TABS = [['home', '主页'], ['practice', '练习'], ['articles', '专栏'], ['rating', 'Rating'], ['guzhi', '估值']];
const LEVEL_LABELS = { super: '超级管理员', senior: '高级管理', admin: '管理员', user: '普通用户' };
const ARTICLE_CATS = { solution: '题解', travel: '游记', other: '其他' };
const GUZHI_ITEMS = [
  ['credit', '基础信用', '正常使用账号获得基础分；账号被封禁清零，禁言等处罚扣分，之后随时间逐步恢复'],
  ['community', '社区贡献', '通过审核的题解、专栏文章、讨论与举办公开赛；长期无贡献会缓慢下降'],
  ['contest', '比赛情况', '参加计入 Rating 的比赛即可加分，名次越高分越多；长期不参赛会缓慢下降'],
  ['practice', '练习情况', '在公开题库通过题目，按题目难度非线性加分；长期不刷题会缓慢下降'],
  ['achievement', '获得成就', '通过高难度题、题解人气、比赛前三名、Rating 峰值等站内成就'],
];

export default function UserPage({ settings = false }) {
  const { uid } = useParams();
  const { me, toast, refresh } = useApp();
  const [sp, setSp] = useSearchParams();
  const tabParam = sp.get('tab') || 'home';
  const tab = PROFILE_TABS.some(([k]) => k === tabParam) ? tabParam : 'home';
  const setTab = k => setSp(k === 'home' ? {} : { tab: k });

  const [data, setData] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [guzhi, setGuzhi] = useState(null);
  const [practice, setPractice] = useState(null);
  const [userArticles, setUserArticles] = useState(null);
  const [history, setHistory] = useState(null);
  const [tabErr, setTabErr] = useState(null);
  const [tabTick, setTabTick] = useState(0);
  const [form, setForm] = useState({
    nickname: '', home_text: '', avatar: '', tag: '', old_password: '', new_password: '',
    new_username: '', username_password: '', confirm_name: '', pm_off: false, hide_purple: false,
  });

  const loadUser = useCallback(() => {
    if (!uid) return;
    setLoadError(null);
    Promise.all([
      get(`/users/${uid}`),
      get(`/users/${uid}/guzhi`).catch(() => null),
    ]).then(([r, gz]) => { setData(r); setGuzhi(gz); setLoadError(null); })
      .catch(e => { setData(null); setGuzhi(null); setLoadError(e); });
  }, [uid]);

  useEffect(() => {
    if (settings) {
      if (me) setForm(f => ({
        ...f, nickname: me.nickname || '', home_text: me.home_text || '', avatar: me.avatar || '',
        tag: me.tag || '', pm_off: !!me.pm_off, hide_purple: !!me.hide_purple,
      }));
      return;
    }
    loadUser();
  }, [uid, settings, me, loadUser]);

  useEffect(() => {
    if (settings || !uid) return undefined;
    let cancelled = false;
    setTabErr(null);
    if (tab === 'practice') {
      setPractice(null);
      get(`/users/${uid}/practice`).then(r => { if (!cancelled) setPractice(r); }).catch(e => { if (!cancelled) setTabErr(e); });
    } else if (tab === 'articles') {
      setUserArticles(null);
      get(`/users/${uid}/articles`).then(r => { if (!cancelled) setUserArticles(r.articles || []); }).catch(e => { if (!cancelled) setTabErr(e); });
    } else if (tab === 'rating') {
      setHistory(null);
      get(`/users/${uid}/rating-history`).then(r => { if (!cancelled) setHistory(r.rows || []); }).catch(e => { if (!cancelled) setTabErr(e); });
    }
    return () => { cancelled = true; };
  }, [uid, tab, tabTick, settings]);

  async function saveProfile() {
    try {
      const r = await put('/me', { nickname: form.nickname, home_text: form.home_text, avatar: form.avatar, tag: form.tag });
      if (r?.me) {
        updateUserMeta(r.me.uid, { avatar: r.me.avatar || '', name_class: r.me.name_class || 'gray', tag: r.me.tag || '' });
        setForm(f => ({ ...f, tag: r.me.tag || '' }));
      }
      toast('已保存', 'success'); refresh();
    } catch (e) { toast(e.message, 'error'); }
  }
  async function savePassword() {
    try { await post('/me/password', { old_password: form.old_password, new_password: form.new_password }); toast('密码已修改', 'success'); setForm(f => ({ ...f, old_password: '', new_password: '' })); }
    catch (e) { toast(e.message, 'error'); }
  }
  async function saveHidePurple() {
    try {
      const r = await post('/me/hide-purple', { hide_purple: form.hide_purple });
      if (r?.me) updateUserMeta(r.me.uid, { avatar: r.me.avatar || '', name_class: r.me.name_class || 'gray', tag: r.me.tag || '' });
      toast(r?.me?.hide_purple ? '已开启藏紫：改用估值颜色并隐藏专属标签' : '已关闭藏紫：恢复紫名与专属标签', 'success');
      refresh();
    } catch (e) { toast(e.message, 'error'); }
  }

  if (settings) return <div>
    <div className="page-head">
      <div>
        <h1>个人设置</h1>
        <p className="meta">管理个人资料、私信偏好与账号安全</p>
      </div>
      <Link className="btn sm" to={me ? `/user/${me.uid}` : '/'}>
        <i className="fa-solid fa-arrow-left" aria-hidden="true" /> 返回个人中心
      </Link>
    </div>
    <div className="grid cols-2">
      <Card title="个人资料">
        <div className="avatar-editor">
          <Avatar src={form.avatar} name={form.nickname || me?.username} size={72} />
          <label className="field" style={{ flex: 1, marginBottom: 0 }}>
            <span>头像链接（站外图床）</span>
            <input className="input" type="url" maxLength={1000} placeholder="https://example.com/avatar.png"
              value={form.avatar} onChange={e => setForm(f => ({ ...f, avatar: e.target.value }))} />
            <small className="meta">支持 http:// 或 https:// 图片链接；留空则使用默认头像。</small>
          </label>
        </div>
        <label className="field"><span>昵称</span><input className="input" value={form.nickname} onChange={e => setForm(f => ({ ...f, nickname: e.target.value }))} /></label>
        {me && me.level && me.level !== 'user' && (
          <label className="field">
            <span>专属标签</span>
            <input className="input" maxLength={6} placeholder="例如：吉祥物" value={form.tag}
              onChange={e => setForm(f => ({ ...f, tag: e.target.value }))} />
            <small className="meta">全站显示在用户名旁，仅支持中英文，最多 4 个汉字或 6 个英文字母；留空不显示。</small>
          </label>
        )}
        <label className="field"><span>个人简介</span><textarea className="textarea" value={form.home_text} onChange={e => setForm(f => ({ ...f, home_text: e.target.value }))} /></label>
        <button className="btn primary" onClick={saveProfile}>保存资料</button>
      </Card>
      {me && me.level && me.level !== 'user' && (
        <Card title="管理显示 · 藏紫">
          <div className="meta" style={{ marginBottom: 8 }}>开启后，你在全站改用估值（咕值）颜色显示用户名，并隐藏专属标签；管理权限与身份不受影响。</div>
          <label className="field"><span>隐藏紫名与专属标签</span>
            <input type="checkbox" checked={form.hide_purple} onChange={e => setForm(f => ({ ...f, hide_purple: e.target.checked }))} />
            <small className="meta">关闭时管理成员仍显示紫名与专属标签。</small>
          </label>
          <button className="btn primary" onClick={saveHidePurple}>保存显示设置</button>
        </Card>
      )}
      <Card title="私信">
        <div className="meta" style={{ marginBottom: 8 }}>关闭后普通用户无法再给你发送私信；管理员仍可送达。</div>
        <label className="field"><span>不接收私信</span>
          <input type="checkbox" checked={form.pm_off} onChange={e => setForm(f => ({ ...f, pm_off: e.target.checked }))} />
        </label>
        <button className="btn primary" onClick={async () => {
          try { const r = await post('/me/pm', { pm_off: form.pm_off }); toast(r.message, 'success'); refresh(); }
          catch (e) { toast(e.message, 'error'); }
        }}>保存私信设置</button>
      </Card>
      <Card title="修改密码">
        <label className="field"><span>原密码</span><input className="input" type="password" value={form.old_password} onChange={e => setForm(f => ({ ...f, old_password: e.target.value }))} /></label>
        <label className="field"><span>新密码</span><input className="input" type="password" value={form.new_password} onChange={e => setForm(f => ({ ...f, new_password: e.target.value }))} /></label>
        <button className="btn primary" onClick={savePassword}>修改密码</button>
      </Card>
      <Card title="修改用户名">
        <div className="meta" style={{ marginBottom: 8 }}>30 天内只能修改一次，所有署名与登录目录会同步更新。</div>
        <label className="field"><span>新用户名</span><input className="input" value={form.new_username} onChange={e => setForm(f => ({ ...f, new_username: e.target.value }))} /></label>
        <label className="field"><span>当前密码</span><input className="input" type="password" value={form.username_password} onChange={e => setForm(f => ({ ...f, username_password: e.target.value }))} /></label>
        <button className="btn primary" onClick={async () => {
          try {
            const r = await post('/me/rename', { username: form.new_username, password: form.username_password });
            toast(r.message, 'success'); refresh();
          } catch (e) { toast(e.message, 'error'); }
        }}>确认改名</button>
      </Card>
      <Card title="申请注销账号">
        <div className="meta" style={{ marginBottom: 8 }}>提交注销工单，由管理员处理；不会直接删除数据。</div>
        <label className="field"><span>输入用户名确认</span><input className="input" value={form.confirm_name} onChange={e => setForm(f => ({ ...f, confirm_name: e.target.value }))} /></label>
        <button className="btn danger" onClick={async () => {
          try { await post('/me/deactivate', { confirm_name: form.confirm_name }); toast('注销申请已提交', 'success'); }
          catch (e) { toast(e.message, 'error'); }
        }}>提交申请</button>
      </Card>
    </div>
  </div>;

  if (loadError) return <Card><LoadError error={loadError} onRetry={loadUser} /></Card>;
  if (!data) return <Card>加载中…</Card>;
  const u = data.user;
  const isSelf = Number(me?.uid) === Number(u.uid);
  const passedGroups = (() => {
    if (!practice?.passed) return [];
    const map = new Map();
    for (const p of practice.passed) {
      const d = difficultyOf(p.difficulty);
      if (!map.has(d.level)) map.set(d.level, { level: d.level, name: d.name, items: [] });
      map.get(d.level).items.push(p);
    }
    return [...map.values()].sort((a, b) => a.level - b.level);
  })();
  const ratingSeq = history?.length
    ? [Number(history[history.length - 1].old_rating ?? 1500), ...history.slice().reverse().map(h => Number(h.new_rating ?? 1500))]
    : [];
  const ratingLo = ratingSeq.length ? Math.min(...ratingSeq) : 0;
  const ratingHi = ratingSeq.length ? Math.max(...ratingSeq) : 1;
  const ratingSpan = Math.max(1, ratingHi - ratingLo);

  return <div className="grid" style={{ gap: 14 }}>
    <Card title={<span className="profile-title"><Avatar src={u.avatar} name={u.username} size={44} /><span className={`uc-${u.name_class || 'gray'}`}>{u.username}<UserTag value={u.tag} tone={u.name_class} /></span></span>} extra={<div className="row wrap" style={{ gap: 8 }}>
      <span className="meta">UID {u.uid}</span>
      {isSelf && <Link className="btn sm" to="/settings"><i className="fa-solid fa-gear" aria-hidden="true" /> 个人设置</Link>}
    </div>}>
      <div className="grid cols-4" style={{ gap: '12px 16px' }}>
        <div><div className="meta">用户名</div>@{u.username}</div>
        <div><div className="meta">身份</div>{LEVEL_LABELS[u.level] || u.level || '普通用户'}</div>
        <div><div className="meta">Rating</div><b style={{ color: 'var(--primary)' }}>{u.rating ?? 1500}</b> <span className="meta">最高 {u.rating_max ?? 1500}</span></div>
        <div><div className="meta">信用分</div>{u.credit ?? 100}/100</div>
        <div><div className="meta">估值</div>{guzhi ? <b className={guzhi.level?.class || ''}>{guzhi.total} · {guzhi.level?.name || ''}</b> : <span className="meta">—</span>}</div>
        <div><div className="meta">注册时间</div>{u.created_at || '—'}</div>
        <div><div className="meta">状态</div>{u.is_banned ? <span className="tag red">已封禁</span> : u.is_muted ? <span className="tag orange">禁言中</span> : <span className="tag green">正常</span>}</div>
        <div><div className="meta">提交 / 通过</div>{data.stats.submissions} / {data.stats.accepted}</div>
      </div>
    </Card>

    <div className="tabs profile-tabs" role="tablist">
      {PROFILE_TABS.map(([k, label]) => <button key={k} type="button" role="tab" aria-selected={tab === k}
        className={`tab${tab === k ? ' sel' : ''}`} onClick={() => setTab(k)}>{label}</button>)}
    </div>

    {tab === 'home' && <div className="grid" style={{ gap: 14 }}>
      <Card title="个人简介">
        {u.home_text
          ? <div className="md"><Suspense fallback={<span className="meta">正在渲染…</span>}><LazyMarkdown text={u.home_text} /></Suspense></div>
          : <p className="meta" style={{ margin: 0 }}>{isSelf ? '还没有填写个人简介，可以在个人设置里添加。' : '这个人很懒，什么也没有留下。'}</p>}
      </Card>
      <Card title="数据统计">
        <div className="grid cols-4">
          {[['提交数', data.stats.submissions], ['通过数', data.stats.accepted], ['出题数', data.stats.problems], ['文章数', data.stats.articles]].map(([k, v]) => (
            <div key={k} className="stat-box"><b>{v}</b><span>{k}</span></div>
          ))}
        </div>
      </Card>
      <Card title="最近提交" extra={<Link className="meta" to={`/submissions?uid=${u.uid}`}>查看全部 →</Link>}>
        {data.recent?.length ? <div className="table-wrap"><table className="tbl">
          <thead><tr><th>编号</th><th>题目</th><th>状态</th><th>得分</th><th>时间</th></tr></thead>
          <tbody>{data.recent.map(s => <tr key={s.id}>
            <td><Link to={`/submission/${s.id}`}>#{s.id}</Link></td>
            <td><Link to={`/problem/${s.problem_id}`}>#{s.problem_id}</Link></td>
            <td><StatusTag value={s.status} /></td><td>{s.score}</td><td className="meta">{s.created_at}</td>
          </tr>)}</tbody>
        </table></div> : <div className="meta">暂无提交</div>}
      </Card>
    </div>}

    {tab !== 'home' && tabErr && <Card><LoadError error={tabErr} onRetry={() => setTabTick(t => t + 1)} /></Card>}

    {tab === 'practice' && !tabErr && (!practice ? <Card><Loading /></Card> : <div className="grid" style={{ gap: 14 }}>
      <Card title={`近 ${practice.days || 180} 天练习热力图`} extra={<span className="meta">共 {practice.total_ac} 次通过</span>}>
        <div className="heat-grid">
          {(practice.daily || []).map(d => {
            const lvl = d.count === 0 ? 0 : (d.count === 1 ? 1 : (d.count <= 3 ? 2 : (d.count <= 6 ? 3 : 4)));
            return <div key={d.date} className={`heat-cell heat-${lvl}`} title={`${d.date} · ${d.count} 题`} />;
          })}
        </div>
        <div className="row" style={{ gap: 6, marginTop: 8 }}>
          <span className="meta">少</span>
          {[0, 1, 2, 3, 4].map(i => <span key={i} className={`heat-cell heat-${i}`} />)}
          <span className="meta">多</span>
          <span className="meta" style={{ marginLeft: 'auto' }}>按每天通过次数统计</span>
        </div>
      </Card>
      <Card title="已通过题目" extra={practice.passed ? <span className="meta">共 {practice.passed.length} 题</span> : null}>
        {practice.passed === null
          ? <p className="meta" style={{ margin: 0 }}>通过题目明细仅本人和拥有用户管理权限的管理员可见。</p>
          : !passedGroups.length ? <Empty text="还没有通过题目" />
            : <div className="grid" style={{ gap: 12 }}>
              {passedGroups.map(g => <div key={g.level} className="row wrap" style={{ gap: 8, alignItems: 'flex-start' }}>
                <DifficultyTag value={g.name} />
                <span className="meta" style={{ minWidth: 44 }}>{g.items.length} 题</span>
                <div className="row wrap" style={{ gap: 6, flex: 1 }}>
                  {g.items.map(p => <Link key={p.id} to={`/problem/${p.id}`} className="tag grey" title={p.title}>#{p.id} {p.title}</Link>)}
                </div>
              </div>)}
            </div>}
      </Card>
    </div>)}

    {tab === 'articles' && !tabErr && (!userArticles ? <Card><Loading /></Card> : <Card title={`${u.username} 的专栏文章`} extra={isSelf && <a className="btn primary sm" href="/article/new" target="_blank" rel="noreferrer">写文章</a>}>
      {userArticles.length ? <div>
        {userArticles.map(a => <div key={a.id} style={{ padding: '12px 0', borderBottom: '1px solid var(--border)' }}>
          <div className="row wrap" style={{ justifyContent: 'space-between', gap: 8 }}>
            <Link to={`/article/${a.id}`} style={{ fontWeight: 600, fontSize: 15 }}>{a.title}</Link>
            <span className="tag grey">{ARTICLE_CATS[a.category] || a.category}</span>
          </div>
          <div className="meta" style={{ marginTop: 4 }}>
            {a.created_at} · {a.views || 0} 次阅读
            {a.audit_status === 'pending' ? ' · 审核中' : ''}
            {a.domain === 'private' ? ' · 私有' : ''}
          </div>
        </div>)}
      </div> : <Empty text="还没有专栏文章" />}
    </Card>)}

    {tab === 'rating' && !tabErr && (!history ? <Card><Loading /></Card> : !history.length
      ? <Card><p className="meta" style={{ margin: 0 }}>还没有参加过计分比赛，参加一场计入 Rating 的比赛后就会出现在这里。</p></Card>
      : <div className="grid" style={{ gap: 14 }}>
        <Card title="Rating 变化" extra={<span className="meta">共 {history.length} 场计分比赛 · 当前 {u.rating ?? 1500} · 最高 {u.rating_max ?? 1500}</span>}>
          <div className="rating-spark">
            {ratingSeq.map((v, i) => <i key={i} style={{ height: `${Math.max(8, Math.round((v - ratingLo) * 100 / ratingSpan))}%` }} title={String(v)} />)}
          </div>
        </Card>
        <Card title="Rating 历史">
          <div className="table-wrap"><table className="tbl">
            <thead><tr><th>比赛</th><th style={{ width: 80 }}>名次</th><th style={{ width: 140 }}>Rating</th><th style={{ width: 90 }}>变化</th><th style={{ width: 160 }}>时间</th></tr></thead>
            <tbody>{history.map(h => <tr key={h.id}>
              <td><Link to={`/contest/${h.contest_id}`}>{h.contest_title || `比赛 #${h.contest_id}`}</Link></td>
              <td className="num">#{h.rank}</td>
              <td className="num">{h.old_rating} → <b>{h.new_rating}</b></td>
              <td className={`num ${h.delta > 0 ? 'rt-up' : h.delta < 0 ? 'rt-down' : 'meta'}`}>{h.delta > 0 ? `+${h.delta}` : h.delta}</td>
              <td className="meta">{h.created_at}</td>
            </tr>)}</tbody>
          </table></div>
        </Card>
      </div>)}

    {tab === 'guzhi' && (!guzhi ? <Card><Empty text="暂无估值数据" /></Card> : <div className="grid" style={{ gap: 14 }}>
      <Card title="用户估值（咕值）" extra={<span className="meta">最近更新：{guzhi.updated_at || '—'}</span>}>
        <div className={`gz-total ${guzhi.level?.class || ''}`}>{guzhi.total ?? 0} <span className="gz-legend">/ 500 · {guzhi.level?.name || '灰名'}</span></div>
        <p className="meta" style={{ marginBottom: 0 }}>用户名颜色由总分决定：<span className="gz-gray">灰名 0~99</span> ·
          <span className="gz-blue">蓝名 100~119</span> · <span className="gz-green">绿名 120~169</span> ·
          <span className="gz-orange">橙名 170~229</span> · <span className="gz-red">红名 230~500</span>；
          作弊者固定棕名，管理成员默认紫名（可在个人设置开启「藏紫」改按估值颜色显示）。正常情况下每周重算一次。</p>
      </Card>
      <Card title="分项明细">
        {GUZHI_ITEMS.map(([k, label, desc]) => {
          const v = Math.max(0, Math.min(100, Number(guzhi.items?.[k]) || 0));
          return <div className="gz-item" key={k}>
            <div className="lab"><span><b>{label}</b> <span className="gz-legend">{desc}</span></span><span><b>{v}</b> / 100</span></div>
            <div className="gz-bar"><i style={{ width: `${v}%` }} /></div>
          </div>;
        })}
      </Card>
    </div>)}
  </div>;
}
