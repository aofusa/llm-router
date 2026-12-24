// `app-connector --smoke-test 結果.json` のときだけ読み込まれる自己診断。
// 実物の CLI には表示と入力欄の確認だけを行い、依頼は模擬 CLI にだけ送る。
import { deliver, rpc, toBase64 } from './bridge.js';
import { S, load, openConversation } from './app.js';
import * as terminal from './terminal.js';
import { showSettings } from './settings.js';

const { mock, real, hold } = globalThis.__SMOKE;
const report = { steps: [], errors: [], ua: navigator.userAgent };
globalThis.__REPORT = report;
const $ = (s) => document.querySelector(s);
const sleep = (ms) => globalThis.__TAURI__.core.invoke('smoke_sleep', { ms });
addEventListener('error', (e) => report.errors.push(String(e.message)));
addEventListener('unhandledrejection', (e) => report.errors.push(String(e.reason)));
addEventListener('securitypolicyviolation', (e) => report.errors.push(`CSP ${e.violatedDirective} ${e.blockedURI}`));

async function until(what, f, ms = 30000) {
  const t = Date.now();
  for (;;) {
    const v = await f();
    if (v) return v;
    if (Date.now() - t > ms) throw new Error(`${what} を待って時間切れ: ${$('#messages').innerText.slice(-400)}`);
    await sleep(60);
  }
}
async function step(name, f) {
  const t = Date.now();
  try {
    report.steps.push({ name, ok: true, detail: (await f()) ?? null, ms: Date.now() - t });
  } catch (e) {
    report.steps.push({ name, ok: false, detail: String(e.message ?? e), ms: Date.now() - t });
  }
}
const check = (v, m) => { if (!v) throw new Error(m); };
const type = (t) => { $('#input').value = t; $('#input').dispatchEvent(new Event('input')); };
const key = (o) => $('#input').dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...o }));
const last = () => S.messages.at(-1);
const settled = () => until('応答', () => last()?.role === 'assistant' && last().status !== 'streaming' && !S.running.has(S.id) && last());
const send = async (t) => { const n = S.messages.length; type(t); key({ key: 'Enter' }); await until('送信', () => S.messages.length > n); };

