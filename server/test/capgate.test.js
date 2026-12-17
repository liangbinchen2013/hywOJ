import test from 'node:test';
import assert from 'node:assert/strict';
import {
  issuePass, verifyPass, gatePageHtml, capExempt, normalizeEndpoint, capGateEnabled, capPublicConfig,
} from '../src/capgate.js';
import { db, setSetting, setting } from '../src/db.js';

const SECRET = 'test-cap-gate-secret';

test('pass cookie round-trips with a UA binding', () => {
  const pass = issuePass('Mozilla/5.0 Test', SECRET);
  assert.match(pass, /^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/);
  assert.equal(verifyPass(pass, 'Mozilla/5.0 Test', SECRET), true);
  assert.equal(verifyPass(pass, 'curl/8.0', SECRET), false);
});

test('pass cookie rejects tampering and garbage', () => {
  const pass = issuePass('ua', SECRET);
  const parts = pass.split('.');
  const tampered = parts[0].slice(0, -2) + 'AA.' + parts[1];
  assert.equal(verifyPass(tampered, 'ua', SECRET), false);
  assert.equal(verifyPass('garbage', 'ua', SECRET), false);
  assert.equal(verifyPass('', 'ua', SECRET), false);
  assert.equal(verifyPass(`${parts[0]}.${parts[1]}.extra`, 'ua', SECRET), false);
});

test('gate page is Cloudflare-style, self-hosts assets and relabels ray id', () => {
  const html = gatePageHtml({ host: 'oj.example', siteKey: 'site_123' });
  assert.match(html, /Cap 人机验证/);
  assert.doesNotMatch(html, /Ray ID/i);
  assert.match(html, /\/static\/cap\/widget\.js/);
  assert.match(html, /\/static\/cap\/hashwx\.wasm/);
  assert.match(html, /\/cap-api\/site_123\//);
  assert.match(html, /\/api\/cap\/verify/);
  assert.match(html, /正在检查您的浏览器/);
  // The challenge owns the whole viewport: full-height stage, pinned footer,
  // and an outage auto-reloads so the server can fail open.
  assert.match(html, /min-height:100vh/);
  assert.match(html, /class="foot"/);
  assert.match(html, /location\.reload\(\)/);
});

test('exempt paths never trigger the gate', () => {
  for (const p of ['/health', '/healthz', '/favicon.ico', '/favicon.svg', '/login', '/api/auth/login', '/api/site', '/api/me', '/assets/index.js', '/cap-api/site/challenge', '/api/cap/verify', '/static/cap/widget.js']) {
    assert.equal(capExempt(p), true, p);
  }
  for (const p of ['/', '/problems', '/api/contests', '/static/widgets/other.js', '/api/admin/cap']) {
    assert.equal(capExempt(p), false, p);
  }
});

test('cap endpoint accepts only loopback addresses', () => {
  assert.equal(normalizeEndpoint('http://127.0.0.1:3000/'), 'http://127.0.0.1:3000');
  assert.equal(normalizeEndpoint('http://localhost:3000'), 'http://localhost:3000');
  assert.throws(() => normalizeEndpoint('http://evil.example:3000'), /本机地址/);
  assert.throws(() => normalizeEndpoint('file:///etc/passwd'), /http/);
});

test('gate defaults to off and requires complete config to engage', () => {
  const before = {
    enabled: setting('cap_gate_enabled', '0'),
    key: setting('cap_site_key', ''),
    secret: setting('cap_secret', ''),
    gs: setting('cap_gate_secret', ''),
  };
  try {
    setSetting('cap_gate_enabled', '1');
    setSetting('cap_site_key', 'site_1');
    setSetting('cap_secret', 'sk-testsecret');
    setSetting('cap_gate_secret', '');
    assert.equal(capGateEnabled(), false);
    assert.equal(capPublicConfig().configured, false);
    setSetting('cap_gate_secret', 'gs');
    assert.equal(capGateEnabled(), true);
    assert.equal(capPublicConfig().configured, true);
    assert.equal(capPublicConfig().secret_set, true);
  } finally {
    setSetting('cap_gate_enabled', before.enabled);
    setSetting('cap_site_key', before.key);
    setSetting('cap_secret', before.secret);
    setSetting('cap_gate_secret', before.gs);
  }
});
