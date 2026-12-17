import crypto from 'node:crypto';
import { setting, setSetting } from './db.js';

// The capd instance runs on the machine and its port is closed to the internet,
// so the browser can never call it directly. hywOJ proxies the widget API and
// keeps a signed, UA-bound pass cookie that lasts one hour.
const DEFAULT_ENDPOINT = 'http://127.0.0.1:3000';
const PASS_TTL_MS = 60 * 60 * 1000;
const PROBE_TIMEOUT_MS = 2500;
const PROXY_TIMEOUT_MS = 10000;
const HEALTH_CACHE_MS = 30000;
// Gate decisions use a much shorter cache so an outage opens the site within
// ~2 seconds instead of the admin 30-second probe cache.
const GATE_CACHE_MS = 2000;
const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1']);

const EXEMPT_EXACT = new Set([
  '/health', '/healthz', '/favicon.ico', '/favicon.svg', '/robots.txt',
  // 登录页与登录/首屏公开接口放行：管理员即便在 Cap 不可用或浏览器被判定为自动化的环境下，
  // 也能先登录拿到管理员会话，再依据管理员豁免进入并关闭/调整人机验证，避免把自己锁在门外。
  '/login', '/api/auth/login', '/api/site', '/api/me',
]);
const EXEMPT_PREFIX = ['/cap-api/', '/api/cap/', '/static/cap/', '/assets/'];

let healthCache = { at: 0, ok: false, detail: '尚未检测' };
let gateHealth = { at: 0, ok: true, detail: '尚未检测' };
let warnedAt = 0;

export function capConfig() {
  const endpoint = (setting('cap_endpoint', '') || process.env.HYWOJ_CAP_ENDPOINT || DEFAULT_ENDPOINT).replace(/\/+$/, '');
  return {
    endpoint,
    site_key: setting('cap_site_key', '') || process.env.HYWOJ_CAP_SITE_KEY || '',
    secret: setting('cap_secret', '') || process.env.HYWOJ_CAP_SECRET || '',
    gate_secret: setting('cap_gate_secret', ''),
    enabled: setting('cap_gate_enabled', '0') === '1',
  };
}

export function capPublicConfig() {
  const c = capConfig();
  return {
    enabled: c.enabled,
    endpoint: c.endpoint,
    site_key: c.site_key,
    secret_set: !!c.secret,
    configured: !!(c.site_key && c.secret && c.gate_secret),
    pass_hours: 1,
  };
}

export function capGateEnabled() {
  const c = capConfig();
  return c.enabled && !!c.site_key && !!c.secret && !!c.gate_secret;
}

export function capExempt(pathname) {
  const p = String(pathname || '');
  return EXEMPT_EXACT.has(p) || EXEMPT_PREFIX.some(prefix => p.startsWith(prefix));
}

// Restrict the proxy target to loopback: an admin setting must never turn the
// widget proxy into a general-purpose SSRF relay.
export function normalizeEndpoint(input) {
  let raw = String(input || '').trim().replace(/\/+$/, '');
  if (!raw) raw = DEFAULT_ENDPOINT;
  let u;
  try { u = new URL(raw); } catch { throw new Error('Cap 地址格式不正确'); }
  if (!['http:', 'https:'].includes(u.protocol)) throw new Error('Cap 地址只支持 http / https');
  if (!LOOPBACK_HOSTS.has(u.hostname.replace(/^\[|\]$/g, ''))) {
    throw new Error('Cap 地址必须是本机地址（127.0.0.1 / localhost / ::1）');
  }
  if (u.username || u.password || u.search || u.hash) throw new Error('Cap 地址不能包含认证信息或查询串');
  return u.origin + (u.pathname && u.pathname !== '/' ? u.pathname : '');
}

