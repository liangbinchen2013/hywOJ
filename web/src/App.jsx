import React, { useCallback, useEffect, useMemo, useRef, useState, lazy, Suspense } from 'react';
import { Routes, Route, Link, NavLink, useLocation, useNavigate } from 'react-router-dom';
import { toast } from './alert.js';
import { get, post } from './api.js';
import { startWebSocket, stopWebSocket, onSocketMessage, onSocketReady } from './ws.js';
import { AppContext, useApp } from './context.jsx';
import { Avatar, UserTag } from './components/Common.jsx';
import IsolineField from './components/IsolineField.jsx';
import { ThemeProvider } from './theme/ThemeContext.jsx';
import ThemeSwitcher from './theme/ThemeSwitcher.jsx';
// 站点 logo：浅色主题用 color 版，深色主题用 white 版（CSS 按 data-theme 切换）。
import logoColor from './assets/logo-symbol-color.svg';
import logoWhite from './assets/logo-symbol-white.svg';

import Home from './pages/Home.jsx';
import NotFound from './pages/NotFound.jsx';

// Route-level code splitting: the first paint only needs the shell and Home.
// Heavy pages (Problem -> CodeMirror, Paintboard, Admin, Markdown/KaTeX pages)
// are downloaded on demand when the user actually opens them.
const ROUTE_LOADERS = {
  '/login': () => import('./pages/Auth.jsx'),
  '/problems': () => import('./pages/Problems.jsx'),
  '/lists': () => import('./pages/Lists.jsx'),
  '/list': () => import('./pages/List.jsx'),
  '/problem': () => import('./pages/Problem.jsx'),
  '/problem-edit': () => import('./pages/ProblemEdit.jsx'),
  '/problem-cases': () => import('./pages/ProblemCases.jsx'),
  '/create_problem': () => import('./pages/ProblemEdit.jsx'),
  '/tags': () => import('./pages/Tags.jsx'),
  '/submissions': () => import('./pages/Submissions.jsx'),
  '/submission': () => import('./pages/Submission.jsx'),
  '/contests': () => import('./pages/Contests.jsx'),
  '/contest': () => import('./pages/Contest.jsx'),
  '/contest-edit': () => import('./pages/ContestEdit.jsx'),
  '/ranking': () => import('./pages/Ranking.jsx'),
  '/discuss': () => import('./pages/Discuss.jsx'),
  '/discuss-new': () => import('./pages/DiscussNew.jsx'),
  '/discussion': () => import('./pages/Discussion.jsx'),
  '/discussion-edit': () => import('./pages/DiscussionEdit.jsx'),
  '/articles': () => import('./pages/Articles.jsx'),
  '/article': () => import('./pages/Article.jsx'),
  '/article-new': () => import('./pages/ArticleEdit.jsx'),
  '/tickets': () => import('./pages/Tickets.jsx'),
  '/ticket': () => import('./pages/Ticket.jsx'),
  '/ticket-edit': () => import('./pages/TicketEdit.jsx'),
  '/list-new': () => import('./pages/ListEdit.jsx'),
  '/list-edit': () => import('./pages/ListEdit.jsx'),
  '/team-edit': () => import('./pages/TeamEdit.jsx'),
  '/help': () => import('./pages/Help.jsx'),
  '/messages': () => import('./pages/Messages.jsx'),
  '/notifications': () => import('./pages/Notifications.jsx'),
  '/user': () => import('./pages/User.jsx'),
  '/admin': () => import('./pages/Admin.jsx'),
  '/paintboard': () => import('./pages/Paintboard.jsx'),
  '/teams': () => import('./pages/Teams.jsx'),
  '/team': () => import('./pages/Team.jsx'),
  '/search': () => import('./pages/Search.jsx'),
};

