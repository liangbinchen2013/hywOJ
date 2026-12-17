import fs from 'node:fs';
import path from 'node:path';
import { db } from '../db.js';
import { normalizeDifficulty, DIFFICULTY_SQL_CASE } from '../difficulty.js';
import { PROBLEMS_DIR, MB, CASE_MAX_FILE, CASE_MAX_TOTAL } from '../config.js';
import { nowStr, intOr, ValueError, humanSize } from '../util.js';
import { hasPerm, userRow, canManage, isSuperUser } from '../auth.js';
import { assertNoSensitive } from './sensitive.js';
import { contestHiddenProblemIds } from './contestHide.js';

const ST_ORDER = [
  ['题目背景', 'background'], ['题目描述', 'description'], ['输入格式', 'input_desc'],
  ['输出格式', 'output_desc'], ['数据范围', 'data_range'], ['提示', 'hint'],
];

export function problemDir(pid) { return path.join(PROBLEMS_DIR, String(intOr(pid))); }

export function readJson(file, fallback = null) {
  try { return JSON.parse(fs.readFileSync(file, 'utf8')); } catch { return fallback; }
}
export function writeJson(file, obj) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, JSON.stringify(obj, null, 2), 'utf8');
}

export function parseStatement(md) {
  const out = { background: '', description: '', input_desc: '', output_desc: '', data_range: '', hint: '' };
  const text = String(md || '');
  const parts = text.split(/^#{1,3}\s+/m).slice(1);
  const aliases = { '题目背景': 'background', '题目描述': 'description', '输入格式': 'input_desc', '输出格式': 'output_desc', '数据范围': 'data_range', '数据范围与提示': 'data_range', '说明/提示': 'data_range', '提示': 'hint' };
  for (const part of parts) {
    const nl = part.indexOf('\n');
    let head = (nl < 0 ? part : part.slice(0, nl)).trim();
    const body = (nl < 0 ? '' : part.slice(nl + 1)).trim();
    head = head.replace(/[:：]$/, '').trim();
    const key = aliases[head];
    if (key) out[key] = body;
    else if (!out.description && head.length < 30) out.description = `${head}\n${body}`.trim();
  }
  return out;
}

export function statementMarkdown(st) {
  const parts = [];
  for (const [heading, key] of ST_ORDER) {
    const val = String(st?.[key] || '').trim();
    if (!val && key !== 'description') continue;
    parts.push(`## ${heading}\n\n${val}`);
  }
  return parts.join('\n\n') + '\n';
}

export function readProblemText(pid) {
  const d = problemDir(pid);
  const metaFile = path.join(d, 'meta.json');
  if (!fs.existsSync(metaFile)) return null;
  const meta = readJson(metaFile, null);
  const config = readJson(path.join(d, 'config.json'), {});
  let statement = {};
  try { statement = parseStatement(fs.readFileSync(path.join(d, 'statement.md'), 'utf8')); } catch { /* ignore */ }
  if (!meta) return null;
  return { meta, statement, config };
}

export function loadCaseCfg(pid) {
  const p = path.join(problemDir(pid), 'testcases.json');
  const cfg = readJson(p, []);
  return { p, cfg: Array.isArray(cfg) ? cfg : [] };
}

export function saveCaseCfg(p, cfg) {
  cfg.forEach((t, i) => { t.seq = i; });
  writeJson(p, cfg);
}

export function caseCount(pid, includeSamples = false) {
  const { cfg } = loadCaseCfg(pid);
  return includeSamples ? cfg.length : cfg.filter(t => !t.is_sample).length;
}

export function caseTotalTime(pid) {
  const { cfg } = loadCaseCfg(pid);
  return cfg.filter(t => !t.is_sample).reduce((s, t) => s + (Number(t.time_limit) || 0), 0);
}

export function readCase(pid, seq, ext = 'in') {
  const p = path.join(problemDir(pid), 'data', `${seq}.${ext}`);
  try { return { text: fs.readFileSync(p, 'utf8'), size: fs.statSync(p).size }; } catch { return { text: '', size: 0 }; }
}

export function getProblemLock(pid) {
  const row = db.prepare('SELECT locked,locked_by,locked_at,owner_uid FROM problems WHERE id=?').get(intOr(pid));
  if (!row) return { locked: false, by: 0, at: '', owner_uid: 0 };
  return { locked: !!row.locked, by: Number(row.locked_by) || 0, at: row.locked_at || '', owner_uid: Number(row.owner_uid) || 0 };
}

export function setProblemLock(pid, on, byUid = 0) {
  if (!db.prepare('SELECT 1 FROM problems WHERE id=?').get(intOr(pid))) throw new ValueError('题目不存在');
  if (on) db.prepare('UPDATE problems SET locked=1,locked_by=?,locked_at=? WHERE id=?').run(intOr(byUid), nowStr(), intOr(pid));
  else db.prepare('UPDATE problems SET locked=0,locked_by=0,locked_at=? WHERE id=?').run('', intOr(pid));
  return on ? '已锁定该题：级别不高于你的管理员将无法再修改' : '已解锁该题';
}

export function canEditProblem(user, pid, ownerUid = null) {
  if (!user) return [false, '请先登录'];
  const uid = Number(user.uid) || 0;
  const st = getProblemLock(pid);
  const own = ownerUid === null ? st.owner_uid : intOr(ownerUid);
  if (uid && uid === own) return [true, ''];
  if (!(isSuperUser(user) || hasPerm(user, 'problem'))) return [false, '只有出题人或题目管理员可以操作'];
  if (!st.locked || isSuperUser(user) || uid === st.by || canManage(user, st.by)) return [true, ''];
  return [false, `这道题已被题目管理员锁定（锁定人 UID ${st.by}，级别不低于你），只有出题人与更高层管理员可以修改或解锁`];
}

export function canViewProblem(user, p) {
  const uid = Number(user?.uid) || 0;
  const domain = p.domain || 'public';
  if (domain === 'public') return true;
  if (!user) return false;
  if (isSuperUser(user) || hasPerm(user, 'problem')) return true;
  if (uid === Number(p.owner_uid)) return true;
  return domain === 'link';
}

// 测试数据（data/<seq>.in|.out）的下载权限：
//   1) 题目本身必须对请求者可见，与题目页的可见性保持一致；
//   2) 样例测试点随题面公开，可见者都能下载；
//   3) 正式测试点就是答案数据，只有出题人和题目管理员能下载，
//      否则任何人拉到测试点就能写死答案 AC，破坏评测公平性。
export function canDownloadCase(user, p, caseCfg) {
  if (!p) return [false, '题目不存在'];
  if (!canViewProblem(user, p)) return [false, '题目不可见'];
  if (caseCfg && caseCfg.is_sample) return [true, ''];
  if (!user) return [false, '请先登录'];
  if (Number(user.uid) === Number(p.owner_uid)) return [true, ''];
  if (isSuperUser(user) || hasPerm(user, 'problem')) return [true, ''];
  return [false, '只有出题人或题目管理员可以下载测试数据'];
}

export function createProblem(user, data) {
  const uid = Number(user.uid) || 0;
  const title = String(data.title || '').trim().slice(0, 200);
  if (!title) throw new ValueError('标题不能为空');
  const description = String(data.description || '').trim();
  if (!description && !data.allowEmpty) throw new ValueError('题目描述不能为空');
  assertNoSensitive(user, title, description, data.background || '', data.input_desc || '', data.output_desc || '', data.data_range || '', data.hint || '', data.tags || '');
  const isAdmin = hasPerm(user, 'problem');
  const domain = isAdmin && data.domain ? String(data.domain) : 'private';
  const info = db.prepare(`INSERT INTO problems(owner_uid,title,description,input_desc,output_desc,data_range,hint,sample_in,sample_out,time_limit,memory_limit,difficulty,tags,scoring,domain,allow_solution,created_at)
    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`).run(
    uid, title, description, String(data.input_desc || ''), String(data.output_desc || ''),
    String(data.data_range || ''), String(data.hint || ''), String(data.sample_in || ''), String(data.sample_out || ''),
    intOr(data.time_limit, 1000), intOr(data.memory_limit, 256 * MB), normalizeDifficulty(data.difficulty),
    String(data.tags || ''), String(data.scoring || 'average'), domain,
    data.allow_solution === undefined ? 1 : (data.allow_solution ? 1 : 0), nowStr());
  const pid = Number(info.lastInsertRowid);
  const d = problemDir(pid);
  fs.mkdirSync(path.join(d, 'data'), { recursive: true });
  fs.mkdirSync(path.join(d, 'attach'), { recursive: true });
  const row = db.prepare('SELECT * FROM problems WHERE id=?').get(pid);
  const meta = { id: pid, owner_uid: uid, title, difficulty: row.difficulty, tags: row.tags, domain };
  writeJson(path.join(d, 'meta.json'), meta);
  const config = { time_limit: row.time_limit, memory_limit: row.memory_limit, scoring: row.scoring };
  writeJson(path.join(d, 'config.json'), config);
  fs.writeFileSync(path.join(d, 'statement.md'), statementMarkdown({
    background: data.background || '', description, input_desc: data.input_desc || '',
    output_desc: data.output_desc || '', data_range: data.data_range || '', hint: data.hint || '',
  }), 'utf8');
  const samples = parseSamples(data.sample_in || '', data.sample_out || '');
  const cases = samples.map((s, i) => ({ seq: i, is_sample: 1, time_limit: row.time_limit, memory_limit: row.memory_limit, score: 0 }));
  saveCaseCfg(path.join(d, 'testcases.json'), cases);
  samples.forEach((s, i) => {
    fs.writeFileSync(path.join(d, 'data', `${i}.in`), s.input, 'utf8');
    fs.writeFileSync(path.join(d, 'data', `${i}.out`), s.output, 'utf8');
  });
  return pid;
}

export function parseSamples(input, output) {
  const ins = String(input || '').split(/^---+$/m).map(s => s.trim()).filter(Boolean);
  const outs = String(output || '').split(/^---+$/m).map(s => s.trim()).filter(Boolean);
  const n = Math.max(ins.length, outs.length);
  const out = [];
  for (let i = 0; i < n; i++) out.push({ input: ins[i] || '', output: outs[i] || '' });
  return out;
}

export function updateProblem(user, pid, patch) {
  const row = db.prepare('SELECT * FROM problems WHERE id=?').get(intOr(pid));
  if (!row) throw new ValueError('题目不存在');
  const [ok, msg] = canEditProblem(user, pid, row.owner_uid);
  if (!ok) throw new ValueError(msg);
  assertNoSensitive(user, ['title', 'background', 'description', 'input_desc', 'output_desc', 'data_range', 'hint', 'tags']
    .map(k => patch[k]).filter(v => v !== undefined));
  const allowed = ['title', 'difficulty', 'tags', 'time_limit', 'memory_limit', 'scoring', 'domain', 'allow_solution', 'judge_paused'];
  const sets = []; const vals = [];
  if (patch.difficulty !== undefined) patch = { ...patch, difficulty: normalizeDifficulty(patch.difficulty) };
  for (const k of allowed) {
    if (patch[k] === undefined) continue;
    sets.push(`${k}=?`); vals.push(k === 'domain' ? String(patch[k]) : k === 'allow_solution' || k === 'judge_paused' ? (patch[k] ? 1 : 0) : ['time_limit', 'memory_limit'].includes(k) ? intOr(patch[k]) : String(patch[k]));
  }
  if (patch.owner_uid !== undefined && isSuperUser(user)) { sets.push('owner_uid=?'); vals.push(intOr(patch.owner_uid)); }
  if (sets.length) db.prepare(`UPDATE problems SET ${sets.join(',')} WHERE id=?`).run(...vals, pid);
  const d = problemDir(pid);
  const got = readProblemText(pid);
  if (got) {
    const meta = { ...got.meta, ...(patch.title ? { title: patch.title } : {}), ...(patch.difficulty ? { difficulty: patch.difficulty } : {}), ...(patch.tags !== undefined ? { tags: patch.tags } : {}), ...(patch.domain ? { domain: patch.domain } : {}) };
    writeJson(path.join(d, 'meta.json'), meta);
    const config = { ...got.config, ...(patch.time_limit !== undefined ? { time_limit: intOr(patch.time_limit, 1000) } : {}), ...(patch.memory_limit !== undefined ? { memory_limit: intOr(patch.memory_limit, 256 * MB) } : {}), ...(patch.scoring ? { scoring: patch.scoring } : {}) };
    writeJson(path.join(d, 'config.json'), config);
    const st = { ...got.statement };
    for (const k of ['background', 'description', 'input_desc', 'output_desc', 'data_range', 'hint']) {
      if (patch[k] !== undefined) st[k] = String(patch[k]);
    }
    fs.writeFileSync(path.join(d, 'statement.md'), statementMarkdown(st), 'utf8');
    if (patch.sample_in !== undefined || patch.sample_out !== undefined) {
      const { cfg: currentCfg } = loadCaseCfg(pid);
      const sampleInputs = currentCfg.filter(t => t.is_sample).map(t => readCase(pid, t.seq, 'in').text);
      const sampleOutputs = currentCfg.filter(t => t.is_sample).map(t => readCase(pid, t.seq, 'out').text);
      const samples = parseSamples(
        patch.sample_in !== undefined ? patch.sample_in : sampleInputs.join('\n---\n'),
        patch.sample_out !== undefined ? patch.sample_out : sampleOutputs.join('\n---\n'));
      if (samples.length) {
        const { cfg } = loadCaseCfg(pid);
        const rest = cfg.filter(t => !t.is_sample);
        const scfg = samples.map((s, i) => ({ seq: i, is_sample: 1, time_limit: config.time_limit, memory_limit: config.memory_limit, score: 0 }));
        saveCaseCfg(path.join(d, 'testcases.json'), [...scfg, ...rest.map((t, i) => ({ ...t, seq: samples.length + i }))]);
        samples.forEach((s, i) => {
          fs.writeFileSync(path.join(d, 'data', `${i}.in`), s.input, 'utf8');
          fs.writeFileSync(path.join(d, 'data', `${i}.out`), s.output, 'utf8');
        });
      }
    }
  }
  return true;
}

export function deleteProblem(user, pid) {
  const row = db.prepare('SELECT * FROM problems WHERE id=?').get(intOr(pid));
  if (!row) throw new ValueError('题目不存在');
  const [ok, msg] = canEditProblem(user, pid, row.owner_uid);
  if (!ok) throw new ValueError(msg);
  db.prepare('DELETE FROM problems WHERE id=?').run(pid);
  db.prepare('DELETE FROM testcases WHERE problem_id=?').run(pid);
  try { fs.rmSync(problemDir(pid), { recursive: true, force: true }); } catch { /* ignore */ }
  return true;
}

export function problemView(user, pid, { withCases = false } = {}) {
  const row = db.prepare('SELECT * FROM problems WHERE id=?').get(intOr(pid));
  if (!row) throw new ValueError('题目不存在');
  if (!canViewProblem(user, row)) throw new ValueError('题目不可见');
  const got = readProblemText(pid) || { meta: {}, statement: {}, config: {} };
  const { cfg } = loadCaseCfg(pid);
  const samples = [];
  for (const t of cfg) {
    if (!t.is_sample) continue;
    samples.push({ input: readCase(pid, t.seq, 'in').text, output: readCase(pid, t.seq, 'out').text });
  }
  const files = db.prepare('SELECT id,filename,size,note,uploaded_by,downloads,created_at FROM problem_files WHERE problem_id=? ORDER BY id').all(pid);
  const [editable, editMsg] = canEditProblem(user, pid, row.owner_uid);
  const owner = db.prepare('SELECT username FROM users WHERE uid=?').get(row.owner_uid);
  // 赛时（及 VP）对非管理成员隐藏算法标签、难度、题解通道等信息。
  const contestHidden = contestHiddenProblemIds(user).has(Number(pid));
  // 题目页右栏「历史分数」：当前用户在这道题上的最高分与是否通过。
  let myScore = null; let mySolved = false;
  if (user) {
    const best = db.prepare('SELECT MAX(score) AS score, MAX(CASE WHEN UPPER(status)=\'AC\' THEN 1 ELSE 0 END) AS ac FROM submissions WHERE uid=? AND problem_id=?').get(user.uid, pid);
    if (best && best.score !== null && best.score !== undefined) myScore = Number(best.score) || 0;
    mySolved = !!(best && best.ac);
  }
  return {
    ...row,
    difficulty: contestHidden ? '' : row.difficulty,
    tags: contestHidden ? '' : row.tags,
    allow_solution: contestHidden ? 0 : row.allow_solution,
    contest_hidden: contestHidden,
    owner_name: owner?.username || `UID ${row.owner_uid}`,
    my_score: myScore, my_solved: mySolved,
    statement: got.statement,
    config: got.config,
    samples,
    case_count: caseCount(pid),
    files,
    editable, edit_msg: editMsg,
    judge_cases: withCases ? cfg.filter(t => !t.is_sample).map(t => ({
      seq: t.seq, input: readCase(pid, t.seq, 'in').text, output: readCase(pid, t.seq, 'out').text,
      time_limit: t.time_limit, memory_limit: t.memory_limit, score: t.score,
    })) : undefined,
  };
}

// 难度筛选时把历史/手写写法归到同一档，避免「普及」和「中等」被当成两道不同难度。
export const DIFFICULTY_GROUPS = {
  '暂无评定': ['暂无评定', '未知', '未评定', '无', ''],
  '入门': ['入门', '简单'],
  '普及-': ['普及-', '普及−'],
  '普及': ['普及', '中等', '普及/提高-', '普及/提高'],
  '普及+/提高-': ['普及+/提高-', '普及+/提高', '普及+'],
  '提高': ['提高', '困难'],
  '提高+/省选-': ['提高+/省选-', '提高+', '省选-'],
  '省选/NOI-': ['省选/NOI-', '省选', '特别困难'],
  'NOI/IOI/CTS': ['NOI/IOI/CTS', 'NOI/IOI/CTSC', 'NOI/NOI+', 'NOI', 'NOI-', 'NOI+', 'CTSC', 'CTS', 'IOI'],
  'IOI+': ['IOI+'],
};

export function listProblems(user, { q = '', tag = '', difficulty = '', domain = '', page = 1, size = 20, sort = 'id', scope = '' } = {}) {
  const p = Math.max(1, intOr(page, 1)); const s = Math.min(200, Math.max(1, intOr(size, 20)));
  const where = ['1=1']; const args = [];
  const admin = !!(user && hasPerm(user, 'problem'));
  if (q) { where.push('(p.title LIKE ? OR CAST(p.id AS TEXT)=?)'); args.push(`%${q}%`, q); }
  if (tag) { where.push('p.tags LIKE ?'); args.push(`%${tag}%`); }
  if (difficulty) {
    // 允许传等级号（0~9）或难度名，历史写法一并归一
    const wanted = normalizeDifficulty(difficulty);
    const aliasGroup = DIFFICULTY_GROUPS[wanted] || [wanted];
    where.push(`p.difficulty IN (${aliasGroup.map(() => '?').join(',')})`);
    args.push(...aliasGroup);
  }
  if (domain && hasPerm(user || {}, 'problem')) { where.push('p.domain=?'); args.push(String(domain)); }
  if (scope === 'mine') {
    if (!user) throw new ValueError('请先登录');
    where.push('p.owner_uid=?'); args.push(user.uid);
  } else if (scope === 'all' && admin) {
    // 管理员看全部（含隐藏 / 仅链接），不再限定域
  } else if (scope === 'all' && user) {
    where.push("(p.domain IN ('public','link') OR p.owner_uid=?)"); args.push(user.uid);
  } else {
    // 默认「主题库」：只有公开题目；仅链接、隐藏题不进取题单
    where.push("p.domain='public'");
  }
  const order = sort === 'difficulty' ? `${DIFFICULTY_SQL_CASE.replace(/difficulty/g, 'p.difficulty')},p.id`
    : sort === 'title' ? 'p.title,p.id' : 'p.id';
  // 赛时隐藏相关题目：按标签/难度筛选时不能把隐蔽题目筛出来，否则会泄露元信息。
  const hiddenIds = contestHiddenProblemIds(user);
  if (hiddenIds.size && (tag || difficulty)) {
    where.push(`p.id NOT IN (${[...hiddenIds].map(() => '?').join(',')})`);
    args.push(...hiddenIds);
  }
  const total = db.prepare(`SELECT COUNT(*) n FROM problems p WHERE ${where.join(' AND ')}`).get(...args).n;
  const rows = db.prepare(`SELECT p.id,p.title,p.difficulty,p.tags,p.domain,p.time_limit,p.memory_limit,
      p.owner_uid,p.allow_solution,p.locked,p.created_at, u.username AS owner_name
    FROM problems p LEFT JOIN users u ON u.uid=p.owner_uid
    WHERE ${where.join(' AND ')} ORDER BY ${order} LIMIT ? OFFSET ?`).all(...args, s, (p - 1) * s);

  // 当前用户在这批题目上的通过情况：v2 列表首列是 ✓ / ✗ / –
  const state = {};
  if (user && rows.length) {
    const ids = rows.map(r => r.id);
    const marks = db.prepare(`SELECT problem_id,
        MAX(CASE WHEN UPPER(status)='AC' THEN 1 ELSE 0 END) AS ac
      FROM submissions WHERE uid=? AND problem_id IN (${ids.map(() => '?').join(',')})
      GROUP BY problem_id`).all(user.uid, ...ids);
    for (const m of marks) state[m.problem_id] = m.ac ? 'ac' : 'wa';
  }
  return { total, page: p, size: s, scope: scope || 'public', problems: rows.map(r => {
    const hidden = hiddenIds.has(Number(r.id));
    return {
      ...r,
      difficulty: hidden ? '' : r.difficulty,
      tags: hidden ? '' : r.tags,
      allow_solution: hidden ? 0 : r.allow_solution,
      contest_hidden: hidden,
      mark: state[r.id] || '',
    };
  }) };
}

export function listTags() { return db.prepare('SELECT id,name,color,sort_order FROM tags ORDER BY sort_order,id').all(); }
export function addTag(name, color = '#3498db') {
  const n = String(name || '').trim();
  if (!n) throw new ValueError('标签名不能为空');
  return Number(db.prepare('INSERT INTO tags(name,color,sort_order) VALUES(?,?,0)').run(n, color).lastInsertRowid);
}
export function deleteTag(id) { db.prepare('DELETE FROM tags WHERE id=?').run(intOr(id)); return true; }
// 标签管理页：带「被多少道题使用」计数，并按颜色分组（颜色顺序按首次出现稳定）。
export function listTagsWithCount() {
  const rows = listTags();
  return rows.map(t => ({
    ...t,
    used: db.prepare('SELECT COUNT(*) n FROM problems WHERE tags LIKE ?').get(`%${t.name}%`).n,
  }));
}
export function updateTag(id, { name, color } = {}) {
  const tag = db.prepare('SELECT * FROM tags WHERE id=?').get(intOr(id));
  if (!tag) throw new ValueError('标签不存在');
  const n = name === undefined ? tag.name : String(name).trim().slice(0, 20);
  if (!n) throw new ValueError('标签名不能为空');
  const c = color === undefined ? tag.color : String(color).trim();
  if (!/^#([0-9a-f]{3}|[0-9a-f]{6})$/i.test(c)) throw new ValueError('颜色格式不正确');
  if (n !== tag.name) {
    const dup = db.prepare('SELECT id FROM tags WHERE name=? AND id<>?').get(n, tag.id);
    if (dup) throw new ValueError('标签名已存在');
  }
  db.prepare('UPDATE tags SET name=?, color=? WHERE id=?').run(n, c, tag.id);
  return true;
}

export function getCaseView(pid) {
  const { cfg } = loadCaseCfg(pid);
  return cfg.map(t => {
    const i = readCase(pid, t.seq, 'in'); const o = readCase(pid, t.seq, 'out');
    return { seq: t.seq, is_sample: !!t.is_sample, time_limit: t.time_limit, memory_limit: t.memory_limit, score: t.score,
      input: i.size <= 256 * 1024 ? i.text : '', output: o.size <= 256 * 1024 ? o.text : '',
      input_size: i.size, output_size: o.size,
      input_preview: i.size > 256 * 1024 ? i.text.slice(0, 2000) : '', output_preview: o.size > 256 * 1024 ? o.text.slice(0, 2000) : '' };
  });
}

export function updateCase(pid, seq, patch) {
  const { p, cfg } = loadCaseCfg(pid);
  seq = intOr(seq);
  if (seq < 0 || seq >= cfg.length) throw new ValueError('测试点不存在');
  const d = path.join(problemDir(pid), 'data');
  fs.mkdirSync(d, { recursive: true });
  if (patch.input !== undefined) fs.writeFileSync(path.join(d, `${seq}.in`), String(patch.input), 'utf8');
  if (patch.output !== undefined) fs.writeFileSync(path.join(d, `${seq}.out`), String(patch.output), 'utf8');
  for (const k of ['time_limit', 'memory_limit', 'score', 'is_sample']) {
    if (patch[k] !== undefined) cfg[seq][k] = k === 'is_sample' ? (patch[k] ? 1 : 0) : intOr(patch[k]);
  }
  saveCaseCfg(p, cfg);
  return true;
}

export function addCase(pid, input = '', output = '') {
  const { p, cfg } = loadCaseCfg(pid);
  const row = db.prepare('SELECT time_limit,memory_limit FROM problems WHERE id=?').get(intOr(pid));
  cfg.push({ seq: cfg.length, is_sample: 0, time_limit: row?.time_limit || 1000, memory_limit: row?.memory_limit || 256 * MB, score: 0 });
  saveCaseCfg(p, cfg);
  const seq = cfg.length - 1;
  const d = path.join(problemDir(pid), 'data'); fs.mkdirSync(d, { recursive: true });
  fs.writeFileSync(path.join(d, `${seq}.in`), String(input), 'utf8');
  fs.writeFileSync(path.join(d, `${seq}.out`), String(output), 'utf8');
  return seq;
}

export function deleteCase(pid, seq) {
  const { p, cfg } = loadCaseCfg(pid);
  seq = intOr(seq);
  if (seq < 0 || seq >= cfg.length) throw new ValueError('测试点不存在');
  cfg.splice(seq, 1);
  saveCaseCfg(p, cfg);
  const d = path.join(problemDir(pid), 'data');
  for (const ext of ['in', 'out']) {
    const from = path.join(d, `${cfg.length}.${ext}`);
    if (fs.existsSync(from)) fs.renameSync(from, path.join(d, `${seq}.${ext}`));
  }
  for (let i = 0; i < cfg.length; i++) {
    const dst = path.join(d, `${i}.in`);
    if (!fs.existsSync(dst)) continue;
  }
  return true;
}

export function listAttachments(pid) {
  return db.prepare('SELECT id,filename,size,note,uploaded_by,downloads,created_at FROM problem_files WHERE problem_id=? ORDER BY id').all(intOr(pid));
}

export function addAttachment(pid, file, uid, note = '') {
  const target = path.join(problemDir(pid), 'attach');
  fs.mkdirSync(target, { recursive: true });
  const stored = `${Date.now()}_${Math.random().toString(36).slice(2, 12)}_${String(file.originalname || 'file').replace(/[^\w.\-]/g, '_')}`;
  fs.writeFileSync(path.join(target, stored), file.data);
  const info = db.prepare('INSERT INTO problem_files(problem_id,filename,stored,size,sha256,note,uploaded_by,created_at) VALUES(?,?,?,?,?,?,?,?)')
    .run(intOr(pid), String(file.originalname || 'file').slice(0, 255), stored, file.data.length, '', String(note || '').slice(0, 500), intOr(uid), nowStr());
  return Number(info.lastInsertRowid);
}

export function deleteAttachment(pid, id) {
  const row = db.prepare('SELECT * FROM problem_files WHERE id=? AND problem_id=?').get(intOr(id), intOr(pid));
  if (!row) throw new ValueError('附件不存在');
  try { fs.unlinkSync(path.join(problemDir(pid), 'attach', row.stored)); } catch { /* ignore */ }
  db.prepare('DELETE FROM problem_files WHERE id=?').run(row.id);
  return true;
}

export function attachmentPath(pid, id) {
  const row = db.prepare('SELECT * FROM problem_files WHERE id=? AND problem_id=?').get(intOr(id), intOr(pid));
  if (!row) return null;
  const p = path.join(problemDir(pid), 'attach', row.stored);
  return fs.existsSync(p) ? { path: p, filename: row.filename, row } : null;
}
