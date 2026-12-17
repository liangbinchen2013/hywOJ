import React, { Suspense, useEffect, useState } from 'react';
import { ticketStatusInfo } from '../tickets.js';
import { createPortal } from 'react-dom';
import { motion, AnimatePresence } from 'framer-motion';
import { Link } from 'react-router-dom';
import { useApp } from '../context.jsx';
import { appConfirm } from '../alert.js';
import { difficultyOf } from '../difficulty.js';
import defaultAvatarUrl from '../assets/default-avatar.png';

// Markdown 渲染器带 marked + KaTeX（约 300KB），只在真正预览时按需加载，
// 否则每个页面都会被它拖慢首屏。
const LazyMarkdown = React.lazy(() => import('./Markdown.jsx').then(m => ({ default: m.Markdown })));

export function Card({ title, extra, children, className = '', tight = false }) {
  return (
    <motion.section className={`card ${tight ? 'tight' : ''} ${className}`}
      initial={{ opacity: 0, y: 14 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: .3 }}>
      {(title || extra) && <div className="card-head">
        {title ? <h2 className="card-title">{title}</h2> : <span />}
        {extra}
      </div>}
      {children}
    </motion.section>
  );
}

export function Empty({ text = '暂无数据', icon = 'fa-solid fa-xmark' }) {
  // Match Font Awesome class names: fa-solid / fa-regular / fa-brands and legacy fas / far / fab.
  const isFontAwesome = /^fa[-sbr]/.test(icon);
  return <div className="empty">
    <div className="icon">{isFontAwesome ? <i className={icon} aria-hidden="true" /> : icon}</div>
    <div>{text}</div>
  </div>;
}

export function Loading({ text = '正在加载…' }) {
  return <div className="empty">
    <div className="icon"><i className="fa-solid fa-spinner fa-spin" aria-hidden="true" /></div>
    <div>{text}</div>
  </div>;
}

// Shared load-failure state: permission errors (403 or a permission-denied message)
// show a clear "权限不足" instead of leaving the page stuck on "加载中…".
export function LoadError({ error, onRetry }) {
  const msg = typeof error === 'string' ? error : (error?.message || '加载失败');
  const denied = error?.status === 403 || /权限|无权|forbidden|unauthor/i.test(msg);
  const text = denied ? '权限不足' : msg;
  return <div className="empty">
    <div className="icon"><i className={`fa-solid ${denied ? 'fa-lock' : 'fa-triangle-exclamation'}`} aria-hidden="true" /></div>
    <div>{text}</div>
    {onRetry && <button className="btn sm" style={{ marginTop: 12 }} onClick={onRetry}>重试</button>}
  </div>;
}

export function Pager({ page, size, total, onChange }) {
  const pages = Math.ceil((total || 0) / (size || 20));
  if (pages <= 1) return null;
  const cur = Number(page) || 1;
  const list = [];
  for (let i = 1; i <= pages; i++) {
    if (i <= 2 || i >= pages - 1 || Math.abs(i - cur) <= 2) list.push(i);
    else if (list[list.length - 1] !== '…') list.push('…');
  }
  return <div className="pager">
    <button disabled={cur <= 1} onClick={() => onChange(cur - 1)}>‹</button>
    {list.map((p, i) => p === '…' ? <span key={`e${i}`} style={{ padding: '6px' }}>…</span> :
      <button key={p} className={p === cur ? 'active' : ''} onClick={() => onChange(p)}>{p}</button>)}
    <button disabled={cur >= pages} onClick={() => onChange(cur + 1)}>›</button>
  </div>;
}

// 评测状态统一显示英文缩写；颜色见 main.css：AC 绿 / WA 红 / RE 紫 / CE 黄 / TLE·MLE·UKE 黑。
export const STATUS_CODES = {
  AC: 'AC', WA: 'WA', TLE: 'TLE', MLE: 'MLE', OLE: 'OLE', CE: 'CE', RE: 'RE',
  PENDING: 'PENDING', JUDGING: 'JUDGING', CANCELLED: 'CANCELLED', UKE: 'UKE',
};
export const STATUS_LABELS_CN = {
  AC: '通过', WA: '答案错误', TLE: '时间超限', MLE: '内存超限', OLE: '输出超限',
  CE: '编译错误', RE: '运行错误', PENDING: '等待评测', JUDGING: '评测中',
  CANCELLED: '已中止', UKE: '未知错误',
};
export function statusCode(value) {
  const v = String(value || '').toUpperCase();
  return STATUS_CODES[v] ? v : 'UKE';
}
export function StatusTag({ value, title }) {
  const code = statusCode(value);
  return <span className={`st st-${code}`} title={title || STATUS_LABELS_CN[code] || ''}>{code}</span>;
}