export function saveCapConfig(patch = {}) {
  if (patch.endpoint !== undefined) setSetting('cap_endpoint', normalizeEndpoint(patch.endpoint));
  if (patch.site_key !== undefined) {
    const key = String(patch.site_key).trim();
    if (!/^[A-Za-z0-9_-]{1,128}$/.test(key)) throw new Error('站点密钥格式不正确（只允许字母、数字、下划线和横线）');
    setSetting('cap_site_key', key);
  }
  if (patch.secret !== undefined) {
    const secret = String(patch.secret).trim();
    // An empty secret means "leave the stored one unchanged" so saving other
    // fields (or enabling from a form that blanks the secret after save) never
    // wipes an already configured Cap secret.
    if (secret) {
      if (!/^sk-[A-Za-z0-9._~-]{6,200}$/.test(secret)) throw new Error('密钥格式不正确（应以 sk- 开头）');
      setSetting('cap_secret', secret);
    }
  }
}

function resetGateHealth() {
  gateHealth = { at: 0, ok: true, detail: '尚未检测' };
}

async function fetchCap(url, init = {}, timeout = PROBE_TIMEOUT_MS) {
  const res = await fetch(url, { ...init, signal: AbortSignal.timeout(timeout) });
  const text = await res.text();
  let json = null;
  try { json = JSON.parse(text); } catch { /* capd may answer with plain text on some errors */ }
  return { ok: res.ok, status: res.status, json, text };
}

export async function probeCap(endpoint = capConfig().endpoint, force = false) {
  const now = Date.now();
  if (!force && now - healthCache.at < HEALTH_CACHE_MS) return healthCache;
  let result;
  try {
    const r = await fetchCap(`${endpoint}/health`);
    const healthy = r.ok && r.json?.status === 'ok';
    result = { at: now, ok: healthy, detail: healthy ? 'Cap 服务正常' : `Cap 服务响应异常（HTTP ${r.status}）` };
  } catch (e) {
    result = { at: now, ok: false, detail: `无法连接本机 Cap 服务：${e.message}` };
  }
  healthCache = result;
  return result;
}

// Ask capd for a real challenge so an invalid site key is caught before enabling.
export async function checkSiteKey(endpoint, siteKey) {
  try {
    const r = await fetchCap(`${endpoint}/${encodeURIComponent(siteKey)}/challenge`, { method: 'POST' });
    if (!r.ok) return { ok: false, detail: `站点密钥校验失败（HTTP ${r.status}）` };
    const j = r.json || {};
    const hasChallenge = !!(j.challenge || (Array.isArray(j.challenges) && j.challenges.length));
    if (!j.token || !hasChallenge) return { ok: false, detail: '站点密钥校验失败：Cap 响应格式不正确' };
    return { ok: true, detail: '站点密钥可用' };
  } catch (e) {
    return { ok: false, detail: `站点密钥校验失败：${e.message}` };
  }
}

export async function enableCap() {
  const c = capConfig();
  if (!c.site_key) throw new Error('请先填写 Cap 站点密钥（Site Key）');
  if (!c.secret) throw new Error('请先填写 Cap 密钥（Secret Key）');
  const health = await probeCap(c.endpoint, true);
  if (!health.ok) throw new Error(`本机 ${c.endpoint} 未检测到 Cap 服务，无法开启（${health.detail}）`);
  const key = await checkSiteKey(c.endpoint, c.site_key);
  if (!key.ok) throw new Error(key.detail);
  if (!c.gate_secret) setSetting('cap_gate_secret', crypto.randomBytes(32).toString('base64url'));
  setSetting('cap_gate_enabled', '1');
  resetGateHealth();
  return capPublicConfig();
}

export function disableCap() {
  setSetting('cap_gate_enabled', '0');
  resetGateHealth();
  return capPublicConfig();
}

