import React, { useEffect, useMemo, useRef, useState } from 'react';
import { marked } from 'marked';
import katex from 'katex';
import DOMPurify from 'dompurify';
import hljs from 'highlight.js/lib/common';
import 'katex/dist/katex.min.css';
import { get } from '../api.js';
import { DIFFICULTY_LEVELS, difficultyByLevel } from '../difficulty.js';

marked.setOptions({ gfm: true, breaks: true });

// 代码块高亮：marked v15 的 renderer 收到的是原始 token，hljs.highlight 的输出
// 已转义；未识别语言的块用 highlightAuto 兜底，全部失败则退回纯转义文本。
marked.use({
  renderer: {
    code(token) {
      const text = String(token?.text ?? '');
      const lang = String(token?.lang || '').trim().split(/\s+/)[0].toLowerCase();
      let html = '';
      try {
        if (lang && hljs.getLanguage(lang)) html = hljs.highlight(text, { language: lang, ignoreIllegals: true }).value;
        else if (text.length <= 20000) html = hljs.highlightAuto(text).value;
      } catch { html = ''; }
      if (!html) html = escapeHtml(text);
      const cls = `hljs${lang && hljs.getLanguage(lang) ? ` language-${lang}` : ''}`;
      return `<pre><code class="${cls}">${html}</code></pre>`;
    },
  },
});

// 统计某个位置前面的连续反斜杠：奇数表示该字符被转义（例如 \$ 不是公式边界）。
function isEscaped(str, index) {
  let n = 0;
  for (let i = index - 1; i >= 0 && str[i] === '\\'; i--) n++;
  return n % 2 === 1;
}

// 公式必须在 marked 解析之前抽出来：marked 会把 & 转成 &amp;、把 \\ 折成 \，
// 先解析再渲染公式会导致 $&$ 报 &amp;、$\\$ 报 \ 等错乱。
function extractMathSegment(seg, store, prefix, render) {
  let out = '';
  let i = 0;
  const stash = (tex, display) => {
    let html;
    try {
      html = display
        ? `<span class="katex-block">${katex.renderToString(tex, { displayMode: true, throwOnError: false })}</span>`
        : katex.renderToString(tex, { throwOnError: false });
    } catch { html = escapeHtml(tex); }
    const idx = store.push(html) - 1;
    return `${prefix}Z${String(idx).padStart(6, '0')}Z`;
  };
  while (i < seg.length) {
    if (seg[i] !== '$' || isEscaped(seg, i)) { out += seg[i]; i++; continue; }
    if (seg[i + 1] === '$') {
      const end = seg.indexOf('$$', i + 2);
      if (end > i + 2) {
        out += stash(seg.slice(i + 2, end), true);
        i = end + 2;
        continue;
      }
      out += '$$'; i += 2; continue;
    }
    let j = i + 1;
    let close = -1;
    while (j < seg.length) {
      const c = seg[j];
      if (c === '\n') break;
      if (c === '$' && !isEscaped(seg, j)) { close = j; break; }
      j++;
    }
    if (close > i + 1) {
      out += stash(seg.slice(i + 1, close), false);
      i = close + 1;
      continue;
    }
    out += seg[i]; i++;
  }
  return out;
}

// 在 marked 前保护公式，解析后再把占位符换回 KaTeX HTML。
function parseWithMath(src) {
  let prefix = 'HYWOMATH';
  do { prefix += Math.random().toString(36).slice(2, 4).toUpperCase(); } while (src.includes(prefix));
  const store = [];
  const body = mapOutsideCode(src, seg => extractMathSegment(seg, store, prefix));
  let html = marked.parse(body);
  html = html.replace(new RegExp(`${prefix}Z(\\d{6})Z`, 'g'), (_, n) => store[Number(n)] ?? '');
  return html;
}

// @mention: cache of username -> display info, shared across all Markdown blocks.
const mentionCache = new Map();
const MENTION_RE = /@([A-Za-z0-9_\-\u4e00-\u9fa5]{2,24})/g;

// 站内速写：
//   ?[problem](1) ?[user](3) ?[ticket](12) …   由后端解析标题
//   ?[difficult](0~10)                          难度徽章（0 暂无评定）
//   ?[tag](贪心)                                 预设标签徽章（文本需与标签库完全一致）
const QUICK_RE = /\?\[([A-Za-z]+)\]\(([^)\n]*)\)/g;
const QUICK_TYPES = new Set(['problem', 'user', 'ticket', 'record', 'discuss', 'article', 'list', 'contest']);
const LOCAL_TYPES = new Set(['difficult', 'tag']);
const quickCache = new Map();

