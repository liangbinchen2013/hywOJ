// 远程评测节点的管理与调度（主站侧）。
// 每个评测任务发出前都会先探测节点健康状态；节点异常或发送失败就自动换下一台，
// 全部不可用时由 judge.js 回退到本机评测。
import zlib from 'node:zlib';
import { db } from '../db.js';
import { nowStr, intOr, ValueError } from '../util.js';

const PROBE_TIMEOUT_MS = 2500;
const activeCount = new Map();       // nodeId -> 本机已派发且未完成的任务数
const activeJobs = new Map();        // sid -> { nodeId, abort }
let lastRemoteError = '';
let changeHook = null;

export function setJudgeNodesChangeHook(fn) { changeHook = typeof fn === 'function' ? fn : null; }
function notifyChange() { try { changeHook?.(); } catch { /* ignore */ } }

function parseInfo(raw) {
  if (!raw) return null;
  try {
    const info = typeof raw === 'string' ? JSON.parse(raw) : raw;
    return info && typeof info === 'object' ? info : null;
  } catch { return null; }
}

function nodeView(row) {
  return {
    id: row.id,
    name: row.name || '',
    url: row.url,
    enabled: !!Number(row.enabled || 0),
    priority: Number(row.priority || 0),
    max_concurrent: Number(row.max_concurrent || 0),
    created_at: row.created_at || '',
    token_set: !!row.token,
    last_check_at: row.last_check_at || '',
    last_ok_at: row.last_ok_at || '',
    last_latency_ms: Number(row.last_latency_ms || 0),
    last_error: row.last_error || '',
    last_info: parseInfo(row.last_info),
    active: activeCount.get(row.id) || 0,
  };
}

export function normalizeJudgeUrl(raw) {
  const s = String(raw || '').trim();
  if (!s) throw new ValueError('请填写评测节点地址');
  let u;
  try { u = new URL(s); } catch { throw new ValueError('评测节点地址格式错误（示例：http://1.2.3.4:8100）'); }
  if (u.protocol !== 'http:' && u.protocol !== 'https:') throw new ValueError('评测节点地址只支持 http/https');
  if (u.username || u.password) throw new ValueError('请不要把凭据写进地址，令牌填在下方输入框');
  const pathname = u.pathname.replace(/\/+$/, '');
  return `${u.protocol}//${u.host}${pathname}`;
}

function validateNodeFields(data, existing = null) {
  const out = {};
  if (data.name !== undefined || !existing) out.name = String(data.name ?? '').trim().slice(0, 60);
  if (data.url !== undefined || !existing) out.url = normalizeJudgeUrl(data.url);
  const rawToken = data.token !== undefined ? String(data.token).trim() : '';
  if (!existing) {
    if (!rawToken) throw new ValueError('请填写节点令牌（与评测节点环境变量 HYWOJ_JUDGE_TOKEN 一致）');
    out.token = rawToken.slice(0, 200);
  } else if (rawToken) {
    out.token = rawToken.slice(0, 200);
  }
  if (data.priority !== undefined || !existing) out.priority = Math.max(-1000, Math.min(1000, intOr(data.priority, 0)));
  if (data.max_concurrent !== undefined || !existing) out.max_concurrent = Math.max(0, Math.min(64, intOr(data.max_concurrent, 0)));
  if (data.enabled !== undefined || !existing) out.enabled = data.enabled === undefined ? 1 : (data.enabled ? 1 : 0);
  if (out.url) {
    const dup = db.prepare('SELECT id FROM judge_nodes WHERE url=?').all(out.url).find(r => !existing || r.id !== existing.id);
    if (dup) throw new ValueError('该地址的评测节点已存在');
  }
  return out;
}

export function listJudgeNodes() {
  return db.prepare('SELECT * FROM judge_nodes ORDER BY priority DESC, id ASC').all().map(nodeView);
}

export function addJudgeNode(data = {}) {
  const f = validateNodeFields(data, null);
  const info = db.prepare('INSERT INTO judge_nodes(name,url,token,enabled,priority,max_concurrent,created_at) VALUES(?,?,?,?,?,?,?)')
    .run(f.name || new URL(f.url).host, f.url, f.token, f.enabled, f.priority, f.max_concurrent, nowStr());
  notifyChange();
  return nodeView(db.prepare('SELECT * FROM judge_nodes WHERE id=?').get(Number(info.lastInsertRowid)));
}

