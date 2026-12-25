import { rpc, onEvent, openUrl, licenses, pickFolder, signOut, desktop } from './bridge.js';
import { $, el, time, confirmBox } from './dom.js';
import * as terminal from './terminal.js';
import { S, stateText, login, load, openConversation } from './app.js';

const TABS = { services: 'サービス', connectors: '連携', mcp: 'MCP', proxy: 'プロキシ', chat: '会話と承認', commands: 'コマンド実行', accounts: '外部サービス', look: '表示と履歴', audit: '操作の記録', account: 'アカウント', about: 'このアプリ' };
let tab = 'services', draft, note = '';
// 連携の設定を進めているサービス
let joining = '';
const LINKS = {
  slack: { name: 'Slack', url: 'https://api.slack.com/apps', page: 'Slack アプリの一覧', prefix: 'xoxp-',
    help: 'アプリの「OAuth & Permissions」で、User Token Scopes に下の権限を足してインストールし、User OAuth Token(xoxp- で始まるもの)を貼り付けてください。',
    scopes: 'channels:read groups:read im:read mpim:read channels:history groups:history im:history mpim:history users:read users:read.email search:read chat:write reactions:write im:write' },
  notion: { name: 'Notion', url: 'https://www.notion.so/developers/tokens', page: 'Notion の開発者ページ', prefix: 'ntn_', help: '「Notion API」を選んで個人用アクセストークン(ntn_ で始まるもの)を作り、貼り付けてください。' },
  aws: { name: 'AWS' },
};
const AWS = { login: 'IAM ユーザーでログイン(aws login)', sso: 'IAM Identity Center', role: 'サーバに付けたロール(EC2・ECS)', key: 'アクセスキー' };
const AWS_HELP = {
  login: '表示された URL を手元のブラウザで開き、コードを端末に貼り付けます。最長 12 時間で入り直しになります。IAM ユーザーに SignInLocalDevelopmentAccess の権限が要ります。',
  sso: '端末で開始 URL などを答え、ブラウザで承認します。',
  role: 'サーバに保存するものはありません。無人の実行に向いています。',
  key: '期限がないので、ほかの方法が使えないときだけにしてください。サーバのファイルに保管します。',
};
const STEP = { '': '待っています', download: '取得しています', check: '確かめています', install: '入れています', done: '完了' };
const mb = (n) => `${Math.max(1, Math.round(n / 1e6))}MB`;

