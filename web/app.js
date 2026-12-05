(function () {
  var DEMO = /[?&]demo=1/.test(location.search);
  var VISIBLE = 4;
  var WAIT_MS = 45000;   // дольше ждать ответ не заставляем: покажем понятное сообщение
  var $ = function (id) { return document.getElementById(id); };
  var chat = $('chat'), chips = $('chips'), dbgEl = $('dbg'), leftEl = $('left');
  var units = [], expanded = false, fade = null, turn = null;
  var dialogId = null, es = null, seen = {}, subscriber = null, gotMsg = false, demoTimers = [];
  var busy = false, lastText = '', watchdog = null, handoffOn = false, connOk = true;
  var payPolicy = null;   // из /api/session: на какие хосты и по какой схеме можно вести по ссылке оплаты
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
    if (v > 0 && v < 0.0001) return 'меньше 0,0001 ₽';
    return (v >= 0.1 || v === 0 ? v.toFixed(2) : v >= 0.001 ? v.toFixed(3) : v.toFixed(4)).replace('.', ',') + ' ₽';
  }
  function onCost(ev) {
    var p = ev.payload || {};
    costEl.textContent = 'стоимость диалога: ' + (p.price_known === false ? 'не меньше ' : '') + rub(p.dialog_total_rub);
    costEl.title = 'последний ответ: ' + rub(p.last_turn_rub) + (p.llm_calls ? ' · вызовов LLM: ' + p.llm_calls + (p.model ? ' (' + p.model + ')' : '') : '');
  }

  function plural(n) { var a = n % 10, b = n % 100; return a === 1 && b !== 11 ? 'сообщение' : (a >= 2 && a <= 4 && (b < 12 || b > 14)) ? 'сообщения' : 'сообщений'; }

  // ---- ожидание: кнопки неактивны, пока идёт ответ; через WAIT_MS — понятное сообщение вместо тишины
  function setBusy(b) {
    busy = b;
    var f = $('form'), sb = f.querySelector ? f.querySelector('button') : null;
    if (sb) sb.disabled = b;
    chips.setAttribute('aria-busy', b ? 'true' : 'false');
    for (var i = 0; i < chips.children.length; i++) chips.children[i].disabled = b;
    if (watchdog) { clearTimeout(watchdog); watchdog = null; }
    if (b) watchdog = setTimeout(function () { if (busy) fail('Ответ идёт дольше обычного. Подождите немного или нажмите «Позвать оператора».'); }, WAIT_MS);
  }
  function clearTyping(t) { if (t && t.typing) { t.typing.remove(); t.typing = null; } }
  function fail(msg) {
    var t = botTurn(); clearTyping(t); finishSteps(t);
    t.body.appendChild(el('div', 'text warn-msg', msg));
    var list = DEFAULT_CHIPS.slice();
    if (lastText) list.unshift({ label: 'Повторить вопрос', text: lastText, primary: true });
    setBusy(false); setChips(list); layout();
  }

  // ---- лента: видно последние VISIBLE блоков, старые свёрнуты
  function layout() {
    var hidden = Math.max(0, units.length - VISIBLE);
    units.forEach(function (u, i) { u.classList.toggle('old', !expanded && i < hidden); });
    if (fade) { fade.remove(); fade = null; }
    if (hidden > 0) {
      fade = el('button', 'fade', expanded ? 'Свернуть' : 'Ещё ' + hidden + ' ' + plural(hidden) + ' выше');
      fade.setAttribute('aria-expanded', expanded ? 'true' : 'false');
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
    var t = botTurn(); t.typing = el('div', 'typing'); t.typing.setAttribute('aria-hidden', 'true');
    for (var k = 0; k < 3; k++) t.typing.appendChild(el('i'));
    t.body.appendChild(t.typing); layout();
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
    clearTyping(t);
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
    var p = ev.payload || {}, t = botTurn(); finishSteps(t); clearTyping(t);
    gotMsg = true; setBusy(false);
    if (p.text) { t.body.appendChild(el('div', 'text', p.text)); }
    (p.cards || []).forEach(function (c) { renderCard(t, c); });
    setChips(p.chips);
    layout();
  }
  function renderCard(t, c) {
    if (!c || !(c.title || c.why || (c.rows && c.rows.length) || (c.buttons && c.buttons.length) || c.tip || c.note)) return;   // пустую карточку не рисуем
    var card = el('div', 'card');
    if (c.title || c.why) card.appendChild(el('div', 'why', c.title || c.why));
    (c.rows || []).forEach(function (r) {
      var row = el('div', 'row' + (r.big ? ' big' : ''));
      row.appendChild(el('span', null, r.label == null ? '' : String(r.label))); row.appendChild(el('b', null, r.value == null ? '' : String(r.value)));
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
    var t = botTurn(); finishSteps(t); clearTyping(t); gotMsg = true; setBusy(false); renderCard(t, ev.payload || {}); layout();
  }
  function onHandoff(ev) {
    var p = ev.payload || {};
    clearTyping(botTurn());
    $('handoff').textContent = p.text || 'Оператор подключён и видит ваш вопрос';
    $('handoff').hidden = false; handoffOn = true;
    setStatus();
  }
  var stEl = document.querySelector ? document.querySelector('.st') : null;
  function setStatus() {
    if (!stEl) return;
    stEl.textContent = !connOk ? 'нет связи, переподключаюсь…' : handoffOn ? 'оператор подключён' : 'онлайн';
    stEl.className = 'st' + (!connOk ? ' off' : handoffOn ? ' op' : '');
  }
  function setChips(list) {
    chips.textContent = '';
    (list || DEFAULT_CHIPS).forEach(function (c, i) {
      var label = typeof c === 'string' ? c : c.label;
      var b = el('button', 'chip' + (c.primary ? ' p' : ''), label); b.type = 'button'; b.disabled = busy;
      b.onclick = function () { if (!busy) send(typeof c === 'string' ? c : (c.text || c.label)); };
      chips.appendChild(b);
    });
  }

  // ---- действие: запрос -> код из SMS -> подтверждение
  function requestAction(t, card, btn, act) {
    btn.disabled = true;
    var label = btn.textContent; btn.textContent = 'Отправляем…';
    var fail2 = function () { btn.disabled = false; btn.textContent = label; cardErr(card, 'Не удалось отправить запрос. Попробуйте ещё раз.'); };
    var done = function (res) {
      if (res && res.url) {   // пополнение: ссылка на оплату вместо SMS
        var safe = safePayUrl(res.url);
        if (!safe) { btn.disabled = false; btn.textContent = label; cardErr(card, 'Ссылка на оплату выглядит небезопасно, поэтому я её не показываю. Попробуйте позже или позовите оператора.'); return; }
        var a = el('a', 'pay', 'Перейти к оплате'); a.href = safe; a.target = '_blank'; a.rel = 'noopener noreferrer';
        card.appendChild(a); layout(); return;
      }
      if (res && res.error === 'unavailable') { btn.disabled = false; btn.textContent = label; cardErr(card, 'Сейчас это действие для вашего номера недоступно. Код не отправлялся.'); return; }
      if (!res || !res.action_id) { fail2(); return; }
      btn.textContent = label; showSms(card, res.action_id);
    };
    if (DEMO) { done({ action_id: 'demo-1' }); return; }
    api('/api/action/request', { service_code: act.service_code, op: act.op })
      .then(function (r) { return r.json(); }).then(done)
      .catch(fail2);
  }
  // ссылка на оплату: только https (http — только если сервер так разрешил, мок) и только хост стенда
  function safePayUrl(u) {
    try {
      var p = new URL(String(u));
      var pol = payPolicy;
      if (!pol || !Array.isArray(pol.hosts)) return null;
      if (p.protocol !== 'https:' && !(p.protocol === 'http:' && pol.https_only === false)) return null;
      if (p.username || p.password) return null;
      return pol.hosts.indexOf(p.host.toLowerCase()) >= 0 ? p.href : null;
    } catch (e) { return null; }
  }
  function cardErr(card, msg) {
    var old = card.querySelector('.err'); if (old) old.remove();
    var e = el('div', 'err', msg); e.setAttribute('role', 'alert'); card.appendChild(e); layout();
  }
  function showSms(card, actionId) {
    var box = el('div', 'sms');
    var inp = el('input'); inp.inputMode = 'numeric'; inp.maxLength = 6; inp.placeholder = 'Код из SMS'; inp.autocomplete = 'one-time-code'; inp.setAttribute('aria-label', 'Код из SMS');
    var ok = el('button', null, 'Подтвердить'); ok.type = 'button';
    box.appendChild(inp); box.appendChild(ok);
    card.appendChild(el('div', 'tip', 'Мы отправили SMS с кодом. Введите 4–6 цифр.'));
    card.appendChild(box); inp.focus({ preventScroll: true }); layout();
    inp.oninput = function () { inp.value = inp.value.replace(/\D/g, ''); };
    inp.onkeydown = function (e) { if (e.key === 'Enter') { e.preventDefault(); ok.onclick(); } };
    ok.onclick = function () {
      if (ok.disabled) return;
      var code = inp.value.trim();
      if (!/^\d{4,6}$/.test(code)) { cardErr(card, 'Код: от 4 до 6 цифр'); inp.focus({ preventScroll: true }); return; }
      ok.disabled = true; inp.disabled = true;
      var again = function (msg) { ok.disabled = false; inp.disabled = false; cardErr(card, msg); inp.focus({ preventScroll: true }); };
      if (DEMO) { box.remove(); card.appendChild(el('div', 'tip', 'Готово: действие подтверждено.')); return; }
      api('/api/action/confirm', { action_id: actionId, sms_code: code })
        .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
        .then(function (x) {
          if (x.ok && x.j.ok !== false) { box.remove(); card.appendChild(el('div', 'tip', x.j.text || 'Готово: действие подтверждено.')); }
          else { again((x.j && (x.j.text || x.j.error)) || 'Код не подошёл. Проверьте SMS и попробуйте ещё раз.'); }
        })
        .catch(function () { again('Не удалось подтвердить. Попробуйте ещё раз.'); });
    };
  }

  // ---- события
  function renderDbg() { if (dbgEl.hidden) return; var top = dbgEl.scrollTop; window.Dbg.render(dbgEl); dbgEl.scrollTop = top; }
  function showDebug() {
    if (!DBG) return;
    dbgEl.hidden = false; leftEl.hidden = false; buildSubs();
    if (document.body && document.body.classList) document.body.classList.add('dbgon');
  }
  function buildSubs() {
    var box = $('subs'); box.textContent = '';
    var note = $('subs-note'); if (note) note.textContent = 'Стенд: абонентов ' + SUBS.length + '. Выбор открывает новую сессию и новый диалог.';
    SUBS.forEach(function (sb) {
      var b = el('button', 'sub' + (subscriber === sb.n ? ' on' : '')); b.type = 'button';
      b.appendChild(el('b', null, String(sb.n))); b.appendChild(el('span', null, sb.label));
      b.setAttribute('aria-label', 'Абонент ' + sb.n + ': ' + sb.label); b.setAttribute('aria-pressed', subscriber === sb.n ? 'true' : 'false');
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
    else if (ev.type === 'action') { var p = ev.payload || {}; if (p.text) { var t = botTurn(); clearTyping(t); t.body.appendChild(el('div', 'text', p.text)); layout(); } }
    renderDbg();
  }

  // ---- сервер
  function openEvents() {
    if (es) es.close();
    es = new EventSource('/events/' + encodeURIComponent(dialogId));
    es.onopen = function () { connOk = true; setStatus(); };
    es.onerror = function () { connOk = false; setStatus(); };
    es.onmessage = function (m) { try { handle(JSON.parse(m.data)); } catch (e) { console.warn('bad event', e); } };
  }
  function newSession(sub) {
    if (DEMO) { playDemo(); return; }
    var body = sub ? { subscriber: sub } : {};
    api('/api/session', body).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok || !j.dialog_id) { var e = new Error('http ' + r.status); e.status = r.status; e.text = j && j.message; throw e; }
        return j;
      });
    }).then(function (j) {
      dialogId = j.dialog_id; seen = {}; payPolicy = j.pay || null;
      DBG = DEMO || j.debug === true;
      SUBS = DBG && Array.isArray(j.subscribers) ? j.subscribers : [];
      if (!DBG) { dbgEl.hidden = true; leftEl.hidden = true; if (document.body && document.body.classList) document.body.classList.remove('dbgon'); }
      if (DBG) showDebug();
      resetChat();
      return loadHistory().then(openEvents);
    }).catch(function (e) {
      var m = e && e.text ? e.text
        : e && (e.status === 401 || e.status === 403) ? 'Не удалось начать диалог: сессия не распознана или истекла. Откройте чат заново из приложения.'
        : e && e.status ? 'Не удалось начать диалог: сервис ответил ошибкой (' + e.status + '). Обновите страницу или повторите позже.'
        : 'Не удалось начать диалог. Проверьте соединение и обновите страницу.';
      var t = botTurn(); clearTyping(t); t.body.appendChild(el('div', 'text warn-msg', m)); setBusy(false); layout();
    });
  }
  // история переживает перезагрузку страницы: сервер отдаёт последние реплики этого браузера и этого номера (без кнопок)
  function loadHistory() {
    return fetch('/api/history', { credentials: 'same-origin' })
      .then(function (r) { return r.ok ? r.json() : { messages: [] }; })
      .then(function (j) {
        (j.messages || []).forEach(function (m) {
          if (m.role === 'user') { addUnit(el('div', 'me', m.text || '')); turn = null; return; }
          var t = botTurn();
          if (m.text) t.body.appendChild(el('div', 'text', m.text));
          (m.cards || []).forEach(function (c) { renderCard(t, c); });
          turn = null;
        });
        turn = null; layout();
      })
      .catch(function () { turn = null; });
  }
  function resetChat() {
    chat.textContent = ''; units = []; fade = null; turn = null; expanded = false; handoffOn = false; lastText = ''; setBusy(false); setStatus();
    window.Dbg.reset(); renderDbg(); $('handoff').hidden = true; setChips(DEFAULT_CHIPS);
    costEl.textContent = 'стоимость диалога: 0,00 ₽'; costEl.title = '';
  }
  function send(text) {
    text = (text || '').trim(); if (!text) return;
    if (DEMO) { playDemo(text); return; }
    if (busy) return;
    lastText = text; setBusy(true); gotMsg = false;
    addUser(text);
    api('/api/chat', { text: text }).then(function (r) {
      if (!r.ok) { var e = new Error('http ' + r.status); e.status = r.status; throw e; }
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
        if (gotMsg) return;
        if (!fin) { if (busy) fail('Ответ не получен. Попробуйте ещё раз или позовите оператора.'); return; }
        onMessage({ payload: { text: fin.text, cards: fin.cards } });
      }, 1500);
    }).catch(function (e) {
      fail(e && e.status === 429 ? 'Слишком много сообщений подряд. Подождите минуту и повторите.'
        : e && (e.status === 401 || e.status === 403) ? 'Сессия истекла или не начата. Обновите страницу или откройте чат заново из приложения.'
        : e && e.status >= 500 ? 'Сервис ответил ошибкой (' + e.status + '). Повторите вопрос чуть позже.'
        : 'Не удалось связаться с сервисом. Проверьте интернет и повторите вопрос.');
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

  $('form').onsubmit = function (e) { e.preventDefault(); var i = $('text'); var v = i.value; if (busy || !v.trim()) { i.focus({ preventScroll: true }); return; } i.value = ''; send(v); i.focus({ preventScroll: true }); };
  setChips(DEFAULT_CHIPS);
  newSession();
})();