export function updateJudgeNode(id, data = {}) {
  const row = db.prepare('SELECT * FROM judge_nodes WHERE id=?').get(intOr(id));
  if (!row) throw new ValueError('评测节点不存在');
  const f = validateNodeFields(data, row);
  const keys = Object.keys(f);
  if (!keys.length) return nodeView(row);
  const changedTarget = (f.url && f.url !== row.url) || (f.token && f.token !== row.token);
  const sets = keys.map(k => `${k}=?`);
  const args = keys.map(k => f[k]);
  if (changedTarget) sets.push("last_check_at=''", "last_ok_at=''", 'last_latency_ms=0', "last_error=''", "last_info=''");
  db.prepare(`UPDATE judge_nodes SET ${sets.join(', ')} WHERE id=?`).run(...args, row.id);
  notifyChange();
  return nodeView(db.prepare('SELECT * FROM judge_nodes WHERE id=?').get(row.id));
}

export function deleteJudgeNode(id) {
  const row = db.prepare('SELECT id FROM judge_nodes WHERE id=?').get(intOr(id));
  if (!row) throw new ValueError('评测节点不存在');
  db.prepare('DELETE FROM judge_nodes WHERE id=?').run(row.id);
  activeCount.delete(row.id);
  notifyChange();
  return true;
}

function errText(e) {
  if (!e) return '未知错误';
  const name = String(e.name || '');
  if (name === 'TimeoutError' || name === 'AbortError') return `连接超时（${PROBE_TIMEOUT_MS}ms 内无响应）`;
  const cause = e.cause || {};
  const code = cause.code || cause.errno || '';
  const map = { ECONNREFUSED: '连接被拒绝（端口未开放或服务未启动）', ECONNRESET: '连接被重置', ENOTFOUND: '域名无法解析', EHOSTUNREACH: '主机不可达', ETIMEDOUT: '连接超时', CERT_HAS_EXPIRED: 'HTTPS 证书过期' };
  if (code && map[code]) return map[code];
  return String(e.message || e).slice(0, 300);
}

function trimInfo(info) {
  if (!info || typeof info !== 'object') return {};
  return {
    service: info.service || '',
    name: info.name || '',
    version: info.version || '',
    workers: intOr(info.workers, 0),
    running: intOr(info.running, 0),
    queued: intOr(info.queued, 0),
    total_runs: intOr(info.total_runs, 0),
    cpus: intOr(info.cpus, 0),
    uptime: intOr(info.uptime, 0),
    sandbox: info.sandbox ? { backend: info.sandbox.backend || '', enabled: !!info.sandbox.enabled } : null,
  };
}

function persistProbe(row, probe) {
  const now = nowStr();
  if (probe.ok) {
    db.prepare("UPDATE judge_nodes SET last_check_at=?, last_ok_at=?, last_latency_ms=?, last_error='', last_info=? WHERE id=?")
      .run(now, now, probe.latency_ms, JSON.stringify(trimInfo(probe.info)), row.id);
  } else {
    db.prepare('UPDATE judge_nodes SET last_check_at=?, last_latency_ms=?, last_error=? WHERE id=?')
      .run(now, probe.latency_ms, String(probe.error || '节点异常').slice(0, 300), row.id);
  }
}

export async function probeJudgeNode(row, timeoutMs = PROBE_TIMEOUT_MS) {
  const started = Date.now();
  let probe;
  try {
    const res = await fetch(`${row.url}/api/judge/health`, {
      headers: { 'x-judge-token': row.token || '', Accept: 'application/json' },
      signal: AbortSignal.timeout(timeoutMs),
    });
    const text = await res.text();
    if (!res.ok) throw new Error(`HTTP ${res.status}${text ? `：${text.slice(0, 160)}` : ''}`);
    let info;
    try { info = JSON.parse(text); } catch { throw new Error('返回内容不是 JSON'); }
    if (!info || info.service !== 'hywoj-judge') throw new Error('目标不是 hywOJ 评测节点');
    if (!info.ready) throw new Error(info.error || '节点未就绪（沙箱或工具链异常）');
    probe = { ok: true, latency_ms: Date.now() - started, info };
  } catch (e) {
    probe = { ok: false, latency_ms: Date.now() - started, error: errText(e) };
  }
  persistProbe(row, probe);
  return probe;
}

