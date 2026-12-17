import path from 'node:path';
import os from 'node:os';
import fs from 'node:fs';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
export const BASE = path.resolve(__dirname, '../..');
export const DATA = path.join(BASE, 'data');
export const DB_PATH = path.join(DATA, 'oj.db');
export const USERS_DIR = path.join(DATA, 'users');
export const PROBLEMS_DIR = path.join(DATA, 'problems');
export const RUN_DIR = path.join(BASE, 'run');
export const UPLOAD_DIR = path.join(RUN_DIR, 'uploads');
export const SNAPSHOT_DIR = path.join(RUN_DIR, 'snapshots');
export const WEB_DIST = path.join(BASE, 'web', 'dist');
export const STATIC_DIR = path.join(BASE, 'static');
export const SANDBOX_LOG = path.join(DATA, 'sandbox_anomalies.log');

export const HOST = process.env.HYWOJ_HOST || '0.0.0.0';
export const PORT = parseInt(process.env.HYWOJ_PORT || '8000', 10);
export const MB = 1024 * 1024;
export const GB = 1024 * MB;
export const SESSION_COOKIE_MAX_AGE = 30 * 24 * 3600;

export const LANGS = {
  cpp14: { name: 'C++14', ext: 'cpp' },
  python3: { name: 'Python 3', ext: 'py' },
  plusc: { name: '++C (cqq)', ext: 'cqq' },
};

export const MAX_SMALL_BODY = 2 * MB;
export const MAX_LOGIN_BODY = 64 * 1024;
export const CHUNK_SIZE = 4 * MB;
export const MAX_CHUNK_BODY = CHUNK_SIZE + MB;
export const MAX_UPLOAD_BYTES = Math.max(1, parseInt(process.env.HYWOJ_MAX_UPLOAD_MB || '1024', 10)) * MB;
export const IMPORT_MAX_UPLOAD_BYTES = Math.max(0, parseInt(process.env.HYWOJ_IMPORT_MAX_MB || '0', 10)) * MB;
export const RUN_MIN_GAP = 1.0;
export const SUBMIT_MIN_GAP = parseInt(process.env.HYWOJ_SUBMIT_GAP || '5', 10);
export const PUBLIC_MODE = process.env.HYWOJ_PUBLIC === '1';
export const ALLOW_UNSANDBOXED = process.env.HYWOJ_ALLOW_UNSANDBOXED === '1';
export const JUDGE_WORKERS = Math.max(1, parseInt(process.env.HYWOJ_JUDGE_WORKERS || String(Math.max(1, Math.floor((os.cpus() || []).length / 2))), 10));
export const CASE_MAX_FILE = parseInt(process.env.HYWOJ_CASE_MAX_FILE_MB || '1024', 10) * MB;
export const CASE_MAX_TOTAL = parseInt(process.env.HYWOJ_CASE_TOTAL_MAX_MB || '0', 10) * MB;
export const ATTACH_MAX_MB = parseInt(process.env.HYWOJ_ATTACH_MAX_MB || '1024', 10);
export const ATTACH_MAX_COUNT = parseInt(process.env.HYWOJ_ATTACH_MAX_COUNT || '20', 10);
export const ATTACH_TOTAL_MAX_MB = parseInt(process.env.HYWOJ_ATTACH_TOTAL_MAX_MB || '0', 10);

export const PERM_KEYS = ['problem', 'contest', 'discuss', 'ticket', 'solution', 'rejudge', 'submit', 'backup', 'grant', 'senior'];

for (const dir of [DATA, USERS_DIR, PROBLEMS_DIR, RUN_DIR, UPLOAD_DIR, SNAPSHOT_DIR]) {
  fs.mkdirSync(dir, { recursive: true });
}