const Auth = lazy(ROUTE_LOADERS['/login']);
const Problems = lazy(ROUTE_LOADERS['/problems']);
const Lists = lazy(ROUTE_LOADERS['/lists']);
const ListPage = lazy(ROUTE_LOADERS['/list']);
const Problem = lazy(ROUTE_LOADERS['/problem']);
const ProblemEdit = lazy(ROUTE_LOADERS['/problem-edit']);
const ProblemCases = lazy(ROUTE_LOADERS['/problem-cases']);
const ProblemCreate = lazy(ROUTE_LOADERS['/create_problem']);
const TagsPage = lazy(ROUTE_LOADERS['/tags']);
const Submissions = lazy(ROUTE_LOADERS['/submissions']);
const Submission = lazy(ROUTE_LOADERS['/submission']);
const Contests = lazy(ROUTE_LOADERS['/contests']);
const Contest = lazy(ROUTE_LOADERS['/contest']);
const ContestEdit = lazy(ROUTE_LOADERS['/contest-edit']);
const Ranking = lazy(ROUTE_LOADERS['/ranking']);
const Discuss = lazy(ROUTE_LOADERS['/discuss']);
const DiscussNew = lazy(ROUTE_LOADERS['/discuss-new']);
const Discussion = lazy(ROUTE_LOADERS['/discussion']);
const DiscussionEdit = lazy(ROUTE_LOADERS['/discussion-edit']);
const Articles = lazy(ROUTE_LOADERS['/articles']);
const Article = lazy(ROUTE_LOADERS['/article']);
const ArticleEdit = lazy(ROUTE_LOADERS['/article-new']);
const Tickets = lazy(ROUTE_LOADERS['/tickets']);
const Ticket = lazy(ROUTE_LOADERS['/ticket']);
const TicketEdit = lazy(ROUTE_LOADERS['/ticket-edit']);
const ListEdit = lazy(ROUTE_LOADERS['/list-edit']);
const TeamEdit = lazy(ROUTE_LOADERS['/team-edit']);
const Help = lazy(ROUTE_LOADERS['/help']);
const Messages = lazy(ROUTE_LOADERS['/messages']);
const Notifications = lazy(ROUTE_LOADERS['/notifications']);
const UserPage = lazy(ROUTE_LOADERS['/user']);
const Admin = lazy(ROUTE_LOADERS['/admin']);
const Paintboard = lazy(ROUTE_LOADERS['/paintboard']);
const Teams = lazy(ROUTE_LOADERS['/teams']);
const Team = lazy(ROUTE_LOADERS['/team']);
const Search = lazy(ROUTE_LOADERS['/search']);
// 底栏静态页（帮助中心 / 协议 / 管理名单 / 陶片 / 关于）共用一个按需 chunk。
const DocsLazy = lazy(() => import('./pages/Docs.jsx'));

// Warm a chunk only while the pointer rests on a link, keeping route-level
// lazy loading intact. Store the promise so navigation can await it.
const prefetched = new Map();
function prefetchRoute(path) {
  const loader = ROUTE_LOADERS[path];
  if (!loader) return Promise.resolve();
  if (prefetched.has(path)) return prefetched.get(path);
  const promise = loader().catch(() => { prefetched.delete(path); });
  prefetched.set(path, promise);
  return promise;
}

// Detail and alias paths share a lazy loader with their list page.
function loaderKeyForPath(pathname) {
  if (pathname.startsWith('/register')) return '/login';
  if (pathname === '/submit' || pathname.startsWith('/submit/')) return '/problem';
  if (pathname.startsWith('/settings')) return '/user';
  if (pathname === '/discuss/new') return '/discuss-new';
  if (/^\/discussion\/\d+\/edit$/.test(pathname)) return '/discussion-edit';
  if (pathname === '/article/new') return '/article-new';
  if (pathname === '/lists/new' || /^\/list\/\d+\/edit$/.test(pathname)) return '/list-edit';
  if (pathname === '/teams/new' || /^\/team\/\d+\/edit$/.test(pathname)) return '/team-edit';
  if (pathname === '/tickets/new' || /^\/ticket\/\d+\/edit$/.test(pathname)) return '/ticket-edit';
  if (pathname === '/contests/new') return '/contest-edit';
  return Object.keys(ROUTE_LOADERS)
    .filter(k => pathname === k || pathname.startsWith(k + '/'))
    .sort((a, b) => b.length - a.length)[0] || null;
}