export async function probeJudgeNodes(id = 0) {
  const rows = id
    ? db.prepare('SELECT * FROM judge_nodes WHERE id=?').all(intOr(id))
    : db.prepare('SELECT * FROM judge_nodes ORDER BY priority DESC, id ASC').all();
  if (id && !rows.length) throw new ValueError('评测节点不存在');
  const results = await Promise.all(rows.map(async row => {
    const p = await probeJudgeNode(row);
    return { id: row.id, name: row.name || '', url: row.url, ...p };
  }));
  return { results, nodes: listJudgeNodes() };
}

export function hasEnabledJudgeNodes() {
  return db.prepare('SELECT 1 AS x FROM judge_nodes WHERE enabled=1 LIMIT 1').get() !== undefined;
}

export function nodeCapacity(row) {
  if (Number(row.max_concurrent) > 0) return Number(row.max_concurrent);
  const info = parseInfo(row.last_info);
  const workers = info ? intOr(info.workers, 0) : 0;
  return workers > 0 ? workers : 2;
}

export function remoteJudgeCapacity() {
  let total = 0;
  for (const row of db.prepare('SELECT max_concurrent, last_info FROM judge_nodes WHERE enabled=1').all()) total += nodeCapacity(row);
  return total;
}

export function remoteJudgeSummary() {
  const rows = db.prepare('SELECT id, name, url, enabled, priority, max_concurrent, last_check_at, last_ok_at, last_latency_ms, last_error, last_info FROM judge_nodes').all();
  let active = 0;
  for (const n of activeCount.values()) active += n;
  return {
    configured: rows.length,
    enabled: rows.filter(r => Number(r.enabled)).length,
    capacity: remoteJudgeCapacity(),
    active,
    last_error: lastRemoteError,
    nodes: rows.map(r => ({
      id: r.id, name: r.name || '', url: r.url, enabled: !!Number(r.enabled),
      priority: Number(r.priority || 0), max_concurrent: Number(r.max_concurrent || 0),
      last_ok_at: r.last_ok_at || '', last_error: r.last_error || '', active: activeCount.get(r.id) || 0,
    })),
  };
}

function deadlineFor(job, cases, workers) {
  let sumWall = 0;
  for (const c of cases) {
    const tl = intOr(c[2], 1000);
    sumWall += Math.max(0.5, tl / 1000 * 1.5 + 0.5);
  }
  const w = Math.max(1, workers || 1);
  const worst = 45000 + Math.ceil(sumWall / w * 1.5) * 1000;
  return Math.min(20 * 60 * 1000, Math.max(60 * 1000, worst));
}

async function dispatchRemote(row, job, cases, workers, controller) {
  const language = String(job.language || job.lang || '');
  const payload = {
    sid: job.sid,
    code: job.code,
    language,
    scoring: job.scoring || 'average',
    rejudge: !!job.rejudge,
    cases,
  };
  let body = Buffer.from(JSON.stringify(payload), 'utf8');
  const headers = { 'Content-Type': 'application/json', 'x-judge-token': row.token || '', Accept: 'application/json' };
  // 测试数据可能很大，超过 64KB 时用 gzip 传输（节点端按 Content-Encoding 解压）。
  if (body.length > 64 * 1024) {
    body = zlib.gzipSync(body, { level: 1 });
    headers['Content-Encoding'] = 'gzip';
  }
  const timeout = deadlineFor(job, cases, workers);
  const timer = setTimeout(() => controller.abort(), timeout);
  let res;
  try {
    res = await fetch(`${row.url}/api/judge/run`, { method: 'POST', headers, body, signal: controller.signal });
  } catch (e) {
    if (controller.signal.aborted) throw new Error(`节点在 ${Math.round(timeout / 1000)}s 内未返回结果`);
    throw new Error(`连接节点失败：${errText(e)}`);
  } finally {
    clearTimeout(timer);
  }
  const text = await res.text();
  if (!res.ok) {
    let msg = text.slice(0, 160);
    try { msg = JSON.parse(text).error || msg; } catch { /* ignore */ }
    throw new Error(`节点返回 HTTP ${res.status}${msg ? `：${msg}` : ''}`);
  }
  let data;
  try { data = JSON.parse(text); } catch { throw new Error('节点返回内容不是 JSON'); }
  const result = data && data.result;
  if (!data || !data.ok || !result || typeof result.status !== 'string') throw new Error('节点返回格式错误');
  return {
    status: String(result.status),
    score: Number(result.score) || 0,
    runtime: Number(result.runtime) || 0,
    detail: String(result.detail ?? ''),
  };
}

