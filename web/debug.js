// Панель отладки: рисуется только из событий audience=debug, пришедших с сервера.
(function () {
  var evs = [], t0 = null, closed = {};   // closed: свёрнутые вручную секции переживают перерисовку

  function tms(ev) {
    var t = ev.ts;
    if (typeof t === 'string') t = Date.parse(t);
    if (typeof t !== 'number' || isNaN(t)) return 0;
    if (t > 1e12) return t;       // мс эпохи
    if (t > 1e9) return t * 1000; // секунды эпохи
    return t;                     // относительные мс
  }
  // время от получения сообщения сервер кладёт в payload.t_ms; иначе разница меток времени
  function rel(ev) { var p = ev.payload; return p && typeof p.t_ms === 'number' ? p.t_ms : Math.round(tms(ev) - t0); }
  function sec(ms) { if (ms < 1000) return Math.round(ms) + ' мс'; return secs(ms); }
  function secs(ms) { return (ms / 1000).toFixed(2).replace('.', ',') + ' с'; }
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function sec_(title) {
    var s = el('details', 'sec'), sm = el('summary');
    s.open = !closed[title];
    s.ontoggle = function () { closed[title] = !s.open; };
    sm.appendChild(el('h3', null, title)); s.appendChild(sm); return s;
  }
  function fmt(v) {
    if (v == null) return '–';
    if (typeof v !== 'object') return String(v);
    if (Array.isArray(v)) return v.length ? v.map(fmt).join(', ') : '[]';
    return Object.keys(v).map(function (k) { return k + '=' + (v[k] != null && typeof v[k] === 'object' ? JSON.stringify(v[k]) : v[k]); }).join(', ');
  }
  function kv(pairs) {
    var g = el('div', 'kv');
    pairs.forEach(function (x) { g.appendChild(el('span', null, x[0])); g.appendChild(el('span', null, x[1])); });
    return g;
  }
  function rubs(v) { return v == null ? 'цена: уточнить' : (v >= 0.1 || v === 0 ? v.toFixed(2) : v >= 0.001 ? v.toFixed(3) : v.toFixed(5)).replace('.', ',') + ' ₽'; }
  function pretty(v) { return typeof v === 'string' ? v : JSON.stringify(v, null, 2); }
  function by(type) { return evs.filter(function (e) { return e.type === type; }); }

  var STAGES = [['normalize', 'нормализация'], ['classifier', 'классификатор'], ['route', 'маршрут'],
    ['diagnose', 'регламент'], ['message', 'ответ'], ['number_check', 'сверка чисел']];

  function render(root) {
    root.textContent = '';
    root.appendChild(el('div', 'warn', 'ОТЛАДКА ДЛЯ КОМАНДЫ. Абонент этого не видит.'));
    if (!evs.length) { root.appendChild(el('div', 'dbg-empty', 'Ждём событий…')); return; }
    var s, p;

    // код из SMS (только мок): сервер шлёт событие sms_hint в debug
    var hint = by('sms_hint').slice(-1)[0];
    if (hint) {
      s = sec_('Код из SMS'); s.appendChild(el('div', 'sms-hint', (hint.payload || {}).text || '')); root.appendChild(s);
    }

    // этапы
    s = sec_('Этап конвейера');
    var pipe = el('div', 'pipe'), seen = {}, lastIdx = -1;
    evs.forEach(function (e) { seen[e.type] = 1; });
    STAGES.forEach(function (st, i) { if (seen[st[0]] || (st[0] === 'message' && seen.card)) lastIdx = i; });
    STAGES.forEach(function (st, i) {
      var g = el('b'); if (i) g.appendChild(document.createTextNode('›'));
      g.appendChild(el('span', i < lastIdx ? 'd' : i === lastIdx ? 'a' : '', st[1]));
      pipe.appendChild(g);
    });
    s.appendChild(pipe); root.appendChild(s);

    // нормализация
    by('normalize').forEach(function (e) {
      p = e.payload || {};
      s = sec_('Нормализация');
      var pairs = [['было', String(p.original != null ? p.original : p.raw || '')], ['стало', String(p.normalized != null ? p.normalized : '')]];
      if (p.numbers) pairs.push(['номера', Array.isArray(p.numbers) && !p.numbers.length ? 'нет' : fmt(p.numbers)]);
      s.appendChild(kv(pairs));
      root.appendChild(s);
    });

    // классификатор
    by('classifier').forEach(function (e) {
      p = e.payload || {};
      s = sec_('Классификатор');
      var top = p.top3 || p.top || [];
      if (top[0]) {
        var pr = Number(top[0].p != null ? top[0].p : top[0].prob);
        s.appendChild(el('div', null, 'намерение ' + (top[0].id != null ? top[0].id + ' ' : '') + '«' + (top[0].label || top[0].name || '') + '», уверенность ' + pr.toFixed(2)));
        var bar = el('div', 'bar'), i = el('i'); i.style.width = Math.max(0, Math.min(100, pr * 100)) + '%'; bar.appendChild(i); s.appendChild(bar);
      }
      var t = el('table');
      top.forEach(function (x) {
        var tr = el('tr');
        tr.appendChild(el('td', null, (x.id != null ? x.id + ' ' : '') + (x.label || x.name || '')));
        tr.appendChild(el('td', null, Number(x.p != null ? x.p : x.prob).toFixed(2)));
        t.appendChild(tr);
      });
      s.appendChild(t);
      s.appendChild(el('div', null, 'margin ' + (p.margin != null ? p.margin : '–') + (p.c2 ? ' · ушло в C2' : '')));
      root.appendChild(s);
    });

    // маршрут
    by('route').forEach(function (e) {
      p = e.payload || {};
      s = sec_('Маршрут');
      s.appendChild(el('div', null, p.decision + (p.reason ? ' — ' + p.reason : '') + (p.escalation ? ' · эскалация: ' + p.escalation : '')));
      root.appendChild(s);
    });

    // вызовы стенда
    var results = by('tool_result');
    if (results.length) {
      s = sec_('Вызовы стенда');
      var tb = el('table');
      results.forEach(function (e) {
        p = e.payload || {};
        var tr = el('tr');
        tr.appendChild(el('td', null, (p.method || e.stage || 'call') + (p.cache_hit ? ' (кэш)' : '')));
        var ms = e.latency_ms != null ? e.latency_ms : p.latency_ms;
        tr.appendChild(el('td', null, ms != null ? sec(ms) : ''));
        tb.appendChild(tr);
      });
      s.appendChild(tb);
      results.forEach(function (e) {
        p = e.payload || {};
        if (p.raw === undefined) return;
        var d = el('details'); d.appendChild(el('summary', null, (p.method || 'ответ') + ' (сырой JSON)'));
        d.appendChild(el('pre', null, pretty(p.raw))); s.appendChild(d);
      });
      root.appendChild(s);
    }

    // регламент
    by('diagnose').forEach(function (e) {
      p = e.payload || {};
      s = sec_('Регламент: 8 причин сверху вниз'); s.className += ' ck';
      var ul = el('ul');
      (p.checks || []).forEach(function (c) {
        var li = el('li', c.hit ? 'hit' : c.skipped ? 'skip' : 'ok');
        li.appendChild(el('i', null, c.hit ? '● СРАБОТАЛА' : c.skipped ? '–' : '✓ нет'));
        var body = el('span'); body.appendChild(document.createTextNode('№' + c.n + ' ' + c.name + ' '));
        body.appendChild(el('em', null, c.note || '')); li.appendChild(body);
        ul.appendChild(li);
      });
      s.appendChild(ul);
      if (p.formula) s.appendChild(el('div', null, 'формула: ' + p.formula));
      root.appendChild(s);
    });

    // LLM
    var reqs = by('llm_request'), resps = by('llm_response');
    if (reqs.length || resps.length) {
      s = sec_('LLM');
      reqs.forEach(function (e) {
        p = e.payload || {};
        var d = el('details'); d.appendChild(el('summary', null, 'запрос' + (p.model ? ' ' + p.model : '') + (p.tokens != null ? ' (' + p.tokens + ' токенов)' : '')));
        d.appendChild(el('pre', null, pretty(p.prompt != null ? p.prompt : p))); s.appendChild(d);
      });
      resps.forEach(function (e) {
        p = e.payload || {};
        var d = el('details'); d.appendChild(el('summary', null, 'ответ' + (p.tokens != null ? ' (' + p.tokens + ' токенов)' : '') + (e.latency_ms != null ? ' · ' + e.latency_ms + ' мс' : '')));
        d.appendChild(el('pre', null, pretty(p.text != null ? p.text : p.raw != null ? p.raw : p))); s.appendChild(d);
      });
      root.appendChild(s);
    }

    // стоимость диалога: разбивка по шагам (токены из usage × тариф app/pricing.py)
    var cs = by('cost_steps').slice(-1)[0];
    if (cs) {
      s = sec_('Стоимость диалога по шагам'); p = cs.payload || {};
      var ct = el('table');
      (p.steps || []).forEach(function (x) {
        var tr = el('tr');
        tr.appendChild(el('td', null, 'ход ' + x.turn + ' · ' + x.step + (x.model ? ' · ' + x.model : '')));
        tr.appendChild(el('td', null, (x.kind === 'llm' ? x.tokens_in + '→' + x.tokens_out + ' ток · ' : '') + rubs(x.rub) + ' (' + x.label + ')'));
        ct.appendChild(tr);
      });
      s.appendChild(ct);
      if (p.pricing) s.appendChild(el('div', null, p.pricing.note));
      root.appendChild(s);
    }

    // сверка чисел
    var nc = by('number_check');
    if (nc.length) {
      s = sec_('Сверка чисел'); var ul2 = el('ul');
      nc.forEach(function (e) {
        var arr = (e.payload && e.payload.numbers) || [e.payload || {}];
        arr.forEach(function (n) {
          var ok = n.ok !== false && n.source;
          var li = el('li');
          li.appendChild(el('span', ok ? 'good' : 'bad', ok ? '✓ ' : '✗ '));
          li.appendChild(el('span', ok ? null : 'bad', n.value + ' : ' + (n.source || 'НЕТ ИСТОЧНИКА')));
          ul2.appendChild(li);
        });
      });
      s.appendChild(ul2); root.appendChild(s);
    }

    // security / action / handoff
    ['security', 'action', 'handoff'].forEach(function (ty) {
      var a = by(ty); if (!a.length) return;
      s = sec_({ security: 'Защита', action: 'Действия', handoff: 'Передача оператору' }[ty]);
      a.forEach(function (e) {
        var p = e.payload || {};
        s.appendChild(kv([[sec(rel(e)), p.text || p.state || fmt(p)]]));
      });
      root.appendChild(s);
    });

    // таймлайн
    s = sec_('Таймлайн (новые сверху)'); s.className += ' tl';
    evs.slice().reverse().forEach(function (e, i) {
      var p = e.payload || {}, d = el('div', i === 0 ? 'nw' : null);
      d.appendChild(el('b', null, sec(rel(e))));
      var lbl = e.type + (p.text ? ' «' + p.text + '»' : p.method ? ' ' + p.method : p.decision ? ' ' + p.decision : '');
      d.appendChild(document.createTextNode(lbl));
      s.appendChild(d);
    });
    root.appendChild(s);

    // итог
    var sm = by('summary')[0], sp = (sm && sm.payload) || {};
    var firstStage = evs.filter(function (e) { return e.type === 'stage'; })[0];
    var first = sp.first_status_ms != null ? sp.first_status_ms : firstStage ? rel(firstStage) : null;
    var total = sp.total_ms != null ? sp.total_ms : rel(evs[evs.length - 1]);
    var box = el('div', 'sum');
    [['до первого статуса', first != null ? sec(first) : '–'], ['всего', sec(total)],
     ['цена диалога', sp.cost != null ? rubs(sp.cost) : '–']].forEach(function (x) {
      var d = el('div', null, x[0]); d.appendChild(el('b', null, x[1])); box.appendChild(d);
    });
    root.insertBefore(box, root.children[1] || null);
  }

  window.Dbg = {
    reset: function () { evs = []; t0 = null; },
    add: function (ev) { if (t0 === null) t0 = tms(ev); evs.push(ev); },
    rel: function (ev) { return t0 === null ? 0 : rel(ev); },
    render: render
  };
})();
