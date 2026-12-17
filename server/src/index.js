import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import { db, initDb } from './db.js';
import { HOST, PORT, WEB_DIST, MAX_SMALL_BODY, MAX_CHUNK_BODY, MAX_LOGIN_BODY } from './config.js';
import { parseCookies, nowStr, esc, ValueError } from './util.js';
import { currentUser, clientIp, ipBanned, isSenior, hasAnyPerm, userLevel, cookieHeader } from './auth.js';
import { Router, HttpError, ok, fail } from './routes/router.js';
import { registerCoreRoutes } from './routes/core.js';
import { registerProblemRoutes } from './routes/problems.js';
import { registerJudgeRoutes } from './routes/judge.js';
import { registerContestRoutes } from './routes/contests.js';
import { registerContentRoutes } from './routes/content.js';
import { registerMessageRoutes } from './routes/messages.js';
import { registerAdminRoutes } from './routes/admin.js';
import { registerUploadRoutes } from './routes/upload.js';
import { registerExtraRoutes } from './routes/extra.js';
import { registerPaintRoutes } from './routes/paint.js';
import { registerCapRoutes } from './routes/cap.js';
import {
  capGateEnabled, capExempt, capdAvailable, proxyCapAction, gatePageHtml, capConfig, verifyPass,
} from './capgate.js';
import { migrateLegacyAccessKeys } from './core/paint.js';
import { registerTeamRoutes } from './routes/teams.js';
import { registerPollRoutes } from './routes/polls.js';
import { wsHub } from './ws.js';
import { isStaticPath, resolveStaticPath } from './static.js';
import {
  paintEnabled, initPaintboard, shutdownPaintboard, getBoardPng,
  verifyAccessKey, issueToken, handlePaintboardUpgrade,
} from './core/paintboard.js';
import { failStalePending, pump, judgeQueueStatus } from './core/judge.js';
import { sandboxInfo } from './sandbox.js';
import { autoSettleRatings } from './core/contests.js';

initDb();
// Retire legacy base64url paint keys and reissue them as UUIDs.
try {
  const n = migrateLegacyAccessKeys();
  if (n) console.log(`[paint] 已将 ${n} 个旧格式 Access Key 作废并换发 UUID`);
} catch (e) { console.warn('[paint] Access Key 迁移失败:', e.message); }
const stale = failStalePending();
if (stale) console.log(`[judge] 已将 ${stale} 条中断的评测标记为已中止`);
try { autoSettleRatings(); } catch (e) { console.warn('[rating] 结算失败:', e.message); }
const si = sandboxInfo();
console.log(`[sandbox] backend=${si.backend} enabled=${si.enabled} ${si.bwrap || ''}`);
console.log(`[judge] workers=${judgeQueueStatus().workers}`);

const router = new Router();
registerCoreRoutes(router);
registerProblemRoutes(router);
registerJudgeRoutes(router);
registerContestRoutes(router);
registerContentRoutes(router);
registerMessageRoutes(router);
registerAdminRoutes(router);
registerUploadRoutes(router);
registerExtraRoutes(router);
registerPaintRoutes(router);
registerCapRoutes(router);
registerTeamRoutes(router);
registerPollRoutes(router);

const MIME = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8', '.json': 'application/json; charset=utf-8', '.svg': 'image/svg+xml',
  '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif', '.ico': 'image/x-icon',
  '.woff': 'font/woff', '.woff2': 'font/woff2', '.ttf': 'font/ttf', '.map': 'application/json',
};

// Per-IP token bucket. Static assets, health checks and the paintboard proxy are
// exempt so a normal page load or a WebSocket session is not throttled.
const RATE_LIMIT = Math.max(0, parseInt(process.env.HYWOJ_RATE_LIMIT || '10', 10) || 0);
const RATE_BURST = Math.max(1, parseInt(process.env.HYWOJ_RATE_BURST || String(RATE_LIMIT || 1), 10) || 1);
const rateBuckets = new Map();
let rateCalls = 0;

