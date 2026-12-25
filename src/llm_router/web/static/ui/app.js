import { rpc, onEvent, deliver, listen, saveText, onFileDrop, toBase64, pickFolder, desktop } from './bridge.js';
import { $, el, markdown, dialog, confirmBox, promptBox, time } from './dom.js';
import * as terminal from './terminal.js';
import { showSettings } from './settings.js';

export const S = {
  settings: null, providers: [], catalog: [], conversations: [], connectors: { items: [], servers: [] },
  id: null, conv: null, messages: [], attachments: [], runs: [], live: {}, running: new Set(), approvals: [], files: [], banner: null,
};

const names = () => Object.fromEntries(S.catalog.map((c) => [c.id, c.title]));
const fail = (e) => banner(e.message ?? String(e));

// ---- 会話の一覧 ----

function renderList(hits) {
  const box = $('#list');
  if (hits) {
    box.replaceChildren(...(hits.length ? hits.map((h) => el('button', { onclick: () => openConversation(h.conversation_id, h.message_id) }, h.title, el('small', {}, h.snippet || time(h.created_at)))) : [el('p', { class: 'dim' }, '見つかりませんでした')]));
    return;
  }
  const item = (c) => el('button', { 'aria-current': c.id === S.id, title: c.title, onclick: () => openConversation(c.id) }, c.title, S.running.has(c.id) ? el('span', { class: 'busy dim' }) : null);
  const day = new Date().setHours(0, 0, 0, 0);
  const groups = [
    ['固定', (c) => c.pinned],
    ['今日', (c) => !c.pinned && c.updated_at >= day],
    ['7 日以内', (c) => !c.pinned && c.updated_at < day && c.updated_at >= day - 6 * 864e5],
    ['それ以前', (c) => !c.pinned && c.updated_at < day - 6 * 864e5],
  ];
  box.replaceChildren(...groups.flatMap(([name, f]) => {
    const g = S.conversations.filter(f);
    return g.length ? [el('h2', {}, name), ...g.map(item)] : [];
  }));
}

async function reloadList() {
  S.conversations = await rpc('conversations.list');
  if (!$('#search').value.trim()) renderList();
}

let searching;
$('#search').addEventListener('input', () => {
  clearTimeout(searching);
  searching = setTimeout(async () => {
    const q = $('#search').value.trim();
    renderList(q ? await rpc('conversations.search', { query: q }).catch((e) => (fail(e), [])) : undefined);
  }, 180);
});

// ---- 会話の表示 ----

export async function openConversation(id, messageId) {
  $('#app').classList.remove('nav');
  $('#settings').hidden = true;
  $('#chat').hidden = false;
  const d = await rpc('conversations.get', { id });
  Object.assign(S, { id, conv: d.conversation, messages: d.messages, attachments: d.attachments, runs: d.runs, files: d.attachments.filter((a) => !a.message_id), banner: null });
  d.running ? S.running.add(id) : S.running.delete(id);
  render();
  const target = messageId && document.getElementById(`m-${messageId}`);
  target ? target.scrollIntoView({ block: 'center' }) : bottom();
  $('#input').focus();
}

function newConversation() {
  $('#app').classList.remove('nav');
  $('#settings').hidden = true;
  $('#chat').hidden = false;
  Object.assign(S, { id: null, conv: { title: '', provider: S.conv?.provider ?? '', model: S.conv?.model ?? '', effort: S.conv?.effort ?? '', cwd: '' }, messages: [], attachments: [], runs: [], files: [], banner: null });
  render();
  $('#input').focus();
}

const bottom = () => { const m = $('#messages'); m.scrollTop = m.scrollHeight; };

function render() {
  $('#title').textContent = S.conv?.title || '新しい会話';
  $('#more').hidden = !S.id;
  renderList();
  renderBanner();
  renderFiles();
  renderPickers();
  renderMessages();
  renderBusy();
}