// 主导航沿用参考站点的层级与入口名称：顶栏（品牌 / 折叠 / 返回比赛，
// 右侧搜索、主题、通知、私信、账号），左侧栏为全站功能入口。
const NAV = [
  ['/', '首页', 'fa-solid fa-house'],
  ['/problems', '题库', 'fa-solid fa-list-ul'],
  ['/contests', '比赛', 'fa-regular fa-calendar-days'],
  ['/submissions', '评测', 'fa-solid fa-tasks'],
  ['/discuss', '讨论', 'fa-regular fa-comments'],
  ['/tickets', '工单', 'fa-solid fa-ticket'],
];

// 当前站点独有的板块放在主入口之后的「更多」分组，保证既有页面入口不丢失。
const MORE_NAV = [
  ['/lists', '题单', 'fa-solid fa-list-ol'],
  ['/teams', '团队', 'fa-solid fa-users'],
  ['/articles', '专栏', 'fa-regular fa-newspaper'],
  ['/paintboard', '冬日绘版', 'fa-regular fa-snowflake'],
  ['/ranking', '排名', 'fa-solid fa-signal'],
  ['/help', '帮助', 'fa-regular fa-circle-question'],
];

// Detail pages use singular paths (/problem/1), while the sidebar links are
// plural (/problems). Keep the matching sidebar entry highlighted.
const NAV_ALIASES = {
  '/problems': ['/problem', '/create_problem'],
  '/lists': ['/list'],
  '/submissions': ['/submission'],
  '/contests': ['/contest'],
  '/discuss': ['/discussion'],
  '/articles': ['/article'],
  '/tickets': ['/ticket'],
  '/teams': ['/team'],
};

function navIsActive(to, pathname) {
  if (to === '/') return pathname === '/';
  return pathname.startsWith(to) || (NAV_ALIASES[to] || []).some(prefix => pathname.startsWith(prefix));
}

const SIDEBAR_KEY = 'hywoj_sidebar_collapsed';
function readCollapsed() {
  try { return localStorage.getItem(SIDEBAR_KEY) === 'true'; } catch { return false; }
}

function NavItem({ to, label, icon, onNavigate }) {
  const loc = useLocation();
  const active = navIsActive(to, loc.pathname);
  return (
    <NavLink to={to} title={label} aria-label={label} aria-current={active ? 'page' : undefined}
      className={() => `nav-link${active ? ' active' : ''}`}
      onMouseEnter={() => prefetchRoute(to)}
      onFocus={() => prefetchRoute(to)}
      onClick={onNavigate}>
      <i className={icon} aria-hidden="true" />
      <span className="nav-text">{label}</span>
    </NavLink>
  );
}

function Sidebar({ onNavigate }) {
  const { me, site } = useApp();
  const canSeePaint = !!site?.paint_enabled;
  const mainNav = NAV.filter(([to]) => to !== '/tickets' || !!me);
  const moreNav = MORE_NAV.filter(([to]) => to !== '/paintboard' || canSeePaint);

  return (
    <aside className="sidebar" aria-label="站内导航">
      <Link to="/" className="sidebar-brand" onClick={onNavigate} title="hywOJ 首页">
        <span className="sidebar-logo" aria-hidden="true">
          <img src={logoColor} alt="" className="logo-img logo-light" />
          <img src={logoWhite} alt="" className="logo-img logo-dark" />
        </span>
        <span className="sidebar-brand-name">hywOJ</span>
      </Link>
      <nav className="nav" aria-label="主导航">
        {mainNav.map(([to, label, icon]) => (
          <NavItem key={to} to={to} label={label} icon={icon} onNavigate={onNavigate} />
        ))}
      </nav>
      {moreNav.length > 0 && <>
        <div className="sidebar-group-title">更多</div>
        <nav className="nav nav-more" aria-label="更多入口">
          {moreNav.map(([to, label, icon]) => (
            <NavItem key={to} to={to} label={label} icon={icon} onNavigate={onNavigate} />
          ))}
        </nav>
      </>}
      <div className="sidebar-foot">hywOJ v3</div>
    </aside>
  );
}