/** 確認 → 導入 → ログイン。「インストールする」を押すまで何も取得しない。 */
function connect(id, link, st, set, update) {
  const cancel = el('button', { class: 'quiet', onclick: () => { joining = ''; note = ''; draw(); } }, 'やめる');
  const busy = st.setup?.running, missing = st.missing[id];
  const failed = !busy && st.setup?.service === id && st.setup.error ? el('p', { class: 'state failed' }, `準備できませんでした: ${st.setup.error}`) : null;
  if (busy) {
    return [el('p', {}, '必要なものを入れています。この間も会話は使えます。'),
      el('ul', { class: 'steps' }, st.setup.tools.map((t) => el('li', {}, el('span', { class: 'grow' }, `${t.title} ${t.version}`),
        t.state === 'download' ? el('progress', { max: t.total, value: t.done }) : null,
        el('span', { class: 'dim' }, STEP[t.state] + (t.state === 'download' ? ` ${mb(t.done)} / ${mb(t.total)}` : ''))))),
      el('div', { class: 'buttons' }, el('button', { onclick: run(() => rpc('services.setup.stop')) }, '止める'))];
  }
  if (missing.length) {
    if (!st.can_setup) return [el('p', {}, `この端末では自動で入れられません。${{ slack: 'PowerShell 7.6 以上', notion: 'PowerShell 7.6 以上と Notion CLI(ntn)', aws: 'AWS CLI' }[id]}を入れてから、もう一度開いてください。`), el('div', { class: 'buttons' }, cancel)];
    return [failed, el('p', {}, '次のものを入れます。このアプリのデータフォルダの中だけに置き、ほかのアプリや OS の設定は変えません。'),
      el('ul', { class: 'steps' }, missing.map((t) => el('li', {}, el('span', { class: 'grow' }, `${t.title} ${t.version}`), el('span', { class: 'dim' }, `${t.from} から ${mb(t.total)}`)))),
      el('p', { class: 'dim' }, `置き場所: ${st.folder}`),
      el('div', { class: 'buttons' }, el('button', { class: 'primary', onclick: run(async () => update(await rpc('services.setup', { service: id }))) }, failed ? 'もう一度試す' : `インストールする(${mb(missing.reduce((n, t) => n + t.total, 0))})`), cancel)];
  }
  if (id === 'aws') return awsForm(st, update, cancel);
  const token = el('input', { type: 'password', autocomplete: 'off', placeholder: `${link.prefix}…` });
  return [el('p', {}, link.help), link.scopes ? el('pre', {}, link.scopes) : null,
    el('div', { class: 'buttons' }, el('button', { onclick: () => openUrl(link.url) }, `${link.page}を開く`), link.scopes ? el('button', { class: 'quiet', onclick: (e) => navigator.clipboard.writeText(link.scopes).then(() => { e.target.textContent = 'コピーしました'; }) }, '権限をコピー') : null),
    row('トークン', token, desktop ? 'この端末に暗号化して保管します。接続できたときだけ保存します。' : 'サーバに保管します。接続できたときだけ保存します。'),
    el('div', { class: 'buttons' }, el('button', { class: 'primary', onclick: run(async () => {
      if (!token.value.trim()) throw new Error('トークンを入力してください');
      const { account } = await rpc('services.connect', { service: id, token: token.value });
      joining = '';
      await set({ [id]: true });
      note = `${link.name} に ${account} として接続しました`;
      draw();
    }) }, '接続する'), cancel)];
}

/** AWS への入り方。操作できる範囲は IAM の側で決める。 */
function awsForm(st, update, cancel) {
  const f = { method: 'login', region: 'ap-northeast-1', role_arn: '', ...st.aws }, body = el('div');
  const put = (k, props = {}) => text(f[k] ?? '', (v) => { f[k] = v; }, { oninput: (e) => { f[k] = e.target.value; }, ...props });
  const show = () => body.replaceChildren(...[
    row('入り方', choice(f.method, AWS, (v) => { f.method = v; show(); }), AWS_HELP[f.method]),
    row('リージョン', put('region')),
    ...(f.method === 'key' ? [row('アクセスキー ID', put('key_id', { autocomplete: 'off' })), row('シークレットアクセスキー', put('secret', { type: 'password', autocomplete: 'off' }))] : []),
    row('引き受けるロール(任意)', put('role_arn', { placeholder: 'arn:aws:iam::123456789012:role/名前' }), '権限を絞ったロールを使うことをお勧めします。最初は ReadOnlyAccess が安全です。'),
  ]);
  show();
  return [el('p', {}, 'あなたの IAM の権限で操作します。一覧や状態の確認はそのまま行い、変更は毎回、内容を見て承認するまで送りません。'), body,
    el('div', { class: 'buttons' }, el('button', { class: 'primary', onclick: run(async () => {
      const v = await rpc('services.aws.save', f);
      joining = '';
      note = f.method === 'login' || f.method === 'sso' ? '端末の表示に従ってログインし、終わったら「接続を試す」を押してください。' : '登録しました。「接続を試す」で確かめてください。';
      update(v);
      if (f.method === 'login' || f.method === 'sso') terminal.open((await rpc('services.aws.login')).pane_id);
    }) }, '登録する'), cancel)];
}

// 自由なシェルと任意の場所を使えるか(Web 版の一般の利用者だけ使えない)
const free = () => S.info.free_shell !== false;
const title = (id) => S.catalog.find((c) => c.id === id)?.title ?? id;
const root = $('#settings');