// 工单状态沿用 tickets.js 的统一映射（含历史 done/rejected），配色由 fix ui 决定。
export function TicketStatusTag({ value }) {
  const s = ticketStatusInfo(value);
  return <span className={`tag ${s.cls}`}>{s.label}</span>;
}

// 全站统一用用户名渲染；昵称只在个人资料里作为附加信息出现。
export const DEFAULT_AVATAR = defaultAvatarUrl;

// 用户展示信息（头像 + 用户名颜色）按 uid 批量拉取并缓存：UserLink 遍布全站，
// 逐个请求会打爆后端，这里把同一帧里出现的 uid 合成一次 /api/avatars。
// 颜色统一按估值渲染：gray/blue/green/orange/red，作弊者 brown，管理员 purple。
const userMetaCache = new Map();
const userMetaWaiters = new Set();
const userMetaPending = new Set();
let userMetaTimer = null;

function flushUserMeta() {
  userMetaTimer = null;
  const ids = [...userMetaPending];
  userMetaPending.clear();
  if (!ids.length) return;
  const fill = (id, meta) => { if (!userMetaCache.has(id)) userMetaCache.set(id, meta); };
  const blank = { avatar: '', name_class: 'gray', tag: '' };
  fetch(`/api/avatars?uids=${ids.slice(0, 200).join(',')}`, { credentials: 'same-origin' })
    .then(r => r.ok ? r.json() : { users: [] })
    .then(d => {
      for (const u of d.users || []) {
        userMetaCache.set(Number(u.uid), { avatar: u.avatar || '', name_class: u.name_class || 'gray', tag: u.tag || '' });
      }
      for (const id of ids) fill(id, blank);
    })
    .catch(() => { for (const id of ids) fill(id, blank); })
    .finally(() => { for (const fn of userMetaWaiters) fn(); });
}

// 修改资料后立即同步用户名/头像/标签缓存，避免当前页面显示旧值。
export function updateUserMeta(uid, patch) {
  const id = Number(uid) || 0;
  if (!id) return;
  const prev = userMetaCache.get(id) || { avatar: '', name_class: 'gray', tag: '' };
  userMetaCache.set(id, { ...prev, ...patch });
  for (const fn of userMetaWaiters) fn();
}

function useUserMeta(uid) {
  const [, force] = useState(0);
  const id = Number(uid) || 0;
  useEffect(() => {
    if (!id) return undefined;
    const fn = () => force(v => v + 1);
    userMetaWaiters.add(fn);
    if (!userMetaCache.has(id)) {
      userMetaPending.add(id);
      if (!userMetaTimer) userMetaTimer = setTimeout(flushUserMeta, 0);
    }
    return () => { userMetaWaiters.delete(fn); };
  }, [id]);
  return id ? userMetaCache.get(id) : null;
}

export function Avatar({ src = '', name = '', size = 32, className = '' }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => { setFailed(false); }, [src]);
  const safeSrc = /^https?:\/\//i.test(String(src || '').trim()) ? String(src).trim() : '';
  const shown = safeSrc && !failed ? safeSrc : DEFAULT_AVATAR;
  return (
    <span className={`avatar${className ? ` ${className}` : ''}`}
      style={{ width: size, height: size, fontSize: Math.max(11, Math.round(size * .42)) }}
      title={name || undefined}>
      <img src={shown} alt={name ? `${name} 的头像` : '头像'} loading="lazy" referrerPolicy="no-referrer"
        onError={() => { if (safeSrc && !failed) setFailed(true); }} />
    </span>
  );
}

