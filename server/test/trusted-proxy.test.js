import test from 'node:test';
import assert from 'node:assert/strict';
import { clientIp, isTrustedProxy } from '../src/auth.js';

// V08 回归测试：以前 clientIp 无条件取 X-Forwarded-For 第一段，可伪造 IP 绕过限流与封禁。
// 现在默认只取 socket 地址，仅当直连对端属于 HYWOJ_TRUST_PROXY 时才解析代理链。

const OLD = process.env.HYWOJ_TRUST_PROXY;

test.after(() => {
  if (OLD === undefined) delete process.env.HYWOJ_TRUST_PROXY;
  else process.env.HYWOJ_TRUST_PROXY = OLD;
});

function req(remoteAddress, headers = {}) {
  return { headers, socket: { remoteAddress } };
}

test('默认忽略 X-Forwarded-For 与 X-Real-IP，使用 socket 地址', () => {
  delete process.env.HYWOJ_TRUST_PROXY;
  assert.equal(clientIp(req('::ffff:127.0.0.1', {
    'x-forwarded-for': '203.0.113.9',
    'x-real-ip': '198.51.100.7',
  })), '127.0.0.1');
  assert.equal(isTrustedProxy('127.0.0.1'), false);
});

test('仅可信代理可提供 XFF，并按代理链自右向左取第一个不可信地址', () => {
  process.env.HYWOJ_TRUST_PROXY = '127.0.0.1,10.0.0.0/8';
  // 直连对端不在可信列表时完全忽略 XFF
  assert.equal(clientIp(req('203.0.113.10', { 'x-forwarded-for': '1.2.3.4' })), '203.0.113.10');
  // 127.0.0.1 可信，右起 10.0.0.5 也可信，继续向左得到真实客户端
  assert.equal(clientIp(req('::ffff:127.0.0.1', { 'x-forwarded-for': '203.0.113.9, 10.0.0.5' })), '203.0.113.9');
  // 右起第一段不可信，则它就是代理看到的直接客户端，不接受更左侧的伪造值
  assert.equal(clientIp(req('127.0.0.1', { 'x-forwarded-for': '198.51.100.1, 192.0.2.8' })), '192.0.2.8');
  // 可信代理未给 XFF 时可回退 X-Real-IP
  assert.equal(clientIp(req('127.0.0.1', { 'x-real-ip': '198.51.100.2' })), '198.51.100.2');
});