function markDispatch(row, ok, ms, err = '') {
  const now = nowStr();
  try {
    if (ok) {
      db.prepare("UPDATE judge_nodes SET last_check_at=?, last_ok_at=?, last_latency_ms=?, last_error='' WHERE id=?")
        .run(now, now, ms, row.id);
    } else {
      db.prepare('UPDATE judge_nodes SET last_check_at=?, last_latency_ms=?, last_error=? WHERE id=?')
        .run(now, ms, String(err || '派发失败').slice(0, 300), row.id);
    }
  } catch { /* 记录失败不影响评测 */ }
}

async function pickNode(excludeIds) {
  const rows = db.prepare('SELECT * FROM judge_nodes WHERE enabled=1 ORDER BY priority DESC, id ASC').all()
    .filter(r => !excludeIds.has(r.id));
  if (!rows.length) return null;
  const probed = await Promise.all(rows.map(async row => ({ row, probe: await probeJudgeNode(row) })));
  const healthy = probed.filter(x => x.probe.ok);
  if (!healthy.length) return null;
  healthy.sort((a, b) => {
    const capA = Number(a.row.max_concurrent) > 0 ? Number(a.row.max_concurrent) : (intOr(a.probe.info.workers, 1) || 1);
    const capB = Number(b.row.max_concurrent) > 0 ? Number(b.row.max_concurrent) : (intOr(b.probe.info.workers, 1) || 1);
    const loadA = (activeCount.get(a.row.id) || 0) + intOr(a.probe.info.running, 0) + intOr(a.probe.info.queued, 0);
    const loadB = (activeCount.get(b.row.id) || 0) + intOr(b.probe.info.running, 0) + intOr(b.probe.info.queued, 0);
    return (loadA / Math.max(1, capA)) - (loadB / Math.max(1, capB));
  });
  return healthy[0];
}

// 返回远程评测结果；返回 null 表示没有可用节点 / 全部失败，由调用方回退本机评测。
export async function runRemoteJob(job, cases, { isCancelled } = {}) {
  const excluded = new Set();
  let lastErr = '';
  while (true) {
    if (isCancelled?.()) return { status: 'CANCELLED', score: 0, runtime: 0, detail: '本次评测已被管理员中止。' };
    const picked = await pickNode(excluded);
    if (!picked) break;
    const { row, probe } = picked;
    excluded.add(row.id);
    const workers = Number(row.max_concurrent) > 0 ? Number(row.max_concurrent) : (intOr(probe.info.workers, 1) || 1);
    const controller = new AbortController();
    activeCount.set(row.id, (activeCount.get(row.id) || 0) + 1);
    if (job.sid) activeJobs.set(job.sid, { nodeId: row.id, abort: () => controller.abort() });
    const t0 = Date.now();
    try {
      const result = await dispatchRemote(row, job, cases, workers, controller);
      markDispatch(row, true, Date.now() - t0);
      lastRemoteError = '';
      return result;
    } catch (e) {
      const msg = String(e && e.message ? e.message : e);
      lastRemoteError = `${row.name || row.url}：${msg}`;
      markDispatch(row, false, Date.now() - t0, msg);
      if (isCancelled?.()) return { status: 'CANCELLED', score: 0, runtime: 0, detail: '本次评测已被管理员中止。' };
      lastErr = msg;
    } finally {
      const n = (activeCount.get(row.id) || 1) - 1;
      if (n > 0) activeCount.set(row.id, n); else activeCount.delete(row.id);
      const cur = activeJobs.get(job.sid);
      if (cur && cur.nodeId === row.id) activeJobs.delete(job.sid);
    }
  }
  if (lastErr) console.warn(`[judge] 远程节点全部失败，回退本机评测：${lastErr}`);
  return null;
}

// 取消正在远程评测的任务：中止主站等待并通知节点停止。
export function cancelRemoteJob(sid) {
  const cur = activeJobs.get(intOr(sid));
  if (!cur) return false;
  try { cur.abort(); } catch { /* ignore */ }
  const row = db.prepare('SELECT url, token FROM judge_nodes WHERE id=?').get(cur.nodeId);
  if (row) {
    fetch(`${row.url}/api/judge/cancel`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'x-judge-token': row.token || '' },
      body: JSON.stringify({ sid: intOr(sid) }),
      signal: AbortSignal.timeout(1500),
    }).catch(() => {});
  }
  return true;
}
