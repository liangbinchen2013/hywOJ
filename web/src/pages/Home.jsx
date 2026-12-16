import React, { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { motion } from 'framer-motion';
import { get, post } from '../api.js';
import { useApp } from '../context.jsx';
import { useTheme } from '../theme/ThemeContext.jsx';
import { Card, UserLink, UserAvatar } from '../components/Common.jsx';

const RULE_LABELS = {
  ioi: 'IOI', oi: 'OI', icpc: 'ICPC', leduo: '乐多', atcoder: 'AtCoder',
  codeforces: 'Codeforces', ioi_strict: 'IOI（严格）',
};
const BOARD_LABELS = { academic: '学术版', problem: '题目版', notice: '站务版' };

function parseLocalTime(s) {
  const d = new Date(String(s || '').trim().replace(' ', 'T'));
  return Number.isNaN(d.getTime()) ? null : d;
}

function shortTime(s) {
  const d = parseLocalTime(s);
  if (!d) return String(s || '');
  const p = n => String(n).padStart(2, '0');
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function phaseOf(contest, nowMs) {
  const start = parseLocalTime(contest.start_time);
  const end = parseLocalTime(contest.end_time);
  if (start && nowMs < start.getTime()) return 'before';
  if (end && nowMs > end.getTime()) return 'ended';
  if (start && end) return 'running';
  return contest.phase || 'ended';
}

function countdownText(startTime, nowMs) {
  const start = parseLocalTime(startTime);
  if (!start) return '';
  const ms = start.getTime() - nowMs;
  if (ms <= 0) return '';
  const totalMin = Math.ceil(ms / 60000);
  const days = Math.floor(totalMin / 1440);
  const hours = Math.floor((totalMin % 1440) / 60);
  const mins = totalMin % 60;
  let text = '';
  if (days > 0) text += `${days}天`;
  if (days > 0 || hours > 0) text += `${hours}时`;
  return `${text}${mins}分后`;
}

export default function Home() {
  const { site, me, toast, setFieldIntensity, FIELD_INTENSITY } = useApp();
  const { quoteKind } = useTheme();
  const navigate = useNavigate();
  const [contests, setContests] = useState([]);
  const [posts, setPosts] = useState([]);
  const [query, setQuery] = useState('');
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [checkin, setCheckin] = useState(null);
  const [checkinBusy, setCheckinBusy] = useState(false);

  useEffect(() => {
    get('/contests?preview=1').then(r => setContests(r.contests || [])).catch(() => {});
    get('/discussions?preview=1').then(r => setPosts(r.posts || [])).catch(() => {});
  }, []);

  useEffect(() => {
    if (!me) { setCheckin(null); return; }
    let cancelled = false;
    get('/checkin')
      .then(r => { if (!cancelled) setCheckin(r); })
      .catch(() => { if (!cancelled) setCheckin({ checked_in: false, streak: 0, max_streak: 0, total: 0 }); });
    return () => { cancelled = true; };
  }, [me?.uid]);

  async function handleCheckin() {
    if (!me || checkinBusy || checkin?.checked_in) return;
    setCheckinBusy(true);
    try {
      const r = await post('/checkin', {});
      setCheckin(r);
      toast(r.already ? '今日已签到' : `签到成功，已连续签到 ${r.streak} 天`, 'success');
    } catch (e) {
      toast(e.message || '签到失败', 'error');
    } finally {
      setCheckinBusy(false);
    }
  }

  useEffect(() => {
    const timer = setInterval(() => setNowMs(Date.now()), 30000);
    return () => clearInterval(timer);
  }, []);

  const onSearchChange = (v) => {
    setQuery(v);
    setFieldIntensity(FIELD_INTENSITY[v ? 'typing' : 'focused']);
  };
  // 名言按主题偏好取「金句」或「梗」，该类型未配置时回退到随机一条。
  // site 未返回前先显示占位骨架，避免先弹出默认名言、加载完再更换造成闪变。
  const heroQuote = site ? (site.quotes_by_kind?.[quoteKind] || site.quote || null) : null;
  return (
    <div>
      <div className="hero-grid">
        <motion.div className="hero" initial={{ opacity: 0, y: 16 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: .4 }}>
          <div className="hero-content">
            <h1>hywOJ · 在线评测系统</h1>
            <form className="hero-search" role="search" onSubmit={(e) => {
              e.preventDefault();
              if (query.trim()) navigate(`/search?q=${encodeURIComponent(query.trim())}`);
            }}>
              <i className="fa-solid fa-magnifying-glass" aria-hidden="true" />
              <input
                type="text"
                value={query}
                placeholder="搜索题目、文章或用户"
                aria-label="站内搜索"
                autoComplete="off"
                onChange={(e) => onSearchChange(e.target.value)}
                onFocus={() => setFieldIntensity(FIELD_INTENSITY[query ? 'typing' : 'focused'])}
                onBlur={() => setFieldIntensity(FIELD_INTENSITY.idle)}
              />
              <button type="submit" className="hero-search-btn">搜索</button>
            </form>
          </div>
        </motion.div>

        <div className="hero-side">
          <motion.div className="hero-checkin" initial={{ opacity: 0, y: 16 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: .4, delay: .05 }}>
            <div className="hero-checkin-head">
              <span className="hero-checkin-title"><i className="fa-solid fa-calendar-check" aria-hidden="true" />每日签到</span>
              {me && <span className="meta">{checkin?.checked_in ? '今日已签到' : '打卡累计连签'}</span>}
            </div>
            {!me ? (
              <div className="hero-checkin-guest">
                <span>登录后即可参与每日签到</span>
                <Link to="/login" className="btn sm primary">去登录</Link>
              </div>
            ) : (
              <div className="hero-checkin-body">
                <div>
                  <div className="hero-checkin-streak">
                    <b>{checkin ? checkin.streak : '—'}</b>
                    <span>天连续签到</span>
                  </div>
                  {!!checkin?.total && <div className="hero-checkin-meta">最长连签 {checkin.max_streak} 天 · 累计 {checkin.total} 天</div>}
                </div>
                <button type="button" className="btn primary" disabled={checkinBusy || !checkin || checkin.checked_in} onClick={handleCheckin}>
                  {checkinBusy ? '签到中…' : checkin?.checked_in ? '今日已签到' : '立即签到'}
                </button>
              </div>
            )}
          </motion.div>

          <motion.div className="hero-quote-card" initial={{ opacity: 0, y: 16 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: .4, delay: .08 }}>
            {heroQuote ? <>
              <div className="hero-quote">“{heroQuote.text}”</div>
              <div className="hero-quote-author meta">— {heroQuote.author || '佚名'}</div>
            </> : <>
              <div className="hero-quote-skeleton" aria-hidden="true" />
              <div className="hero-quote-skeleton short" aria-hidden="true" />
            </>}
          </motion.div>
        </div>
      </div>

      <div className="home-sections">
        <Card title="近期比赛" extra={<Link to="/contests" className="meta">查看全部 →</Link>}>
          {contests.length ? <div className="home-feed">
            {contests.map(x => {
              const phase = phaseOf(x, nowMs);
              const countdown = phase === 'before' ? countdownText(x.start_time, nowMs) : '';
              const phaseLabel = phase === 'before' ? '未开始' : phase === 'running' ? '进行中' : '已结束';
              return <div key={x.id} className="home-contest">
                <div className="home-contest-head">
                  <Link to={`/contest/${x.id}`} className="home-contest-title">{x.title}</Link>
                  {!!x.rated && <span className="tag green">Rated</span>}
                </div>
                <div className="home-contest-body">
                  <div className="home-contest-badges">
                    <span className={`tag ${x.domain === 'public' || !x.domain ? 'red' : 'grey'}`}>{x.domain === 'public' || !x.domain ? '公开比赛' : '非公开比赛'}</span>
                    <span className="tag orange">{RULE_LABELS[x.rule] || String(x.rule || 'IOI').toUpperCase()}</span>
                  </div>
                  <div className="home-contest-status">
                    <span className={`tag ${phase === 'running' ? 'green' : phase === 'before' ? 'orange' : 'grey'}`}>{phaseLabel}</span>
                    {countdown && <span className="home-countdown">{countdown}</span>}
                  </div>
                  <div className="home-contest-times meta">
                    <div>{shortTime(x.start_time)}</div>
                    <div>{shortTime(x.end_time)}</div>
                  </div>
                  <div className="home-contest-creator"><span className="home-contest-creator-label">创建者</span> <UserLink uid={x.owner_uid} name={x.owner_name || `UID ${x.owner_uid}`} plain /></div>
                </div>
              </div>;
            })}
          </div> : <div className="meta">暂无比赛</div>}
        </Card>

        <Card title="最近讨论" extra={<Link to="/discuss" className="meta">更多 →</Link>}>
          {posts.length ? <div className="home-feed">
            {posts.map(p => <div key={p.id} className="home-post">
              <Link to={`/user/${p.uid}`} className="home-post-avatar">
                <UserAvatar uid={p.uid} name={p.username} size={36} />
              </Link>
              <div className="home-post-main">
                <Link to={`/discussion/${p.id}`} className="home-post-title">{p.title}</Link>
                <div className="home-post-author">
                  <UserLink uid={p.uid} name={p.username} plain />
                  <span className="home-post-in">in {BOARD_LABELS[p.board] || p.board}</span>
                </div>
                <div className="home-post-meta meta">
                  <span>@ {shortTime(p.created_at)}</span>
                  <span>{p.replies || 0} 回复</span>
                  {!!p.pinned && <span className="tag orange">置顶</span>}
                </div>
              </div>
            </div>)}
          </div> : <div className="meta">还没有讨论</div>}
        </Card>
      </div>

      {(() => {
        const hasLinks = (site?.links || []).length > 0;
        const hasAnn = (site?.announcements || []).length > 0;
        if (!hasLinks && !hasAnn) return null;
        return <div className={`grid ${hasLinks && hasAnn ? 'cols-2' : ''}`}>
          {hasLinks && <Card title="友情链接" tight>
            <div className="links">{site.links.map(l => <a key={l.id || l.url} href={l.url} target="_blank" rel="noreferrer">{l.title}</a>)}</div>
          </Card>}
          {hasAnn && <Card title="本站公告" tight>
            <div className="announcements">{site.announcements.map((a, i) => a.url
              ? (a.url.startsWith('/')
                ? <Link key={i} className="ann-line" to={a.url}>{a.text}</Link>
                : <a key={i} className="ann-line" href={a.url} target="_blank" rel="noreferrer">{a.text}</a>)
              : <div key={i} className="ann-line ann-plain">{a.text}</div>)}
            </div>
          </Card>}
        </div>;
      })()}
    </div>
  );
}
