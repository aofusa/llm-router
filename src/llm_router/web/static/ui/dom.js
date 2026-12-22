import { marked } from './vendor/marked.esm.js';
import DOMPurify from './vendor/purify.es.mjs';
import { openUrl } from './bridge.js';

export const $ = (s, root = document) => root.querySelector(s);

/** 要素を作る。文字列は必ずテキストとして入れ、HTML としては解釈しない。 */
export function el(tag, props = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'class') e.className = v;
    else if (k in e && k !== 'list') e[k] = v;
    else e.setAttribute(k, v === true && !k.startsWith('aria-') ? '' : v);
  }
  e.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return e;
}

/** LLM の出力は信頼できない。スクリプト・外部画像・フォームなどを除いてから表示する。 */
export function markdown(text) {
  const html = DOMPurify.sanitize(marked.parse(text, { gfm: true, breaks: true }), {
    FORBID_TAGS: ['style', 'form', 'input', 'button', 'textarea', 'select', 'iframe', 'object', 'embed', 'svg', 'math', 'video', 'audio'],
    FORBID_ATTR: ['style', 'srcset', 'id', 'name', 'class'],
  });
  // template の中では画像の読み込みが始まらない。外部画像を除いてから画面に移す
  const box = document.createElement('template').content.ownerDocument.createElement('div');
  box.className = 'md';
  box.innerHTML = html;
  for (const i of box.querySelectorAll('img')) {
    if (!i.src.startsWith('data:')) i.replaceWith(el('span', { class: 'dim' }, `[画像: ${i.alt || i.getAttribute('src') || ''}]`));
  }
  for (const a of box.querySelectorAll('a')) {
    const url = a.getAttribute('href') ?? '';
    a.removeAttribute('target');
    a.title = url;
    a.addEventListener('click', (e) => {
      e.preventDefault();
      if (/^https?:\/\//.test(url)) openUrl(url);
    });
  }
  for (const p of box.querySelectorAll('pre')) {
    const b = el('button', { class: 'quiet', onclick: async () => {
      await navigator.clipboard.writeText($('code', p)?.textContent ?? '');
      b.textContent = 'コピーしました';
    } }, 'コピー');
    p.after(b);
  }
  return document.adoptNode(box);
}

export function dialog(title, ...body) {
  const d = $('#dialog');
  d.replaceChildren(el('h2', {}, title), ...body);
  d.showModal();
  return new Promise((ok) => {
    d.onclose = () => ok(d.returnValue);
  });
}

export async function confirmBox(title, text, label, danger = false) {
  const d = $('#dialog');
  d.returnValue = '';
  const r = await dialog(title, el('p', {}, text), el('div', { class: 'actions' },
    el('button', { onclick: () => d.close('') }, 'やめる'),
    el('button', { class: danger ? 'danger' : 'primary', onclick: () => d.close('ok') }, label)));
  return r === 'ok';
}

export async function promptBox(title, value, label = '保存') {
  const d = $('#dialog');
  d.returnValue = '';
  const input = el('input', { value });
  const form = el('form', { onsubmit: (e) => { e.preventDefault(); d.close('ok'); } }, input,
    el('div', { class: 'actions' }, el('button', { type: 'button', onclick: () => d.close('') }, 'やめる'), el('button', { class: 'primary' }, label)));
  return (await dialog(title, form)) === 'ok' ? input.value.trim() : null;
}

export const time = (ms) => new Date(ms).toLocaleString('ja-JP', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });
