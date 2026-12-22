const $ = (s) => document.querySelector(s);

async function post(path, body) {
  $('#error').textContent = '';
  const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).catch(() => null);
  if (r?.ok) return location.assign('/app/');
  const detail = (await r?.json().catch(() => null))?.detail;
  $('#error').textContent = !r ? 'サーバにつながりません' : r.status === 429 ? '試行が多すぎます。1 分ほど待ってください' : typeof detail === 'string' ? detail : '入力を確かめてください';
}

const on = (form, f) => $(form).addEventListener('submit', (e) => (e.preventDefault(), f()));
on('#token-form', () => post('/api/v1/auth/session', { token: $('#token').value }));
on('#user-form', () => post('/api/v1/auth/login', { name: $('#name').value, password: $('#password').value }));
on('#setup-form', () => post('/api/v1/auth/setup', { token: $('#setup-token').value, name: $('#setup-name').value, password: $('#setup-password').value }));

const state = await fetch('/api/v1/auth/state').then((r) => r.json()).catch(() => ({}));
const form = $(state.setup ? '#setup-form' : state.accounts ? '#user-form' : '#token-form');
form.hidden = false;
form.querySelector('input').focus();