export function showSettings(t = tab) {
  tab = t;
  draft = structuredClone(S.settings);
  note = '';
  $('#app').classList.remove('nav');
  $('#chat').hidden = true;
  root.hidden = false;
  draw();
  root.scrollTop = 0;
}

async function save(change) {
  Object.assign(draft, change);
  try {
    draft = structuredClone(await rpc('settings.set', { settings: draft }));
    note = '保存しました';
  } catch (e) {
    note = e.message;
    draft = structuredClone(S.settings);
  }
  await load();
  draw();
}
const run = (f) => async (e) => {
  const b = e?.currentTarget;
  if (b) b.disabled = true;
  try { await f(); } catch (err) { note = err.message; draw(); } finally { if (b) b.disabled = false; }
};
const row = (label, control, help) => el('div', { class: 'row' }, el('label', { htmlFor: control.id || (control.id = `f${Math.random().toString(36).slice(2)}`) }, label), control, help ? el('small', {}, help) : null);
const choice = (value, options, onchange) => el('select', { onchange: (e) => onchange(e.target.value) }, Object.entries(options).map(([v, l]) => el('option', { value: v, selected: v === String(value) }, l)));
const check = (value, onchange) => el('input', { type: 'checkbox', checked: value, onchange: (e) => onchange(e.target.checked) });
const text = (value, onchange, props = {}) => el('input', { value, onchange: (e) => onchange(e.target.value.trim()), ...props });
const number = (value, onchange) => el('input', { type: 'number', min: 0, value, onchange: (e) => onchange(Number(e.target.value)) });
const shell = (command, provider) => run(async () => terminal.open((await rpc('panes.shell', { provider, command })).pane_id));

