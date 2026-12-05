(function () {
  var DEMO = /[?&]demo=1/.test(location.search);
  var VISIBLE = 3;
  var $ = function (id) { return document.getElementById(id); };
  var chat = $('chat'), chips = $('chips'), dbgEl = $('dbg'), leftEl = $('left');
  var units = [], expanded = false, fade = null, turn = null;
  var dialogId = null, es = null, seen = {}, subscriber = null, gotMsg = false, demoTimers = [];
  var DBG = DEMO;   // панель отладки: только если сервер сказал debug=true в ответе /api/session (или демо-режим)
  var SUBS = [];   // список абонентов приходит с сервера (конфиг), только в debug
  var DEFAULT_CHIPS = [{ label: 'Другой вопрос', text: 'У меня другой вопрос' }, { label: 'Позвать оператора', text: 'Позовите оператора' }];

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function api(path, body) {
    return fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin', body: JSON.stringify(body || {}) });
  }

  // строка «стоимость диалога» под шапкой: мелко и серо, видна и абоненту (цена диалога — критерий кейса)
  var costEl = el('div', 'cost', 'стоимость диалога: 0,00 ₽'); costEl.id = 'cost';
  if (chat.parentNode && chat.parentNode.insertBefore) chat.parentNode.insertBefore(costEl, chat);
  function rub(v) {
    if (v == null) return '—';
    if (v > 0 && v < 0.0001) return '<0,0001 ₽';
    return (v >= 0.1 || v === 0 ? v.toFixed(2) : v >= 0.001 ? v.toFixed(3) : v.toFixed(4)).replace('.', ',') + ' ₽';
  }
  function onCost(ev) {
    var p = ev.payload || {};
    costEl.textContent = 'стоимость диалога: ' + (p.price_known === false ? 'не меньше ' : '') + rub(p.dialog_total_rub);
    costEl.title = 'последний ответ: ' + rub(p.last_turn_rub) + (p.llm_calls ? ' · вызовов LLM: ' + p.llm_calls + (p.model ? ' (' + p.model + ')' : '') : '');
  }

  // ---- лента: видно последние VISIBLE блоков, старые свёрнуты
  function layout() {
    var hidden = Math.max(0, units.length - VISIBLE);
    units.forEach(function (u, i) { u.classList.toggle('old', !expanded && i < hidden); });
    if (fade) { fade.remove(); fade = null; }
    if (hidden > 0) {
      fade = el('button', 'fade', expanded ? '· · · свернуть · · ·' : '· · · ещё ' + hidden + ' выше · · ·');
      fade.type = 'button';
      fade.onclick = function () { expanded = !expanded; layout(); };
      chat.insertBefore(fade, chat.firstChild);
    }
    chat.scrollTop = chat.scrollHeight;
  }
  function addUnit(node) { chat.appendChild(node); units.push(node); layout(); return node; }

  function addUser(text) {
    var d = el('div', 'me', text);
    addUnit(d);
    turn = null; gotMsg = false;
    window.Dbg.reset(); renderDbg();
    $('handoff').hidden = true;
  }
  function botTurn() {
    if (turn) return turn;
    var wrap = el('div', 'bot');
    var img = el('img'); img.src = 'avatar.svg'; img.alt = '';
    var body = el('div');
    wrap.appendChild(img); wrap.appendChild(body);
    addUnit(wrap);
    turn = { wrap: wrap, body: body, steps: null, last: null };
    return turn;
  }
  function doneStep(t) {
    if (t.last) { t.last.mark.className = 'c'; t.last.mark.textContent = '✓ '; if (t.last.ms != null) t.last.mark.appendChild(el('small', null, (t.last.ms / 1000).toFixed(1).replace('.', ',') + ' с')); t.last = null; }
  }
  function onStage(ev) {
    var p = ev.payload || {}, t = botTurn(), text = p.text || p.status;
    if (!text) return;
    if (!t.steps) { t.steps = el('div', 'steps'); t.body.insertBefore(t.steps, t.body.firstChild); }
    doneStep(t);
    var row = el('div'); var lbl = el('span', null, text); var mark = el('span', 'w', '…');
    row.appendChild(lbl); row.appendChild(mark); t.steps.appendChild(row);
    t.last = { mark: mark, ms: p.ms != null ? p.ms : null };
    if (p.final || p.done) doneStep(t);
    layout();
  }
  function finishSteps(t) {
    if (t.last) { doneStep(t); }
  }
  function onMessage(ev) {
    var p = ev.payload || {}, t = botTurn(); finishSteps(t);
    gotMsg = true;
    if (p.text) { t.body.appendChild(el('div', 'text', p.text)); }
    (p.cards || []).forEach(function (c) { renderCard(t, c); });
    setChips(p.chips);
    layout();
  }
  function renderCard(t, c) {
    var card = el('div', 'card');
    if (c.title || c.why) card.appendChild(el('div', 'why', c.title || c.why));
    (c.rows || []).forEach(function (r) {
      var row = el('div', 'row' + (r.big ? ' big' : ''));
      row.appendChild(el('span', null, r.label)); row.appendChild(el('b', null, r.value));
      card.appendChild(row);
    });
    (c.buttons || []).forEach(function (b) {
      var btn = el('button', 'pay', b.label); btn.type = 'button';
      btn.onclick = function () {
        if (b.action || b.service_code) { requestAction(t, card, btn, b.action || b); }
        else if (b.text) { send(b.text); }
      };
      card.appendChild(btn);
    });
    if (c.tip) card.appendChild(el('div', 'tip', c.tip));
    if (c.note) card.appendChild(el('div', 'ex', c.note));
    t.body.appendChild(card);
  }
  function onCard(ev) {
    var t = botTurn(); finishSteps(t); gotMsg = true; renderCard(t, ev.payload || {}); layout();
  }
  function onHandoff(ev) {
    var p = ev.payload || {};
    $('handoff').textContent = p.text || 'Оператор подключён и видит ваш вопрос';
    $('handoff').hidden = false;
  }
  function setChips(list) {
    chips.textContent = '';
    (list || DEFAULT_CHIPS).forEach(function (c, i) {
      var label = typeof c === 'string' ? c : c.label;
      var b = el('button', 'chip' + (c.primary ? ' p' : ''), label); b.type = 'button';
      b.onclick = function () { send(typeof c === 'string' ? c : (c.text || c.label)); };
      chips.appendChild(b);
    });
  }

  // ---- действие: запрос -> код из SMS -> подтверждение
  function requestAction(t, card, btn, act) {
    btn.disabled = true;
    var done = function (res) {
      if (res && res.url) {   // пополнение: ссылка на оплату вместо SMS
        var a = el('a', 'pay', 'Перейти к оплате'); a.href = res.url; a.target = '_blank'; a.rel = 'noopener';
        card.appendChild(a); layout(); return;
      }
      if (!res || !res.action_id) { btn.disabled = false; cardErr(card, 'Не удалось отправить запрос'); return; }
      showSms(card, res.action_id);
    };
    if (DEMO) { done({ action_id: 'demo-1' }); return; }
    api('/api/action/request', { service_code: act.service_code, op: act.op })
      .then(function (r) { return r.json(); }).then(done)
      .catch(function () { btn.disabled = false; cardErr(card, 'Не удалось отправить запрос'); });
  }
  function cardErr(card, msg) {
    var old = card.querySelector('.err'); if (old) old.remove();
    card.appendChild(el('div', 'err', msg));
  }
  function showSms(card, actionId) {
    var box = el('div', 'sms');
    var inp = el('input'); inp.inputMode = 'numeric'; inp.maxLength = 6; inp.placeholder = 'Код из SMS'; inp.setAttribute('aria-label', 'Код из SMS');
    var ok = el('button', null, 'Подтвердить'); ok.type = 'button';
    box.appendChild(inp); box.appendChild(ok);
    card.appendChild(el('div', 'tip', 'Мы отправили SMS с кодом. Введите 4–6 цифр.'));
    card.appendChild(box); inp.focus(); layout();
    ok.onclick = function () {
      var code = inp.value.trim();
      if (!/^\d{4,6}$/.test(code)) { cardErr(card, 'Код: от 4 до 6 цифр'); return; }
      ok.disabled = true;
      if (DEMO) { box.remove(); card.appendChild(el('div', 'tip', 'Готово: действие подтверждено.')); return; }
      api('/api/action/confirm', { action_id: actionId, sms_code: code })
        .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
        .then(function (x) {
          if (x.ok && x.j.ok !== false) { box.remove(); card.appendChild(el('div', 'tip', x.j.text || 'Готово: действие подтверждено.')); }
          else { ok.disabled = false; cardErr(card, (x.j && (x.j.text || x.j.error)) || 'Код не подошёл'); }
        })
        .catch(function () { ok.disabled = false; cardErr(card, 'Не удалось подтвердить'); });
    };
  }

  // ---- события
  function renderDbg() { if (!dbgEl.hidden) window.Dbg.render(dbgEl); }
  function showDebug() {
    if (!DBG) return;
    dbgEl.hidden = false; leftEl.hidden = false; buildSubs();
  }
  function buildSubs() {
    var box = $('subs'); box.textContent = '';
    var note = $('subs-note'); if (note) note.textContent = 'Стенд: абонентов ' + SUBS.length + '. Выбор открывает новую сессию и новый диалог.';
    SUBS.forEach(function (sb) {
      var b = el('button', 'sub' + (subscriber === sb.n ? ' on' : '')); b.type = 'button';
      b.appendChild(el('b', null, String(sb.n))); b.appendChild(el('span', null, sb.label));
      b.onclick = function () { subscriber = sb.n; buildSubs(); newSession(sb.n); };
      box.appendChild(b);
    });
  }
  function handle(ev) {
    if (ev.seq != null) { var k = ev.dialog_id + ':' + ev.seq; if (seen[k]) return; seen[k] = 1; }
    if (ev.type === 'user_message') { addUser((ev.payload || {}).text || ''); return; }
    if (ev.audience === 'debug' || ev.audience === 'user+debug' || ev.audience === 'both') {
      if (DBG) { showDebug(); window.Dbg.add(ev); }
    }
    if (ev.audience === 'debug') { renderDbg(); return; }
    if (ev.type === 'stage') onStage(ev);
    else if (ev.type === 'message') onMessage(ev);
    else if (ev.type === 'card') onCard(ev);
    else if (ev.type === 'cost') onCost(ev);
    else if (ev.type === 'handoff') onHandoff(ev);
    else if (ev.type === 'action') { var p = ev.payload || {}; if (p.text) { var t = botTurn(); t.body.appendChild(el('div', 'text', p.text)); layout(); } }
    renderDbg();
  }

  // ---- сервер
  function openEvents() {
    if (es) es.close();
    es = new EventSource('/events/' + encodeURIComponent(dialogId));
    es.onmessage = function (m) { try { handle(JSON.parse(m.data)); } catch (e) { console.warn('bad event', e); } };
  }
  function newSession(sub) {
    if (DEMO) { playDemo(); return; }
    var body = sub ? { subscriber: sub } : {};
    api('/api/session', body).then(function (r) { return r.json(); }).then(function (j) {
      dialogId = j.dialog_id; seen = {};
      DBG = DEMO || j.debug === true;
      SUBS = DBG && Array.isArray(j.subscribers) ? j.subscribers : [];
      if (!DBG) { dbgEl.hidden = true; leftEl.hidden = true; }
      if (DBG) showDebug();
      resetChat(); openEvents();
    }).catch(function () { addUnit(el('div', 'text', 'Не удалось начать диалог. Обновите страницу.')); });
  }
  function resetChat() {
    chat.textContent = ''; units = []; fade = null; turn = null; expanded = false;
    window.Dbg.reset(); renderDbg(); $('handoff').hidden = true; setChips(DEFAULT_CHIPS);
    costEl.textContent = 'стоимость диалога: 0,00 ₽'; costEl.title = '';
  }
  function send(text) {
    text = (text || '').trim(); if (!text) return;
    if (DEMO) { playDemo(text); return; }
    addUser(text);
    api('/api/chat', { text: text }).then(function (r) {
      var reader = r.body.getReader(), dec = new TextDecoder(), buf = '', last = null;
      function line(s) {
        if (!s.trim()) return;
        try { var j = JSON.parse(s); } catch (e) { return; }
        if (j.type === 'status') { /* статусы приходят и по SSE */ } else last = j;
      }
      function pump() {
        return reader.read().then(function (x) {
          if (x.done) { buf.split('\n').forEach(line); return last; }
          buf += dec.decode(x.value, { stream: true });
          var parts = buf.split('\n'); buf = parts.pop(); parts.forEach(line);
          return pump();
        });
      }
      return pump();
    }).then(function (fin) {
      // запасной путь: если SSE не донёс итог, рисуем из последней строки ndjson
      setTimeout(function () {
        if (gotMsg || !fin) return;
        onMessage({ payload: { text: fin.text, cards: fin.cards } });
      }, 1500);
    }).catch(function () {
      var t = botTurn(); t.body.appendChild(el('div', 'text', 'Что-то пошло не так. Попробуйте ещё раз.')); layout();
    });
  }

  // ---- демо
  var demoData = null;
  function playDemo(text) {
    demoTimers.forEach(clearTimeout); demoTimers = []; seen = {};
    resetChat();
    var run = function (list) {
      list.forEach(function (ev) {
        var e = JSON.parse(JSON.stringify(ev));
        if (e.type === 'user_message' && text) e.payload.text = text;
        demoTimers.push(setTimeout(function () { handle(e); }, e.ts));
      });
    };
    if (demoData) run(demoData);
    else fetch('demo_events.json').then(function (r) { return r.json(); }).then(function (d) { demoData = d; run(d); });
  }

  $('form').onsubmit = function (e) { e.preventDefault(); var i = $('text'); var v = i.value; i.value = ''; send(v); };
  setChips(DEFAULT_CHIPS);
  newSession();
})();