function Topbar({ collapsed, onToggleNav }) {
  const { me, site, refresh } = useApp();
  const loc = useLocation();
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef(null);
  // Both counts come from /site, which refresh() re-fetches whenever the
  // shared socket reports a new message or notification. No polling needed.
  const unreadNotif = site?.unread_notifications || 0;
  const unreadMsg = site?.unread_messages || 0;
  const badge = n => (n > 99 ? '99+' : n);
  const inContest = loc.pathname.startsWith('/contest/');

  useEffect(() => { setMenuOpen(false); }, [loc.pathname]);

  useEffect(() => {
    if (!menuOpen) return undefined;
    const onDown = e => { if (menuRef.current && !menuRef.current.contains(e.target)) setMenuOpen(false); };
    const onKey = e => { if (e.key === 'Escape') setMenuOpen(false); };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [menuOpen]);

  async function logout() {
    setMenuOpen(false);
    await post('/auth/logout', {});
    await refresh();
    window.location.href = '/';
  }

  return (
    <header className="topbar">
      <div className="topbar-left">
        <button type="button" className="topbar-toggle" onClick={onToggleNav}
          title={collapsed ? '展开侧栏' : '折叠侧栏'} aria-label={collapsed ? '展开侧栏' : '折叠侧栏'}
          aria-expanded={!collapsed}>
          <i className="fa-solid fa-bars" aria-hidden="true" />
        </button>
        <Link to="/" className="topbar-brand">
          <span className="topbar-logo" aria-hidden="true">
            <img src={logoColor} alt="" className="logo-img logo-light" />
            <img src={logoWhite} alt="" className="logo-img logo-dark" />
          </span>
          <span className="topbar-brand-name">hywOJ</span>
        </Link>
        {inContest && (
          <Link to="/contests" className="topbar-back">
            <i className="fa-solid fa-arrow-left" aria-hidden="true" />返回比赛
          </Link>
        )}
      </div>
      <div className="topbar-right">
        <Link to="/search" className="topbar-icon" title="站内搜索" aria-label="站内搜索">
          <i className="fa-solid fa-magnifying-glass" aria-hidden="true" />
        </Link>
        <ThemeSwitcher />
        {me ? (
          <>
            <Link to="/notifications" className="topbar-icon" title="通知中心" aria-label="通知中心">
              <i className="fa-regular fa-bell" aria-hidden="true" />
              {unreadNotif > 0 && <span className="topbar-badge">{badge(unreadNotif)}</span>}
            </Link>
            <Link to="/messages" className="topbar-icon" title="私信" aria-label="私信">
              <i className="fa-regular fa-envelope" aria-hidden="true" />
              {unreadMsg > 0 && <span className="topbar-badge">{badge(unreadMsg)}</span>}
            </Link>
            <div className="topbar-user-wrap" ref={menuRef}>
              <button type="button" className={`topbar-user${menuOpen ? ' open' : ''}`}
                onClick={() => setMenuOpen(o => !o)} aria-haspopup="menu" aria-expanded={menuOpen}
                title={me.username ? `${me.username}${me.tag ? ` · ${me.tag}` : ''}` : '我的账号'}
                aria-label={me.username ? `账号菜单：${me.username}` : '账号菜单'}>
                <Avatar src={me.avatar} name={me.username} size={26} />
                <i className="fa-solid fa-caret-down" aria-hidden="true" />
              </button>
              {menuOpen && (
                <div className="user-menu" role="menu">
                  <Link className="user-menu-head" role="menuitem" to={`/user/${me.uid}`} onClick={() => setMenuOpen(false)}>
                    <Avatar src={me.avatar} name={me.username} size={36} />
                    <span className="user-menu-head-info">
                      <span className={`user-menu-name uc-${me.name_class || 'gray'}`}>
                        {me.username || '我的账号'}<UserTag value={me.tag} tone={me.name_class} />
                      </span>
                      <span className="user-menu-uid meta">UID {me.uid}</span>
                    </span>
                  </Link>
                  <div className="user-menu-divider" />
                  <Link className="user-menu-item" role="menuitem" to={`/user/${me.uid}`}>
                    <i className="fa-solid fa-user" aria-hidden="true" />我的主页
                  </Link>
                  <Link className="user-menu-item" role="menuitem" to="/settings">
                    <i className="fa-solid fa-pen-to-square" aria-hidden="true" />修改资料
                  </Link>
                  <Link className="user-menu-item" role="menuitem" to={`/submissions?uid=${me.uid}`}>
                    <i className="fa-solid fa-paper-plane" aria-hidden="true" />我的提交
                  </Link>
                  {['admin', 'senior', 'super'].includes(me.level) && <>
                    <div className="user-menu-divider" />
                    <Link className="user-menu-item" role="menuitem" to="/admin">
                      <i className="fa-solid fa-shield-halved" aria-hidden="true" />管理面板
                    </Link>
                  </>}
                  {(me.perms?.paint || me.level === 'super') && <>
                    <Link className="user-menu-item" role="menuitem" to="/admin?tab=paint">
                      <i className="fa-regular fa-snowflake" aria-hidden="true" />绘版管理
                    </Link>
                  </>}
                  <div className="user-menu-divider" />
                  <button type="button" className="user-menu-item" role="menuitem" onClick={logout}>
                    <i className="fa-solid fa-right-from-bracket" aria-hidden="true" />退出登录
                  </button>
                </div>
              )}
            </div>
          </>
        ) : (
          <>
            <Link to="/login" className="topbar-text-btn">登录</Link>
            {site?.registration_open !== false && (
              <Link to="/register" className="topbar-text-btn primary">注册</Link>
            )}
          </>
        )}
      </div>
    </header>
  );
}

function PageFallback() {
  return <div className="empty"><div className="icon">◌</div>正在加载…</div>;
}

// Top loading bar shown while the next route's chunk is being prepared.
function NavProgress({ value }) {
  return (
    <div className={`nav-progress${value > 0 ? ' show' : ''}`}
      role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(value)}>
      <div className="nav-progress-bar" style={{ width: `${value}%` }} />
    </div>
  );
}

