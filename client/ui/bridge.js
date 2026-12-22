// 本体との通信。デスクトップは Tauri、Web 版(llm-router)は HTTP で、同じ名前の操作を呼ぶ。
const T = globalThis.__TAURI__;
export const desktop = !!T;

let handlers = [];
export const onEvent = (f) => handlers.push(f);
const deliver = (e) => handlers.forEach((f) => f(e));

function csrf() {
  return document.cookie.split('; ').find((c) => c.startsWith('llm_router_csrf='))?.slice(16) ?? '';
}

export async function rpc(name, args = {}) {
  if (T) {
    try {
      return await T.core.invoke('rpc', { name, args });
    } catch (e) {
      throw new Error(String(e));
    }
  }
  const r = await fetch(`/api/v1/rpc/${name}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': decodeURIComponent(csrf()) },
    body: JSON.stringify(args),
  });
  if (r.status === 401) {
    location.href = '/';
    throw new Error('もう一度ログインしてください');
  }
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.detail ?? `通信に失敗しました(${r.status})`);
  return body.result;
}

export async function listen(onReconnect) {
  if (T) {
    await T.event.listen('ac', (e) => deliver(e.payload));
    return;
  }
  let first = true;
  const es = new EventSource('/api/v1/events');
  es.onmessage = (e) => deliver(JSON.parse(e.data));
  es.onopen = () => {
    if (!first) onReconnect?.();
    first = false;
  };
}

export const openUrl = (url) => (T ? T.core.invoke('open_url', { url }) : window.open(url, '_blank', 'noopener,noreferrer'));

export async function saveText(name, text) {
  if (T) return T.core.invoke('save_text', { name, text });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([text], { type: 'text/markdown' }));
  a.download = name;
  a.click();
  URL.revokeObjectURL(a.href);
  return true;
}

// Web 版だけの操作
export async function signOut() {
  await fetch('/api/v1/auth/logout', { method: 'POST', headers: { 'X-CSRF-Token': decodeURIComponent(csrf()) } });
  location.href = '/';
}

export const licenses = () => (T ? T.core.invoke('licenses') : rpc('about.licenses'));
export const pickFolder = () => T?.dialog?.open({ directory: true });

export function onFileDrop(f) {
  T?.event.listen('tauri://drag-drop', (e) => f(e.payload.paths));
}

export const toBase64 = (bytes) => {
  let s = '';
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
};
export const fromBase64 = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