function renderBusy() {
  const busy = S.running.has(S.id);
  $('#stop').hidden = !busy;
  $('#send').hidden = busy;
}

function banner(text, pane) {
  S.banner = text ? { text, pane } : null;
  renderBanner();
}
function renderBanner() {
  const b = $('#banner');
  b.hidden = !S.banner;
  if (!S.banner) return;
  b.replaceChildren(el('span', { class: 'grow' }, S.banner.text),
    ...(S.banner.pane ? [el('button', { onclick: () => terminal.open(S.banner.pane) }, '端末を開く')] : []),
    el('button', { class: 'quiet', 'aria-label': '閉じる', onclick: () => banner(null) }, '閉じる'));
}

const STATE = { ready: '使えます', rate_limited: '利用制限中', auth_required: '要ログイン', error: 'エラー', missing: '未導入', disabled: '無効', unknown: '確認中' };
export const stateText = (p) => (STATE[p.state] ?? p.state) + (p.reason && p.state !== 'disabled' ? `: ${p.reason}` : '');

function emptyView() {
  return el('div', { class: 'empty' }, el('h2', {}, '何をしますか?'), el('p', { class: 'dim' }, '使えるサービスを、上から順に使います。'),
    el('ul', {}, S.providers.filter((p) => p.state !== 'disabled').map((p) => el('li', {}, el('span', { class: 'grow' }, names()[p.id] ?? p.id), el('span', { class: `state ${p.state}` }, stateText(p)),
      p.state === 'auth_required' ? el('button', { onclick: () => login(p.id) }, 'ログイン') : null,
      p.state === 'missing' ? el('button', { onclick: () => showSettings('services') }, '設定を開く') : null))));
}

export async function login(id) {
  const r = await rpc('providers.login', { id });
  await terminal.open(r.pane_id);
}

function messageView(m) {
  const files = S.attachments.filter((a) => a.message_id === m.id);
  const live = S.live[m.id];
  const kind = m.role === 'user' ? 'user' : m.status === 'failed' ? 'bad' : m.status.startsWith('needs_') ? 'ask' : '';
  const box = el('article', { class: `msg ${kind}`, id: `m-${m.id}` });
  const meta = el('div', { class: 'meta' });
  if (m.role === 'assistant') {
    const p = m.provider || live?.provider;
    if (p) meta.append([names()[p] ?? p, m.model || live?.model, m.effort || live?.effort].filter(Boolean).join(' / '));
  }
  if (m.source === 'terminal') meta.append(el('span', {}, '端末で操作'));
  meta.append(el('time', {}, time(m.created_at)));
  box.append(meta);
  for (const r of S.runs.filter((r) => r.message_id === m.id && r.outcome !== 'completed' && r.outcome !== 'stopped')) {
    box.append(el('p', { class: 'route' }, `${names()[r.provider] ?? r.provider} を使えませんでした: ${r.reason}`));
  }
  for (const s of live?.switched ?? []) if (!S.runs.some((r) => r.message_id === m.id)) box.append(el('p', { class: 'route' }, `${s.from} から ${s.to} に切り替えました: ${s.reason}`));
  if (m.status === 'streaming') {
    box.append(live?.text ? markdown(live.text) : el('p', { class: 'dim busy' }, live?.provider ? '応答を待っています' : '準備しています'));
    if (live?.tool) box.append(el('p', { class: 'dim busy' }, `実行中: ${live.tool}`));
  } else {
    const body = m.role === 'user' || kind ? el('div', { class: 'body' }, m.content) : markdown(m.content);
    if (m.content) box.append(body);
    if (m.status === 'stopped') box.append(el('p', { class: 'dim' }, '停止しました'));
  }
  if (files.length) box.append(el('div', { class: 'files' }, files.map((f) => el('span', { class: 'file' }, f.name))));
  const actions = el('div', { class: 'actions' });
  const last = S.messages.at(-1) === m;
  const retry = (label, o = {}) => el('button', { onclick: () => rpc('chat.retry', { message_id: m.id, connectors: chosen(), ...o }).catch(fail) }, label);
  if (last && m.role === 'assistant' && !S.running.has(S.id)) {
    if (m.status === 'needs_switch') actions.append(retry('ほかのサービスで続ける', { any_provider: true }), retry('もう一度試す'));
    else if (m.status === 'needs_confirm') actions.append(el('button', { onclick: async () => {
      if (await confirmBox('もう一度実行しますか?', '外部への書き込みが二重になることがあります。先に結果を確かめてください。', '実行する')) rpc('chat.retry', { message_id: m.id }).catch(fail);
    } }, '再試行'));
    else if (m.status === 'failed' || m.status === 'stopped') actions.append(retry('もう一度試す'));
  }
  if (m.role === 'assistant' && m.status === 'done') actions.append(el('button', { class: 'quiet', onclick: (e) => navigator.clipboard.writeText(m.content).then(() => { e.target.textContent = 'コピーしました'; }) }, 'コピー'));
  if (actions.childElementCount) box.append(actions);
  return box;
}