async function main() {
  await until('起動', () => document.documentElement.dataset.ready);
  if (real) {
    await step('実物の CLI を探す', async () => { await until('検出', () => S.providers.every((p) => p.state !== 'unknown')); return S.providers.map((p) => `${p.id}: ${p.state} ${p.version} ${p.reason}`); });
    for (const p of S.providers.filter((p) => p.state === 'ready')) {
      await step(`${p.id} の対話画面が端末に出る`, async () => {
        const pane = await until('待機ペイン', async () => (await rpc('panes.list')).find((x) => x.provider === p.id && x.alive));
        await terminal.open(pane.id);
        const re = p.id === 'claude' ? /Claude Code|trust this folder/i : /Grok/;
        await until('表示', () => re.test(terminal.text()));
        await sleep(1500);
        return terminal.text().split('\n').filter((l) => l.trim()).slice(0, 24);
      });
    }
    await terminal.hide();
  }
  await step('模擬 CLI に切り替える(設定が再起動なしで効く)', async () => {
    const s = await rpc('settings.get');
    s.providers = ['mock-a', 'mock-b'].map((id) => ({ id, command: mock, enabled: true }));
    await rpc('settings.set', { settings: s });
    await until('検出', async () => (await rpc('bootstrap')).providers.every((p) => p.state === 'ready'));
    location.hash = 'mock';
    const b = await rpc('bootstrap');
    S.catalog = b.catalog;
    S.providers = b.providers;
    $('#new').click();
  });
  await step('Enter で送信し、変換中の Enter では送らない', async () => {
    type('最初の依頼\n2行目 日本語');
    key({ key: 'Enter', isComposing: true });
    await sleep(200);
    check(S.messages.length === 0, '変換中に送信された');
    key({ key: 'Enter' });
    const m = await settled();
    check(m.content.includes('lines=2'), m.content);
    return m.content;
  });
  await step('Markdown を安全に表示する', async () => {
    globalThis.pwned = 0;
    await send('**太字** `code`\n<img src=x onerror="pwned=1"><script>pwned=1</script><iframe src="https://example.com"></iframe>\n[l](javascript:pwned=1) ![x](https://example.com/a.png)');
    await settled();
    await sleep(300);
    const b = [...document.querySelectorAll('.msg:not(.user) .md')].at(-1);
    check(b.querySelector('strong') && b.querySelector('code'), 'Markdown が効いていない');
    check(!b.querySelector('script, iframe, img, [onerror]') && ![...b.querySelectorAll('a')].some((a) => a.href.startsWith('javascript:')) && !globalThis.pwned, b.innerHTML);
  });
  await step('モデルと深さを選ぶ', async () => {
    for (const [id, v] of [['provider', 'mock-a'], ['model', 'large'], ['effort', 'high']]) {
      $(`#${id}`).value = v;
      $(`#${id}`).dispatchEvent(new Event('change'));
      await until(id, () => S.conv[id] === v);
    }
    await send('選択後');
    check((await settled()).content.includes('model=large effort=high'), last().content);
    $('#provider').value = '';
    $('#provider').dispatchEvent(new Event('change'));
    await until('自動', () => S.conv.provider === '');
  });
  await step('制限で切り替わり、理由が見える', async () => {
    await send('続けて [limit:mock-a]');
    const m = await settled();
    check(m.provider === 'mock-b', m.provider);
    await until('理由', () => $('.route'));
    return $('.route').innerText;
  });
  await step('承認を画面で答える', async () => {
    await send('投稿 [approve]');
    const b = await until('承認', () => document.querySelector('.approval .actions button'));
    const text = $('.approval').innerText;
    check(text.includes('hello'), text);
    b.click();
    await settled();
    check(!$('.approval'), '承認の表示が残った');
    return text;
  });
  await step('添付', async () => {
    const f = new File(['本文'], '会議 メモ.txt');
    const dt = new DataTransfer();
    dt.items.add(f);
    $('#picker').files = dt.files;
    $('#picker').dispatchEvent(new Event('change'));
    await until('添付', () => S.files.length === 1);
    await send('読んで');
    check((await settled()).content.includes('会議 メモ.txt'), last().content);
    const bad = new DataTransfer();
    bad.items.add(new File([new Uint8Array([77, 90, 0, 0])], 'a.exe'));
    $('#picker').files = bad.files;
    $('#picker').dispatchEvent(new Event('change'));
    await until('断り', () => !$('#banner').hidden);
    return $('#banner').innerText;
  });
  await step('端末から直接操作し、履歴に残る', async () => {
    const p = (await rpc('panes.list')).find((x) => x.conversation_id === S.id && x.provider === 'mock-b');
    await terminal.open(p.id);
    await until('表示', () => terminal.text().includes('echo #'));
    await rpc('panes.write', { id: p.id, data: toBase64(new TextEncoder().encode('端末から\r')) });
    await until('履歴', () => S.messages.some((m) => m.source === 'terminal' && m.role === 'assistant'));
  });
  await step('停止', async () => {
    await send('[slow]');
    await sleep(1200);
    $('#stop').click();
    check((await settled()).status === 'stopped', last().status);
  });
  await step('検索', async () => {
    $('#search').value = '最初の';
    $('#search').dispatchEvent(new Event('input'));
    const b = await until('結果', () => $('#list button small') && $('#list button'));
    b.click();
    $('#search').value = '会議';
    $('#search').dispatchEvent(new Event('input'));
    await until('2 文字', () => $('#list button small')?.innerText.includes('会議') );
    $('#search').value = '';
    $('#search').dispatchEvent(new Event('input'));
  });
  await step('読み込み中に届いた状態が、古い内容で上書きされない', async () => {
    const wait = load();
    deliver({ type: 'providers', providers: S.providers.map((p) => ({ ...p, reason: '新しい状態' })) });
    await wait;
    check(S.providers.length && S.providers.every((p) => p.reason === '新しい状態'), JSON.stringify(S.providers));
    await load();
    check(S.providers.every((p) => p.reason !== '新しい状態'), '読み込み直しても変わらない');
  });
  await step('設定の全項目を開く', async () => {
    const seen = [];
    for (const t of ['services', 'connectors', 'mcp', 'proxy', 'chat', 'commands', 'accounts', 'look', 'audit', 'about']) {
      showSettings(t);
      await sleep(150);
      check(document.querySelectorAll('#settings [aria-selected=true]').length === 1, '選んだタブが強調されていない');
      seen.push(`${t}:${$('#settings').innerText.length}`);
    }
    await openConversation(S.id);
    return seen;
  });
  await step('外部サービスは、確認してからでないと何も入れない', async () => {
    showSettings('accounts');
    const root = $('#settings'), sections = () => root.querySelectorAll('[data-service]');
    check(!sections().length && !S.settings.services.enabled, '最初からオンになっている');
    root.querySelector('input[type=checkbox]').click();
    const slack = await until('サービスの一覧', () => sections().length === 2 && sections()[0]);
    [...slack.querySelectorAll('button')].find((b) => b.innerText === '連携する').click();
    const text = await until('確認の画面', () => { const t = sections()[0].innerText; return /インストールする|自動で入れられません|トークン/.test(t) && t; });
    check(!S.info.services.setup, '確認の前に導入が始まった');
    [...sections()[0].querySelectorAll('button')].find((b) => b.innerText === 'やめる').click();
    root.querySelector('input[type=checkbox]').click();
    await until('オフ', () => !sections().length && !S.settings.services.enabled);
    await openConversation(S.id);
    return text;
  });
  await step('ファイル経由のコマンド実行を画面で切り替える', async () => {
    showSettings('commands');
    const boxes = () => document.querySelectorAll('#settings input[type=checkbox]');
    check(boxes().length === 1 && !boxes()[0].checked, '最初からオンになっている');
    boxes()[0].click();
    await until('項目', () => boxes().length > 1 && S.settings.commands.enabled);
    const text = $('#settings').innerText;
    boxes()[0].click();
    await until('オフ', () => boxes().length === 1 && !S.settings.commands.enabled);
    await openConversation(S.id);
    return text;
  });
  await step('アプリが求める承認は、項目ごとに全文を出す', async () => {
    const set = (change) => rpc('settings.set', { settings: { ...S.settings, commands: { ...S.settings.commands, ...change } } });
    await set({ enabled: true, approve: true });
    await sleep(1500);
    const id = `smoke-${Date.now()}`;
    await send(`[request] ${JSON.stringify({ id, kind: 'run', script: 'echo 1\nreason: 偽の項目', reason: '本当の理由' })}`);
    await until('承認', () => $('.approval'));
    const parts = [...document.querySelectorAll('.approval pre')].map((e) => e.innerText);
    check(parts.includes('echo 1\nreason: 偽の項目') && parts.includes('本当の理由'), JSON.stringify(parts));
    document.querySelectorAll('.approval .actions button')[1].click();
    await settled();
    await set({ enabled: false, approve: false });
    return parts;
  });
  await step('横にはみ出さない', () => {
    check(document.documentElement.scrollWidth <= innerWidth, `${document.documentElement.scrollWidth} > ${innerWidth}`);
    return `${innerWidth}x${innerHeight}`;
  });
}

try {
  await main();
} catch (e) {
  report.errors.push(String(e));
}
if (hold) await sleep(hold);
await globalThis.__TAURI__.core.invoke('smoke_report', { report });