function rateAllowed(ip) {
  if (!RATE_LIMIT) return true;
  const key = String(ip || '?');
  const now = Date.now();
  const [tokens, last] = rateBuckets.get(key) || [RATE_BURST, now];
  const refill = Math.min(RATE_BURST, tokens + ((now - last) / 1000) * RATE_LIMIT);
  const allowed = refill >= 1;
  rateBuckets.set(key, [allowed ? refill - 1 : refill, now]);
  if (++rateCalls >= 512) {
    rateCalls = 0;
    const stale = now - Math.max(60000, (2 * RATE_BURST / RATE_LIMIT) * 1000);
    for (const [k, [, ts]] of rateBuckets) if (ts < stale) rateBuckets.delete(k);
  }
  return allowed;
}

const gzipCache = new Map();

function gzip(buf) {
  if (buf.length < 1024) return null;
  const key = require_hash(buf);
  if (gzipCache.has(key)) return gzipCache.get(key);
  const out = zlib.gzipSync(buf, { level: 6 });
  if (out.length >= buf.length * 0.95) { gzipCache.set(key, null); return null; }
  if (gzipCache.size > 300) gzipCache.clear();
  gzipCache.set(key, out);
  return out;
}
function require_hash(buf) {
  let h = 2166136261;
  for (let i = 0; i < Math.min(buf.length, 4096); i++) { h ^= buf[i]; h = Math.imul(h, 16777619); }
  return `${buf.length}_${h}`;
}

// Static files are served compressed (Brotli first, then gzip) and cached per
// path + mtime + size. This is the big first-load win: the SPA bundle is ~1.5 MB
// raw and ~470 KB gzip / ~400 KB Brotli.
const COMPRESSIBLE_EXT = new Set(['.js', '.mjs', '.css', '.html', '.json', '.svg', '.txt', '.map', '.xml']);
// All static resources (SPA bundle, /static, /katex, /codemirror) are cached
// for 30 days, independent of their URL prefix.
const STATIC_CACHE_SECONDS = 30 * 24 * 60 * 60;
const staticCompressCache = new Map();

function acceptsEncoding(header, encoding) {
  const value = String(header || '').toLowerCase();
  if (!value) return false;
  for (const part of value.split(',')) {
    const fields = part.trim().split(';');
    if (fields[0].trim() !== encoding) continue;
    const q = fields.slice(1).map(f => f.trim()).find(f => f.startsWith('q='));
    return q ? Number(q.slice(2)) > 0 : true;
  }
  return false;
}

function compressedStatic(filePath, stat, encoding) {
  const key = `${filePath}|${stat.mtimeMs}|${stat.size}`;
  let entry = staticCompressCache.get(key);
  if (!entry) {
    if (staticCompressCache.size > 100) staticCompressCache.clear();
    entry = {};
    staticCompressCache.set(key, entry);
  }
  if (Object.prototype.hasOwnProperty.call(entry, encoding)) return entry[encoding];
  let out = null;
  try {
    const buf = fs.readFileSync(filePath);
    out = encoding === 'br'
      ? zlib.brotliCompressSync(buf, { params: { [zlib.constants.BROTLI_PARAM_QUALITY]: 5 } })
      : zlib.gzipSync(buf, { level: 6 });
    if (out.length >= buf.length * 0.95) out = null;
  } catch { out = null; }
  entry[encoding] = out;
  return out;
}

// `npm run build` writes .br/.gz siblings next to hashed assets. Prefer those:
// they use a higher compression level and cost the server no CPU on first hit.
function precompressedStatic(filePath, stat, encoding) {
  const suffix = encoding === 'br' ? '.br' : '.gz';
  try {
    const packed = `${filePath}${suffix}`;
    const packedStat = fs.statSync(packed);
    if (packedStat.mtimeMs + 1000 < stat.mtimeMs) return null;
    return fs.readFileSync(packed);
  } catch { return null; }
}