function approvalView(a) {
  const choose = (key) => rpc('chat.approve', { conversation_id: a.conversation_id, approval_id: a.id, key }).catch(fail);
  // アプリ自身が求める承認は、本文に別の項目を装う行があっても見分けられるよう、項目ごとの枠に全文を出す
  const own = a.id.startsWith('cmd-');
  const fields = Object.entries(a.input ?? {}).sort(([x], [y]) => /^[A-Za-z]/.test(x) - /^[A-Za-z]/.test(y));
  const input = !fields.length ? null : own ? fields.flatMap(([k, v]) => [el('small', { class: 'dim' }, k), el('pre', {}, typeof v === 'string' ? v : JSON.stringify(v, null, 2))]) : el('pre', {}, JSON.stringify(a.input, null, 2));
  return el('section', { class: 'approval', role: 'alertdialog', 'aria-label': '承認' }, el('h3', {}, `${names()[a.provider] ?? a.provider} が操作の許可を求めています`),
    a.tool ? el('p', { class: 'cmd' }, a.tool) : null, input, a.question ? el('p', {}, a.question) : null,
    el('div', { class: 'actions' }, a.options.map(([k, label]) => el('button', { onclick: () => choose(k) }, label)),
      a.pane_id ? el('button', { class: 'quiet', onclick: () => terminal.open(a.pane_id) }, a.options.length ? '端末で見る' : '端末で答える') : null));
}

function renderMessages() {
  const box = $('#messages');
  if (!S.messages.length) return box.replaceChildren(emptyView());
  box.replaceChildren(...S.messages.map(messageView), ...S.approvals.filter((a) => a.conversation_id === S.id).map(approvalView));
}

/** 応答中の 1 件だけを描き直す。下端を見ているときは追いかける。 */
function renderOne(id) {
  const m = S.messages.find((x) => x.id === id), old = document.getElementById(`m-${id}`);
  if (!m || !old) return renderMessages();
  const box = $('#messages'), stick = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  old.replaceWith(messageView(m));
  if (stick) bottom();
}

// ---- 入力欄 ----

const opt = (value, label, selected) => el('option', { value, selected }, label);

