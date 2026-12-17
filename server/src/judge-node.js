// 独立评测节点（只部署评测功能的最小入口）。
//
// 启动方式：
//   HYWOJ_JUDGE_TOKEN=<令牌> HYWOJ_JUDGE_PORT=8100 node server/src/judge-node.js
//
// 依赖：Node.js 22、bubblewrap、gcc/g++、python3、toolchain/ojruns（以及 ++g）。
// 不需要安装 better-sqlite3 / 数据库，也不需要前端与题目数据。
import http from 'node:http';
import os from 'node:os';
import zlib from 'node:zlib';
import crypto from 'node:crypto';
import { LANGS, ALLOW_UNSANDBOXED } from './config.js';
import { judgeCode, cancelSet } from './core/runner.js';
import { sandboxInfo, selftest } from './sandbox.js';
import { intOr } from './util.js';

const PORT = parseInt(process.env.HYWOJ_JUDGE_PORT || '8100', 10);
const HOST = process.env.HYWOJ_JUDGE_HOST || '0.0.0.0';
const TOKEN = String(process.env.HYWOJ_JUDGE_TOKEN || '').trim();
const NAME = process.env.HYWOJ_JUDGE_NAME || os.hostname();
const JOBS = Math.max(1, parseInt(process.env.HYWOJ_JUDGE_JOBS || process.env.HYWOJ_JUDGE_WORKERS || String(os.cpus().length || 1), 10));
const CPUS = Math.max(1, (os.cpus() || []).length);
const MAX_BODY = Math.max(1, parseInt(process.env.HYWOJ_JUDGE_MAX_BODY_MB || '512', 10)) * 1024 * 1024;

if (!TOKEN) {
  console.error('[judge-node] 缺少环境变量 HYWOJ_JUDGE_TOKEN，拒绝启动。');
  process.exit(1);
}
if (TOKEN.length < 8) {
  console.error('[judge-node] HYWOJ_JUDGE_TOKEN 太短，请至少使用 8 个字符的随机令牌。');
  process.exit(1);
}

const nodeQueue = [];
let running = 0;
let totalRuns = 0;

function healthInfo() {
  const info = sandboxInfo();
  const checks = selftest();
  const checksOk = checks.every(c => c.ok);
  // Linux 生产环境必须沙箱 + ojruns 都就绪；开发环境（非 Linux 或显式允许）才可无沙箱。
  const ready = info.enabled ? checksOk : (process.platform !== 'linux' || ALLOW_UNSANDBOXED);
  return {
    ok: true,
    ready,
    service: 'hywoj-judge',
    name: NAME,
    version: '3.0.0',
    node: process.version,
    platform: process.platform,
    pid: process.pid,
    cpus: CPUS,
    workers: JOBS,
    running,
    queued: nodeQueue.length,
    total_runs: totalRuns,
    uptime: Math.round(process.uptime()),
    sandbox: info,
    checks,
    error: ready ? '' : '评测沙箱或工具链未就绪（需要 bubblewrap + toolchain/ojruns）',
  };
}