// 只渲染带估值颜色的用户名（不带头像、不带链接），用于会话标题/列表等自定义布局。
// 仅头像版本：与 UserLink 共用同一份 uid→头像/用户名颜色缓存。
export function UserAvatar({ uid, name = '', size = 32, className = '' }) {
  const meta = useUserMeta(uid);
  return <Avatar src={meta?.avatar || ''} name={name} size={size} className={className} />;
}

export function UserTag({ value, tone = '', className = '' }) {
  if (!value) return null;
  return <span className={`uc-tag${tone ? ` tone-${tone}` : ''}${className ? ` ${className}` : ''}`}>{value}</span>;
}

export function UserName({ uid, name, className = '', style }) {
  const meta = useUserMeta(uid);
  return <span className={`uc-${meta?.name_class || 'gray'}${className ? ` ${className}` : ''}`} style={style}>
    {name || (uid ? `UID ${uid}` : '—')}
    <UserTag value={meta?.tag} tone={meta?.name_class} />
  </span>;
}

export function UserLink({ uid, name, nickname, avatar = '', className = '', size = 18, plain = false }) {
  const label = name || nickname || (uid ? `UID ${uid}` : '—');
  const meta = useUserMeta(uid);
  if (!uid) return <span className={`uc-${meta?.name_class || 'gray'}${className ? ` ${className}` : ''}`}>{label}</span>;
  const cls = `uc-${meta?.name_class || 'gray'}`;
  if (plain) return <Link className={className} to={`/user/${uid}`}><span className={cls}>{label}<UserTag value={meta?.tag} tone={meta?.name_class} /></span></Link>;
  return (
    <Link className={`ulink${className ? ` ${className}` : ''}`} to={`/user/${uid}`}>
      <Avatar src={avatar || meta?.avatar || ''} name={label} size={size} />
      <span className={cls}>{label}<UserTag value={meta?.tag} tone={meta?.name_class} /></span>
    </Link>
  );
}

export function DifficultyTag({ value }) {
  const d = difficultyOf(value);
  return <span className={`diff diff-${d.level}`} title={`难度：${d.name}`}>{d.name}</span>;
}

export function TagPill({ name, color, className = '' }) {
  const c = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.test(String(color || '')) ? color : '#64748b';
  return <span className={`tag tinted ${className}`} style={{ '--tag-color': c }}>{name}</span>;
}

// 预设标签选择器：从标签库里按颜色分组勾选（与 /tags 标签管理页同一份库），
// 这样同一颜色的标签会聚在一起，而不是所有标签乱堆成一坨。
export function TagPicker({ value = '', onChange }) {
  const [all, setAll] = useState([]);
  const [filter, setFilter] = useState('');
  useEffect(() => {
    fetch('/api/tags', { credentials: 'same-origin' }).then(r => r.ok ? r.json() : { tags: [] })
      .then(d => setAll(d.tags || [])).catch(() => {});
  }, []);
  const chosen = String(value || '').split(/[,，]/).map(s => s.trim()).filter(Boolean);
  const toggle = name => {
    const set = new Set(chosen);
    if (set.has(name)) set.delete(name); else set.add(name);
    onChange([...set].join(', '));
  };
  const kw = filter.trim().toLowerCase();
  const groups = [];
  for (const t of all) {
    if (kw && !String(t.name || '').toLowerCase().includes(kw)) continue;
    const color = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.test(t.color || '') ? t.color : '#64748b';
    const g = groups.find(x => x.color === color);
    if (g) g.items.push(t); else groups.push({ color, items: [t] });
  }
  return <div className="tag-picker">
    <div className="row" style={{ gap: 6, alignItems: 'center', marginBottom: 6 }}>
      <input className="input tag-filter" placeholder="搜索标签，例如「二分」「DP」" value={filter} onChange={e => setFilter(e.target.value)} />
      <span className="meta">已选 {chosen.length} 个</span>
    </div>
    {groups.length ? <div className="tag-groups">
      {groups.map(g => <div className="tag-group" key={g.color}>
        <span className="color-dot" style={{ background: g.color }} title={g.color} />
        <div className="row wrap" style={{ gap: 5 }}>
          {g.items.map(t => {
            const on = chosen.includes(t.name);
            return <button type="button" key={t.id} className="tag tinted"
              style={{ cursor: 'pointer', opacity: on ? 1 : .62, '--tag-color': t.color || '#64748b', fontWeight: on ? 700 : 500 }}
              onClick={() => toggle(t.name)}>{on ? '✓ ' : ''}{t.name}</button>;
          })}
        </div>
      </div>)}
    </div> : <span className="meta">没有匹配的标签</span>}
    <input className="input" style={{ marginTop: 8 }} placeholder="标签（逗号分隔，可直接编辑）" value={value || ''} onChange={e => onChange(e.target.value)} />
  </div>;
}