function renderPickers() {
  const c = S.conv ?? {};
  $('#provider').replaceChildren(opt('', '自動', !c.provider), ...S.catalog.filter((p) => S.providers.find((x) => x.id === p.id)?.state !== 'disabled').map((p) => opt(p.id, p.title, p.id === c.provider)));
  const cat = S.catalog.find((p) => p.id === c.provider);
  const models = cat?.models ?? [];
  $('#model').hidden = !cat;
  $('#model').replaceChildren(opt('', 'モデル: 既定', !c.model), ...models.map((m) => opt(m, m, m === c.model)), ...(c.model && !models.includes(c.model) ? [opt(c.model, c.model, true)] : []), opt('__other', '名前を入力…'));
  const efforts = cat?.efforts ?? ['low', 'medium', 'high', 'max'];
  $('#effort').replaceChildren(opt('', '深さ: 既定', !c.effort), ...efforts.map((e) => opt(e, `深さ: ${e}`, e === c.effort)));
  const picked = chosen();
  $('#connectors').replaceChildren(el('p', { class: 'dim' }, '選んだ連携を使えるサービスだけに依頼します。'), ...S.connectors.items.map((k) => {
    const ok = k.providers.some((p) => p.status === 'connected');
    return el('label', {}, el('input', { type: 'checkbox', value: k.id, checked: picked.includes(k.id), disabled: !ok, onchange: markUse }), ` ${k.title}`, ok ? '' : el('span', { class: 'dim' }, '(未接続)'));
  }), el('button', { type: 'button', class: 'quiet', onclick: () => showSettings('connectors') }, '連携を設定'));
}
const chosen = () => [...document.querySelectorAll('#connectors input:checked')].map((i) => i.value);
const markUse = () => $('#use').classList.toggle('on', chosen().length > 0);

async function setPick(change) {
  Object.assign(S.conv, change);
  renderPickers();
  if (S.id) S.conv = await rpc('conversations.update', { id: S.id, ...change });
  renderPickers();
}
$('#provider').addEventListener('change', (e) => setPick({ provider: e.target.value, model: '' }).catch(fail));
$('#effort').addEventListener('change', (e) => setPick({ effort: e.target.value }).catch(fail));
$('#model').addEventListener('change', async (e) => {
  let model = e.target.value;
  if (model === '__other') {
    model = await promptBox('モデル名', S.conv.model, '使う');
    if (model === null) return renderPickers();
  }
  setPick({ model }).catch(fail);
});

function renderFiles() {
  $('#files').replaceChildren(...S.files.map((f) => el('span', { class: 'file' }, f.name, el('button', { type: 'button', 'aria-label': `${f.name} を外す`, onclick: async () => {
    await rpc('attachments.remove', { id: f.id });
    S.files = S.files.filter((x) => x !== f);
    renderFiles();
  } }, '×'))));
}

async function ensureConversation() {
  if (S.id) return S.id;
  const c = await rpc('conversations.create', { cwd: S.conv.cwd });
  S.conv = await rpc('conversations.update', { id: c.id, provider: S.conv.provider, model: S.conv.model, effort: S.conv.effort });
  S.id = c.id;
  $('#more').hidden = false;
  return c.id;
}

async function addFiles(list) {
  for (const f of list) {
    try {
      const conversation_id = await ensureConversation();
      const args = typeof f === 'string' ? { path: f } : { name: f.name || '貼り付けた画像.png', data: toBase64(new Uint8Array(await f.arrayBuffer())) };
      S.files.push(await rpc('attachments.add', { conversation_id, ...args }));
    } catch (e) {
      fail(e);
    }
  }
  renderFiles();
}
$('#attach').addEventListener('click', () => $('#picker').click());
$('#picker').addEventListener('change', async (e) => { await addFiles([...e.target.files]); e.target.value = ''; });
$('#input').addEventListener('paste', (e) => {
  if (e.clipboardData.files.length) {
    e.preventDefault();
    addFiles([...e.clipboardData.files]);
  }
});
onFileDrop(addFiles);
for (const t of ['dragover', 'drop']) document.addEventListener(t, (e) => {
  e.preventDefault();
  if (t === 'drop' && e.dataTransfer?.files.length) addFiles([...e.dataTransfer.files]);
});

const grow = () => { const i = $('#input'); i.style.height = 'auto'; i.style.height = `${i.scrollHeight}px`; };
$('#input').addEventListener('input', grow);
$('#input').addEventListener('keydown', (e) => {
  // 変換の確定の Enter では送らない
  if (e.key !== 'Enter' || e.isComposing || e.keyCode === 229) return;
  const mod = e.ctrlKey || e.metaKey;
  if (S.settings.send_with_enter ? !e.shiftKey : mod) {
    e.preventDefault();
    $('#composer').requestSubmit();
  }
});