// 预设标签只取一次，全站共用。
let tagsPromise = null;
let tagMap = new Map();
const tagListeners = new Set();
export function preloadTags() {
  if (!tagsPromise) {
    tagsPromise = fetch('/api/tags', { credentials: 'same-origin' })
      .then(r => r.ok ? r.json() : { tags: [] })
      .then(d => {
        tagMap = new Map((d.tags || []).map(t => [String(t.name), t]));
      })
      .catch(() => { tagsPromise = null; })
      .finally(() => { for (const fn of tagListeners) fn(); });
  }
  return tagsPromise;
}

// 用户名颜色统一按估值（咕值）渲染，而不是按管理权限/ Rating。
function levelClass(u) {
  return `uc-${u?.name_class || 'gray'}`;
}

function quickKey(type, id) { return `${type}:${id}`; }

function escapeHtml(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// 只在不处于代码块/行内代码里的片段上做替换，避免把示例代码改坏。
function mapOutsideCode(text, fn) {
  const src = String(text || '');
  const parts = src.split(/(```[\s\S]*?```|`[^`\n]*`)/);
  return parts.map(part => (/^(```|`)/.test(part) ? part : fn(part))).join('');
}

function hexToRgba(hex, alpha) {
  const m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(String(hex || ''));
  if (!m) return null;
  let h = m[1];
  if (h.length === 3) h = h.split('').map(c => c + c).join('');
  const n = parseInt(h, 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
}

function difficultBadge(raw) {
  const n = Number(String(raw).trim());
  const d = difficultyByLevel(n);
  if (!d) return '';
  return `<span class="diff diff-${d.level}">${d.name}</span>`;
}

function tagBadge(raw) {
  // 严格匹配（包括空格），预设库里没有就不渲染。
  const t = tagMap.get(String(raw));
  if (!t) return '';
  const color = t.color || '#64748b';
  const bg = hexToRgba(color, 0.15) || 'rgba(100,116,139,.15)';
  const bd = hexToRgba(color, 0.34) || 'rgba(100,116,139,.34)';
  return `<span class="tag md-tag" style="color:${color};background-color:${bg};border-color:${bd}">${t.name}</span>`;
}

function collectQuickLinks(text, enabled) {
  if (!enabled) return new Map();
  const m = new Map();
  for (const match of String(text || '').matchAll(QUICK_RE)) {
    const type = match[1].toLowerCase();
    if (!QUICK_TYPES.has(type)) continue;
    const key = quickKey(type, match[2]);
    if (quickCache.has(key)) m.set(key, quickCache.get(key));
  }
  return m;
}

export function Markdown({ text = '', className = '', mentions = false, quickLinks = true }) {
  const [, bumpTags] = useState(0);
  const [users, setUsers] = useState(() => {
    if (!mentions) return null;
    const m = new Map();
    for (const name of new Set(String(text || '').match(MENTION_RE) || [])) {
      const key = name.slice(1);
      if (mentionCache.has(key)) m.set(key, mentionCache.get(key));
    }
    return m;
  });
  const [links, setLinks] = useState(() => collectQuickLinks(text, quickLinks));

  useEffect(() => {
    if (!quickLinks) return undefined;
    const needTags = /(\?\[(tag|difficult)\])/i.test(String(text || ''));
    if (!needTags || tagMap.size) return undefined;
    const fn = () => bumpTags(v => v + 1);
    tagListeners.add(fn);
    preloadTags();
    return () => { tagListeners.delete(fn); };
  }, [text, quickLinks]);

  useEffect(() => {
    if (!mentions) return undefined;
    const names = [...new Set(Array.from(String(text || '').matchAll(MENTION_RE), x => x[1]))];
    const missing = names.filter(n => !mentionCache.has(n));
    if (!missing.length) {
      const m = new Map();
      for (const n of names) if (mentionCache.has(n)) m.set(n, mentionCache.get(n));
      setUsers(m); return undefined;
    }
    let alive = true;
    fetch(`/api/users/lookup?names=${encodeURIComponent(missing.join(','))}`, { credentials: 'same-origin' })
      .then(r => r.ok ? r.json() : { users: [] })
      .then(d => {
        for (const u of d.users || []) mentionCache.set(u.username, u);
        // Remember misses too, to avoid re-querying nonexistent names.
        for (const n of missing) if (!d.users?.some(u => u.username === n)) mentionCache.set(n, null);
        if (!alive) return;
        const m = new Map();
        for (const n of names) { const v = mentionCache.get(n); if (v) m.set(n, v); }
        setUsers(m);
      }).catch(() => {});
    return () => { alive = false; };
  }, [text, mentions]);

  useEffect(() => {
    if (!quickLinks) return undefined;
    const keys = [];
    for (const match of String(text || '').matchAll(QUICK_RE)) {
      const type = match[1].toLowerCase();
      if (!QUICK_TYPES.has(type)) continue;
      const key = quickKey(type, match[2]);
      if (!quickCache.has(key) && !keys.some(k => k.key === key)) keys.push({ key, type, id: match[2].trim() });
    }
    if (!keys.length) { setLinks(collectQuickLinks(text, true)); return undefined; }
    let alive = true;
    Promise.all(keys.map(k => fetch(`/api/quicklink?type=${encodeURIComponent(k.type)}&id=${encodeURIComponent(k.id)}`, { credentials: 'same-origin' })
      .then(r => r.ok ? r.json() : { missing: true })
      .then(d => { quickCache.set(k.key, d.missing ? null : d); return d; })
      .catch(() => { quickCache.set(k.key, null); }))).then(() => {
      if (alive) setLinks(collectQuickLinks(text, true));
    });
    return () => { alive = false; };
  }, [text, quickLinks]);

  const html = useMemo(() => {
    let src = String(text || '');
    if (mentions && users && users.size) {
      // Replace @name with a Markdown link before parsing; user text is escaped by marked.
      src = mapOutsideCode(src, seg => seg.replace(MENTION_RE, (full, name) => {
        const u = users.get(name);
        return u ? `@[${u.username}](/user/${u.uid})` : full;
      }));
    }
    if (quickLinks) {
      src = mapOutsideCode(src, seg => seg.replace(QUICK_RE, (full, rawType, rawArg) => {
        const type = rawType.toLowerCase();
        const arg = String(rawArg ?? '').trim();
        if (type === 'difficult') return difficultBadge(arg);
        if (type === 'tag') return tagBadge(rawArg);
        if (!QUICK_TYPES.has(type)) return full;
        const info = links.get(quickKey(type, arg));
        if (!info || info.missing) return '';
        return `[${info.text}](${info.url})`;
      }));
    }
    let out = DOMPurify.sanitize(parseWithMath(src));
    if (mentions && users && users.size) {
      // marked renders "@[name](/user/12)" as '@<a href="/user/12">name</a>'.
      out = out.replace(/@?<a href="\/user\/(\d+)">([^<]*)<\/a>/g, (full, uid, label) => {
        const hit = [...users.values()].find(u => String(u.uid) === uid);
        const cls = hit ? levelClass(hit) : 'uc-gray';
        const tone = hit?.name_class || 'gray';
        const tag = hit?.tag ? `<span class="uc-tag tone-${tone}">${escapeHtml(hit.tag)}</span>` : '';
        return `<a class="mention ${cls}" href="/user/${uid}">@${label}${tag}</a>`;
      });
    }
    return out;
  }, [text, mentions, quickLinks, users, links]);

  return <div className={`md ${className}`} dangerouslySetInnerHTML={{ __html: html }} />;
}

// Full texts fetched for in-place expansion, shared across list items.
const fullArticleCache = new Map();

// Article list preview: long text fades out at the cut and offers a "read full
// article" button that expands the whole content in place (no navigation).
export function ArticleExcerpt({ id, text = '', preview = false }) {
  const raw = String(text || '');
  const truncated = raw.length > 320;
  const [expanded, setExpanded] = useState(false);
  const [full, setFull] = useState(() => fullArticleCache.get(id) ?? '');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [clipped, setClipped] = useState(false);
  const boxRef = useRef(null);

  const body = expanded ? (full || raw) : (preview ? raw : raw.slice(0, 320));

  // Detect whether the collapsed preview is visually folded. Plain-text length
  // is not enough: short articles with code blocks / math still render tall.
  useEffect(() => {
    if (expanded) { setClipped(false); return undefined; }
    const el = boxRef.current;
    if (!el) return undefined;
    const check = () => setClipped(el.scrollHeight > el.clientHeight + 1);
    check();
    const ro = new ResizeObserver(check);
    ro.observe(el);
    window.addEventListener('resize', check);
    return () => { ro.disconnect(); window.removeEventListener('resize', check); };
  }, [expanded, body, text]);

  async function toggle() {
    if (expanded) { setExpanded(false); return; }
    if (fullArticleCache.has(id)) { setFull(fullArticleCache.get(id)); setExpanded(true); return; }
    setLoading(true); setError('');
    try {
      const d = await get(`/articles/${id}?raw=1`);
      const content = String(d.article?.content || '');
      fullArticleCache.set(id, content);
      setFull(content);
      setExpanded(true);
    } catch (e) {
      setError(e.message || '加载失败，请稍后重试');
    } finally {
      setLoading(false);
    }
  }

  const showMore = truncated || clipped;

  return <div ref={boxRef} className={`desc article-excerpt${expanded ? ' expanded' : ''}`}>
    <Markdown text={body} />
    {showMore && (
      <button type="button" className="article-more" onClick={toggle} disabled={loading}>
        {loading ? '加载中…' : expanded ? '收起全文 ∧' : '查看完整文章 ∨'}
      </button>
    )}
    {error && <div className="meta article-more-error">{error}</div>}
  </div>;
}

export { DIFFICULTY_LEVELS };
