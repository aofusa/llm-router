import { Terminal } from './vendor/xterm.mjs';
import { FitAddon } from './vendor/addon-fit.mjs';
import { rpc, onEvent, fromBase64, toBase64, desktop } from './bridge.js';
import { $, el } from './dom.js';

let term, fit, current = null, panes = [], opening = 0;
const enc = new TextEncoder();
export const currentPane = () => current;
export const isOpen = () => !$('#terminal').hidden;

function create() {
  term = new Terminal({
    fontFamily: 'ui-monospace, "SF Mono", Consolas, "Hiragino Sans", "Yu Gothic UI", monospace',
    fontSize: 13,
    scrollback: 5000,
    theme: { background: '#16181d', foreground: '#e6e6e6' },
    screenReaderMode: false,
  });
  fit = new FitAddon();
  term.loadAddon(fit);
  term.open($('#screen'));
  // 打った順に届くよう、前の書き込みが終わってから次を送る
  let queue = Promise.resolve();
  term.onData((d) => {
    const id = current;
    if (id) queue = queue.then(() => rpc('panes.write', { id, data: toBase64(enc.encode(d)) })).catch(() => {});
  });
  term.onResize(({ rows, cols }) => current && rpc('panes.resize', { id: current, rows, cols }).catch(() => {}));
  new ResizeObserver(() => isOpen() && fit.fit()).observe($('#screen'));
}

export async function refresh() {
  panes = await rpc('panes.list');
  const sel = $('#panes');
  sel.replaceChildren(...panes.map((p) => el('option', { value: p.id, selected: p.id === current }, `${p.title}${p.kind === 'cli' ? `(${p.provider})` : ''}${p.alive ? '' : ' 終了'}`)));
  if (!panes.length) sel.append(el('option', { value: '' }, '端末はありません'));
}

export async function open(id) {
  $('#terminal').hidden = false;
  $('#toggle-term').setAttribute('aria-expanded', 'true');
  if (!term) create();
  await refresh();
  if (id) await view(id);
  term.focus();
}

export async function hide() {
  $('#terminal').hidden = true;
  $('#toggle-term').setAttribute('aria-expanded', 'false');
  if (current) await rpc('panes.unview', { id: current }).catch(() => {});
  current = null;
}

async function view(id) {
  const mine = ++opening;
  if (current && current !== id) rpc('panes.unview', { id: current }).catch(() => {});
  current = id;
  $('#panes').value = id;
  fit.fit();
  await rpc('panes.resize', { id, rows: term.rows, cols: term.cols }).catch(() => {});
  buffered = [];
  const { replay } = await rpc('panes.view', { id });
  if (mine !== opening) return;
  term.reset();
  term.write(fromBase64(replay));
  buffered.forEach((d) => term.write(d));
  buffered = null;
  $('#attach-hint').textContent = desktop ? `普段の端末からつなぐ: app-connector attach ${id}(Ctrl+] で離れる)` : '';
}
let buffered = null;

export const text = () => {
  const b = term?.buffer.active;
  return b ? Array.from({ length: b.length }, (_, i) => b.getLine(i)?.translateToString(true) ?? '').join('\n') : '';
};

onEvent((e) => {
  if (e.type === 'pane_output' && e.pane_id === current) {
    const d = fromBase64(e.data);
    if (buffered) buffered.push(d);
    else term.write(d);
  } else if (e.type === 'pane_closed' && e.pane_id === current) {
    term.write('\r\n\x1b[2m[この端末は終了しました]\x1b[0m\r\n');
    refresh();
  } else if (e.type === 'panes' && isOpen()) {
    refresh();
  }
});

$('#panes').addEventListener('change', (e) => e.target.value && view(e.target.value));
$('#hide-term').addEventListener('click', hide);
$('#new-shell').addEventListener('click', async () => open((await rpc('panes.shell', { provider: '' })).pane_id));
$('#close-pane').addEventListener('click', async () => {
  if (!current) return;
  await rpc('panes.close', { id: current });
  current = null;
  term.reset();
  await refresh();
  if (panes[0]) view(panes[0].id);
});