function tokenOk(req) {
  const header = String(req.headers['x-judge-token'] || '');
  const m = /^Bearer\s+(.+)$/i.exec(String(req.headers.authorization || ''));
  const given = header || (m ? m[1] : '');
  const a = Buffer.from(given);
  const b = Buffer.from(TOKEN);
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

function sendJson(res, status, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': Buffer.byteLength(body), 'Cache-Control': 'no-store' });
  res.end(body);
}

function sendText(res, status, text) {
  res.writeHead(status, { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store' });
  res.end(text);
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    req.on('data', d => {
      total += d.length;
      if (total > MAX_BODY) {
        reject(Object.assign(new Error('请求体过大'), { status: 413 }));
        req.destroy();
        return;
      }
      chunks.push(d);
    });
    req.on('end', () => {
      let buf = Buffer.concat(chunks);
      try {
        if (String(req.headers['content-encoding'] || '').toLowerCase().includes('gzip')) buf = zlib.gunzipSync(buf);
      } catch {
        reject(Object.assign(new Error('请求体 gzip 解压失败'), { status: 400 }));
        return;
      }
      resolve(buf);
    });
    req.on('error', reject);
  });
}

function normalizeCases(cases) {
  if (!Array.isArray(cases) || !cases.length) throw new Error('缺少测试点数据');
  if (cases.length > 10000) throw new Error('测试点数量过多');
  return cases.map((c, i) => {
    if (!Array.isArray(c)) throw new Error(`第 ${i + 1} 个测试点格式错误`);
    return [
      String(c[0] ?? ''),
      String(c[1] ?? ''),
      intOr(c[2], 1000),
      intOr(c[3], 256 * 1024 * 1024),
      intOr(c[4], 0),
    ];
  });
}

function pumpNode() {
  while (running < JOBS && nodeQueue.length) {
    const item = nodeQueue.shift();
    running++;
    runOne(item.job).then(result => item.resolve(result)).finally(() => {
      running = Math.max(0, running - 1);
      setImmediate(pumpNode);
    });
  }
}

function enqueueNodeJob(job) {
  return new Promise(resolve => {
    nodeQueue.push({ job, resolve });
    setImmediate(pumpNode);
  });
}

async function runOne(job) {
  totalRuns++;
  const sid = intOr(job.sid);
  if (sid && cancelSet.has(sid)) {
    cancelSet.delete(sid);
    return { status: 'CANCELLED', score: 0, runtime: 0, detail: '本次评测已被管理员中止。' };
  }
  try {
    const result = await judgeCode(job.code, job.language, job.cases, job.scoring || 'average', {
      sid,
      lang: job.language,
      rejudge: !!job.rejudge,
      case_workers: Math.max(1, Math.floor(CPUS / JOBS)),
    });
    return {
      status: String(result.status || 'RE'),
      score: Number(result.score) || 0,
      runtime: Number(result.runtime) || 0,
      detail: String(result.detail ?? ''),
    };
  } catch (e) {
    return { status: 'RE', score: 0, runtime: 0, detail: String(e && e.message ? e.message : e) };
  }
}

const server = http.createServer(async (req, res) => {
  let url;
  try { url = new URL(req.url, `http://${req.headers.host || 'localhost'}`); }
  catch { return sendText(res, 400, 'Bad Request'); }
  const pathname = url.pathname;

  // 存活探针（不校验令牌，只返回 ok；详细信息走带鉴权的 /api/judge/health）
  if (pathname === '/healthz' || pathname === '/health') return sendText(res, 200, 'ok\n');

  if (!pathname.startsWith('/api/judge/')) return sendJson(res, 404, { error: 'Not Found' });
  if (!tokenOk(req)) return sendJson(res, 401, { error: '评测节点令牌不正确' });

  try {
    if (pathname === '/api/judge/health' && req.method === 'GET') {
      return sendJson(res, 200, healthInfo());
    }
    if (pathname === '/api/judge/cancel' && req.method === 'POST') {
      const raw = await readBody(req);
      let body = {};
      try { body = JSON.parse(raw.toString('utf8') || '{}'); } catch { body = {}; }
      const sid = intOr(body.sid);
      if (sid) cancelSet.add(sid);
      return sendJson(res, 200, { ok: true });
    }
    if (pathname === '/api/judge/run' && req.method === 'POST') {
      const raw = await readBody(req);
      let body;
      try { body = JSON.parse(raw.toString('utf8') || '{}'); } catch { return sendJson(res, 400, { error: 'JSON 格式错误' }); }
      const language = String(body.language || '');
      if (!LANGS[language]) return sendJson(res, 400, { error: '不支持的语言' });
      const code = String(body.code ?? '');
      if (code.length > 64 * 1024) return sendJson(res, 400, { error: '代码过长' });
      let cases;
      try { cases = normalizeCases(body.cases); } catch (e) { return sendJson(res, 400, { error: e.message }); }
      const result = await enqueueNodeJob({
        sid: intOr(body.sid),
        code,
        language,
        cases,
        scoring: body.scoring === 'sum' ? 'sum' : 'average',
        rejudge: !!body.rejudge,
      });
      return sendJson(res, 200, { ok: true, node: NAME, result });
    }
    return sendJson(res, 404, { error: 'Not Found' });
  } catch (e) {
    const status = e && e.status ? e.status : 500;
    if (status >= 500) console.error('[judge-node] error', e);
    return sendJson(res, status, { error: e && e.message ? e.message : String(e) });
  }
});

// 评测请求会一直挂到出结果；禁用 Node 默认的 5 分钟请求超时。
server.requestTimeout = 0;
server.headersTimeout = 20000;
server.timeout = 0;

server.listen(PORT, HOST, () => {
  const info = healthInfo();
  console.log(`[judge-node] ${NAME} listening on http://${HOST}:${PORT} workers=${JOBS} ready=${info.ready}`);
  if (info.sandbox && !info.sandbox.enabled && process.platform === 'linux' && !ALLOW_UNSANDBOXED) {
    console.warn('[judge-node] 未检测到 bubblewrap：评测会 fail-closed，请安装 bubblewrap（apt install bubblewrap）。');
  }
});

let closing = false;
function shutdown() {
  if (closing) return;
  closing = true;
  server.close(() => process.exit(0));
  setTimeout(() => process.exit(0), 3000).unref();
}
process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);