// Gate decisions probe capd freshly (throttled to GATE_CACHE_MS). An outage
// always fails open: visitors are never locked out, no matter whether the gate
// is enabled, and the site reopens within ~2 seconds of capd dying.
export async function capdAvailable() {
  const now = Date.now();
  if (now - gateHealth.at >= GATE_CACHE_MS) {
    const health = await probeCap(capConfig().endpoint, true);
    gateHealth = { at: now, ok: health.ok, detail: health.detail };
    if (!health.ok && now - warnedAt > 60000) {
      warnedAt = now;
      console.warn(`[cap] 本机 Cap 服务不可用，验证门临时放行：${health.detail}`);
    }
  }
  return gateHealth.ok;
}

function uaHash(ua) {
  return crypto.createHash('sha256').update(String(ua || '')).digest('hex').slice(0, 16);
}

function passSecret(c, override) {
  return override || c.gate_secret || c.secret;
}

export function issuePass(ua, secretOverride = '') {
  const payload = { exp: Date.now() + PASS_TTL_MS, ua: uaHash(ua) };
  const body = Buffer.from(JSON.stringify(payload)).toString('base64url');
  const sig = crypto.createHmac('sha256', passSecret(capConfig(), secretOverride)).update(body).digest('base64url');
  return `${body}.${sig}`;
}

export function verifyPass(value, ua, secretOverride = '') {
  if (!value || typeof value !== 'string') return false;
  const parts = value.split('.');
  if (parts.length !== 2 || !parts[0] || !parts[1]) return false;
  const expected = crypto.createHmac('sha256', passSecret(capConfig(), secretOverride)).update(parts[0]).digest();
  let actual;
  try { actual = Buffer.from(parts[1], 'base64url'); } catch { return false; }
  if (actual.length !== expected.length || !crypto.timingSafeEqual(actual, expected)) return false;
  let payload;
  try { payload = JSON.parse(Buffer.from(parts[0], 'base64url').toString('utf8')); } catch { return false; }
  if (!payload || !Number.isFinite(payload.exp) || payload.exp < Date.now()) return false;
  if (payload.ua && payload.ua !== uaHash(ua)) return false;
  return true;
}

export function passCookie(value, secure = false) {
  return `oj_cap_pass=${value}; Max-Age=${PASS_TTL_MS / 1000}; Path=/; HttpOnly; SameSite=Lax${secure ? '; Secure' : ''}`;
}

export async function verifyToken(token) {
  const c = capConfig();
  if (!c.site_key || !c.secret) return false;
  if (typeof token !== 'string' || token.length < 10 || token.length > 2000 || /\s/.test(token)) return false;
  try {
    const r = await fetchCap(`${c.endpoint}/${encodeURIComponent(c.site_key)}/siteverify`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ secret: c.secret, response: token }),
    });
    return r.ok && r.json?.success === true;
  } catch {
    return false;
  }
}

// Only challenge/redeem are relayed; capd's admin API stays unreachable.
export async function proxyCapAction(siteKey, action, rawBody, contentType, query = '') {
  const c = capConfig();
  if (!c.site_key || siteKey !== c.site_key) {
    return { status: 403, body: JSON.stringify({ error: 'Invalid site key' }), ctype: 'application/json; charset=utf-8' };
  }
  if (action !== 'challenge' && action !== 'redeem') {
    return { status: 404, body: 'Not found', ctype: 'text/plain; charset=utf-8' };
  }
  try {
    const url = `${c.endpoint}/${encodeURIComponent(siteKey)}/${action}${query || ''}`;
    const res = await fetch(url, {
      method: 'POST',
      headers: contentType ? { 'content-type': contentType } : {},
      body: rawBody && rawBody.length ? rawBody : undefined,
      signal: AbortSignal.timeout(PROXY_TIMEOUT_MS),
    });
    return {
      status: res.status,
      body: Buffer.from(await res.arrayBuffer()),
      ctype: res.headers.get('content-type') || 'application/json; charset=utf-8',
    };
  } catch (e) {
    return {
      status: 502,
      body: JSON.stringify({ error: `Cap 服务暂不可用：${e.message}` }),
      ctype: 'application/json; charset=utf-8',
    };
  }
}

function escHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, ch => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));
}