const views = {
  services() {
    const move = (i, d) => { const p = draft.providers; [p[i], p[i + d]] = [p[i + d], p[i]]; save({}); };
    const set = (i, change) => { Object.assign(draft.providers[i], change); save({}); };
    return [el('h2', {}, 'サービス'), el('p', { class: 'dim' }, '上にあるものから順に使います。ログインは公式の CLI で行い、アプリは認証情報を読みません。'),
      draft.providers.map((p, i) => {
        const st = S.providers.find((x) => x.id === p.id) ?? { state: 'unknown' }, cat = S.catalog.find((c) => c.id === p.id) ?? { models: [], efforts: [] };
        const models = [...new Set([...cat.models, ...(p.model ? [p.model] : [])])];
        return el('section', { class: 'svc' }, el('header', {}, el('h3', {}, `${i + 1}. ${cat.title ?? p.id}`), el('span', { class: `state ${st.state}` }, stateText(st)), el('span', { class: 'grow' }),
          el('button', { class: 'quiet', disabled: i === 0, 'aria-label': `${cat.title} の優先度を上げる`, onclick: () => move(i, -1) }, '上へ'),
          el('button', { class: 'quiet', disabled: i === draft.providers.length - 1, 'aria-label': `${cat.title} の優先度を下げる`, onclick: () => move(i, 1) }, '下へ')),
        el('p', { class: 'cmd' }, st.version ? `${st.command} ${st.version}` : ''),
        el('div', { class: 'grid' },
          el('label', {}, 'モデル', choice(p.model, { '': 'CLI の既定', ...Object.fromEntries(models.map((m) => [m, m])) }, (v) => set(i, { model: v }))),
          el('label', {}, '思考の深さ', choice(p.effort, { '': 'CLI の既定', ...Object.fromEntries(cat.efforts.map((m) => [m, m])) }, (v) => set(i, { effort: v }))),
          el('label', {}, '選択肢に加えるモデル名', text(p.extra_models.join(', '), (v) => set(i, { extra_models: v.split(/[,\s]+/).filter(Boolean) }))),
          cat.cli !== false && free() ? el('label', {}, 'CLI の場所', text(p.command, (v) => set(i, { command: v }), { placeholder: '自動で探す' })) : null),
        el('div', { class: 'actions', style: 'display:flex;flex-wrap:wrap;gap:8px;margin-top:12px' },
          el('button', { onclick: () => set(i, { enabled: !p.enabled }) }, p.enabled ? '無効にする' : '有効にする'),
          st.state === 'missing' ? el('button', { onclick: () => openUrl(cat.install_url) }, '導入方法を見る') : cat.cli !== false ? el('button', { onclick: run(() => login(p.id)) }, 'ログイン') : null,
          ['rate_limited', 'error', 'auth_required'].includes(st.state) ? el('button', { onclick: run(async () => { S.providers = await rpc('providers.reset', { id: p.id }); draw(); }) }, '今すぐ使えるようにする') : null));
      }),
      el('button', { onclick: run(async () => { S.providers = await rpc('providers.refresh'); note = '確認しました'; draw(); }) }, '状態を確認する')];
  },
  connectors() {
    const label = { connected: '接続済み', needs_login: 'ログインが必要', failed: '接続に失敗', none: '未設定', configured: '登録済み', unknown: '未確認' };
    return [el('h2', {}, '連携'), el('p', { class: 'dim' }, '接続と認証は各サービスの CLI が管理します。書き込みは、そのつど許可を求めます。'),
      S.connectors.items.map((k) => el('section', { class: 'svc' }, el('header', {}, el('h3', {}, k.title)), k.note ? el('p', { class: 'dim' }, k.note) : null,
        k.providers.map((p) => el('div', { style: 'margin-top:12px' }, el('p', {}, `${title(p.provider)}: `, el('span', { class: `state ${p.status}` }, label[p.status] ?? p.status), p.detail ? el('span', { class: 'dim' }, ` ${p.detail}`) : null),
          p.actions.length ? p.actions.map((a) => el('p', {}, el('button', { onclick: a.url ? () => openUrl(a.url) : shell(a.command, p.provider) }, a.label), ' ', el('span', { class: 'cmd' }, a.url ?? a.command))) : el('p', { class: 'dim' }, 'このサービスからの利用は確認できていません。'))))),
      el('button', { onclick: run(async () => { S.connectors = await rpc('connectors.refresh'); note = '確認しました'; draw(); }) }, '接続状態を確認する')];
  },
  mcp() {
    const f = { provider: draft.providers.find((p) => p.enabled)?.id ?? '', name: '', target: '' };
    const act = (name, args) => run(async () => { const r = await rpc(name, args); note = `端末で実行しています: ${r.command}`; draw(); terminal.open(r.pane_id); });
    return [el('h2', {}, 'MCP'), el('p', { class: 'dim' }, '各 CLI に登録された MCP サーバーです。追加と削除は、CLI のコマンドを端末で実行して行います。'),
      el('table', { class: 'plain' }, el('thead', {}, el('tr', {}, ['サービス', '名前', '状態', ''].map((h) => el('th', {}, h)))),
        el('tbody', {}, S.connectors.servers.length ? S.connectors.servers.map((s) => el('tr', {}, el('td', {}, title(s.provider)), el('td', {}, s.name ?? ''), el('td', { class: `state ${s.status ?? 'failed'}` }, s.detail ?? s.error),
          el('td', {}, s.name && /^[\w-]+$/.test(s.name) ? el('button', { class: 'quiet danger', onclick: act('mcp.remove', { provider: s.provider, name: s.name }) }, '削除') : ''))) : el('tr', {}, el('td', { colSpan: 4, class: 'dim' }, 'まだ確認していません。')))),
      el('button', { onclick: run(async () => { S.connectors = await rpc('connectors.refresh'); note = '確認しました'; draw(); }) }, '一覧を取得する'),
      el('h2', {}, '追加'), row('サービス', choice(f.provider, Object.fromEntries(draft.providers.filter((p) => p.enabled).map((p) => [p.id, title(p.id)])), (v) => { f.provider = v; })),
      row('名前', text('', (v) => { f.name = v; }), '英数字・ハイフン・下線'), row(free() ? 'URL または起動コマンド' : 'URL', text('', (v) => { f.target = v; }), free() ? '例: https://example.com/mcp、npx -y some-mcp-server' : '例: https://example.com/mcp'),
      el('button', { style: 'margin-top:12px', onclick: (e) => act('mcp.add', f)(e) }, '追加する')];
  },
  proxy() {
    const p = draft.proxy, set = (c) => { Object.assign(p, c); draw(); };
    const manual = p.mode === 'http' || p.mode === 'socks5';
    let password = '';
    return [el('h2', {}, 'プロキシ'), el('p', { class: 'dim' }, 'CLI とこのアプリの通信に使います。HTTP と SOCKS5 の切り替えは、動作中の CLI にもすぐ効きます。'),
      row('方式', choice(p.mode, { none: '使わない', system: desktop ? 'OS の設定に従う' : 'サーバの環境変数に従う', http: 'HTTP', socks5: 'SOCKS5' }, (mode) => set({ mode }))),
      manual ? [row('ホスト', text(p.host, (host) => { p.host = host; }, { placeholder: 'proxy.example.com' })), row('ポート', number(p.port || '', (port) => { p.port = port; })),
        row('利用者名', text(p.username, (username) => { p.username = username; }), '認証がなければ空のまま'),
        row('パスワード', el('input', { type: 'password', autocomplete: 'off', placeholder: S.info.proxy_password_set ? '保存済み(変えるときだけ入力)' : '', onchange: (e) => { password = e.target.value; } }), desktop ? 'OS の資格情報ストアに保管します' : 'サーバに保管します')] : null,
      p.mode !== 'none' ? row('使わない宛先', text(p.no_proxy, (v) => { p.no_proxy = v; }, { placeholder: 'localhost, .example.local' }), 'カンマ区切り') : null,
      el('div', { style: 'display:flex;gap:8px;margin-top:14px' },
        el('button', { class: 'primary', onclick: run(async () => { if (password) await rpc('proxy.password', { password }); await save({}); }) }, '保存する'),
        el('button', { onclick: run(async () => { if (password) await rpc('proxy.password', { password }); const r = await rpc('proxy.test', { proxy: p }); note = `接続できました(${r.via}、${r.ms} ミリ秒)`; draw(); }) }, '接続を試す'))];
  },
  chat() {
    const folder = el('div', { style: 'display:flex;gap:8px' }, text(draft.default_cwd, (v) => save({ default_cwd: v }), { placeholder: S.info.workspace }), desktop ? el('button', { onclick: run(async () => { const d = await pickFolder(); if (d) await save({ default_cwd: d }); }) }, '選ぶ') : null);
    return [el('h2', {}, '会話と承認'),
      row('操作の承認', choice(draft.permission_mode, { default: 'そのつど確認する', acceptEdits: 'ファイルの編集は自動で許可', plan: '計画だけ立てる' }, (v) => save({ permission_mode: v })), '外部サービスへの書き込みは、どの設定でも確認します。'),
      !free() ? null : row('既定の作業フォルダ', folder, 'CLI がファイルを読み書きする場所です。'),
      row('同時に常駐させる会話', number(draft.max_resident, (v) => save({ max_resident: v })), '超えた分は終了し、次に使うときに再開します。1 つあたり数百 MB のメモリを使います。'),
      row('CLI を先に起動しておく', check(draft.prewarm, (v) => save({ prewarm: v }))),
      row('指定したサービスでも切り替える', check(draft.switch_when_pinned, (v) => save({ switch_when_pinned: v })), 'オフのときは、使えない場合に確認します。'),
      row('時間切れ(分)', number(draft.idle_timeout_min, (v) => save({ idle_timeout_min: v })), 'CLI の表示がこの時間止まったら、次のサービスに切り替えます。'),
      row('再び試すまで(分)', number(draft.cooldown_min, (v) => save({ cooldown_min: v })), '利用制限になったサービスを休ませる時間です。'),
      row('曖昧なエラーを FunctionGemma で判定', check(draft.local_llm, (v) => save({ local_llm: v })), desktop ? 'この端末の中だけで動きます。回答は作りません。' : 'サーバの中だけで動きます。回答は作りません。'),
      !free() ? null : row('シェル', text(draft.shell, (v) => save({ shell: v }), { placeholder: '自動' }))];
  },
  commands() {
    const c = draft.commands, set = (change) => save({ commands: { ...c, ...change } }), st = S.info.commands ?? {};
    const others = Object.fromEntries(draft.providers.filter((p) => p.enabled).map((p) => [p.id, title(p.id)]));
    return [el('h2', {}, 'ファイル経由のコマンド実行'), el('p', { class: 'dim' }, 'コマンドを直接実行できない CLI のための仕組みです。作業フォルダの .handoff に置かれた依頼を、このアプリが代わりに実行します。オフの間は何も動きません。'),
      row('使う', check(c.enabled, (enabled) => set({ enabled })), '組織の決まりで CLI のコマンド実行が止められている場合は、管理者の許可を得てから使ってください。オフにすると、実行中のコマンドとジョブを止めます。'),
      !c.enabled ? null : [st.error ? el('p', { class: 'state failed' }, st.error) : el('p', { class: 'dim' }, `受け付けるフォルダ: ${st.folder}`),
        row('実行の前に確認する', check(c.approve, (approve) => set({ approve })), 'オフのときは、依頼されたコマンドを確認なしで実行します。任せた作業も確認なしで進みます。'),
        row('実行できる場所', text(c.root, (root) => set({ root }), { placeholder: st.folder }), '実行を始める場所の範囲です。コマンドの中から外のファイルに触れることは防げません。'),
        row('同時に実行する数', number(c.max_parallel, (max_parallel) => set({ max_parallel }))),
        row('終わったら会話に知らせる', check(c.notify, (notify) => set({ notify }))),
        row('知らせるまでの秒数', number(c.notify_after_sec, (notify_after_sec) => set({ notify_after_sec })), 'これより長くかかった依頼だけ知らせます。'),
        row('作業を任せるサービス', choice(c.task_provider, { '': '依頼元と別のサービス', ...others }, (task_provider) => set({ task_provider })))]];
  },
  accounts() {
    const c = draft.services, st = S.info.services, set = (change) => save({ services: { ...draft.services, ...change } });
    const update = (v) => { S.info.services = v; draw(); };
    return [el('h2', {}, '外部サービス'), el('p', { class: 'dim' }, 'あなたのアカウントで Slack や Notion を操作します。投稿や編集は、宛先と全文を見て承認するまで送りません。オフの間は何も動きません。'),
      row('使う', check(c.enabled, (enabled) => { joining = ''; set({ enabled }); }), '読んだ内容は LLM のサービスに送られます。外部の内容を読んだ会話では、設定に関係なく、コマンドの実行も毎回確認します。'),
      !c.enabled ? null : [
        S.settings.commands?.enabled && !S.settings.commands.approve ? el('p', { class: 'state rate_limited' }, '「コマンド実行」が確認なしになっています。実行されたコマンドはトークンを読めるので、「実行の前に確認する」をオンにすることをお勧めします。') : null,
        ...Object.entries(LINKS).filter(([id]) => st.missing[id]).map(([id, link]) => {
          const ready = st.tokens[id] && !st.missing[id].length;
          return el('section', { class: 'svc', 'data-service': id }, el('header', {}, el('h3', {}, link.name),
            el('span', { class: `state ${ready ? 'ready' : ''}` }, ready ? (st.accounts[id] ? `接続済み(${st.accounts[id]})` : id === 'aws' ? '登録済み' : 'トークンを保存済み') : '未設定')),
          joining === id ? connect(id, link, st, set, update) : ready ? [
            row('使う', check(c[id], (on) => set({ [id]: on }))),
            el('div', { class: 'buttons' },
              el('button', { onclick: run(async () => { const { account } = await rpc('services.test', { service: id }); if (id === 'aws' && !c.aws) await set({ aws: true }); note = `${link.name}: ${account} として接続できました`; update(await rpc('services.status')); }) }, '接続を試す'),
              id === 'aws' && ['login', 'sso'].includes(st.aws.method) ? el('button', { onclick: run(async () => terminal.open((await rpc('services.aws.login')).pane_id)) }, '入り直す') : null,
              el('button', { onclick: () => { joining = id; note = ''; draw(); } }, id === 'aws' ? '登録を変える' : 'トークンを変える'),
              el('button', { class: 'quiet danger', onclick: run(async () => { await set({ [id]: false }); note = `${link.name} との連携を解除しました`; update(await rpc('services.token', { service: id, token: '' })); }) }, '解除する'))]
            : el('div', { class: 'buttons' }, el('button', { class: 'primary', disabled: st.setup?.running, onclick: () => { joining = id; note = ''; draw(); } }, '連携する')));
        }),
        el('h2', {}, '道具'), el('p', { class: 'dim' }, st.pwsh ? `PowerShell: ${st.pwsh}` : st.error),
        row('PowerShell 7 の場所', text(c.pwsh, (pwsh) => set({ pwsh }), { placeholder: '自動で探す' }), '空なら「連携する」で入れたものを使います。'),
        st.can_setup ? el('div', { class: 'buttons' }, el('button', { class: 'quiet danger', disabled: st.setup?.running, onclick: run(async () => {
          if (!(await confirmBox('入れた道具を削除しますか?', `${st.folder} に入れた道具をすべて消します。もう一度使うときは入れ直しになります。`, '削除する', true))) return;
          update(await rpc('services.tools.remove'));
        }) }, '入れた道具を削除する')) : null]];
  },
  look() {
    return [el('h2', {}, '表示'), row('外観', choice(draft.theme, { system: 'OS に合わせる', light: '明るい', dark: '暗い' }, (v) => save({ theme: v }))),
      row('Enter で送信', check(draft.send_with_enter, (v) => save({ send_with_enter: v })), 'オフのときは Ctrl+Enter(Mac は ⌘+Enter)で送信します。'),
      el('h2', {}, '履歴'), row('残す日数', number(draft.history_days, (v) => save({ history_days: v })), '0 なら消しません。過ぎた会話は添付ごと削除します。固定した会話は残ります。')];
  },
  audit() {
    const body = el('tbody');
    rpc('audit.list').then((list) => body.replaceChildren(...(list.length ? list.map((a) => el('tr', {}, el('td', {}, time(a.at)), el('td', {}, title(a.provider)), el('td', {}, { approval: '承認への回答', approval_requested: '承認の要求', external_write: '外部への書き込み', mcp: 'MCP の変更', cli: 'コマンドからの操作', command: 'コマンドの実行', service_read: '外部サービスの閲覧', service_token: 'トークンの変更', service_setup: '道具の導入' }[a.action] ?? a.action), el('td', { class: 'cmd' }, a.detail))) : [el('tr', {}, el('td', { class: 'dim' }, 'まだ記録はありません。'))])));
    return [el('h2', {}, '操作の記録'), el('p', { class: 'dim' }, '外部サービスへの書き込みと承認の記録です。新しい順に 200 件まで表示します。'), el('table', { class: 'plain' }, body)];
  },
  account() {
    const me = S.info.user, pw = {};
    const secret = (k, auto) => el('input', { type: 'password', autocomplete: auto, onchange: (e) => { pw[k] = e.target.value; } });
    const out = [el('h2', {}, 'アカウント'), me ? el('p', {}, `${me.name}(${me.role === 'admin' ? '管理者' : '一般'})`) : el('p', { class: 'dim' }, 'API トークンで開いています。'), el('button', { onclick: run(signOut) }, 'サインアウト')];
    if (!me) return out;
    out.push(el('h2', {}, 'パスワードを変える'), row('今のパスワード', secret('current', 'current-password')), row('新しいパスワード', secret('password', 'new-password'), '12 文字以上'),
      el('button', { style: 'margin-top:12px', onclick: run(async () => { await rpc('account.password', pw); note = 'パスワードを変えました'; draw(); }) }, '変える'));
    if (me.role !== 'admin') return out;
    const body = el('tbody'), add = { role: 'member' };
    const list = async () => body.replaceChildren(...(await rpc('users.list')).map((u) => {
      const set = (change) => run(async () => { await rpc('users.update', { id: u.id, ...change }); await list(); });
      return el('tr', {}, el('td', {}, u.name), el('td', {}, u.role === 'admin' ? '管理者' : '一般'), el('td', { class: 'dim' }, u.disabled ? '停止中' : ''),
        el('td', {}, u.name === me.name ? '' : [el('button', { class: 'quiet', onclick: set({ role: u.role === 'admin' ? 'member' : 'admin' }) }, u.role === 'admin' ? '一般にする' : '管理者にする'), el('button', { class: 'quiet', onclick: set({ disabled: !u.disabled }) }, u.disabled ? '再開する' : '停止する')]));
    }));
    list().catch((e) => { note = e.message; });
    out.push(el('h2', {}, '利用者'), el('table', { class: 'plain' }, body), el('h2', {}, '利用者を加える'), row('利用者名', text('', (v) => { add.name = v; }, { autocomplete: 'off' })),
      row('最初のパスワード', el('input', { type: 'password', autocomplete: 'new-password', onchange: (e) => { add.password = e.target.value; } }), '12 文字以上。本人に伝え、変えてもらってください。'),
      row('役割', choice('member', { member: '一般', admin: '管理者' }, (v) => { add.role = v; })),
      el('button', { style: 'margin-top:12px', onclick: run(async () => { await rpc('users.create', add); note = `${add.name} を加えました`; draw(); }) }, '加える'));
    return out;
  },
  about() {
    const box = el('div');
    licenses().then((l) => box.replaceChildren(el('h2', {}, 'FunctionGemma'), el('pre', { class: 'notice' }, l.gemma), el('button', { onclick: () => openUrl(l.gemma_terms) }, '利用規約を開く'), el('h2', {}, '使用しているソフトウェア'), el('pre', { class: 'notice' }, l.third_party))).catch(() => {});
    return [el('h2', {}, 'このアプリ'), el('p', {}, `${desktop ? 'app-connector' : 'llm-router'} ${S.info.version}`), el('p', { class: 'dim' }, 'MIT OR Apache-2.0'), box];
  },
};

