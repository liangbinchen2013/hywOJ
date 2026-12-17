const TOKEN_KEY = 'hywoj_token';
let gateRedirecting = false;

export async function api(path, options = {}) {
  const { method = 'GET', body, headers = {}, raw = false, signal } = options;
  const h = { ...headers };
  let payload;
  if (body instanceof FormData) payload = body;
  else if (body instanceof Blob || body instanceof ArrayBuffer || ArrayBuffer.isView(body)) {
    payload = body;
    h['Content-Type'] = 'application/octet-stream';
  } else if (body !== undefined) {
    h['Content-Type'] = 'application/json';
    payload = JSON.stringify(body);
  }
  const res = await fetch(`/api${path}`, {
    method, headers: h, body: payload, credentials: 'same-origin', signal,
  });
  if (res.status === 204) return null;
  const ct = res.headers.get('content-type') || '';
  if (raw || !ct.includes('application/json')) {
    if (!res.ok) throw new Error(await res.text());
    return res;
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    // Carry the HTTP status so pages can show a precise state (e.g. 403 -> permission denied)
    // instead of an endless loading indicator.
    const err = new Error(data.error || `请求失败 (${res.status})`);
    err.status = res.status;
    // 未通过人机验证时自动跳回入口/刷新，让浏览器看到验证页而不是停留在报错界面。
    if (res.status === 401 && data.error === '请先完成人机验证' && typeof window !== 'undefined' && !gateRedirecting) {
      gateRedirecting = true;
      const p = window.location.pathname;
      if (p === '/login' || p === '/register') window.location.assign('/');
      else window.location.reload();
      setTimeout(() => { gateRedirecting = false; }, 5000);
    }
    throw err;
  }
  return data;
}

export const get = (p, o) => api(p, { ...o, method: 'GET' });
export const post = (p, b, o) => api(p, { ...o, method: 'POST', body: b });
export const put = (p, b, o) => api(p, { ...o, method: 'PUT', body: b });
export const del = (p, o) => api(p, { ...o, method: 'DELETE' });

export function download(url) {
  const a = document.createElement('a');
  a.href = url;
  a.style.display = 'none';
  document.body.appendChild(a);
  a.click();
  a.remove();
}