// 等高线场强度分档：空闲 / 聚焦 / 输入中（首页搜索框驱动，全站背景共享）
const FIELD_INTENSITY = { idle: 0.2, focused: 0.4, typing: 0.6 };

export default function App() {
  const [me, setMe] = useState(null);
  const [site, setSite] = useState(null);
  const [ready, setReady] = useState(false);
  const [fieldIntensity, setFieldIntensity] = useState(FIELD_INTENSITY.idle);
  const loc = useLocation();
  const navigate = useNavigate();
  // 侧栏折叠 / 移动端抽屉：折叠偏好与参考站点一致，存本机 localStorage。
  const [collapsed, setCollapsed] = useState(readCollapsed);
  const [navOpen, setNavOpen] = useState(false);
  // The rendered page lags behind the URL until its chunk is ready, so the
  // previous page stays visible under the progress bar during navigation.
  const [displayLoc, setDisplayLoc] = useState(loc);
  const [progress, setProgress] = useState(0);

  // Keep callback identities stable: consumers put toast/refresh in effect
  // dependencies, and a fresh function on every render would tear down and
  // rebuild their effects. The implementation delegates to the site-wide
  // SweetAlert wrapper (alert.js), which renders small top-right popups.
  const showToast = useCallback((text, type = '') => { toast(text, type); }, []);

  const refresh = useCallback(async () => {
    try {
      const [s, m] = await Promise.all([get('/site'), get('/me')]);
      // 随机名言只在首次加载时取一次；WebSocket 重连/通知触发的 /site 刷新不换掉当前名言，避免首页闪变。
      setSite(prev => {
        if (!prev) return s;
        const merged = { ...s };
        if (prev.quote) merged.quote = prev.quote;
        if (prev.quotes_by_kind) merged.quotes_by_kind = prev.quotes_by_kind;
        return merged;
      });
      setMe(m.me);
    } catch (e) { showToast(e.message, 'error'); }
    finally { setReady(true); }
  }, [showToast]);

  useEffect(() => { refresh(); }, []);

  // Keep the html attribute in sync so first paint (inline script in index.html)
  // and runtime agree on the collapsed state without a flash.
  useEffect(() => {
    const root = document.documentElement;
    if (collapsed) root.setAttribute('data-sidebar-collapsed', 'true');
    else root.removeAttribute('data-sidebar-collapsed');
    try { localStorage.setItem(SIDEBAR_KEY, collapsed ? 'true' : 'false'); } catch { /* storage may be unavailable */ }
  }, [collapsed]);

  // A single socket drives the topbar badges directly: each event carries the
  // recipient's fresh unread count, so we patch /site in place with no extra
  // request. refresh() still runs to keep non-count fields (e.g. /me) current.
  // The Messages and Notifications pages share this same socket.
  useEffect(() => {
    if (!me?.uid) { stopWebSocket(); return undefined; }
    startWebSocket();
    // Every (re)connect refreshes the full site state, so anything that
    // changed while offline is picked up immediately.
    const offReady = onSocketReady(() => refresh());
    const offMessage = onSocketMessage(msg => {
      // The server pushes a data snapshot as soon as the socket opens,
      // including right after an auto-reconnect.
      if (msg.type === 'sync') {
        const d = msg.data || {};
        setSite(prev => {
          if (!prev) return prev;
          const messages = typeof d.unread_messages === 'number' ? d.unread_messages : prev.unread_messages;
          const notifications = typeof d.unread_notifications === 'number' ? d.unread_notifications : prev.unread_notifications;
          if (prev.unread_messages === messages && prev.unread_notifications === notifications) return prev;
          return { ...prev, unread_messages: messages, unread_notifications: notifications };
        });
        return;
      }
      if (msg.type !== 'message' && msg.type !== 'notification') return;
      // 未读数是包在 data 里的（{ type, data:{ ..., unread } }）；
      // 直接读 msg.unread 永远是 undefined，角标就只能等 refresh() 回来。
      const unread = msg.data?.unread;
      setSite(prev => {
        if (!prev || typeof unread !== 'number') return prev;
        const key = msg.type === 'message' ? 'unread_messages' : 'unread_notifications';
        if (prev[key] === unread) return prev;
        return { ...prev, [key]: unread };
      });
      refresh();
    });
    return () => { offReady(); offMessage(); };
  }, [me?.uid]);
  useEffect(() => { window.scrollTo({ top: 0, behavior: 'instant' }); }, [displayLoc.pathname]);

  // Navigation closes the mobile drawer.
  useEffect(() => { setNavOpen(false); }, [loc.pathname]);

  // Drawer: lock page scroll and allow Escape to dismiss while open.
  useEffect(() => {
    if (!navOpen) return undefined;
    const prev = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const onKey = e => { if (e.key === 'Escape') setNavOpen(false); };
    window.addEventListener('keydown', onKey);
    return () => {
      document.body.style.overflow = prev;
      window.removeEventListener('keydown', onKey);
    };
  }, [navOpen]);

  // Leaving the mobile breakpoint drops the drawer so the desktop sidebar
  // is shown in its persisted state.
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return undefined;
    const mq = window.matchMedia('(max-width: 900px)');
    const onChange = e => { if (!e.matches) setNavOpen(false); };
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);

  const toggleNav = () => {
    const mobile = typeof window !== 'undefined' && window.innerWidth <= 900;
    if (mobile) setNavOpen(o => !o);
    else setCollapsed(c => !c);
  };

  // Keep the outgoing page mounted, animate a top progress bar, then reveal
  // the new page once its lazy chunk has loaded (with a minimum visible time).
  useEffect(() => {
    if (loc.key === displayLoc.key) return undefined;
    let cancelled = false;
    let filled = false;
    const started = Date.now();
    const MIN_VISIBLE_MS = 420;

    setProgress(10);
    const creep = setInterval(() => {
      setProgress(p => (p < 82 ? p + 6 : p));
    }, 45);

    const reveal = () => {
      if (cancelled || filled) return;
      filled = true;
      const remaining = Math.max(0, MIN_VISIBLE_MS - (Date.now() - started));
      setTimeout(() => {
        if (cancelled) return;
        clearInterval(creep);
        setProgress(100);
        setTimeout(() => {
          if (cancelled) return;
          setDisplayLoc(loc);
          setProgress(0);
        }, 110);
      }, remaining);
    };

    const key = loaderKeyForPath(loc.pathname);
    const ready = key ? prefetchRoute(key) : Promise.resolve();
    ready.then(reveal, reveal);
    return () => { cancelled = true; clearInterval(creep); };
  }, [loc, displayLoc.key]);

  const ctx = useMemo(() => ({
    me, setMe, site, setSite, refresh, toast: showToast, navigate,
    setFieldIntensity, fieldIntensity, FIELD_INTENSITY,
  }), [me, site, refresh, showToast, navigate, fieldIntensity]);

  if (!ready) return <ThemeProvider><div className="app-shell"><div className="empty"><div className="icon">◌</div>正在加载…</div></div></ThemeProvider>;

  return (
    <ThemeProvider>
    <AppContext.Provider value={ctx}>
      <div className={`app-shell${navOpen ? ' nav-open' : ''}`}>
        {/* 全站等高线场背景：覆盖视口、位于所有内容层下方，pointer-events 已禁用 */}
        <IsolineField className="page-field" intensity={fieldIntensity} focus={[0.5, 0.4]} calm={0.72} />
        <NavProgress value={progress} />
        <Topbar collapsed={collapsed} onToggleNav={toggleNav} />
        <Sidebar onNavigate={() => setNavOpen(false)} />
        <div className="nav-backdrop" onClick={() => setNavOpen(false)} aria-hidden="true" />
        <div className="content-shell">
          <main className="main-area">
            {/* Page changes are a hard cut: an animation starting from opacity:0
                can leave the whole page invisible without rAF or during the
                first-frame race. The outgoing page stays put under the bar. */}
            <div key={displayLoc.pathname}>
                <Suspense fallback={<PageFallback />}>
                  <Routes location={displayLoc}>
                    <Route path="/" element={<Home />} />
                    <Route path="/login" element={<Auth mode="login" />} />
                    <Route path="/register" element={<Auth mode="register" />} />
                    <Route path="/problems" element={<Problems />} />
                    <Route path="/lists" element={<Lists />} />
                    <Route path="/lists/new" element={<ListEdit />} />
                    <Route path="/list/:id" element={<ListPage />} />
                    <Route path="/list/:id/edit" element={<ListEdit />} />
                    <Route path="/problem/:pid" element={<Problem />} />
                    <Route path="/problem/:pid/edit" element={<ProblemEdit />} />
                    <Route path="/problem/:pid/cases" element={<ProblemCases />} />
                    <Route path="/create_problem" element={<ProblemCreate />} />
                    <Route path="/tags" element={<TagsPage />} />
                    <Route path="/submit/:pid" element={<Problem ide />} />
                    <Route path="/submissions" element={<Submissions />} />
                    <Route path="/submission/:sid" element={<Submission />} />
                    <Route path="/contests" element={<Contests />} />
                    <Route path="/contests/new" element={<ContestEdit />} />
                    <Route path="/contest/:cid" element={<Contest />} />
                    <Route path="/contest/:cid/edit" element={<ContestEdit />} />
                    <Route path="/ranking" element={<Ranking />} />
                    <Route path="/discuss" element={<Discuss />} />
                    <Route path="/discuss/new" element={<DiscussNew />} />
                    <Route path="/discussion/:id" element={<Discussion />} />
                    <Route path="/discussion/:id/edit" element={<DiscussionEdit />} />
                    <Route path="/articles" element={<Articles />} />
                    <Route path="/article/new" element={<ArticleEdit />} />
                    <Route path="/article/:id" element={<Article />} />
                    <Route path="/tickets" element={<Tickets />} />
                    <Route path="/tickets/new" element={<TicketEdit />} />
                    <Route path="/ticket/:id" element={<Ticket />} />
                    <Route path="/ticket/:id/edit" element={<TicketEdit />} />
                    <Route path="/help" element={<Help />} />
                    <Route path="/search" element={<Search />} />
                    <Route path="/teams" element={<Teams />} />
                    <Route path="/teams/new" element={<TeamEdit />} />
                    <Route path="/team/:id" element={<Team />} />
                    <Route path="/team/:id/edit" element={<TeamEdit />} />
                    <Route path="/team/:id/:tab" element={<Team />} />
                    <Route path="/messages" element={<Messages />} />
                    <Route path="/notifications" element={<Notifications />} />
                    <Route path="/messages/:uid" element={<Messages />} />
                    <Route path="/user/:uid" element={<UserPage />} />
                    <Route path="/settings" element={<UserPage settings />} />
                    <Route path="/admin" element={<Admin />} />
                    <Route path="/paintboard" element={site?.paint_enabled ? <Paintboard /> : <NotFound />} />
                    <Route path="/terms" element={<DocsLazy />} />
                    <Route path="/privacy" element={<DocsLazy />} />
                    <Route path="/staff" element={<DocsLazy />} />
                    <Route path="/taopian" element={<DocsLazy />} />
                    <Route path="/about" element={<DocsLazy />} />
                    <Route path="*" element={<NotFound />} />
                  </Routes>
                </Suspense>
            </div>
          </main>
          <footer className="footer">
            <div className="footer-cols">
              <div className="footer-col">
                <h4>关于</h4>
                <Link to="/about">关于本站</Link>
                <a href="https://github.com/traveler-end-future/hywOJ" target="_blank" rel="noreferrer">开源仓库</a>
              </div>
              <div className="footer-col">
                <h4>社区</h4>
                <Link to="/discuss">讨论区</Link>
                <Link to="/ranking">排行榜</Link>
                <Link to="/taopian">陶片</Link>
              </div>
              <div className="footer-col">
                <h4>帮助</h4>
                <Link to="/help">帮助中心</Link>
                <Link to="/staff">管理名单</Link>
              </div>
              <div className="footer-col">
                <h4>协议</h4>
                <Link to="/terms">用户协议</Link>
                <Link to="/privacy">隐私政策</Link>
              </div>
            </div>
            <div className="footer-bottom">hywOJ v3 · Node.js + React SPA · MIT License</div>
          </footer>
        </div>

      </div>
    </AppContext.Provider>
    </ThemeProvider>
  );
}