function draw() {
  if (root.hidden) return;
  const tabs = Object.entries(TABS).filter(([k]) => (k !== 'account' || !desktop) && (k !== 'commands' || S.info.commands) && (k !== 'accounts' || S.info.services)).map(([k, l]) => el('button', { class: 'quiet', role: 'tab', 'aria-selected': k === tab, onclick: () => { tab = k; note = ''; draft = structuredClone(S.settings); draw(); } }, l));
  root.replaceChildren(el('div', { class: 'wrap' }, el('div', { class: 'top' }, el('h1', { class: 'grow' }, '設定'), el('button', { onclick: close }, '会話に戻る')), el('nav', { role: 'tablist' }, tabs),
    el('p', { role: 'status', class: 'dim', style: 'min-height:26px' }, note), ...views[tab]().flat().filter(Boolean)));
}

function close() {
  root.hidden = true;
  $('#chat').hidden = false;
  if (S.id) openConversation(S.id);
}

onEvent((e) => {
  if (e.type === 'service_setup') {
    S.info.services = e.status;
    // 入力の途中なら描き直さない
    if (tab === 'accounts' && !root.contains(document.activeElement?.closest('input:not([type=checkbox])'))) setTimeout(draw);
    return;
  }
  if (e.type === 'commands') {
    S.info.commands = e.status;
    if (tab === 'commands') setTimeout(draw);
    return;
  }
  if (['providers', 'connectors'].includes(e.type) && ['services', 'connectors', 'mcp'].includes(tab) && !root.contains(document.activeElement?.closest('input, select'))) setTimeout(draw);
});
