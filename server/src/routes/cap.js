import { ok, fail, needLogin } from './router.js';
import { isSuperUser } from '../auth.js';
import {
  capPublicConfig, saveCapConfig, probeCap, checkSiteKey, enableCap, disableCap,
  verifyToken, issuePass, passCookie, normalizeEndpoint, capConfig,
} from '../capgate.js';

function superOnly(ctx) {
  needLogin(ctx);
  if (!isSuperUser(ctx.user)) fail('只有超级管理员可以配置人机验证', 403);
}

// Cap core functions throw plain Errors for invalid config; render them as 400.
function friendly400(fn) {
  try { return fn(); } catch (e) { fail(e.message || '配置无效', 400); }
}

export function registerCapRoutes(r) {
  // Public status so the SPA can react when the gate is toggled at runtime.
  r.get('/api/cap/status', ctx => ok(capPublicConfig()));

  // The gate page exchanges a solved Cap token for a signed 1-hour pass.
  r.post('/api/cap/verify', async ctx => {
    const cfg = capPublicConfig();
    if (!cfg.enabled) fail('人机验证当前未开启', 403);
    const token = ctx.body && ctx.body.token;
    if (!(await verifyToken(token))) fail('人机验证未通过，请重试', 403);
    const pass = issuePass(ctx.ua);
    return ok({ verified: true }, { setCookie: passCookie(pass, ctx.secure) });
  });

  r.get('/api/admin/cap', async ctx => {
    superOnly(ctx);
    const cfg = capPublicConfig();
    const probe = await probeCap(cfg.endpoint, true);
    return ok({ ...cfg, probe });
  });

  // Save site key/secret without changing the on/off state.
  r.post('/api/admin/cap/config', ctx => {
    superOnly(ctx);
    friendly400(() => saveCapConfig(ctx.body || {}));
    return ok(capPublicConfig());
  });

  // Enabling first probes the local capd: without a reachable Cap service the
  // administrator is not allowed to turn the gate on.
  r.post('/api/admin/cap/enable', async ctx => {
    superOnly(ctx);
    const patch = ctx.body || {};
    if (patch.endpoint !== undefined || patch.site_key !== undefined || patch.secret !== undefined) {
      friendly400(() => saveCapConfig(patch));
    }
    // enableCap throws plain Errors for a missing/invalid local Cap service.
    // Surface them as 400 so the admin sees why the gate cannot be turned on.
    try {
      return ok(await enableCap());
    } catch (e) {
      fail(e.message || '无法开启人机验证', 400);
    }
  });

  r.post('/api/admin/cap/disable', ctx => {
    superOnly(ctx);
    return ok(disableCap());
  });

  r.post('/api/admin/cap/probe', async ctx => {
    superOnly(ctx);
    const cfg = capConfig();
    const patch = ctx.body || {};
    let endpoint = cfg.endpoint;
    let siteKey = cfg.site_key;
    // Probe the values currently typed in the form without persisting them.
    try {
      if (patch.endpoint !== undefined) endpoint = normalizeEndpoint(patch.endpoint);
      if (patch.site_key !== undefined) siteKey = String(patch.site_key).trim();
    } catch (e) {
      fail(e.message || '配置无效', 400);
    }
    const probe = await probeCap(endpoint, true);
    const key = probe.ok && siteKey ? await checkSiteKey(endpoint, siteKey) : null;
    return ok({ probe, key });
  });
}