function send(res, status, body, headers = {}, ctype = 'application/json; charset=utf-8', req = null) {
  const h = { ...headers };
  if (body && !h['Content-Type'] && ctype) h['Content-Type'] = ctype;
  if (!h['Cache-Control']) h['Cache-Control'] = 'no-store';
  if (req && (typeof body === 'string' || Buffer.isBuffer(body))) {
    const accepts = String(req.headers['accept-encoding'] || '');
    if (accepts.includes('gzip') && !accepts.includes('gzip;q=0')) {
      const gz = gzip(Buffer.isBuffer(body) ? body : Buffer.from(body));
      if (gz) { h['Content-Encoding'] = 'gzip'; body = gz; }
    }
  }
  res.writeHead(status, h);
  res.end(body);
}

function sendJson(res, status, obj, extra = {}, req = null, setCookie = '') {
  const h = { ...(extra.headers || {}) };
  if (setCookie) h['Set-Cookie'] = setCookie;
  const body = JSON.stringify(obj);
  send(res, status, body, h, 'application/json; charset=utf-8', req);
}

function readBody(req, limit) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    req.on('data', d => {
      total += d.length;
      if (total > limit) { reject(new HttpError(413, '请求体过大')); req.destroy(); return; }
      chunks.push(d);
    });
    req.on('end', () => resolve(Buffer.concat(chunks)));
    req.on('error', reject);
  });
}

function parseFormData(buf, contentType) {
  const m = /boundary=(?:"([^"]+)"|([^;]+))/.exec(contentType || '');
  if (!m) return {};
  const boundary = `--${m[1] || m[2]}`;
  const text = buf.toString('latin1');
  const out = {};
  const parts = text.split(boundary).slice(1, -1);
  for (const part of parts) {
    const sep = part.indexOf('\r\n\r\n');
    if (sep < 0) continue;
    const head = part.slice(0, sep); const data = part.slice(sep + 4).replace(/\r\n$/, '');
    const nm = /name="([^"]+)"/.exec(head);
    if (!nm) continue;
    const fn = /filename="([^"]+)"/.exec(head);
    if (fn) out.__file = { originalname: decodeURIComponent(fn[1]), data: Buffer.from(data, 'latin1') };
    else out[nm[1]] = Buffer.from(data, 'latin1').toString('utf8');
  }
  return out;
}

function serveFile(req, res, filePath, ctype, cacheSeconds = 0, downloadName = '') {
  if (!fs.existsSync(filePath) || !fs.statSync(filePath).isFile()) return false;
  const stat = fs.statSync(filePath);
  const ext = path.extname(filePath).toLowerCase();
  const canCompress = !downloadName && cacheSeconds > 0 && stat.size >= 1024 && COMPRESSIBLE_EXT.has(ext);
  const h = { 'Content-Type': ctype || MIME[ext] || 'application/octet-stream', 'Content-Length': stat.size };
  if (canCompress) h['Vary'] = 'Accept-Encoding';
  if (downloadName) h['Content-Disposition'] = `attachment; filename*=UTF-8''${encodeURIComponent(downloadName)}`;
  if (cacheSeconds) h['Cache-Control'] = `public, max-age=${cacheSeconds}, immutable`;
  else h['Cache-Control'] = 'no-cache';
  if (req.headers.range) {
    const m = /bytes=(\d+)-(\d*)/.exec(req.headers.range);
    if (m) {
      const start = parseInt(m[1], 10); const end = m[2] ? parseInt(m[2], 10) : stat.size - 1;
      h['Content-Range'] = `bytes ${start}-${end}/${stat.size}`;
      h['Content-Length'] = end - start + 1;
      res.writeHead(206, h);
      fs.createReadStream(filePath, { start, end }).pipe(res);
      return true;
    }
  }
  if (canCompress) {
    const ae = req.headers['accept-encoding'] || '';
    let encoding = acceptsEncoding(ae, 'br') ? 'br' : acceptsEncoding(ae, 'gzip') ? 'gzip' : '';
    let out = encoding ? precompressedStatic(filePath, stat, encoding) : null;
    if (!out && encoding) out = compressedStatic(filePath, stat, encoding);
    if (!out && encoding === 'br' && acceptsEncoding(ae, 'gzip')) {
      encoding = 'gzip';
      out = precompressedStatic(filePath, stat, encoding) || compressedStatic(filePath, stat, encoding);
    }
    if (out) {
      h['Content-Encoding'] = encoding;
      h['Content-Length'] = out.length;
      res.writeHead(200, h);
      res.end(out);
      return true;
    }
  }
  res.writeHead(200, h);
  fs.createReadStream(filePath).pipe(res);
  return true;
}