// A standalone, full-viewport Cloudflare-style interstitial. It deliberately
// does not depend on the SPA bundle so it still renders before any session.
// The whole screen is dedicated to the challenge: no site chrome, an orange
// cloud mark, a spinner and a pinned footer that labels the code as a Cap ID.
export function gatePageHtml({ host = '', siteKey = '' } = {}) {
  const rayId = crypto.randomBytes(8).toString('hex').toUpperCase();
  const endpoint = `/cap-api/${encodeURIComponent(siteKey)}/`;
  return `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>正在检查您的浏览器 · ${escHtml(host)}</title>
<style>
:root{color-scheme:light;--bg:#f7f8fa;--surface:#ffffff;--fg:#1d1f23;--muted:#6b7280;--line:#e5e7eb;--orange:#f6821f;--orange-d:#e4760c}
@media(prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#0b0f19;--surface:#111827;--fg:#e6edf3;--muted:#9aa4b2;--line:#263041;--orange:#f6821f;--orange-d:#ff9a45}}
*{box-sizing:border-box}
html,body{height:100%;margin:0}
body{background:var(--bg);color:var(--fg);font:15px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;display:flex;flex-direction:column;min-height:100vh;overflow-x:hidden}
.stage{flex:1;display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;padding:48px 24px}
.logo{width:80px;height:80px;margin:0 auto 26px;filter:drop-shadow(0 6px 16px rgba(246,130,31,.25))}
h1{font-size:30px;line-height:1.25;font-weight:650;margin:0 0 10px;letter-spacing:.2px}
.who{font-size:15px;color:var(--muted);margin:0 0 34px;max-width:560px;word-break:break-all}
.who b{color:var(--fg);font-weight:600}
.spinner{position:relative;width:64px;height:64px;margin:0 auto 30px}
.spinner:before,.spinner:after{content:"";position:absolute;border-radius:50%;border:5px solid transparent}
.spinner:before{inset:0;border-top-color:var(--orange);border-right-color:var(--orange);animation:spin .9s linear infinite}
.spinner:after{inset:10px;border-bottom-color:var(--orange-d);border-left-color:var(--orange-d);animation:spin 1.4s linear infinite reverse}
@keyframes spin{to{transform:rotate(360deg)}}
.msg{max-width:560px;color:var(--muted);font-size:14.5px;margin:0 auto}
.msg+.msg{margin-top:6px}
.err{margin:26px auto 0;max-width:560px;padding:16px 18px;border:1px solid var(--orange);border-radius:12px;background:var(--surface);color:var(--fg)}
.err-title{font-weight:600;margin-bottom:4px}
.retry{margin-top:12px;padding:9px 20px;border:0;border-radius:8px;background:var(--orange);color:#fff;font-size:14px;font-weight:600;cursor:pointer}
.retry:hover{background:var(--orange-d)}
.foot{border-top:1px solid var(--line);background:var(--surface);padding:14px 24px;display:flex;flex-wrap:wrap;gap:8px 18px;align-items:center;justify-content:center;color:var(--muted);font-size:12.5px;letter-spacing:.3px}
.foot .sep{opacity:.4}
.foot code{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;color:var(--fg);font-size:12px}
.widget-host{position:absolute;width:1px;height:1px;opacity:0;overflow:hidden;pointer-events:none}
noscript{display:block;margin:24px auto 0;max-width:560px;color:var(--orange)}
@media(max-width:520px){h1{font-size:24px}.logo{width:62px;height:62px}.stage{padding:32px 18px}}
</style>
</head>
<body>
<main class="stage">
  <svg class="logo" viewBox="0 0 80 80" fill="none" aria-hidden="true">
    <defs><linearGradient id="cf" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#ffb545"/><stop offset="1" stop-color="#f6821f"/></linearGradient></defs>
    <path d="M58 59H22a14 14 0 0 1-1.7-27.9A20 20 0 0 1 62 27.5 15.8 15.8 0 0 1 58 59Z" fill="url(#cf)"/>
    <path d="M30 43h27M30 50h20" stroke="#fff" stroke-width="3.4" stroke-linecap="round"/>
  </svg>
  <h1>正在检查您的浏览器</h1>
  <p class="who">在访问 <b>${escHtml(host)}</b> 之前，请先完成人机验证。</p>
  <div class="spinner" id="spin"></div>
  <p class="msg" id="hint">此过程为自动完成，验证通过后您的浏览器将自动继续访问。</p>
  <p class="msg">通常只需几秒钟，请稍候…</p>
  <div class="err" id="err" hidden><div class="err-title">验证暂时不可用</div><div id="errmsg"></div><button class="retry" id="retry" type="button">重试验证</button></div>
  <div class="widget-host" id="widgetHost" aria-hidden="true"></div>
  <noscript>请启用 JavaScript 后再访问本站：人机验证需要浏览器完成校验。</noscript>
</main>
<footer class="foot">
  <span>Cap 人机验证</span><span class="sep">·</span><code id="rid">${rayId}</code><span class="sep">·</span><span>由 Cap 提供保护</span>
</footer>
<script>
window.CAP_SILENT = true;
window.CAP_LANG = 'zh-cn';
window.CAP_CUSTOM_WASM_URL = '/static/cap/cap_wasm_bg.wasm';
window.CAP_CUSTOM_HASHWX_URL = '/static/cap/hashwx.wasm';
</script>
<script src="/static/cap/widget.js"></script>
<script>
(function(){
  var endpoint = ${JSON.stringify(endpoint)};
  var settled = false;
  var widget = null;
  var retries = 0;
  // A dead Cap service must never lock visitors out. Reloading lets the
  // server re-probe and fail open, bypassing the gate entirely.
  function failOpen(){
    retries++;
    if(retries>3)return;
    setTimeout(function(){location.reload();},2500);
  }
  function showError(msg){
    document.getElementById('spin').style.display='none';
    document.getElementById('hint').textContent='验证暂时不可用，正在重试…';
    document.getElementById('err').hidden=false;
    document.getElementById('errmsg').textContent=msg||'验证失败，请稍候重试。';
    failOpen();
  }
  async function verify(token){
    if(settled||!token)return;
    settled=true;
    try{
      var res=await fetch('/api/cap/verify',{method:'POST',credentials:'same-origin',headers:{'content-type':'application/json'},body:JSON.stringify({token:token})});
      var data=await res.json().catch(function(){return{}});
      if(!res.ok)throw new Error(data.error||'验证失败，请重试。');
      location.reload();
    }catch(e){showError(e&&e.message);}
  }
  function run(){
    widget=document.createElement('cap-widget');
    widget.setAttribute('data-cap-api-endpoint',endpoint);
    widget.style.cssText='position:absolute;width:1px;height:1px;opacity:0;pointer-events:none';
    document.getElementById('widgetHost').appendChild(widget);
    widget.addEventListener('solve',function(e){verify(e.detail&&e.detail.token);});
    widget.addEventListener('error',function(e){if(!settled)showError(e.detail&&e.detail.message);});
    widget.solve().then(function(r){if(r&&r.success)verify(r.token);else if(!settled)showError('验证失败，请稍候重试。');}).catch(function(e){if(!settled)showError(e&&e.message);});
  }
  document.getElementById('retry').addEventListener('click',function(){
    settled=false;
    document.getElementById('err').hidden=true;
    document.getElementById('spin').style.display='';
    if(widget){widget.reset();widget.solve().then(function(r){if(r&&r.success)verify(r.token);}).catch(function(e){showError(e&&e.message);});}
    else run();
  });
  if(window.customElements&&customElements.whenDefined)customElements.whenDefined('cap-widget').then(run).catch(function(){showError('验证组件加载失败，正在重试。');});
  else run();
})();
</script>
</body>
</html>`;
}