// 弹窗挂到 document.body：页面容器带 transform 动画，fixed 会被祖先吞掉而偏位。
export function Modal({ title, children, onClose, width = 560 }) {
  // Escape 关闭与滚动锁定来自 fix ui；宽度用 min() 保证窄屏不溢出。
  useEffect(() => {
    const onKey = e => { if (e.key === 'Escape') onClose?.(); };
    document.addEventListener('keydown', onKey);
    const prev = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => { document.removeEventListener('keydown', onKey); document.body.style.overflow = prev; };
  }, [onClose]);

  if (typeof document === 'undefined') return null;
  return createPortal(
    <AnimatePresence>
      <motion.div className="modal-mask" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
        onMouseDown={e => { if (e.target === e.currentTarget) onClose?.(); }}>
        <motion.div className="modal" style={{ width: `min(${width}px, 100%)` }} initial={{ opacity: 0, y: 24, scale: .96 }}
          animate={{ opacity: 1, y: 0, scale: 1 }} exit={{ opacity: 0, y: 14, scale: .97 }}
          transition={{ type: 'spring', stiffness: 350, damping: 30 }} role="dialog" aria-modal="true">
          <div className="card-head"><h3 style={{ margin: 0 }}>{title}</h3><button className="btn sm" onClick={onClose}>关闭</button></div>
          {children}
        </motion.div>
      </motion.div>
    </AnimatePresence>,
    document.body,

  );
}

// 带预览的 Markdown 编辑框：编辑 / 预览 两个页签，预览用站内同一个渲染器，
// 因此 ?[problem](1)、?[difficult](3)、?[tag](贪心) 这些扩展也能直接看到效果。
export function MdEditor({ value = '', onChange, rows = 8, placeholder = '支持 Markdown', minHeight = 150, hint = true, preview = true }) {
  const [tab, setTab] = useState('edit');
  if (!preview) {
    return <div className="md-editor">
      <textarea rows={rows} style={{ minHeight }} value={value} placeholder={placeholder} onChange={e => onChange?.(e.target.value)} spellCheck={false} />
    </div>;
  }
  return <div className="md-editor">
    <div className="md-editor-bar">
      <button type="button" className={`md-editor-tab ${tab === 'edit' ? 'sel' : ''}`} onClick={() => setTab('edit')}>编辑</button>
      <button type="button" className={`md-editor-tab ${tab === 'preview' ? 'sel' : ''}`} onClick={() => setTab('preview')}>预览</button>
      <span className="spacer-x" />
      {hint && <span className="md-editor-hint">支持 Markdown · ?[problem](编号) · ?[user](UID) · ?[difficult](0-10) · ?[tag](标签)</span>}
    </div>
    {tab === 'edit'
      ? <textarea rows={rows} style={{ minHeight }} value={value} placeholder={placeholder} onChange={e => onChange?.(e.target.value)} />
      : <div className="md-editor-preview">{value?.trim()
        ? <Suspense fallback={<span className="meta">预览加载中…</span>}><LazyMarkdown text={value} mentions quickLinks /></Suspense>
        : <span className="meta">还没有内容</span>}</div>}
  </div>;
}

export function useConfirm() {
  const { toast } = useApp();
  // SweetAlert 确认对话框替代浏览器原生 confirm；fn 可以是同步或异步。
  return async (msg, fn, opts) => {
    const ok = await appConfirm(msg, opts);
    if (!ok) return;
    try { const r = fn(); if (r && typeof r.then === 'function') r.catch(e => toast(e.message, 'error')); }
    catch (e) { toast(e.message, 'error'); }
  };
}