const server = http.createServer(async (req, res) => {
  const started = Date.now();
  let url;
  try { url = new URL(req.url, `http://${req.headers.host || 'localhost'}`); }
  catch { return send(res, 400, 'Bad Request', {}, 'text/plain', req); }
  // decodeURIComponent throws on malformed escapes (e.g. "%E0%A4%A"). The handler
  // is async, so an uncaught throw becomes an unhandled rejection and Node exits:
  // one anonymous request would take the whole site down.
  let pathname;
  try { pathname = decodeURIComponent(url.pathname); }
  catch { return send(res, 400, 'Bad Request', {}, 'text/plain', req); }
  const ip = clientIp(req);

  if (pathname === '/healthz' || pathname === '/health') {
    return send(res, 200, 'ok\n', { 'Cache-Control': 'no-store' }, 'text/plain; charset=utf-8');
  }

  // Cap verification gate. The widget's API lives on localhost:3000, which is
  // closed to the internet, so /cap-api/ relays just challenge/redeem here.
  if (pathname.startsWith('/cap-api/')) {
    if (!capGateEnabled()) return send(res, 404, 'Not found', { 'Cache-Control': 'no-store' }, 'text/plain; charset=utf-8', req);
    const m = /^\/cap-api\/([^/]+)\/(challenge|redeem)$/.exec(pathname);
    if (!m || req.method !== 'POST') return send(res, 404, 'Not found', { 'Cache-Control': 'no-store' }, 'text/plain; charset=utf-8', req);
    const body = await readBody(req, MAX_SMALL_BODY);
    const result = await proxyCapAction(m[1], m[2], body, req.headers['content-type'], url.search);
    return send(res, result.status, result.body, { 'Content-Type': result.ctype, 'Cache-Control': 'no-store' }, '', req);
  }

  // Gate every page/API request unless the visitor holds a valid pass. The
  // challenge page, its self-hosted widget assets and the cap status endpoints
  // are exempt; otherwise the visitor could never solve the challenge.
  if (capGateEnabled() && !capExempt(pathname)) {
    const allowed = await capdAvailable();
    if (allowed) {
      const cookies = parseCookies(req.headers.cookie);
      // Logged-in administrators are exempt so a bad config can always be
      // turned off from the admin panel without a lockout.
      const adminUser = currentUser(req);
      const isAdmin = adminUser && ['admin', 'senior', 'super'].includes(userLevel(adminUser));
      if (!isAdmin && !verifyPass(cookies.oj_cap_pass, req.headers['user-agent'])) {
        // 页面导航一律返回验证页（不依赖 Accept 头，兼容各种内置浏览器/WebView）；
        // 仅 API 请求返回 JSON 401。
        const isApi = pathname.startsWith('/api/');
        if (!isApi && (req.method === 'GET' || req.method === 'HEAD')) {
          const html = gatePageHtml({ host: String(req.headers.host || ''), siteKey: capConfig().site_key });
          return send(res, 200, html, { 'Cache-Control': 'no-store', 'X-Robots-Tag': 'noindex' }, 'text/html; charset=utf-8', req);
        }
        return sendJson(res, 401, { error: '请先完成人机验证' }, {}, req);
      }
    }
  }

  if (RATE_LIMIT && !pathname.startsWith('/assets/') && !pathname.startsWith('/static/') &&
      !pathname.startsWith('/katex/') && !pathname.startsWith('/codemirror/') &&
      !pathname.startsWith('/paint-api/') && !pathname.startsWith('/cap-api/') &&
      !pathname.startsWith('/api/cap/') && !pathname.startsWith('/upload/') && !rateAllowed(ip)) {
    return send(res, 429, '请求过于频繁：每个 IP 每秒最多 10 个请求，请稍后再试。\n',
      { 'Retry-After': '1', 'Cache-Control': 'no-store' }, 'text/plain; charset=utf-8', req);
  }

  // Node paintboard: served in-process under the same-origin /paint-api prefix.
  // getboard returns a compressed PNG; gettoken exchanges an access key for a
  // paint token. Both are gated by the admin toggle.
  if (pathname.startsWith('/paint-api/')) {
    if (!paintEnabled()) {
      return send(res, 404, 'Not found', { 'Cache-Control': 'no-store' }, 'text/plain; charset=utf-8', req);
    }
    if (pathname === '/paint-api/api/paintboard/getboard') {
      const result = getBoardPng(req.headers['if-none-match']);
      const headers = { ETag: result.etag, 'Cache-Control': 'no-store', Vary: 'If-None-Match' };
      if (result.status === 304) { res.writeHead(304, headers); return res.end(); }
      headers['Content-Type'] = 'image/png';
      headers['Content-Length'] = result.png.length;
      headers['X-Width'] = String(2500);
      headers['X-Height'] = String(500);
      res.writeHead(200, headers);
      return res.end(result.png);
    }
    if (pathname === '/paint-api/api/auth/gettoken' && req.method === 'POST') {
      let payload = {};
      try { payload = JSON.parse((await readBody(req, MAX_SMALL_BODY)).toString('utf8')); }
      catch { return sendJson(res, 400, { code: 400, data: { error: 'BAD_REQ' } }); }
      const uid = Number(payload.uid);
      const err = verifyAccessKey(uid, payload.access_key);
      if (err) return sendJson(res, 403, { code: 403, data: { error: err } });
      return sendJson(res, 200, { code: 200, data: { token: issueToken(uid, clientIp(req)) } });
    }
    return send(res, 404, 'Not found', { 'Cache-Control': 'no-store' }, 'text/plain; charset=utf-8', req);
  }

  // Static assets. The request path is percent-decoded above, but URL
  // normalization only collapses literal `..` segments: `..%2f` survives parsing
  // and turns into `../` after decoding. resolveStaticPath() therefore re-checks
  // every candidate against the static roots, so a traversal can never reach
  // data/, run/ or the repository itself.
  if (isStaticPath(pathname)) {
    if (/%2f|%5c/i.test(url.pathname)) return send(res, 400, 'Bad Request', {}, 'text/plain', req);
    const file = resolveStaticPath(pathname);
    if (!file) return send(res, 404, 'Not found', {}, 'text/plain', req);
    serveFile(req, res, file, undefined, STATIC_CACHE_SECONDS);
    return;
  }

  if (!pathname.startsWith('/api/')) {
    // The paintboard page does not exist while the feature is disabled. Serve
    // the SPA shell so the client can render its NotFound page, but report a
    // real 404 status for crawlers and direct navigation.
    const paintboardClosed = pathname === '/paintboard' && !paintEnabled();
    const status = paintboardClosed ? 404 : 200;
    const index = path.join(WEB_DIST, 'index.html');
    if (fs.existsSync(index)) {
      const stat = fs.statSync(index);
      res.writeHead(status, { 'Content-Type': 'text/html; charset=utf-8', 'Content-Length': stat.size, 'Cache-Control': 'no-cache' });
      fs.createReadStream(index).pipe(res);
    } else {
      res.writeHead(status, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end('<!doctype html><h1>hywOJ</h1><p>前端尚未构建，请先运行 install 脚本。</p>');
    }
    return;
  }

  try {
    // Cross-site POST protection
    if (req.method !== 'GET' && req.method !== 'HEAD' && req.method !== 'OPTIONS') {
      const origin = String(req.headers.origin || '');
      if (origin) {
        const host = String(req.headers['x-forwarded-host'] || req.headers.host || '').split(',')[0].trim();
        try {
          if (new URL(origin).host.toLowerCase() !== host.toLowerCase()) fail('跨站请求被拒绝', 403);
        } catch { fail('跨站请求被拒绝', 403); }
      }
    }

    const cookies = parseCookies(req.headers.cookie);
    const user = currentUser(req);
    if (ipBanned(ip) && !(user && (Number(user.uid) === 1 || hasAnyPerm(user) || isSenior(user)))) {
      const allowed = ['/api/auth/login', '/api/auth/logout', '/api/site'];
      if (!allowed.includes(pathname)) fail('当前 IP 已被封禁', 403);
    }

    const isChunk = pathname === '/api/upload/chunk';
    const isLogin = pathname.startsWith('/api/auth/');
    const limit = isChunk ? MAX_CHUNK_BODY : isLogin ? MAX_LOGIN_BODY : MAX_SMALL_BODY;
    const raw = (req.method === 'POST' || req.method === 'PUT' || req.method === 'DELETE') ? await readBody(req, limit) : Buffer.alloc(0);
    const ct = String(req.headers['content-type'] || '');
    let body = {};
    if (raw.length) {
      if (ct.includes('multipart/form-data')) body = parseFormData(raw, ct);
      else if (ct.includes('application/json')) { try { body = JSON.parse(raw.toString('utf8')); } catch { fail('JSON 格式错误', 400); } }
      else { try { body = JSON.parse(raw.toString('utf8')); } catch { body = {}; } }
    }

    const matched = router.match(req.method, pathname);
    if (!matched) fail('接口不存在', 404);
    const ctx = {
      req, res, url, query: Object.fromEntries(url.searchParams), params: matched.params,
      body, rawBody: raw, file: body.__file, user, cookies, ip,
      ua: String(req.headers['user-agent'] || '').slice(0, 500),
      secure: String(req.headers['x-forwarded-proto'] || '').includes('https'),
    };
    const result = await matched.handler(ctx);
    if (!result) return sendJson(res, 200, { ok: true }, {}, req);
    if (result.file) {
      serveFile(req, res, result.file.path, undefined, 0, result.file.filename);
      return;
    }
    const status = result.status || 200;
    const extra = { headers: result.headers || {} };
    sendJson(res, status, result.json === undefined ? { ok: true } : result.json, extra, req, result.setCookie || '');
  } catch (e) {
    const status = e instanceof HttpError ? e.status : e instanceof ValueError ? 400 : 500;
    if (status >= 500) console.error(`[error] ${req.method} ${pathname}`, e);
    sendJson(res, status, { error: status >= 500 ? '服务器内部错误' : (e.message || '请求失败') }, {}, req);
  }
});

server.on('upgrade', (req, socket, head) => {
  let url;
  try { url = new URL(req.url, `http://${req.headers.host || 'localhost'}`); }
  catch { socket.destroy(); return; }
  if (url.pathname === '/paint-api/api/paintboard/ws') handlePaintboardUpgrade(req, socket, head, url);
  else if (url.pathname === '/api/ws') wsHub.handleUpgrade(req, socket, head);
  else socket.destroy();
});

server.requestTimeout = 300000;
server.headersTimeout = 20000;
server.listen(PORT, HOST, async () => {
  wsHub.start();
  console.log(`hywOJ v3 (Node.js) running on http://${HOST}:${PORT}`);
  console.log('首次访问 / 注册的第一个账号即超级管理员。');
  // The Node board always loads its snapshot into memory; the admin toggle
  // only gates the HTTP/WS endpoints, so enabling is instant.
  await initPaintboard();
  console.log(`[paint] Node 冬日绘版已就绪（${paintEnabled() ? '已启用' : '当前关闭，可在管理面板启用'}）`);
});

let shuttingDown = false;
async function shutdown() {
  if (shuttingDown) return;
  shuttingDown = true;
  wsHub.close();
  shutdownPaintboard();
  server.close(() => process.exit(0));
  setTimeout(() => process.exit(0), 3000).unref();
}
process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);
