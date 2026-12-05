// Проверка логики app.js без браузера: панель отладки и переключатель показываются только по debug=true из /api/session.
// Запуск: node tests/ui/ui_check.js debug|plain ; печатает JSON {dbgHidden, leftHidden, subs}
const fs = require('fs'), path = require('path'), vm = require('vm');
const mode = process.argv[2];
const made = [];
const web = path.join(__dirname, '..', '..', 'web');

function mkEl(tag) {
  const e = { tag, children: [], hidden: false, className: '', _text: '', style: {}, dataset: {},
    classList: { toggle() {}, add() {}, remove() {} },
    appendChild(c) { this.children.push(c); return c; },
    insertBefore(c) { this.children.unshift(c); return c; },
    remove() {}, focus() {}, setAttribute() {}, querySelector() { return null; },
    get firstChild() { return this.children[0] || null; },
    set textContent(v) { this._text = v; if (v === '') this.children = []; }, get textContent() { return this._text; } };
  made.push(e);
  return e;
}
const els = {};
const document = { getElementById: (id) => (els[id] = els[id] || mkEl('div')), createElement: mkEl, createTextNode: (t) => ({ t }) };
['dbg', 'left', 'handoff'].forEach((id) => { document.getElementById(id).hidden = true; });
const events = [];
const session = mode === 'debug'
  ? { dialog_id: 'd1', debug: true, subscribers: Array.from({ length: 11 }, (_, i) => ({ n: i + 1, label: 'A' + (i + 1) })) }
  : { dialog_id: 'd1' };
class ES { constructor() { this.m = null; setTimeout(() => events.forEach((ev) => this.onmessage && this.onmessage({ data: JSON.stringify(ev) })), 0); } close() {} }
const ctx = { document, location: { search: '' }, console, setTimeout, clearTimeout, EventSource: ES, TextDecoder,
  fetch: async () => (mode === 'err401' ? { ok: false, status: 401, json: async () => ({ error: 'token_expired', message: 'Сессия истекла. Откройте чат заново из приложения.' }) }
    : mode === 'err500' ? { ok: false, status: 500, json: async () => { throw new Error('not json'); } }
    : { ok: true, json: async () => session }) };
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(web, 'debug.js'), 'utf8'), ctx);
// событие user+debug приходит каждому (стадия) — раньше этого хватало, чтобы открыть панель
events.push({ seq: 1, dialog_id: 'd1', type: 'stage', audience: 'user+debug', payload: { text: 'Проверяю баланс…', t_ms: 1 } });
vm.runInContext(fs.readFileSync(path.join(web, 'app.js'), 'utf8'), ctx);
setTimeout(() => {
  if (mode.startsWith('err')) { console.log(JSON.stringify({ warn: made.filter((e) => e.className.includes('warn-msg')).map((e) => e._text) })); process.exit(0); }
  console.log(JSON.stringify({ dbgHidden: document.getElementById('dbg').hidden, leftHidden: document.getElementById('left').hidden, subs: document.getElementById('subs').children.length }));
  process.exit(0);
}, 100);