$('#composer').addEventListener('submit', async (e) => {
  e.preventDefault();
  const text = $('#input').value;
  if ((!text.trim() && !S.files.length) || S.running.has(S.id)) return;
  $('#send').disabled = true;
  try {
    const conversation_id = await ensureConversation();
    S.running.add(conversation_id);
    renderBusy();
    await rpc('chat.send', { conversation_id, text, attachments: S.files.map((f) => f.id), connectors: chosen() });
    $('#input').value = '';
    grow();
    S.files = [];
    banner(null);
    renderFiles();
    const d = await rpc('conversations.get', { id: conversation_id });
    if (S.id === conversation_id) {
      Object.assign(S, { conv: d.conversation, messages: d.messages, attachments: d.attachments, runs: d.runs });
      if (!d.running) S.running.delete(conversation_id);
      render();
      bottom();
    }
    reloadList();
  } catch (err) {
    S.running.delete(S.id);
    renderBusy();
    fail(err);
  } finally {
    $('#send').disabled = false;
  }
});
$('#stop').addEventListener('click', () => rpc('chat.stop', { conversation_id: S.id }).catch(fail));

// ---- 会話の操作 ----

$('#more').addEventListener('click', () => {
  const d = $('#dialog'), c = S.conv;
  const act = (label, f, cls = 'quiet') => el('button', { class: cls, onclick: () => { d.close(); setTimeout(() => Promise.resolve(f()).catch(fail)); } }, label);
  const update = async (x) => { S.conv = await rpc('conversations.update', { id: S.id, ...x }); await reloadList(); render(); };
  dialog('会話の操作', el('div', { class: 'menu' },
    act('名前を変える', async () => { const t = await promptBox('会話の名前', c.title); if (t) await update({ title: t }); }),
    act(c.pinned ? '固定を外す' : '一覧の上に固定する', () => update({ pinned: !c.pinned })),
    act(`作業フォルダを変える(${c.cwd || '既定'})`, async () => {
      const cwd = pickFolder() ? await pickFolder() : await promptBox('作業フォルダ(空で既定に戻す)', c.cwd);
      if (cwd !== null && cwd !== undefined) await update({ cwd });
    }),
    act('端末で続ける', async () => {
      const p = (await rpc('panes.list')).find((x) => x.conversation_id === S.id && x.alive);
      p ? await terminal.open(p.id) : banner('この会話の端末はまだありません。一度送信すると使えます。');
    }),
    act('Markdown で書き出す', async () => saveText(`${c.title.replace(/[\\/:*?"<>|]/g, '_')}.md`, await rpc('conversations.export', { id: S.id }))),
    act('削除する', async () => {
      if (!(await confirmBox('会話を削除しますか?', `「${c.title}」と添付ファイルを削除します。元に戻せません。`, '削除する', true))) return;
      await rpc('conversations.delete', { id: S.id });
      await reloadList();
      newConversation();
    }, 'quiet danger')), el('div', { class: 'actions' }, el('button', { onclick: () => d.close() }, '閉じる')));
});

$('#new').addEventListener('click', newConversation);
$('#open-settings').addEventListener('click', () => showSettings());
$('#menu').addEventListener('click', () => $('#app').classList.toggle('nav'));
$('#toggle-term').addEventListener('click', async () => {
  if (terminal.isOpen()) return terminal.hide();
  const list = await rpc('panes.list');
  const p = list.find((x) => x.conversation_id && x.conversation_id === S.id) ?? list[0];
  terminal.open(p?.id);
});
document.addEventListener('keydown', (e) => {
  if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || e.target.closest?.('#screen')) return;
  const f = { n: newConversation, k: () => $('#search').focus(), ',': () => showSettings(), j: () => $('#toggle-term').click() }[e.key];
  if (f) {
    e.preventDefault();
    f();
  }
});

// ---- 本体からの知らせ ----

// 全体の状態を読み込む間に届いた知らせ。読み込んだ内容のほうが古いことがあるので、反映した後にもう一度当てる
const loading = new Set();
const AGAIN = ['providers', 'connectors', 'commands', 'service_setup', 'settings', 'approval', 'approval_done', 'turn_done'];

onEvent((e) => {
  if (AGAIN.includes(e.type)) loading.forEach((l) => l.push(e));
  const here = e.conversation_id === S.id;
  switch (e.type) {
    case 'message': {
      const m = e.message;
      if (m.status !== 'streaming') delete S.live[m.id];
      if (m.conversation_id !== S.id) break;
      const i = S.messages.findIndex((x) => x.id === m.id);
      if (i >= 0) {
        S.messages[i] = m;
        renderOne(m.id);
      } else {
        S.messages.push(m);
        renderMessages();
        bottom();
      }
      if (m.status === 'streaming') { S.running.add(m.conversation_id); renderBusy(); }
      break;
    }
    case 'progress':
      S.live[e.message_id] = { ...S.live[e.message_id], provider: e.provider, text: e.text, ...(e.model !== undefined && { model: e.model, effort: e.effort }) };
      if (here) renderOne(e.message_id);
      break;
    case 'tool':
      S.live[e.message_id] = { ...S.live[e.message_id], tool: e.state === 'running' ? e.name : null };
      if (here) renderOne(e.message_id);
      break;
    case 'switched': {
      const l = S.live[e.message_id] ?? {};
      S.live[e.message_id] = { ...l, tool: null, switched: [...(l.switched ?? []), e] };
      if (here) renderOne(e.message_id);
      break;
    }
    case 'approval':
      S.approvals = [...S.approvals.filter((a) => a.id !== e.approval.id), e.approval];
      if (e.approval.conversation_id === S.id) { renderMessages(); bottom(); }
      break;
    case 'approval_done':
      S.approvals = S.approvals.filter((a) => (e.approval_id ? a.id !== e.approval_id : a.conversation_id !== e.conversation_id || a.id.startsWith('cmd-')));
      if (here) renderMessages();
      break;
    case 'attention':
      if (here) banner(e.text, e.pane_id);
      break;
    case 'turn_done':
      S.running.delete(e.conversation_id);
      // ファイル経由のコマンドの確認は、応答が終わっても残る
      S.approvals = S.approvals.filter((a) => a.conversation_id !== e.conversation_id || a.id.startsWith('cmd-'));
      if (here) { S.runs = e.runs; S.banner = null; renderBanner(); renderMessages(); renderBusy(); }
      reloadList();
      break;
    case 'providers':
      S.providers = e.providers;
      if (!S.messages.length) renderMessages();
      renderPickers();
      break;
    case 'connectors':
      S.connectors = e.connectors;
      renderPickers();
      break;
    case 'conversations':
      reloadList();
      break;
    case 'settings':
      applySettings(e.settings);
      break;
  }
});

export function applySettings(s) {
  S.settings = s;
  document.documentElement.dataset.theme = s.theme;
}

export async function load() {
  const missed = [];
  loading.add(missed);
  const b = await rpc('bootstrap').finally(() => loading.delete(missed));
  Object.assign(S, { providers: b.providers, catalog: b.catalog, conversations: b.conversations, connectors: b.connectors, running: new Set(b.running), approvals: b.approvals, info: b });
  applySettings(b.settings);
  // 一般の利用者(Web 版)には自由なシェルを出さない
  $('#new-shell').hidden = b.free_shell === false;
  missed.forEach(deliver);
}

if (desktop) document.title = 'app-connector';
await listen(async () => { await load(); if (S.id) openConversation(S.id); });
await load();
newConversation();
document.documentElement.dataset.ready = '1';
