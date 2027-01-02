/* Умный день · SmartLife BY — интерфейс и состояние (Vanilla JS, без сборки).
 * Зависит от core.js (SLA_CORE), products.js (SLA_PRODUCTS), parser.js (SLA_PARSER). */
(function () {
  'use strict';
  var C = window.SLA_CORE, P = window.SLA_PRODUCTS, PARSER = window.SLA_PARSER;
  var LS_KEY = 'smartlife_by_v1';
  var PRODUCTS = P.products;
  var PRODUCT_BY_NAME = {}, PRODUCT_BY_ID = {};
  PRODUCTS.forEach(function (p) { PRODUCT_BY_NAME[p.name.toLowerCase()] = p; PRODUCT_BY_ID[p.id] = p; });

  var state = null, ui = null, pending = null, modalState = null;

  /* Публичный бесплатный ИИ-бэкенд (Render). Общий токен доступа в клиентском коде
   * больше не хранится: пользователь вводит свой токен в «Настройках» (type="password"),
   * а старый общий токен стирается из localStorage одноразовой миграцией ниже. */
  var AI_BACKEND_URL = 'https://smartlife-api-pe8x.onrender.com';

  /* Старые настройки по умолчанию (localhost:8000, пустой токен, ИИ выключен) считаем
   * «ещё не настроено» и переводим на публичный бэкенд — и при загрузке, и при импорте.
   * tokenMigrated: у прежних установок с публичным URL удаляем зашитый когда-то токен. */
  function upgradeSettings(s) {
    if (!s || typeof s !== 'object') return s;
    if (s.backendUrl === 'http://localhost:8000' && !s.apiToken && !s.aiEnabled) {
      s.backendUrl = AI_BACKEND_URL; s.aiEnabled = true;
    }
    if (s.tokenMigrated !== 1) {
      if (s.backendUrl === AI_BACKEND_URL) s.apiToken = '';
      s.tokenMigrated = 1;
    }
    return s;
  }

  /* Стираем старый общий токен из localStorage сразу, а не при первом сохранении. */
  function purgeLegacyToken() {
    try {
      var s = JSON.parse(localStorage.getItem(LS_KEY));
      if (s && s.settings && s.settings.tokenMigrated !== 1) { upgradeSettings(s.settings); localStorage.setItem(LS_KEY, JSON.stringify(s)); }
    } catch (e) {}
  }

  /* ================= Состояние ================= */
  function freshState() {
    return {
      version: 1, profile: Object.assign({}, C.DEFAULT_PROFILE),
      tasks: [], shopping: [], meals: [], expenses: [], weights: [], priceHistory: [], myProducts: [],
      settings: { backendUrl: AI_BACKEND_URL, aiEnabled: true, apiToken: '', tokenMigrated: 1, lastExportAt: '' },
      sync: { url: '', token: '', userId: 0, rev: 0, profileRev: 0, fp: {}, profileHash: '', lastSyncAt: '' }
    };
  }
  function loadState() {
    var base = freshState();
    try {
      var raw = localStorage.getItem(LS_KEY);
      if (!raw) return base;
      var s = JSON.parse(raw);
      if (!s || typeof s !== 'object') return base;
      base.profile = Object.assign(base.profile, s.profile || {});
      var storedSettings = (s.settings && typeof s.settings === 'object') ? s.settings : {};
      upgradeSettings(storedSettings);
      base.settings = upgradeSettings(Object.assign(base.settings, storedSettings));
      if (s.sync && typeof s.sync === 'object') base.sync = Object.assign(base.sync, s.sync);
      ['tasks', 'shopping', 'meals', 'expenses', 'weights', 'priceHistory', 'myProducts'].forEach(function (k) {
        if (Array.isArray(s[k])) base[k] = s[k].filter(function (x) { return x && typeof x === 'object'; });
      });
      (base.myProducts || []).forEach(function (p) {
        if (!p.id) p.id = 'my-' + uid();
        p.source = 'my';
        if (!p.per100 || typeof p.per100 !== 'object') p.per100 = {};
        if (!Array.isArray(p.aliases) || !p.aliases.length) p.aliases = [PARSER.norm(p.name)];
      });
      return base;
    } catch (e) { return base; }
  }
  function save() {
    try { localStorage.setItem(LS_KEY, JSON.stringify(state)); }
    catch (e) { toast('Не удалось сохранить: хранилище браузера переполнено или недоступно', 'err', 6000); }
    if (window.SLA_SYNC) SLA_SYNC.onLocalChange(); // локально сохранили — отправим изменения на сервер синхронизации
  }
  function todayKey() { return C.dateKey(new Date()); }
  function uid() { return Date.now().toString(36) + Math.random().toString(36).slice(2, 7); }

  /* ================= «Мои продукты» и единый справочник ================= */
  /* Каталог для сопоставления: сначала «Мои продукты» (source='my', строгий приоритет),
   * затем базовый справочник (source='base'). Всегда новый массив — кэш индекса парсера
   * сравнивает массивы по ссылке, поэтому изменения «Моих продуктов» подхватываются сразу. */
  function allProducts() {
    var mine = (state && state.myProducts) || [];
    mine.forEach(function (p) { if (p) p.source = 'my'; });
    return mine.concat(PRODUCTS);
  }
  function myProductFind(name) {
    var n = PARSER.norm(name); if (!n) return null;
    var list = (state && state.myProducts) || [];
    for (var i = 0; i < list.length; i++) {
      var p = list[i]; if (!p) continue;
      if (PARSER.norm(p.name) === n) return p;
      var al = p.aliases || [];
      for (var j = 0; j < al.length; j++) if (PARSER.norm(al[j]) === n) return p;
    }
    return null;
  }
  function upsertMyProduct(name, per100, extraAliases, piece) {
    var cleanName = cap(String(name || '').replace(/\s+/g, ' ').trim()).slice(0, 120);
    if (!cleanName) return null;
    if (!Array.isArray(state.myProducts)) state.myProducts = [];
    var per = {};
    C.SUM_KEYS.forEach(function (k) { per[k] = Math.max(0, C.round(C.num(per100 && per100[k], 0), k === 'kcal' ? 0 : 2)); });
    var found = myProductFind(cleanName);
    var nn = PARSER.norm(cleanName);
    if (found) {
      found.per100 = per; found.source = 'my';
      if (C.num(piece, 0) > 0) found.piece = C.round(C.num(piece, 0), 1);
      if (extraAliases && extraAliases.length) {
        found.aliases = found.aliases || [];
        extraAliases.forEach(function (a) {
          var na = PARSER.norm(a);
          if (na && na !== PARSER.norm(found.name) && found.aliases.indexOf(na) === -1) found.aliases.push(na);
        });
      }
      return found;
    }
    var aliases = [];
    [nn].concat((extraAliases || []).map(function (a) { return PARSER.norm(a); })).forEach(function (a) {
      if (a && aliases.indexOf(a) === -1) aliases.push(a);
    });
    var prod = { id: 'my-' + uid(), name: cleanName, cat: 'Мои продукты', state: 'any', per100: per, piece: C.num(piece, 0) > 0 ? C.round(C.num(piece, 0), 1) : 0, aliases: aliases, source: 'my' };
    state.myProducts.push(prod);
    return prod;
  }
  function sourceBadge(src) {
    if (src === 'my') return '<span class="src-badge src-badge--my" title="Из «Моих продуктов» — ваши значения КБЖУ">Мой</span>';
    if (src === 'ai') return '<span class="src-badge src-badge--ai" title="Оценка ИИ — ориентир, сверяйтесь с этикеткой">ИИ ~</span>';
    return '<span class="src-badge src-badge--base" title="Базовый справочник SmartLife BY">База</span>';
  }
  function itemSource(it, meal) {
    if (it && (it.source === 'my' || it.source === 'base' || it.source === 'ai')) return it.source;
    if (it && it.productId) {
      if (String(it.productId).indexOf('my-') === 0 || String(it.productId).charAt(0) === 'u') return 'my';
      if (PRODUCT_BY_ID[it.productId]) return 'base';
    }
    if (meal && meal.estimate) return 'ai';
    return 'base';
  }
  function mealHasAi(m) {
    return ((m && m.items) || []).some(function (it) { return itemSource(it, m) === 'ai'; });
  }
  function $(sel, root) { return (root || document).querySelector(sel); }
  function esc(s) {
    return String(s === null || s === undefined ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function cap(s) { s = String(s || ''); return s ? s.charAt(0).toUpperCase() + s.slice(1) : s; }
  /* Минималистичные inline SVG-иконки (20×20, stroke=currentColor) вместо эмодзи. */
  var ICON_PATHS = {
    flame: '<path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.07-2.14-.22-4.05 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.15.43-2.29 1-3a2.5 2.5 0 0 0 2.5 2.5z"/>',
    card: '<rect x="2" y="5" width="20" height="14" rx="2"/><path d="M2 10h20"/>'
  };
  function svgIcon(name) {
    return '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + (ICON_PATHS[name] || '') + '</svg>';
  }
  function toast(msg, kind, ms, opts) {
    var box = $('#toasts'); if (!box) return;
    var el = document.createElement('div');
    el.className = 'toast' + (kind ? ' toast--' + kind : '');
    el.setAttribute('role', kind === 'err' || kind === 'warn' ? 'alert' : 'status');
    var txt = document.createElement('span'); txt.textContent = msg; el.appendChild(txt);
    var timer = null;
    var close = function () { if (timer) clearTimeout(timer); if (el.parentNode) el.parentNode.removeChild(el); };
    if (opts && opts.label && typeof opts.fn === 'function') {
      var btn = document.createElement('button'); btn.type = 'button'; btn.textContent = opts.label;
      btn.addEventListener('click', function () { close(); try { opts.fn(); } catch (e) {} });
      el.appendChild(btn);
    }
    box.appendChild(el);
    timer = setTimeout(close, ms || 4200);
  }
  function hasAnyData(s) {
    s = s || state; if (!s) return false;
    return !!(s.tasks.length || s.shopping.length || s.meals.length || s.expenses.length || s.weights.length);
  }
  function dataCounts(s) {
    return 'дел ' + (s.tasks || []).length + ', покупок ' + (s.shopping || []).length + ', питания ' + (s.meals || []).length +
      ', расходов ' + (s.expenses || []).length + ', веса ' + (s.weights || []).length + ', моих продуктов ' + (s.myProducts || []).length;
  }
  /* Удаление записи с возможностью вернуть её из тоста. */
  function removeItemWithUndo(listName, id, message) {
    var list = state[listName]; if (!Array.isArray(list)) return;
    var idx = -1;
    for (var i = 0; i < list.length; i++) if (list[i] && list[i].id === id) { idx = i; break; }
    if (idx === -1) return;
    var removed = list.splice(idx, 1)[0];
    save(); renderAll();
    var label = removed.title || removed.name || removed.note || 'запись';
    toast(message + ': «' + label + '»', '', 7000, { label: 'Вернуть', fn: function () {
      if (!Array.isArray(state[listName])) state[listName] = [];
      var at = Math.min(idx, state[listName].length);
      state[listName].splice(at, 0, removed);
      save(); renderAll(); toast('Восстановлено', 'ok');
    } });
  }
  function barHtml(pct, cls, small) {
    var w = Math.max(0, Math.min(100, pct || 0));
    var over = (pct || 0) > 100 && cls !== 'bar--micro' ? ' bar--over' : '';
    return '<div class="bar ' + (small ? 'bar--sm ' : '') + (cls || '') + over + '"><i style="width:' + w.toFixed(1) + '%"></i></div>';
  }
  function microFull(pct) { return pct >= 100 ? ' bar--full' : ''; }
  var MICRO_UNITS = { fib: 'г', C: 'мг', D: 'мкг', B12: 'мкг', Fe: 'мг', Ca: 'мг', Mg: 'мг', K: 'мг', Zn: 'мг', Fol: 'мкг', A: 'мкг', RAE: '', E: 'мг', B1: 'мг', B2: 'мг', B6: 'мг', PP: 'мг' };
  function microVal(k, v) { return C.fmtNum(v, (k === 'D' || k === 'B12' || k === 'Fol' || k === 'A') ? 1 : (v < 10 ? 1 : 0)); }

  /* ================= Дашборд ================= */
  function renderDashboard() {
    var box = $('#dashboard'); if (!box) return;
    var now = new Date(), tk = todayKey();
    var t = C.sumMeals(state.meals, tk), norms = C.calcNutrition(state.profile);
    var spent = C.sumExpenses(state.expenses, tk), limit = C.dailyBudgetKop(state.profile, now);
    var mk = C.monthStats(state.expenses, state.profile, C.monthKey(now));

    var html = '';
    // 1. Калории и КБЖУ
    var pctK = norms.kcal > 0 ? t.kcal / norms.kcal * 100 : 0, leftK = norms.kcal - t.kcal;
    // data-pct — реальный процент (не обрезанный до 100) для цвета кольца в redesign.js.
    html += '<div class="dash-card" data-ring="kcal" data-pct="' + pctK.toFixed(1) + '">';
    html += '<div class="dash-title"><span>Калории / КБЖУ</span><span>' + svgIcon('flame') + '</span></div>';
    html += '<div class="dash-big">' + Math.round(t.kcal) + ' <small>из ' + norms.kcal + ' ккал</small></div>';
    html += barHtml(pctK, 'bar--kcal');
    html += '<div class="dash-sub">' + (leftK >= 0 ? 'Осталось ' + Math.round(leftK) + ' ккал' : 'Выше нормы на ' + Math.round(-leftK) + ' ккал') + '</div>';
    [['p', 'protein', 'Б', 'bar--p'], ['f', 'fat', 'Ж', 'bar--f'], ['c', 'carbs', 'У', 'bar--c']].forEach(function (m) {
      var val = t[m[0]], tgt = norms[m[1]] || 0, pct = tgt > 0 ? val / tgt * 100 : 0;
      html += '<div class="macro-row"><b>' + m[2] + '</b>' + barHtml(pct, m[3], true) + '<span>' + C.fmtNum(val, 0) + ' / ' + Math.round(tgt) + ' г</span></div>';
    });
    html += '</div>';

    // 2. Бюджет дня
    var pctB = limit > 0 ? spent / limit * 100 : 0;
    html += '<div class="dash-card" data-ring="money" data-pct="' + pctB.toFixed(1) + '">';
    html += '<div class="dash-title"><span>Бюджет дня</span><span>' + svgIcon('card') + '</span></div>';
    if (limit > 0) {
      var leftB = limit - spent;
      html += '<div class="dash-big">' + C.fmtBYN(spent) + ' <small>из ' + C.fmtBYN(limit) + '</small></div>';
      html += barHtml(pctB, 'bar--budget');
      html += '<div class="dash-sub">' + (leftB >= 0 ? 'Осталось ' + C.fmtBYN(leftB) : 'Перерасход ' + C.fmtBYN(-leftB)) + '</div>';
      if (mk.budget > 0) html += '<div class="dash-sub">Месяц: ' + C.fmtBYN(mk.spent) + ' / ' + C.fmtBYN(mk.budget) + '</div>';
    } else {
      html += '<div class="dash-big">— <small>лимит не задан</small></div>';
      // Пустой bar--empty нужен, чтобы карточка бюджета всегда оставалась кольцом рядом с КБЖУ.
      html += barHtml(0, 'bar--budget bar--empty');
      html += '<div class="dash-sub">Потрачено сегодня: ' + C.fmtBYN(spent) + '.</div>';
      html += '<div class="dash-sub"><button class="link-btn" type="button" data-action="goto" data-tab="settings">Задать бюджет</button></div>';
    }
    html += '</div>';
    box.innerHTML = html;
  }

  /* ================= Сегодня ================= */
  function sortTasks(list) {
    var now = Date.now();
    return list.slice().sort(function (a, b) {
      var ao = a.reminderAt && new Date(a.reminderAt).getTime() < now ? 0 : 1, bo = b.reminderAt && new Date(b.reminderAt).getTime() < now ? 0 : 1;
      if (ao !== bo) return ao - bo;
      var at = a.reminderAt ? new Date(a.reminderAt).getTime() : Infinity, bt = b.reminderAt ? new Date(b.reminderAt).getTime() : Infinity;
      if (at !== bt) return at - bt;
      return (a.createdAt || '').localeCompare(b.createdAt || '');
    });
  }
  function taskRow(t) {
    var now = Date.now(), overdue = t.reminderAt && new Date(t.reminderAt).getTime() < now && !t.done;
    var h = '<div class="row' + (t.done ? ' is-done' : '') + (overdue ? ' is-overdue' : '') + '">';
    h += '<button class="check" type="button" data-action="toggle-task" data-id="' + esc(t.id) + '" aria-label="' + (t.done ? 'Вернуть в активные' : 'Отметить выполненным') + '" title="' + (t.done ? 'Вернуть' : 'Выполнено') + '">✓</button>';
    h += '<div class="row-main"><div class="row-title">' + esc(t.title) + '</div>';
    var sub = [];
    if (t.store) sub.push('Магазин: ' + esc(t.store));
    if (t.source === 'ai') sub.push('ИИ');
    if (sub.length) h += '<div class="row-sub">' + sub.join(' · ') + '</div>';
    h += '</div>';
    if (t.reminderAt) h += '<span class="row-time' + (overdue ? ' is-overdue' : '') + '">' + (overdue ? 'просрочено · ' : '') + esc(C.fmtDateTimeRu(t.reminderAt)) + '</span>';
    else h += '<span class="row-sub">без времени</span>';
    h += '<button class="x-btn" type="button" data-action="del-task" data-id="' + esc(t.id) + '" aria-label="Удалить дело" title="Удалить">✕</button>';
    h += '</div>';
    return h;
  }
  function renderToday() {
    var now = new Date(), tk = todayKey();
    var active = sortTasks(state.tasks.filter(function (t) { return !t.done; }));
    var done = state.tasks.filter(function (t) { return t.done && (!t.doneAt || C.dateKey(t.doneAt) === tk); }).sort(function (a, b) { return String(b.doneAt || '').localeCompare(String(a.doneAt || '')); }).slice(0, 8);
    var list = $('#task-list'); if (!list) return;
    if (!active.length && !done.length) {
      list.innerHTML = '<div class="empty">Пока нет дел. Добавьте дело ниже или напишите: «Напомни в 18:30 купить хлеб в Копеечке».</div>';
    } else {
      list.innerHTML = (active.length ? active.map(taskRow).join('') : '<div class="empty">Все активные дела выполнены 🎉</div>') +
        (done.length ? '<div class="row-sub" style="padding:6px 4px 0">Выполнено сегодня</div>' + done.map(taskRow).join('') : '');
    }
    var cnt = $('#today-count'); if (cnt) cnt.textContent = 'активных: ' + active.length;

    // Сводка дня
    var totals = C.sumMeals(state.meals, tk), norms = C.calcNutrition(state.profile);
    var spent = C.sumExpenses(state.expenses, tk), limit = C.dailyBudgetKop(state.profile, now);
    var doneToday = state.tasks.filter(function (t) { return t.done && t.doneAt && C.dateKey(t.doneAt) === tk; }).length;
    var lastW = state.weights.length ? state.weights[state.weights.length - 1] : null;
    var summary = '';
    summary += '<div class="dash-list">';
    summary += '<div><span>Съедено</span><b>' + Math.round(totals.kcal) + ' из ' + norms.kcal + ' ккал' + (totals.kcal > 0 ? ' (' + Math.round(totals.kcal / norms.kcal * 100) + '%)' : '') + '</b></div>';
    summary += '<div><span>Белок</span><b>' + C.fmtNum(totals.p, 0) + ' из ' + norms.protein + ' г</b></div>';
    summary += '<div><span>Потрачено сегодня</span><b>' + C.fmtBYN(spent) + (limit > 0 ? ' из ' + C.fmtBYN(limit) : ' (лимит не задан)') + '</b></div>';
    summary += '<div><span>Дела</span><b>' + active.length + ' активных · ' + doneToday + ' выполнено сегодня</b></div>';
    summary += '<div><span>Вес</span><b>' + (lastW ? C.fmtNum(lastW.kg, 1) + ' кг' : 'не записан') + '</b></div>';
    summary += '</div>';
    var sumBox = $('#day-summary'); if (sumBox) sumBox.innerHTML = summary;
    var sd = $('#summary-date'); if (sd) sd.textContent = C.fmtDateRu(now) + ', ' + C.timeHM(now);

    var wh = $('#weight-history'); if (wh) {
      if (!state.weights.length) wh.textContent = 'История веса пуста. Записывайте 1–2 раза в неделю, чтобы видеть тренд.';
      else wh.innerHTML = 'Последние записи: ' + state.weights.slice(-4).reverse().map(function (w) { return esc(C.fmtNum(w.kg, 1)) + ' кг (' + esc(C.fmtDateRu(w.at)) + ')'; }).join(' · ');
    }
  }
  function addTaskFromForm(e) {
    e.preventDefault();
    var titleEl = $('#task-title'), timeEl = $('#task-time');
    var title = titleEl.value.trim(); if (!title) { titleEl.focus(); return; }
    var reminderAt = null;
    if (timeEl.value) { var d = new Date(timeEl.value); if (!isNaN(d.getTime())) reminderAt = d.toISOString(); }
    state.tasks.push({ id: uid(), title: title, done: false, reminderAt: reminderAt, createdAt: new Date().toISOString(), source: 'manual' });
    titleEl.value = ''; timeEl.value = '';
    save(); renderAll(); toast('Дело добавлено' + (reminderAt ? ', напоминание: ' + C.fmtDateTimeRu(reminderAt) : ''), 'ok');
  }
  function toggleTask(id) {
    var t = state.tasks.filter(function (x) { return x.id === id; })[0]; if (!t) return;
    t.done = !t.done; t.doneAt = t.done ? new Date().toISOString() : null;
    save(); renderAll();
  }
  function delTask(id) { removeItemWithUndo('tasks', id, 'Дело удалено'); }
  function saveWeight() {
    var el = $('#weight-input'), kg = parseFloat(String(el.value).replace(',', '.'));
    if (!isFinite(kg) || kg < 30 || kg > 300) { toast('Укажите вес от 30 до 300 кг', 'warn'); el.focus(); return; }
    var now = new Date();
    state.weights.push({ at: now.toISOString(), kg: kg });
    if (state.weights.length > 400) state.weights = state.weights.slice(-400);
    state.profile.weight = C.round(kg, 1);
    var pfw = $('#pf-weight'); if (pfw) pfw.value = C.round(kg, 1);
    el.value = '';
    save(); renderAll(); renderSettingsPreview(); toast('Вес ' + C.fmtNum(kg, 1) + ' кг записан, нормы пересчитаны', 'ok');
  }

  /* ================= Покупки ================= */
  function priceKey(title) { return String(title || '').toLowerCase().replace(/ё/g, 'е').replace(/[^а-яa-z0-9 ]/g, ' ').replace(/\s+/g, ' ').trim(); }
  function lastPriceKop(title) {
    var key = priceKey(title); if (!key) return 0;
    for (var i = state.priceHistory.length - 1; i >= 0; i--) { var h = state.priceHistory[i]; if (h.key === key) return h.kop || 0; }
    for (var j = state.priceHistory.length - 1; j >= 0; j--) {
      var hj = state.priceHistory[j];
      if (hj.key && key.length >= 4 && hj.key.length >= 4 && (hj.key.indexOf(key) === 0 || key.indexOf(hj.key) === 0)) return hj.kop || 0;
    }
    return 0;
  }
  function recordPrice(name, store, kop) {
    var key = priceKey(name); if (!key || !(kop > 0)) return;
    state.priceHistory.push({ key: key, name: String(name).trim(), store: store || 'Другой', kop: kop, at: new Date().toISOString() });
    if (state.priceHistory.length > 400) state.priceHistory = state.priceHistory.slice(-400);
  }
  function storeOptions(selected, withEmpty) {
    var h = withEmpty ? '<option value="">Магазин не выбран</option>' : '';
    C.STORES.forEach(function (s) { h += '<option value="' + esc(s) + '"' + (s === selected ? ' selected' : '') + '>' + esc(s) + '</option>'; });
    return h;
  }
  function renderShopping() {
    var badge = $('#badge-shopping');
    if (badge) { badge.hidden = !state.shopping.length; badge.textContent = state.shopping.length; }
    var list = $('#shop-list'); if (!list) return;
    if (!state.shopping.length) {
      list.innerHTML = '<div class="empty">Список пуст. Добавьте товары формой выше или напишите: «Добавь в покупки молоко 2 л, хлеб и яйца 10 шт».</div>';
    } else {
      var groups = {}, order = [];
      state.shopping.forEach(function (it) {
        var g = it.store || 'Без магазина';
        if (!groups[g]) { groups[g] = []; order.push(g); }
        groups[g].push(it);
      });
      var storeIdx = function (g) { var i = C.STORES.indexOf(g); return i === -1 ? 99 : i; };
      order.sort(function (a, b) { return storeIdx(a) - storeIdx(b); });
      var html = '';
      order.forEach(function (g) {
        var items = groups[g], sub = items.reduce(function (a, x) { return a + (x.estKop || 0); }, 0);
        html += '<div class="shop-group"><div class="shop-group-head"><span>' + esc(g) + '</span><span>~' + C.fmtBYN(sub) + '</span></div><div class="list">';
        items.forEach(function (it) {
          var priceTxt = it.estKop > 0 ? '~' + C.fmtBYN(it.estKop) : 'цена ?';
          html += '<div class="row">';
          html += '<button class="check" type="button" data-action="buy-shop" data-id="' + esc(it.id) + '" title="Куплено — записать расход" aria-label="Куплено: ' + esc(it.title) + '">✓</button>';
          html += '<div class="row-main"><div class="row-title">' + esc(it.title) + '</div><div class="row-sub">' + esc(C.fmtNum(it.qty || 1, 2).replace(',00', '')) + ' ' + esc(it.unit || 'шт') + (it.estKop > 0 ? '' : ' · цена не указана') + '</div></div>';
          html += '<span class="row-amount' + (it.estKop > 0 ? '' : ' muted') + '">' + priceTxt + '</span>';
          html += '<button class="x-btn" type="button" data-action="del-shop" data-id="' + esc(it.id) + '" title="Удалить из списка" aria-label="Удалить">✕</button>';
          html += '</div>';
        });
        html += '</div></div>';
      });
      list.innerHTML = html;
    }
    var total = state.shopping.reduce(function (a, x) { return a + (x.estKop || 0); }, 0);
    var noPrice = state.shopping.filter(function (x) { return !(x.estKop > 0); }).length;
    var pill = $('#shopping-total');
    if (pill) pill.textContent = state.shopping.length ? state.shopping.length + ' шт · ' + (noPrice ? 'от ~' : '~') + C.fmtBYN(total) : 'пусто';

    var sumBox = $('#shop-summary');
    if (sumBox) {
      var mb = C.monthBudgetKop(state.profile), mk = C.monthStats(state.expenses, state.profile, C.monthKey(new Date()));
      var h = '<div class="sum-row"><span>Товаров в списке</span><b>' + state.shopping.length + '</b></div>';
      h += '<div class="sum-row"><span>Оценено по ценам</span><b>' + (state.shopping.length - noPrice) + ' из ' + state.shopping.length + '</b></div>';
      h += '<div class="sum-row"><span>Ориентировочно к оплате</span><b>' + C.fmtBYN(total) + (noPrice ? ' + ' + noPrice + ' без цены' : '') + '</b></div>';
      if (mb > 0) {
        var after = mb - mk.spent - total;
        h += '<div class="sum-row"><span>Потрачено в месяце</span><b>' + C.fmtBYN(mk.spent) + ' из ' + C.fmtBYN(mb) + '</b></div>';
        h += '<div class="sum-row sum-row--total"><span>' + (after >= 0 ? 'Останется от бюджета' : 'Не хватит до бюджета') + '</span><b style="color:' + (after >= 0 ? 'var(--ok)' : 'var(--danger)') + '">' + C.fmtBYN(Math.abs(after)) + '</b></div>';
      } else if (state.shopping.length) {
        h += '<div class="fin-note">Задайте месячный бюджет в настройках — покажем, как список впишется в него.</div>';
      }
      sumBox.innerHTML = h;
    }

    var ph = $('#price-history'); if (ph) {
      var hist = state.priceHistory.slice(-10).reverse();
      if (!hist.length) ph.innerHTML = '<div class="empty">Здесь появятся цены из ваших покупок — по ним приложение подсказывает ориентир для новых позиций списка.</div>';
      else {
        ph.innerHTML = '<div class="list">' + hist.map(function (x) {
          return '<div class="row"><div class="row-main"><div class="row-title">' + esc(cap(x.name)) + '</div><div class="row-sub">' + esc(x.store || 'Другой') + ' · ' + esc(C.fmtDateRu(x.at)) + '</div></div><span class="row-amount">' + C.fmtBYN(x.kop) + '</span></div>';
        }).join('') + '</div>';
      }
    }
  }
  function addShoppingFromForm(e) {
    e.preventDefault();
    var titleEl = $('#shop-title'), qtyEl = $('#shop-qty'), unitEl = $('#shop-unit'), storeEl = $('#shop-store'), priceEl = $('#shop-price');
    var title = titleEl.value.trim(); if (!title) { titleEl.focus(); return; }
    var qty = parseFloat(String(qtyEl.value).replace(',', '.')); if (!(qty > 0)) qty = 1;
    var store = storeEl.value || '';
    var priceStr = String(priceEl.value).trim();
    var estKop = priceStr !== '' ? C.toKop(priceStr) : lastPriceKop(title);
    state.shopping.push({ id: uid(), title: cap(title), qty: qty, unit: unitEl.value, store: store, estKop: estKop, createdAt: new Date().toISOString() });
    titleEl.value = ''; qtyEl.value = '1'; priceEl.value = '';
    save(); renderAll();
    toast('В список: ' + cap(title) + (estKop > 0 ? ' (~' + C.fmtBYN(estKop) + ')' : ''), 'ok');
    titleEl.focus();
  }
  function delShopping(id) { removeItemWithUndo('shopping', id, 'Убрано из списка'); }
  function openPurchase(id) {
    var it = state.shopping.filter(function (x) { return x.id === id; })[0]; if (!it) return;
    lastModalFocus = document.activeElement;
    modalState = { type: 'purchase', id: id };
    var card = $('#modal-card');
    card.innerHTML = '<div class="modal-scroll">' +
      '<h3 id="modal-title">Куплено: ' + esc(it.title) + '</h3>' +
      '<p class="muted">' + esc(C.fmtNum(it.qty || 1, 2).replace(',00', '')) + ' ' + esc(it.unit || 'шт') + (it.store ? ' · ' + esc(it.store) : '') + '</p>' +
      '<div class="form-grid" style="grid-template-columns:1fr 1fr;margin-top:12px">' +
      '<label>Сколько заплатили, BYN<input id="m-price" type="number" inputmode="decimal" min="0" step="0.01" value="' + (it.estKop > 0 ? C.kopToInput(it.estKop) : '') + '" placeholder="0,00"></label>' +
      '<label>Магазин<select id="m-store">' + storeOptions(it.store || 'Другой', false) + '</select></label></div>' +
      '<p class="note">Сумма автоматически станет расходом за сегодня, а цена запомнится для следующих списков. Оставьте поле пустым, чтобы убрать товар без расхода.</p>' +
      '</div>' +
      '<div class="modal-actions"><button class="btn" type="button" data-action="modal-close">Отмена</button><button class="primary-btn" type="button" data-action="modal-confirm">Записать покупку</button></div>';
    $('#modal').hidden = false;
    var inp = $('#m-price'); if (inp) { inp.focus(); inp.select(); }
  }
  function confirmPurchase() {
    if (!modalState || modalState.type !== 'purchase') return;
    var it = state.shopping.filter(function (x) { return x.id === modalState.id; })[0];
    var priceEl = $('#m-price'), storeEl = $('#m-store');
    if (!it) { closeModal(); return; }
    var store = (storeEl && storeEl.value) || it.store || 'Другой';
    var priceStr = priceEl ? String(priceEl.value).trim() : '';
    var kop = priceStr === '' ? 0 : C.toKop(priceStr);
    if (priceStr !== '' && !(kop > 0)) { toast('Проверьте сумму: число больше нуля или оставьте поле пустым', 'warn'); if (priceEl) priceEl.focus(); return; }
    var shopIdx = state.shopping.indexOf(it);
    state.shopping = state.shopping.filter(function (x) { return x.id !== it.id; });
    var addedExpense = null;
    if (kop > 0) {
      addedExpense = { id: uid(), amountKop: kop, store: store, category: 'Продукты', note: it.title, at: new Date().toISOString(), source: 'shopping' };
      state.expenses.push(addedExpense);
      recordPrice(it.title, store, kop);
    }
    closeModal(); save(); renderAll();
    var undo = function () {
      if (addedExpense) state.expenses = state.expenses.filter(function (e) { return e.id !== addedExpense.id; });
      if (state.shopping.indexOf(it) === -1) state.shopping.splice(Math.min(Math.max(shopIdx, 0), state.shopping.length), 0, it);
      save(); renderAll(); toast('Действие отменено: «' + it.title + '» возвращён в список', 'ok');
    };
    if (kop > 0) toast('Куплено: ' + it.title + ' · −' + C.fmtBYN(kop) + ' · расход записан', 'ok', 7000, { label: 'Вернуть', fn: undo });
    else toast('Убрано из списка без расхода: ' + it.title, 'ok', 7000, { label: 'Вернуть', fn: undo });
  }
  var lastModalFocus = null;
  function closeModal() {
    modalState = null; var m = $('#modal'); if (m) m.hidden = true;
    if (lastModalFocus && lastModalFocus.focus && document.body.contains(lastModalFocus)) { try { lastModalFocus.focus(); } catch (e) {} }
    lastModalFocus = null;
  }

  /* ================= Питание ================= */
  function scaleProduct(p, grams) {
    var it = { productId: p.id, name: p.name, grams: grams, source: p.source === 'my' ? 'my' : 'base' };
    C.SUM_KEYS.forEach(function (k) { it[k] = C.round(((p.per100 && p.per100[k]) || 0) * grams / 100, k === 'kcal' ? 0 : 2); });
    return it;
  }
  /* Поиск продукта для записи дневника: по id -> по имени в базе -> по имени в «Моих продуктах». */
  function findProductFor(it) {
    if (!it) return null;
    return (it.productId && PRODUCT_BY_ID[it.productId]) ||
      (it.name && PRODUCT_BY_NAME[String(it.name).toLowerCase()]) ||
      (it.name && myProductFind(it.name)) || null;
  }
  /* Пояснение веса в дневнике: если у продукта есть вес «штуки» (например, хлебец 10 г),
   * показываем, во сколько штук выражается граммы — «20 г (≈ 2 шт)». */
  function pieceHint(it) {
    var p = findProductFor(it);
    if (!p || !(p.piece > 0)) return '';
    var g = C.num(it.grams, 0);
    if (g >= p.piece && g % p.piece === 0) return ' (≈ ' + Math.round(g / p.piece) + ' шт)';
    return '';
  }
  function renderFood() {
    var dateEl = $('#food-date'); if (dateEl && dateEl.value !== ui.foodDate) dateEl.value = ui.foodDate;
    var day = ui.foodDate, meals = state.meals.filter(function (m) { return C.dateKey(m.at) === day; }).sort(function (a, b) { return new Date(a.at) - new Date(b.at); });
    var diary = $('#food-diary');
    if (diary) {
      if (!meals.length) {
        diary.innerHTML = '<div class="empty">За ' + esc(C.fmtDateRu(day + 'T12:00:00')) + ' записей нет. Напишите в умном вводе «Съел 2 яйца и 200 г гречки» или добавьте продукт справа.</div>';
      } else {
        var html = '';
        C.MEAL_TYPES.forEach(function (type) {
          var list = meals.filter(function (m) { return m.mealType === type; });
          if (!list.length) return;
          var gk = list.reduce(function (a, m) { return a + (m.items || []).reduce(function (b, it) { return b + (it.kcal || 0); }, 0); }, 0);
          html += '<div class="diary-group"><div class="diary-group-title"><span>' + type + '</span><span>' + Math.round(gk) + ' ккал</span></div><div class="list">';
          list.forEach(function (m) {
            var items = m.items || [];
            var kcal = items.reduce(function (a, it) { return a + (it.kcal || 0); }, 0);
            var p = items.reduce(function (a, it) { return a + (it.p || 0); }, 0), f = items.reduce(function (a, it) { return a + (it.f || 0); }, 0), c = items.reduce(function (a, it) { return a + (it.c || 0); }, 0);
            var singleSame = items.length === 1 && items[0].name === m.title;
            var sub = esc(C.timeHM(m.at));
            if (singleSame) sub += ' · ' + C.fmtNum(items[0].grams, 0) + ' г' + pieceHint(items[0]) + ' ' + sourceBadge(itemSource(items[0], m));
            else if (items.length) sub += ' · ' + items.map(function (i) { return esc(i.name) + ' ' + C.fmtNum(i.grams, 0) + ' г' + pieceHint(i) + ' ' + sourceBadge(itemSource(i, m)); }).join(', ');
            else sub += ' · ' + C.fmtNum(0, 0) + ' г';
            html += '<div class="row row--clickable"><div class="row-main row-main--click" data-action="edit-meal" data-id="' + esc(m.id) + '" title="Нажмите, чтобы изменить КБЖУ (например, по этикетке)">';
            html += '<div class="row-title">' + esc(m.title || items.map(function (i) { return i.name; }).join(', ')) + (mealHasAi(m) ? '<span class="estimate-tag" title="Часть значений получена от ИИ и является оценкой">оценка ИИ</span>' : '') + '</div>';
            html += '<div class="row-sub">' + sub + '</div>';
            html += '<div class="kbju-chips"><span class="kbju-chip">' + Math.round(kcal) + ' ккал</span><span class="kbju-chip kbju-chip--p">Б ' + C.fmtNum(p, 1) + '</span><span class="kbju-chip kbju-chip--f">Ж ' + C.fmtNum(f, 1) + '</span><span class="kbju-chip kbju-chip--c">У ' + C.fmtNum(c, 1) + '</span></div>';
            html += '</div><button class="x-btn repeat-btn" type="button" data-action="repeat-meal" data-id="' + esc(m.id) + '" title="Повторить сегодня" aria-label="Повторить сегодня">↻</button><button class="x-btn edit-btn" type="button" data-action="edit-meal" data-id="' + esc(m.id) + '" title="Изменить КБЖУ" aria-label="Изменить КБЖУ">✎</button><button class="x-btn" type="button" data-action="del-meal" data-id="' + esc(m.id) + '" title="Удалить запись" aria-label="Удалить запись">✕</button></div>';
          });
          html += '</div></div>';
        });
        diary.innerHTML = html;
      }
    }
    var totals = C.sumMeals(state.meals, day), norms = C.calcNutrition(state.profile);
    var note = $('#norms-note');
    if (note) note.textContent = 'Цель: ' + norms.kcal + ' ккал · Б ' + norms.protein + ' · Ж ' + norms.fat + ' · У ' + norms.carbs + ' г';
    var nt = $('#nutrient-table');
    if (nt) {
      var h = '<div class="stat-grid">';
      [['Калории', String(Math.round(totals.kcal)), Math.round(totals.kcal), norms.kcal, 'ккал'], ['Белки', C.fmtNum(totals.p, 1), totals.p, norms.protein, 'г'], ['Жиры', C.fmtNum(totals.f, 1), totals.f, norms.fat, 'г'], ['Углеводы', C.fmtNum(totals.c, 1), totals.c, norms.carbs, 'г']].forEach(function (r) {
        var pct = r[3] > 0 ? r[2] / r[3] * 100 : 0;
        h += '<div class="stat-box' + (pct > 105 && r[0] === 'Калории' ? ' is-bad' : '') + '"><small>' + r[0] + '</small><b>' + r[1] + ' / ' + r[3] + ' ' + r[4] + ' · ' + Math.round(pct) + '%</b></div>';
      });
      h += '</div><div class="nutrient-section-title">Витамины, минералы и клетчатка</div>';
      C.MICRO_KEYS.forEach(function (k) {
        var meta = C.MICRO_META[k], val = totals[k] || 0, nrm = norms.norms[k] || 0, pct = nrm > 0 ? val / nrm * 100 : 0;
        h += '<div class="micro-row micro-row--wide"><span>' + esc(meta.label) + '</span>' + barHtml(pct, 'bar--micro' + microFull(pct), true) + '<span' + (pct >= 100 ? ' class="ok-mark"' : '') + '>' + microVal(k, val) + ' / ' + nrm + ' ' + esc(meta.unit) + (pct >= 100 ? ' ✓' : '') + '</span></div>';
      });
      nt.innerHTML = h;
    }
  }
  function addFoodFromForm(e) {
    e.preventDefault();
    var nameEl = $('#food-product'), gramsEl = $('#food-grams'), mealEl = $('#food-meal'), saveEl = $('#food-save-my');
    var typed = nameEl.value.trim(), grams = parseFloat(String(gramsEl.value).replace(',', '.'));
    if (!typed) { nameEl.focus(); return; }
    // Порядок поиска: «Мои продукты» (строгий приоритет) -> базовый справочник.
    var p = PARSER.matchProduct(typed, allProducts()) || PRODUCT_BY_NAME[typed.toLowerCase()];
    if (!p) { toast('Продукт не найден в справочнике. Начните вводить название и выберите из подсказок.', 'warn', 5000); nameEl.focus(); return; }
    if (!(grams > 0) || grams > 20000) { toast('Укажите вес в граммах (1–20000)', 'warn'); gramsEl.focus(); return; }
    var saveMy = !saveEl || saveEl.checked;
    // Нечёткое совпадение: «банановый торт» может подобраться к «Торт бисквитный».
    // Не сохраняем чужой продукт в «Мои продукты» без явного согласия.
    if (saveMy && PARSER.norm(p.name) !== PARSER.norm(typed)) {
      var fuzzyOk = window.confirm('Вы ввели «' + typed + '», подобрано из справочника: «' + p.name + '».\n\nOK — записать и сохранить «' + p.name + '» в «Мои продукты».\nОтмена — записать «' + p.name + '» без сохранения.');
      if (!fuzzyOk) { saveMy = false; }
    }
    var prod = p, savedMy = false;
    if (saveMy) {
      var sp = upsertMyProduct(p.name, p.per100, [typed]);
      if (sp) { prod = sp; savedMy = true; }
    }
    var at = ui.foodDate === todayKey() ? new Date().toISOString() : new Date(ui.foodDate + 'T12:00:00').toISOString();
    var item = scaleProduct(prod, grams);
    state.meals.push({ id: uid(), mealType: mealEl.value, at: at, title: prod.name, items: [item], estimate: false, source: 'manual' });
    nameEl.value = ''; gramsEl.value = '';
    save(); renderAll();
    toast('Добавлено: ' + prod.name + ' ' + grams + ' г · ' + Math.round(item.kcal) + ' ккал' + (savedMy ? ' · сохранено в «Мои продукты»' : ''), 'ok');
    nameEl.focus();
  }
  function delMeal(id) { removeItemWithUndo('meals', id, 'Запись удалена'); }
  /* Повтор приёма пищи в 1 клик: те же продукты добавляются в дневник сегодня. */
  function repeatMeal(id) {
    var m = null;
    for (var i = 0; i < state.meals.length; i++) if (state.meals[i].id === id) { m = state.meals[i]; break; }
    if (!m) return;
    var items = JSON.parse(JSON.stringify(m.items || []));
    var newId = uid();
    state.meals.push({ id: newId, mealType: m.mealType || guessMealType(new Date()), at: new Date().toISOString(), title: m.title || '', items: items, estimate: !!m.estimate, source: 'repeat' });
    if (ui.foodDate !== todayKey()) ui.foodDate = todayKey();
    save(); renderAll();
    var kcal = items.reduce(function (a, it) { return a + (it.kcal || 0); }, 0);
    var label = m.title || items.map(function (i) { return i.name; }).join(', ') || 'запись';
    toast('Повторено: ' + label + ' · ' + Math.round(kcal) + ' ккал', 'ok', 7000, { label: 'Отменить', fn: function () { removeItemWithUndo('meals', newId, 'Повтор отменён'); } });
  }
  /* Список «Моих продуктов» с возможностью удалить ошибочно сохранённый продукт. */
  function renderMyProducts() {
    var box = $('#my-products'); if (!box) return;
    var list = state.myProducts || [];
    if (!list.length) {
      box.innerHTML = '<div class="empty">Пока пусто. Продукты появятся здесь, если отметить «Сохранить в „Мои продукты“» или поправить КБЖУ записи в дневнике (нажмите на запись).</div>';
      return;
    }
    box.innerHTML = '<div class="list">' + list.map(function (p) {
      var per = p.per100 || {};
      var piece = p.piece > 0 ? ' · 1 шт ≈ ' + C.fmtNum(p.piece, 1) + ' г' : '';
      return '<div class="row"><div class="row-main"><div class="row-title">' + esc(p.name) + '</div>' +
        '<div class="row-sub">На 100 г: ' + Math.round(C.num(per.kcal, 0)) + ' ккал · Б ' + C.fmtNum(C.num(per.p, 0), 1) + ' · Ж ' + C.fmtNum(C.num(per.f, 0), 1) + ' · У ' + C.fmtNum(C.num(per.c, 0), 1) + piece + '</div></div>' +
        '<button class="x-btn" type="button" data-action="del-my-product" data-id="' + esc(p.id) + '" title="Удалить из «Моих продуктов»" aria-label="Удалить продукт ' + esc(p.name) + '">✕</button></div>';
    }).join('') + '</div>';
  }
  function delMyProduct(id) {
    state.myProducts = state.myProducts || [];
    var idx = -1; for (var i = 0; i < state.myProducts.length; i++) if (state.myProducts[i] && state.myProducts[i].id === id) { idx = i; break; }
    if (idx === -1) return;
    var removed = state.myProducts.splice(idx, 1)[0];
    save(); renderAll();
    toast('Удалено из «Моих продуктов»: ' + removed.name, '', 7000, { label: 'Вернуть', fn: function () {
      state.myProducts = state.myProducts || [];
      state.myProducts.splice(Math.min(idx, state.myProducts.length), 0, removed);
      save(); renderAll();
    } });
  }

  /* Редактирование записи дневника: КБЖУ за порцию (например, с этикетки).
   * Изменённые значения пересчитываются на 100 г и сохраняются в «Мои продукты»,
   * чтобы в следующий раз продукт считался по вашим цифрам (приоритет «Мой»). */
  function openMealEdit(id) {
    var m = state.meals.filter(function (x) { return x.id === id; })[0]; if (!m) return;
    var items = m.items || [];
    if (!items.length) { toast('В записи нет продуктов для редактирования', 'warn'); return; }
    lastModalFocus = document.activeElement;
    modalState = { type: 'meal-edit', id: id, orig: items.map(function (it) { return Object.assign({}, it); }) };
    var h = '<div class="modal-scroll">' +
      '<h3 id="modal-title">Изменить КБЖУ</h3>' +
      '<p class="muted">' + esc(m.title || '') + ' · ' + esc(C.timeHM(m.at)) + ' · ' + esc(m.mealType || '') + '</p>' +
      '<p class="note" style="margin-top:8px">Впишите значения за порцию (например, с этикетки) или измените вес — КБЖУ пересчитаются автоматически. Если поправить КБЖУ вручную, это значение останется как есть. Для штучных продуктов можно указать вес одной штуки — он сохранится в «Мои продукты». После сохранения КБЖУ на 100 г попадут в «Мои продукты» и будут использоваться в следующий раз.</p>' +
      '<div id="meal-edit-list">';
    items.forEach(function (it, idx) {
      var prod = findProductFor(it);
      var pieceVal = prod && prod.piece > 0 ? esc(C.round(prod.piece, 1)) : '';
      h += '<div class="meal-edit-item" data-idx="' + idx + '" data-old-grams="' + esc(C.round(C.num(it.grams, 100), 0)) + '">' +
        '<div class="meal-edit-head"><b>' + esc(it.name) + '</b>' + sourceBadge(itemSource(it, m)) + '</div>' +
        '<div class="form-grid meal-edit-grid">' +
        '<label>Вес, г<input type="number" min="1" max="20000" step="1" inputmode="numeric" data-me="grams" value="' + esc(C.round(C.num(it.grams, 100), 0)) + '"></label>' +
        '<label>Вес 1 шт, г<input type="number" min="0" max="20000" step="0.1" inputmode="decimal" data-me="piece" value="' + pieceVal + '" placeholder="не задан"></label>' +
        '<label>Ккал<input type="number" min="0" step="1" inputmode="decimal" data-me="kcal" value="' + esc(C.round(C.num(it.kcal, 0), 0)) + '"></label>' +
        '<label>Белки, г<input type="number" min="0" step="0.1" inputmode="decimal" data-me="p" value="' + esc(C.round(C.num(it.p, 0), 1)) + '"></label>' +
        '<label>Жиры, г<input type="number" min="0" step="0.1" inputmode="decimal" data-me="f" value="' + esc(C.round(C.num(it.f, 0), 1)) + '"></label>' +
        '<label>Углеводы, г<input type="number" min="0" step="0.1" inputmode="decimal" data-me="c" value="' + esc(C.round(C.num(it.c, 0), 1)) + '"></label>' +
        '</div></div>';
    });
    h += '</div></div><div class="modal-actions"><button class="btn" type="button" data-action="modal-close">Отмена</button><button class="primary-btn" type="button" data-action="meal-edit-save">Сохранить</button></div>';
    var card = $('#modal-card'); card.innerHTML = h;
    $('#modal').hidden = false;
    var first = card.querySelector('[data-me="grams"]'); if (first) { first.focus(); first.select(); }
  }
  /* Живой пересчёт КБЖУ при изменении веса в модалке: поля, которые пользователь
   * не правил вручную, пересчитываются пропорционально новому весу. */
  function onMealEditInput(e) {
    if (!modalState || modalState.type !== 'meal-edit' || !e.target || !e.target.getAttribute) return;
    var field = e.target.getAttribute('data-me'); if (!field) return;
    var box = e.target.closest ? e.target.closest('.meal-edit-item') : null; if (!box) return;
    if (!box._edited) box._edited = {};
    if (field === 'kcal' || field === 'p' || field === 'f' || field === 'c') {
      var raw = String(e.target.value).trim();
      var v = parseFloat(raw.replace(',', '.'));
      if (raw !== '' && isFinite(v) && v >= 0) box._edited[field] = v; else delete box._edited[field];
      return;
    }
    if (field !== 'grams') return;
    var idx = Number(box.getAttribute('data-idx'));
    var orig = modalState.orig && modalState.orig[idx]; if (!orig) return;
    var newGrams = parseFloat(String(e.target.value).trim().replace(',', '.'));
    if (!(newGrams > 0) || newGrams > 20000) return;
    var scaled = C.scalePortion(orig, newGrams, box._edited);
    ['kcal', 'p', 'f', 'c'].forEach(function (k) {
      if (box._edited[k] !== undefined) return;
      var el = box.querySelector('[data-me="' + k + '"]'); if (!el) return;
      el.value = C.round(C.num(scaled[k], 0), k === 'kcal' ? 0 : 1);
    });
  }
  function confirmMealEdit() {
    if (!modalState || modalState.type !== 'meal-edit') return;
    var m = state.meals.filter(function (x) { return x.id === modalState.id; })[0];
    if (!m) { closeModal(); return; }
    var list = $('#meal-edit-list');
    var rows = list ? list.querySelectorAll('.meal-edit-item') : [];
    var savedNames = [];
    Array.prototype.forEach.call(rows, function (box) {
      var idx = Number(box.getAttribute('data-idx'));
      var it = (m.items || [])[idx]; if (!it) return;
      var orig = (modalState.orig && modalState.orig[idx]) || it;
      var read = function (f) {
        var el = box.querySelector('[data-me="' + f + '"]');
        if (!el) return NaN;
        var s = String(el.value).trim().replace(',', '.');
        return s === '' ? NaN : parseFloat(s);
      };
      var oldGrams = C.num(orig.grams, 100) || 100;
      var before = PARSER.itemPer100(orig);
      var grams = read('grams');
      if (!(grams > 0) || grams > 20000) grams = oldGrams;
      grams = C.round(grams, 0);
      // Поля, которые пользователь изменил вручную (отличаются от пересчитанных по весу),
      // сохраняются как есть; остальные КБЖУ и микронутриенты масштабируются через C.scalePortion.
      var auto = C.scalePortion(orig, grams, null);
      var manuallyEdited = {};
      ['kcal', 'p', 'f', 'c'].forEach(function (k) {
        var v = read(k);
        if (!isFinite(v) || v < 0) return;
        var expected = C.num(auto[k], 0);
        if (Math.abs(v - expected) > (k === 'kcal' ? 0.51 : 0.11)) manuallyEdited[k] = v;
      });
      var updated = C.scalePortion(orig, grams, manuallyEdited);
      it.grams = grams;
      C.SUM_KEYS.forEach(function (k) { it[k] = C.round(C.num(updated[k], 0), k === 'kcal' ? 0 : 2); });
      var after = PARSER.itemPer100(it);
      var differs = C.SUM_KEYS.some(function (k) { return Math.abs(C.num(before[k], 0) - C.num(after[k], 0)) > 0.005; });
      var pieceVal = read('piece');
      var pieceChanged = isFinite(pieceVal) && pieceVal > 0;
      if (differs || pieceChanged) {
        var prod = upsertMyProduct(it.name, after, null, pieceChanged ? pieceVal : 0);
        it.source = 'my';
        if (prod) it.productId = prod.id;
        savedNames.push(it.name);
      } else if (!it.source) {
        it.source = itemSource(it, m);
      }
    });
    if ((m.items || []).length === 1 && m.items[0]) m.title = m.items[0].name || m.title;
    m.estimate = mealHasAi(m);
    closeModal(); save(); renderAll();
    if (savedNames.length) toast('Сохранено · обновлено в «Моих продуктах»: ' + savedNames.join(', '), 'ok', 5000);
    else toast('Изменения сохранены', 'ok');
  }

  /* ================= Финансы ================= */
  function renderFinance() {
    var mEl = $('#fin-month'); if (mEl && mEl.value !== ui.finMonth) mEl.value = ui.finMonth;
    var s = C.monthStats(state.expenses, state.profile, ui.finMonth);
    var hasBudget = s.budget > 0;
    var sum = $('#fin-summary');
    if (sum) {
      var h = '<div class="stat-grid">';
      h += '<div class="stat-box"><small>Потрачено за месяц</small><b>' + C.fmtBYN(s.spent) + '</b></div>';
      h += '<div class="stat-box"><small>Бюджет месяца</small><b>' + (hasBudget ? C.fmtBYN(s.budget) : 'не задан') + '</b></div>';
      if (hasBudget) {
        h += '<div class="stat-box ' + (s.left >= 0 ? 'is-good' : 'is-bad') + '"><small>' + (s.left >= 0 ? 'Осталось' : 'Перерасход') + '</small><b>' + C.fmtBYN(Math.abs(s.left)) + '</b></div>';
        h += '<div class="stat-box"><small>Безопасно тратить в день</small><b>' + (s.daysLeft > 0 ? C.fmtBYN(s.safePerDay) : '—') + '</b></div>';
        h += '<div class="stat-box"><small>Средний расход в день</small><b>' + C.fmtBYN(s.avgPerDay) + '</b></div>';
        h += '<div class="stat-box ' + (s.forecast <= s.budget ? 'is-good' : 'is-bad') + '"><small>Прогноз к концу месяца</small><b>' + C.fmtBYN(s.forecast) + '</b></div>';
      } else {
        h += '<div class="stat-box"><small>Средний расход в день</small><b>' + C.fmtBYN(s.avgPerDay) + '</b></div>';
        h += '<div class="stat-box"><small>Операций за месяц</small><b>' + s.count + '</b></div>';
      }
      h += '</div>';
      if (hasBudget) {
        h += barHtml(s.spent / s.budget * 100, 'bar--budget');
        if (s.spent > s.budget) h += '<div class="fin-note fin-note--warn">Бюджет месяца превышен на ' + C.fmtBYN(s.spent - s.budget) + '. Посмотрите категории с наибольшими тратами.</div>';
        else if (s.forecast <= s.budget) h += '<div class="fin-note">При текущем темпе экономия к бюджету составит ~' + C.fmtBYN(s.budget - s.forecast) + '. Так держать!</div>';
        else h += '<div class="fin-note fin-note--warn">При текущем темпе расходы превысят бюджет на ~' + C.fmtBYN(s.forecast - s.budget) + '. Ориентир: до ' + C.fmtBYN(s.safePerDay) + ' в день.</div>';
      } else {
        h += '<div class="fin-note">Укажите месячный бюджет в настройках — покажем остаток, прогноз и безопасную сумму на день. <button class="link-btn" type="button" data-action="goto" data-tab="settings">К настройкам</button></div>';
      }
      sum.innerHTML = h;
    }
    var fillBars = function (arr, total) {
      if (!arr.length) return '<div class="empty">Пока нет расходов за этот месяц</div>';
      var max = arr[0].kop || 1;
      return arr.map(function (x) {
        var pct = total > 0 ? Math.round(x.kop / total * 100) : 0;
        return '<div class="cat-row"><span title="' + esc(x.name) + '">' + esc(x.name) + '</span>' + barHtml(x.kop / max * 100, '', true) + '<b>' + C.fmtBYN(x.kop) + ' <span class="muted">' + pct + '%</span></b></div>';
      }).join('');
    };
    var cats = $('#fin-cats'); if (cats) cats.innerHTML = fillBars(s.byCategory, s.spent);
    var catsTotal = $('#fin-cats-total'); if (catsTotal) catsTotal.textContent = s.count ? 'всего ' + C.fmtBYN(s.spent) : '';
    var stores = $('#fin-stores'); if (stores) stores.innerHTML = fillBars(s.byStore, s.spent);

    var list = $('#fin-list');
    if (list) {
      var rows = s.list.slice(0, 25);
      list.innerHTML = rows.length ? rows.map(function (e) {
        return '<div class="row"><div class="row-main"><div class="row-title">' + esc(e.note || e.category || 'Расход') + '</div><div class="row-sub">' + esc(e.category || 'Другое') + ' · ' + esc(e.store || 'Другой') + ' · ' + esc(C.fmtDateTimeRu(e.at)) + (e.source === 'ai' ? ' · ИИ' : '') + '</div></div><span class="row-amount">−' + C.fmtBYN(e.amountKop) + '</span><button class="x-btn" type="button" data-action="del-expense" data-id="' + esc(e.id) + '" title="Удалить расход" aria-label="Удалить расход">✕</button></div>';
      }).join('') : '<div class="empty">В этом месяце ещё нет расходов. Напишите: «Купил молоко в Евроопте за 2.50» или добавьте вручную.</div>';
    }
    var fc = $('#fin-count'); if (fc) fc.textContent = s.count ? s.count + ' операций' : '';
  }
  function addExpenseFromForm(e) {
    e.preventDefault();
    var amtEl = $('#exp-amount'), titleEl = $('#exp-title'), catEl = $('#exp-category'), storeEl = $('#exp-store'), dateEl = $('#exp-date');
    var kop = C.toKop(amtEl.value);
    if (!(kop > 0)) { toast('Укажите сумму расхода больше нуля', 'warn'); amtEl.focus(); return; }
    var title = titleEl.value.trim(), cat = catEl.value, store = storeEl.value;
    var atIso = new Date().toISOString();
    var dVal = dateEl ? String(dateEl.value || '') : '';
    if (/^\d{4}-\d{2}-\d{2}$/.test(dVal) && dVal !== todayKey()) {
      var dp = dVal.split('-').map(Number), now = new Date();
      var d = new Date(dp[0], dp[1] - 1, dp[2], now.getHours(), now.getMinutes(), now.getSeconds());
      if (!isNaN(d.getTime()) && d.getFullYear() === dp[0] && d.getMonth() === dp[1] - 1 && d.getDate() === dp[2]) atIso = d.toISOString();
    }
    state.expenses.push({ id: uid(), amountKop: kop, store: store, category: cat, note: title || cat, at: atIso, source: 'manual' });
    if (title) recordPrice(title, store, kop);
    amtEl.value = ''; titleEl.value = ''; if (dateEl) dateEl.value = '';
    save(); renderAll(); toast('Расход ' + C.fmtBYN(kop) + ' записан' + (dVal && dVal !== todayKey() ? ' за ' + C.fmtDateRu(atIso) : ''), 'ok');
  }
  function delExpense(id) { removeItemWithUndo('expenses', id, 'Расход удалён'); }

  /* ================= Настройки ================= */
  function pad2(n) { return (n < 10 ? '0' : '') + n; }
  function toLocalInput(iso) {
    if (!iso) return '';
    var d = new Date(iso); if (isNaN(d.getTime())) return '';
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + 'T' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }
  function numOr(v, d) { var n = parseFloat(String(v === null || v === undefined ? '' : v).replace(',', '.')); return isFinite(n) ? n : d; }
  function readProfileForm() {
    var v = function (id) { var el = $('#' + id); return el ? el.value : ''; };
    return {
      name: v('pf-name').trim().slice(0, 40),
      sex: v('pf-sex') === 'female' ? 'female' : 'male',
      age: numOr(v('pf-age'), 30), height: numOr(v('pf-height'), 170), weight: numOr(v('pf-weight'), 70),
      activity: parseFloat(v('pf-activity')) || 1.55,
      goal: v('pf-goal') || 'maintain', special: v('pf-special') || 'none',
      monthlyBudget: v('pf-monthly').trim().replace(',', '.'), dailyBudget: v('pf-daily').trim().replace(',', '.')
    };
  }
  function fillSettingsForm() {
    var p = state.profile, s = state.settings;
    var set = function (id, val) { var el = $('#' + id); if (el) el.value = val === null || val === undefined ? '' : val; };
    set('pf-name', p.name); set('pf-sex', p.sex === 'female' ? 'female' : 'male'); set('pf-age', p.age); set('pf-height', p.height);
    set('pf-weight', p.weight); set('pf-activity', String(p.activity || 1.55)); set('pf-goal', p.goal || 'maintain'); set('pf-special', p.special || 'none');
    set('pf-monthly', p.monthlyBudget); set('pf-daily', p.dailyBudget);
    set('pf-backend', s.backendUrl || ''); set('pf-token', s.apiToken || '');
    var ai = $('#pf-ai'); if (ai) ai.checked = !!s.aiEnabled;
    renderSettingsPreview();
  }
  function renderSettingsPreview() {
    var p = readProfileForm(), n = C.calcNutrition(p);
    var wbox = $('#profile-warnings');
    if (wbox) {
      if (n.warnings.length) { wbox.hidden = false; wbox.innerHTML = n.warnings.map(function (w) { return '<div class="warning-item">⚠ ' + esc(w) + '</div>'; }).join(''); }
      else { wbox.hidden = true; wbox.innerHTML = ''; }
    }
    var box = $('#profile-preview'); if (!box) return;
    var pill = function (label, val, cls) { return '<div class="norm-pill' + (cls ? ' ' + cls : '') + '"><small>' + esc(label) + '</small><b>' + esc(val) + '</b></div>'; };
    var bmiTxt = n.bmi < 18.5 ? 'недостаток массы' : n.bmi < 25 ? 'норма' : n.bmi < 30 ? 'избыток' : 'ожирение';
    var h = pill('Калории в день', n.kcal + ' ккал', 'norm-pill--kcal') + pill('Белки', n.protein + ' г') + pill('Жиры', n.fat + ' г') + pill('Углеводы', n.carbs + ' г');
    h += pill('Обмен (BMR)', n.bmr + ' ккал') + pill('С учётом активности', n.tdee + ' ккал');
    h += pill('ИМТ', C.fmtNum(n.bmi, 1) + ' · ' + bmiTxt) + pill('Вода (ориентир)', n.water + ' мл');
    var mb = C.monthBudgetKop(p), now = new Date(), dim = C.daysInMonth(C.monthKey(now));
    h += pill('Бюджет в день', mb > 0 ? C.fmtBYN(C.dailyBudgetKop(p, now)) + ' (месяц / ' + dim + ' дн.)' : 'не задан');
    box.innerHTML = h;
  }
  function saveProfile() {
    var p = readProfileForm();
    if (!(p.age >= 14 && p.age <= 100)) { toast('Возраст: от 14 до 100 лет', 'warn'); $('#pf-age').focus(); return; }
    if (!(p.height >= 120 && p.height <= 230)) { toast('Рост: от 120 до 230 см', 'warn'); $('#pf-height').focus(); return; }
    if (!(p.weight >= 30 && p.weight <= 300)) { toast('Вес: от 30 до 300 кг', 'warn'); $('#pf-weight').focus(); return; }
    for (var k = 0; k < 2; k++) {
      var id = k === 0 ? 'pf-monthly' : 'pf-daily', v = k === 0 ? p.monthlyBudget : p.dailyBudget;
      if (v !== '' && (!isFinite(parseFloat(v)) || parseFloat(v) < 0)) { toast('Бюджет должен быть неотрицательным числом', 'warn'); $('#' + id).focus(); return; }
    }
    var url = $('#pf-backend').value.trim().replace(/\/+$/, '');
    if (url && !/^https?:\/\//i.test(url)) { toast('URL бэкенда должен начинаться с http:// или https://', 'warn'); $('#pf-backend').focus(); return; }
    if (url && isMixedContentUrl(url)) { toast('Страница открыта по HTTPS — браузер заблокирует HTTP-адрес бэкенда. Укажите https:// (или откройте приложение по http:// для локального сервера)', 'warn', 6000); $('#pf-backend').focus(); return; }
    state.profile = Object.assign({}, state.profile, p);
    state.settings.backendUrl = url;
    state.settings.aiEnabled = !!$('#pf-ai').checked;
    state.settings.apiToken = $('#pf-token').value.trim();
    state.settings.tokenMigrated = 1;
    pending = null; renderPreview();
    save(); fillSettingsForm(); renderAll(); refreshAiStatus();
    toast('Настройки сохранены, нормы пересчитаны', 'ok');
  }

  /* ================= Данные: экспорт, импорт, демо, сброс ================= */
  var BACKUP_KEY = 'smartlife_by_backup';
  function stateForExport() {
    // Токены, личные адреса серверов и курсор синхронизации в файл не попадают:
    // экспорт можно безопасно пересылать и хранить в облаке.
    // Rev/отпечатки сбрасываем: после импорта на новом устройстве будет полный снимок с сервера.
    var copy = JSON.parse(JSON.stringify(state));
    if (copy && copy.settings) { copy.settings.apiToken = ''; copy.settings.backendUrl = AI_BACKEND_URL; copy.settings.tokenMigrated = 1; }
    if (copy && copy.sync) {
      copy.sync.url = ''; copy.sync.userId = 0;
      copy.sync.token = ''; copy.sync.rev = 0; copy.sync.profileRev = 0;
      copy.sync.fp = {}; copy.sync.profileHash = ''; copy.sync.lastSyncAt = '';
    }
    return copy;
  }
  function exportData() {
    var payload = { app: 'smartlife-by', version: 1, exportedAt: new Date().toISOString(), state: stateForExport() };
    var blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    var a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = 'smartlife-by-' + todayKey() + '.json';
    document.body.appendChild(a); a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); if (a.parentNode) a.parentNode.removeChild(a); }, 800);
    state.settings.lastExportAt = new Date().toISOString();
    save(); renderDashboard();
    toast('Файл экспорта скачан: smartlife-by-' + todayKey() + '.json (токен API не включён)', 'ok', 5500);
  }
  function saveBackup(reason) {
    try { localStorage.setItem(BACKUP_KEY, JSON.stringify({ savedAt: new Date().toISOString(), reason: reason || '', state: state })); return true; }
    catch (e) { return false; }
  }
  function restoreBackup() {
    var raw = null;
    try { raw = localStorage.getItem(BACKUP_KEY); } catch (e) { raw = null; }
    if (!raw) { toast('Резервная копия пока не создавалась: она сохраняется автоматически перед импортом и удалением данных', 'warn', 5500); return; }
    try {
      var b = JSON.parse(raw), s = b && b.state ? b.state : b;
      if (!window.confirm('Восстановить данные из резервной копии' + (b && b.savedAt ? ' от ' + C.fmtDateTimeRu(b.savedAt) : '') + '?\n\nТекущие данные будут заменены.')) return;
      state = sanitizeLoaded(s); pending = null;
      save(); fillSettingsForm(); renderPreview(); renderAll(); refreshAiStatus();
      toast('Данные восстановлены из резервной копии', 'ok');
    } catch (e) { toast('Не удалось восстановить резервную копию', 'err'); }
  }
  var MAX_IMPORT_ITEMS = 20000;
  var MAX_IMPORT_BYTES = 5 * 1024 * 1024;
  function sanitizeLoaded(s) {
    if (!s || typeof s !== 'object') throw new Error('bad');
    if (!s.profile && !s.settings && !Array.isArray(s.tasks)) throw new Error('bad');
    var base = freshState();
    base.profile = Object.assign(base.profile, s.profile || {});
    // Импорт/восстановление не меняет настройки этого устройства: адрес бэкенда, токен API
    // и переключатель ИИ остаются текущими (токены из файла не подставляем).
    var cur = (state && state.settings) || {};
    base.settings = Object.assign({}, base.settings, {
      backendUrl: cur.backendUrl !== undefined ? cur.backendUrl : base.settings.backendUrl,
      apiToken: cur.apiToken || '',
      aiEnabled: cur.aiEnabled !== undefined ? !!cur.aiEnabled : base.settings.aiEnabled,
      tokenMigrated: 1,
      lastExportAt: (s.settings && typeof s.settings.lastExportAt === 'string') ? s.settings.lastExportAt : ''
    });
    if (s.sync && typeof s.sync === 'object') base.sync = Object.assign(base.sync, s.sync);
    // Привязку этого устройства импорт не меняет: адрес и токен синхронизации остаются
    // текущими, а курсор сбрасывается — данные из файла сверятся с сервером заново.
    if (state && state.sync && state.sync.url) {
      base.sync.url = state.sync.url;
      base.sync.token = state.sync.token || '';
    }
    base.sync.rev = 0; base.sync.profileRev = 0; base.sync.fp = {}; base.sync.profileHash = ''; base.sync.lastSyncAt = '';
    ['tasks', 'shopping', 'meals', 'expenses', 'weights', 'priceHistory', 'myProducts'].forEach(function (k) {
      if (Array.isArray(s[k])) {
        base[k] = s[k].filter(function (x) { return x && typeof x === 'object'; }).slice(0, MAX_IMPORT_ITEMS)
          .map(function (x) { return x.id ? x : Object.assign({ id: uid() }, x); });
      }
    });
    (base.myProducts || []).forEach(function (p) { p.source = 'my'; if (!p.per100 || typeof p.per100 !== 'object') p.per100 = {}; if (!Array.isArray(p.aliases)) p.aliases = [PARSER.norm(p.name)]; });
    return base;
  }
  function importData(file) {
    if (file && file.size > MAX_IMPORT_BYTES) { toast('Файл слишком большой для импорта (максимум 5 МБ)', 'err', 5500); return; }
    var reader = new FileReader();
    reader.onload = function () {
      try {
        var parsed = JSON.parse(String(reader.result));
        var s = parsed && parsed.state ? parsed.state : parsed;
        var next = sanitizeLoaded(s);
        // Импорт заменяет состояние целиком: сначала показываем, что придёт и что было,
        // и сохраняем резервную копию текущих данных.
        if (hasAnyData(state)) {
          var ok = window.confirm('Импорт заменит текущие данные.\n\nСейчас: ' + dataCounts(state) +
            '.\nВ файле: ' + dataCounts(next) + '.\n\nПродолжить? Перед заменой текущие данные сохранятся в резервную копию (её можно вернуть кнопкой «Восстановить копию»).');
          if (!ok) return;
        }
        if (!saveBackup('перед импортом')) toast('Не удалось сохранить резервную копию (хранилище переполнено) — импорт продолжен', 'warn', 5000);
        state = next;
        pending = null;
        save(); fillSettingsForm(); renderPreview(); renderAll(); refreshAiStatus();
        toast('Импорт готов: ' + dataCounts(state), 'ok', 6000);
      } catch (e) {
        toast('Не удалось прочитать файл: это не экспорт SmartLife BY', 'err', 5500);
      } finally {
        var f = $('#import-file'); if (f) f.value = '';
      }
    };
    reader.onerror = function () { toast('Ошибка чтения файла', 'err'); };
    reader.readAsText(file);
  }
  function resetAll() {
    if (!hasAnyData(state)) { toast('Данных для удаления нет', ''); return; }
    if (!window.confirm('Удалить ВСЕ данные?\n\nДела, покупки, дневник питания, расходы, вес и настройки будут стёрты. Перед удалением сохраним резервную копию — её можно вернуть кнопкой «Восстановить копию» или выгрузить JSON.')) return;
    var prev = state;
    saveBackup('перед удалением');
    state = freshState(); pending = null; save();
    fillSettingsForm(); renderPreview(); renderAll(); refreshAiStatus();
    toast('Все данные удалены · резервная копия сохранена', '', 8000, { label: 'Вернуть', fn: function () {
      state = prev; pending = null; save(); fillSettingsForm(); renderPreview(); renderAll(); refreshAiStatus();
      toast('Данные восстановлены', 'ok');
    } });
  }
  function loadDemo() {
    var hasData = state.tasks.length || state.shopping.length || state.meals.length || state.expenses.length;
    if (hasData && !window.confirm('Добавить демо-записи к текущим данным?')) return;
    var now = new Date(), tk = todayKey();
    function at(h, m) { return new Date(now.getFullYear(), now.getMonth(), now.getDate(), h, m, 0, 0).toISOString(); }
    function daysAgo(n, h, m) { var d = new Date(now.getFullYear(), now.getMonth(), now.getDate() - n, h || 12, m || 0, 0, 0); return d.toISOString(); }
    var tomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1, 10, 0, 0, 0).toISOString();
    var tomorrowEve = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1, 19, 30, 0, 0).toISOString();
    state.tasks.push(
      { id: uid(), title: 'Оплатить интернет до 10 числа', done: false, reminderAt: tomorrow, createdAt: now.toISOString(), source: 'demo' },
      { id: uid(), title: 'Позвонить маме вечером', done: false, reminderAt: tomorrowEve, createdAt: now.toISOString(), source: 'demo' },
      { id: uid(), title: 'Записаться к стоматологу', done: false, reminderAt: null, createdAt: now.toISOString(), source: 'demo' },
      { id: uid(), title: 'Выпить витамин D', done: true, reminderAt: null, doneAt: now.toISOString(), createdAt: now.toISOString(), source: 'demo' }
    );
    var shopDemo = [
      { title: 'Молоко 2,5%', qty: 2, unit: 'л', store: 'Евроопт', estKop: 440 },
      { title: 'Хлеб «Нарочанский»', qty: 1, unit: 'шт', store: 'Копеечка', estKop: 175 },
      { title: 'Яйца С1', qty: 10, unit: 'шт', store: 'Евроопт', estKop: 369 },
      { title: 'Гречка', qty: 1, unit: 'упак', store: 'Евроопт', estKop: 299 },
      { title: 'Сыр «Пошехонский»', qty: 1, unit: 'упак', store: 'Санта', estKop: 0 }
    ];
    shopDemo.forEach(function (it) { state.shopping.push(Object.assign({ id: uid(), createdAt: now.toISOString() }, it)); recordPrice(it.title, it.store, it.estKop); });
    state.expenses.push(
      { id: uid(), amountKop: 2345, store: 'Евроопт', category: 'Продукты', note: 'Продукты на неделю', at: at(10, 20), source: 'demo' },
      { id: uid(), amountKop: 680, store: 'Копеечка', category: 'Продукты', note: 'Хлеб и молоко', at: at(11, 5), source: 'demo' },
      { id: uid(), amountKop: 950, store: 'Другой', category: 'Кафе и доставка', note: 'Обед в кафе', at: at(13, 40), source: 'demo' },
      { id: uid(), amountKop: 1500, store: 'Другой', category: 'Транспорт', note: 'Такси', at: at(9, 5), source: 'demo' },
      { id: uid(), amountKop: 1290, store: 'Другой', category: 'Здоровье и аптека', note: 'Аптека', at: daysAgo(2, 18, 10), source: 'demo' }
    );
    var mealPlan = [
      ['На завтрак съел овсянку 250 г', 'Завтрак', at(8, 30)],
      ['Съел 150 г куриной грудки и 200 г риса', 'Обед', at(13, 15)],
      ['Выпил кофе с молоком', 'Перекус', at(15, 30)],
      ['Съел 2 яйца и 200 г гречки', 'Ужин', at(18, 45)]
    ];
    mealPlan.forEach(function (mp) {
      var r = PARSER.parseText(mp[0], new Date(mp[2]));
      if (r && r.type === 'food' && r.items && r.items.length) {
        state.meals.push({ id: uid(), mealType: mp[1], at: mp[2], title: r.title, items: r.items, estimate: false, source: 'demo' });
      }
    });
    // Демо-вес добавляем в график, но НЕ подменяем текущий вес профиля и бюджет пользователя
    state.weights.push({ at: daysAgo(10, 8, 0), kg: 81.2 }, { at: daysAgo(5, 8, 0), kg: 80.8 }, { at: daysAgo(1, 8, 0), kg: 80.4 });
    if (!String(state.profile.monthlyBudget || '').trim()) state.profile.monthlyBudget = '1800';
    ui.foodDate = tk; ui.finMonth = C.monthKey(now);
    save(); fillSettingsForm(); renderAll(); switchTab('today');
    toast('Демо-данные загружены: посмотрите дашборд, вкладки и настройки', 'ok', 5500);
  }

  /* ================= Умный ввод, ИИ и подтверждение ================= */
  var smartBusy = false;
  function localIso(d) {
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + 'T' + pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }
  function backendBase() { return String(state.settings.backendUrl || '').trim().replace(/\/+$/, ''); }
  /* Браузер блокирует запросы со страницы HTTPS к http://-адресам (mixed content). */
  function isMixedContentUrl(url) {
    try { return location.protocol === 'https:' && /^http:\/\//i.test(String(url || '').trim()); }
    catch (e) { return false; }
  }
  function authHeaders(extra) {
    var h = extra || {};
    if (state.settings.apiToken) h.Authorization = 'Bearer ' + state.settings.apiToken;
    return h;
  }
  /* Публичный ИИ-бэкенд без токена в настройках недоступен (общий токен из кода убран):
   * не дёргаем его вхолостую и честно говорим, что нужен личный токен API. */
  function needsToken(base) { return base === AI_BACKEND_URL && !state.settings.apiToken; }
  function aiUsable() {
    var base = backendBase();
    return !!state.settings.aiEnabled && !!base && !isMixedContentUrl(base) && !needsToken(base);
  }
  function typeLabel(t) { return { task: 'Дело / напоминание', shopping: 'Список покупок', food: 'Питание', expense: 'Расход' }[t] || t; }
  function guessMealType(d) { var h = new Date(d).getHours(); return h < 11 ? 'Завтрак' : h < 16 ? 'Обед' : h < 22 ? 'Ужин' : 'Перекус'; }

  function refreshAiStatus() {
    var el = $('#ai-status'); if (!el) return;
    var txt = el.querySelector('span');
    var set = function (cls, text, title) { el.className = 'status ' + cls; if (txt) txt.textContent = text; el.title = title || text; };
    var base = backendBase();
    if (!state.settings.aiEnabled) { set('status--local', 'Локальный разбор', 'ИИ-разбор выключен в настройках — фразы разбираются встроенным парсером'); return; }
    if (!base) { set('status--local', 'Локальный разбор', 'URL ИИ-бэкенда не задан — используется встроенный парсер'); return; }
    if (isMixedContentUrl(base)) { set('status--warn', 'ИИ недоступен (HTTP на HTTPS)', 'Страница открыта по HTTPS — браузер блокирует HTTP-адрес бэкенда ' + base + '. Укажите https:// в настройках.'); return; }
    if (needsToken(base)) { set('status--warn', 'ИИ: нужен токен API', 'Публичный ИИ-бэкенд требует токен доступа: вставьте его в Настройках в поле «Токен API». Пока фразы разбираются встроенным парсером.'); return; }
    set('status--local', 'Проверка ИИ…', 'Проверяем доступность ' + base);
    var ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    var timer = setTimeout(function () { if (ctrl) ctrl.abort(); }, 4000);
    var opts = { method: 'GET', headers: authHeaders() }; if (ctrl) opts.signal = ctrl.signal;
    fetch(base + '/health', opts).then(function (r) { return r.json(); }).then(function (j) {
      clearTimeout(timer);
      if (j && j.ok && j.ai_configured) set('status--ai', 'ИИ: ' + (j.model || 'подключён'), 'ИИ-бэкенд доступен. Модель: ' + (j.model || 'не указана'));
      else if (j && j.ok) set('status--warn', 'ИИ не настроен', 'Бэкенд работает, но в backend/.env не задана модель (AI_MODEL). Пока используется локальный разбор.');
      else set('status--local', 'Локальный разбор', 'Неожиданный ответ ' + base + '/health');
    }).catch(function () {
      clearTimeout(timer);
      set('status--local', 'Локальный разбор', 'ИИ-бэкенд ' + base + ' недоступен — фразы разбираются встроенным парсером');
    });
  }
  function callBackend(text, now) {
    var base = backendBase();
    if (!base) return Promise.reject(new Error('URL бэкенда не задан'));
    if (isMixedContentUrl(base)) return Promise.reject(new Error('mixed content: HTTPS-страница не может обращаться к HTTP-бэкенду'));
    var ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    var timer = setTimeout(function () { if (ctrl) ctrl.abort(); }, 16000);
    var opts = { method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }), body: JSON.stringify({ text: text, now: localIso(now) }) };
    if (ctrl) opts.signal = ctrl.signal;
    return fetch(base + '/parse', opts).then(function (r) {
      return r.text().then(function (t) { var j = null; try { j = JSON.parse(t); } catch (e) { j = null; } return { status: r.status, body: j }; });
    }).then(function (res) { clearTimeout(timer); return res; }, function (err) { clearTimeout(timer); throw err; });
  }
  function backendReason(resp) {
    if (!resp) return 'нет ответа';
    var b = resp.body || {};
    if (resp.status === 401) return 'неверный токен API';
    if (resp.status === 429) return 'слишком много запросов';
    if (b.error === 'ai_not_configured') return 'ИИ не настроен на сервере';
    if (resp.status === 404) return 'эндпоинт /parse не найден';
    if (resp.status >= 500) return 'ошибка сервера ' + resp.status;
    return 'код ' + resp.status;
  }
  function normalizeAiFood(d) {
    if (!d || d.type !== 'food') return d;
    var its = (d.items || []).filter(function (i) { return i && i.name && i.grams > 0; });
    if (!its.length && (d.calories > 0 || d.protein > 0 || d.fat > 0 || d.carbs > 0)) {
      var g = d.weight_grams > 0 ? d.weight_grams : 100, v = d.vitamins || {};
      its = [{ productId: null, name: d.title || 'Приём пищи', grams: g, kcal: d.calories || 0, p: d.protein || 0, f: d.fat || 0, c: d.carbs || 0, fib: 0, C: v.C || 0, D: v.D || 0, B12: v.B12 || 0, Fe: v.Fe || v.iron || 0, source: 'ai' }];
    }
    d.items = its;
    if (!d.title && its.length) d.title = its.map(function (i) { return i.name; }).join(', ');
    return d;
  }
  function sumFoodItems(items) {
    var tot = { weight_grams: 0, calories: 0, protein: 0, fat: 0, carbs: 0, vitamins: { C: 0, D: 0, B12: 0, iron: 0 } };
    (items || []).forEach(function (it) {
      tot.weight_grams += C.num(it.grams, 0); tot.calories += C.num(it.kcal, 0);
      tot.protein += C.num(it.p, 0); tot.fat += C.num(it.f, 0); tot.carbs += C.num(it.c, 0);
      tot.vitamins.C += C.num(it.C, 0); tot.vitamins.D += C.num(it.D, 0); tot.vitamins.B12 += C.num(it.B12, 0); tot.vitamins.iron += C.num(it.Fe, 0);
    });
    tot.weight_grams = Math.round(tot.weight_grams); tot.calories = Math.round(tot.calories);
    tot.protein = C.round(tot.protein, 1); tot.fat = C.round(tot.fat, 1); tot.carbs = C.round(tot.carbs, 1);
    tot.vitamins = { C: C.round(tot.vitamins.C, 1), D: C.round(tot.vitamins.D, 2), B12: C.round(tot.vitamins.B12, 2), iron: C.round(tot.vitamins.iron, 1) };
    return tot;
  }
  /* Иерархия для food-черновика: «Мои продукты» -> базовый справочник -> оценка ИИ.
   * Позиции, найденные в каталоге, получают точные КБЖУ справочника; оценка ИИ остаётся
   * только для сложных/отсутствующих блюд (source='ai'). Итоги пересчитываются из items. */
  function resolvePreviewFood(d) {
    if (!d || d.type !== 'food') return d;
    var items = PARSER.resolveFoodItems(d.items || [], allProducts());
    d.items = items;
    var tot = sumFoodItems(items);
    d.weight_grams = tot.weight_grams; d.calories = tot.calories; d.protein = tot.protein;
    d.fat = tot.fat; d.carbs = tot.carbs; d.vitamins = tot.vitamins;
    d.has_ai_estimate = items.some(function (i) { return i.source === 'ai'; });
    if (!d.title && items.length) d.title = items.map(function (i) { return i.name; }).join(', ');
    return d;
  }

  function renderPreview() {
    var box = $('#preview'); if (!box) return;
    if (!pending) { box.hidden = true; box.innerHTML = ''; return; }
    var d = pending.data, src = pending.source, h = '<div class="preview-head">';
    h += '<b>Проверьте перед записью · ' + esc(typeLabel(d.type)) + '</b>';
    h += '<span class="preview-source' + (src === 'ai' ? ' preview-source--ai' : '') + '">' + (src === 'ai' ? 'ИИ' + (pending.model ? ': ' + esc(pending.model) : '') : 'Локальный разбор') + '</span></div>';
    var canConfirm = true;

    if (d.type === 'task') {
      h += '<div class="inline-form" style="margin-top:0">';
      h += '<input type="text" data-pfield="title" maxlength="160" value="' + esc(d.title) + '" placeholder="Название дела" aria-label="Название дела" style="flex:2 1 220px">';
      h += '<input type="datetime-local" data-pfield="reminder" value="' + esc(toLocalInput(d.reminder_time)) + '" aria-label="Время напоминания" style="flex:0 1 200px">';
      h += '</div><div class="preview-rows">';
      h += '<div><span>Напоминание</span><span>' + (d.reminder_time ? esc(C.fmtDateTimeRu(d.reminder_time)) : 'без времени') + '</span></div>';
      if (d.store) h += '<div><span>Магазин</span><span>' + esc(d.store) + '</span></div>';
      h += '</div>';
      if (d._reminderDefault) h += '<div class="preview-warn">Время напоминания не распознано — выберите дату и время выше, иначе дело запишется без напоминания.</div>';
      if (d.reminder_time && new Date(d.reminder_time).getTime() <= Date.now()) h += '<div class="preview-warn">Указанное время уже прошло — напоминание сработает сразу после подтверждения. Поправьте время, если нужно.</div>';
    } else if (d.type === 'expense') {
      h += '<div class="form-grid" style="grid-template-columns:repeat(auto-fit,minmax(150px,1fr));margin-top:8px">';
      h += '<label>Сумма, BYN<input type="number" inputmode="decimal" min="0" step="0.01" data-pfield="amount" value="' + (d.amount_byn != null ? esc(C.kopToInput(C.toKop(d.amount_byn))) : '') + '" placeholder="0,00"></label>';
      h += '<label>На что<input type="text" maxlength="100" data-pfield="title" value="' + esc(d.title) + '" placeholder="например, молоко"></label>';
      h += '<label>Категория<select data-pfield="category">' + C.EXPENSE_CATEGORIES.map(function (c) { return '<option' + (c === d.category ? ' selected' : '') + '>' + esc(c) + '</option>'; }).join('') + '</select></label>';
      h += '<label>Магазин / место<select data-pfield="store">' + storeOptions(d.store || 'Другой', false) + '</select></label>';
      h += '<label>Дата<input type="date" data-pfield="date" value="' + esc(d.date || (d._dateSet ? '' : todayKey())) + '"></label>';
      h += '</div>';
      if (d.amount_byn == null) h += '<div class="preview-warn">Сумма не распознана — впишите её в поле «Сумма», иначе расход не запишется.</div>';
    } else if (d.type === 'shopping') {
      h += '<div class="inline-form" style="margin-top:0;align-items:center"><span class="muted">Магазин для списка:</span><select data-pfield="store" aria-label="Магазин">' + storeOptions(d.store || '', true) + '</select></div>';
      if (d.items && d.items.length) {
        h += '<div class="preview-items">';
        d.items.forEach(function (it, idx) {
          var pr = it.price_byn != null ? ' · ' + C.fmtBYN(C.toKop(it.price_byn)) : '';
          h += '<div class="preview-item"><div><b>' + esc(cap(it.title)) + '</b><small>' + esc(C.fmtNum(it.qty || 1, 2).replace(',00', '')) + ' ' + esc(it.unit || 'шт') + pr + '</small></div>';
          h += '<button class="x-btn" type="button" data-action="preview-del-item" data-idx="' + idx + '" title="Убрать товар" aria-label="Убрать товар">✕</button></div>';
        });
        h += '</div>';
      } else { canConfirm = false; h += '<div class="preview-warn">Товары не распознаны — попробуйте переформулировать фразу, например: «Купить молоко 2 л, хлеб и яйца 10 шт».</div>'; }
    } else if (d.type === 'food') {
      var items = d.items || [], tot = { kcal: 0, p: 0, f: 0, c: 0 };
      items.forEach(function (it) { tot.kcal += it.kcal || 0; tot.p += it.p || 0; tot.f += it.f || 0; tot.c += it.c || 0; });
      var mt = d.meal_type && C.MEAL_TYPES.indexOf(d.meal_type) !== -1 ? d.meal_type : '';
      h += '<div class="inline-form" style="margin-top:0;align-items:center"><span class="muted">Приём пищи:</span><select data-pfield="meal_type" aria-label="Приём пищи"><option value=""' + (!mt ? ' selected' : '') + '>определить по времени</option>' + C.MEAL_TYPES.map(function (x) { return '<option' + (x === mt ? ' selected' : '') + '>' + esc(x) + '</option>'; }).join('') + '</select></div>';
      if (items.length) {
        var aiCount = 0;
        h += '<div class="preview-items">';
        items.forEach(function (it, idx) {
          var isrc = it.source || (src === 'ai' ? 'ai' : 'base');
          if (isrc === 'ai') aiCount++;
          h += '<div class="preview-item"><div><b>' + esc(it.name) + '</b>' + sourceBadge(isrc) + '<small>' + esc(C.fmtNum(it.grams, 0)) + ' г · ' + Math.round(it.kcal || 0) + ' ккал · Б ' + C.fmtNum(it.p || 0, 1) + ' · Ж ' + C.fmtNum(it.f || 0, 1) + ' · У ' + C.fmtNum(it.c || 0, 1) + '</small></div>';
          h += '<button class="x-btn" type="button" data-action="preview-del-item" data-idx="' + idx + '" title="Убрать продукт" aria-label="Убрать продукт">✕</button></div>';
        });
        h += '</div>';
        h += '<div class="preview-rows"><div><span>Итого за приём</span><span><b>' + Math.round(tot.kcal) + ' ккал</b> · Б ' + C.fmtNum(tot.p, 1) + ' · Ж ' + C.fmtNum(tot.f, 1) + ' · У ' + C.fmtNum(tot.c, 1) + ' г</span></div></div>';
        if (aiCount) h += '<div class="preview-warn">КБЖУ продуктов с меткой «ИИ ~» (' + aiCount + ' шт.) — оценка ИИ по типовым данным, это ориентир, а не точные значения с этикетки. Продукты «Мой» и «База» посчитаны точно по справочнику. После записи запись можно поправить: нажмите на неё в дневнике — значения на 100 г сохранятся в «Мои продукты».</div>';
        else h += '<div class="preview-ok">Все продукты найдены в справочнике («Мой» / «База») — КБЖУ точные, оценка ИИ не использовалась.</div>';
      } else { canConfirm = false; h += '<div class="preview-warn">Продукты не распознаны — назовите продукт и вес: «Съел 200 г гречки», «Выпил стакан кефира».</div>'; }
      if (d._unknown && d._unknown.length) {
        var unk = d._unknown.map(function (u) { return typeof u === 'string' ? u : (u && (u.name || u.title)) || String(u); });
        h += '<div class="preview-warn">Не найдено в справочнике: ' + esc(unk.join(', ')) + '. Эти продукты не учтены — добавьте их вручную или опишите иначе.</div>';
      }
      if (d.confidence != null && d.confidence < 0.55) h += '<div class="preview-warn">ИИ не уверен в разборе (уверенность ' + Math.round(d.confidence * 100) + '%) — проверьте состав и при необходимости отмените.</div>';
    } else {
      canConfirm = false; h += '<div class="preview-warn">Неизвестный тип записи.</div>';
    }

    h += '<div class="preview-actions"><button class="primary-btn" type="button" data-action="preview-confirm"' + (canConfirm ? '' : ' disabled') + '>Записать</button><button class="btn" type="button" data-action="preview-cancel">Отмена</button></div>';
    box.innerHTML = h; box.hidden = false;
  }
  function onPreviewEdit(e) {
    if (!pending || !e.target || !e.target.getAttribute) return;
    var f = e.target.getAttribute('data-pfield'); if (!f) return;
    var d = pending.data, v = e.target.value;
    if (f === 'title') d.title = v;
    else if (f === 'amount') { var s = String(v).trim().replace(',', '.'), n = parseFloat(s); d.amount_byn = (s !== '' && isFinite(n) && n >= 0) ? Math.round(n * 100) / 100 : null; }
    else if (f === 'category') d.category = v;
    else if (f === 'store') d.store = v;
    else if (f === 'meal_type') d.meal_type = v;
    else if (f === 'date') { d.date = /^\d{4}-\d{2}-\d{2}$/.test(String(v)) ? String(v) : null; d._dateSet = true; }
    else if (f === 'reminder') {
      if (v) { var dd = new Date(v); d.reminder_time = isNaN(dd.getTime()) ? null : dd.toISOString(); } else d.reminder_time = null;
      d._reminderDefault = false;
      if (e.type === 'change') renderPreview();
    }
  }
  function previewDelItem(idx) {
    if (!pending) return;
    var d = pending.data, its = d.items || [];
    var removed = its[idx]; if (!removed) return;
    its.splice(idx, 1); d.items = its;
    if (d.type === 'food') d.title = its.map(function (i) { return i.name; }).join(', ');
    renderPreview();
    var name = removed.name || removed.title || 'позиция';
    toast('Убрано из черновика: ' + name, '', 7000, { label: 'Вернуть', fn: function () {
      if (!pending || pending.data !== d) return;
      var list = d.items || its;
      list.splice(Math.min(idx, list.length), 0, removed); d.items = list;
      if (d.type === 'food') d.title = list.map(function (i) { return i.name; }).join(', ');
      renderPreview();
    } });
  }
  function cancelPreview() {
    pending = null; renderPreview();
    var hint = $('#smart-hint'); if (hint) { hint.classList.remove('is-error'); hint.textContent = 'Запись отменена. Можно изменить фразу и отправить снова.'; }
  }
  function scrollPreviewIntoView() {
    var box = $('#preview'); if (box && box.scrollIntoView) { try { box.scrollIntoView({ behavior: 'smooth', block: 'nearest' }); } catch (e) {} }
  }
  function setSmartBusy(busy) {
    var btn = $('#smart-form button[type="submit"]');
    if (btn) { btn.disabled = busy; btn.textContent = busy ? 'Разбираю…' : 'Записать'; }
  }
  function handleSmartSubmit(e) {
    if (e) e.preventDefault();
    if (smartBusy) return;
    var inp = $('#smart-input'), hint = $('#smart-hint'); if (!inp || !hint) return;
    var text = inp.value.trim(); if (!text) { inp.focus(); return; }
    var now = new Date();
    smartBusy = true; setSmartBusy(true);
    hint.classList.remove('is-error');
    var useAi = aiUsable();
    hint.textContent = useAi ? 'Разбираю фразу с помощью ИИ…' : 'Разбираю фразу…';
    var done = function () { smartBusy = false; setSmartBusy(false); };
    var runLocal = function (note) {
      var res = null;
      try { res = PARSER.parseText(text, now, { products: allProducts() }); } catch (err) { res = null; }
      if (res && res.type === 'food') { try { res = resolvePreviewFood(res); } catch (err) { /* оставляем как есть */ } }
      if (!res) {
        pending = null; renderPreview();
        hint.classList.add('is-error');
        hint.textContent = 'Не получилось разобрать фразу. Примеры: «Купил молоко в Евроопте за 2.50», «Съел 200 г гречки», «Напомни в 18:30 купить хлеб в Копеечке».';
        if (note) toast(note, 'warn', 5000);
        done(); return;
      }
      pending = { data: res, source: 'local', model: '', rawText: text };
      inp.value = '';
      hint.textContent = (note ? note + ' ' : '') + 'Проверьте черновик и нажмите «Записать».';
      if (note) toast(note, 'warn', 4500);
      renderPreview(); done(); scrollPreviewIntoView();
    };
    if (!useAi) { runLocal(null); return; }
    callBackend(text, now).then(function (resp) {
      if (resp && resp.status === 200 && resp.body && resp.body.ok && resp.body.data) {
        var data = null;
        try {
          data = normalizeAiFood(C.normalizeParsed(resp.body.data, now));
          // Даже если ИИ вернул свои цифры для известного продукта, каталог важнее:
          // «Мои продукты» -> базовый справочник -> оценка ИИ только для остального.
          if (data && data.type === 'food') data = resolvePreviewFood(data);
        } catch (err) { data = null; }
        if (data) {
          pending = { data: data, source: 'ai', model: resp.body.model || '', rawText: text };
          inp.value = '';
          hint.textContent = 'ИИ разобрал фразу' + (resp.body.model ? ' (' + resp.body.model + ')' : '') + '. Проверьте черновик и нажмите «Записать».';
          renderPreview(); done(); scrollPreviewIntoView(); return;
        }
        runLocal('ИИ вернул неожиданный формат — разобрано локально.');
        return;
      }
      runLocal('ИИ-бэкенд недоступен (' + backendReason(resp) + ') — разобрано локально.');
    }).catch(function () {
      runLocal('ИИ-бэкенд не отвечает — разобрано локально.');
    });
  }

  /* Применение подтверждённого черновика к состоянию (без сохранения — его делает confirmPreview) */
  function applyParsed(d, src) {
    var now = new Date(), nowIso = now.toISOString(), tag = src === 'ai' ? 'ai' : 'local';
    if (d.type === 'task') {
      var title = String(d.title || '').trim().slice(0, 160) || 'Задача';
      var reminderAt = null;
      if (d.reminder_time) { var rd = new Date(d.reminder_time); if (!isNaN(rd.getTime())) reminderAt = rd.toISOString(); }
      state.tasks.push({ id: uid(), title: title, store: d.store || '', done: false, reminderAt: reminderAt, createdAt: nowIso, source: tag });
      return { ok: true, tab: 'today', message: 'Дело: «' + title + '»' + (reminderAt ? ' · напоминание ' + C.fmtDateTimeRu(reminderAt) : ' (без времени)') };
    }
    if (d.type === 'expense') {
      var kop = d.amount_byn == null ? 0 : C.toKop(d.amount_byn);
      if (!(kop > 0)) return { ok: false, error: 'Не указана сумма расхода — впишите её в поле «Сумма» и подтвердите' };
      var store = d.store ? (C.STORES.indexOf(d.store) !== -1 ? d.store : (C.findStore(d.store) || 'Другой')) : 'Другой';
      var etitle = String(d.title || '').trim().slice(0, 100) || 'Расход';
      var cat = d.category && C.EXPENSE_CATEGORIES.indexOf(d.category) !== -1 ? d.category : C.detectCategory(etitle, store);
      // Дата расхода: «вчера»/«позавчера» из фразы или выбранная в предпросмотре; время — текущее
      var atIso = nowIso, expDate = null;
      if (d.date && /^\d{4}-\d{2}-\d{2}$/.test(d.date)) {
        var dp = d.date.split('-').map(Number);
        var expD = new Date(dp[0], dp[1] - 1, dp[2], now.getHours(), now.getMinutes(), now.getSeconds());
        if (!isNaN(expD.getTime()) && dp[0] === expD.getFullYear() && dp[1] === expD.getMonth() + 1 && dp[2] === expD.getDate()) { atIso = expD.toISOString(); expDate = d.date; }
      }
      state.expenses.push({ id: uid(), amountKop: kop, store: store, category: cat, note: etitle, at: atIso, source: tag });
      recordPrice(etitle, store, kop);
      var pk = priceKey(etitle), removed = null;
      if (pk && pk.length >= 3) {
        for (var i = 0; i < state.shopping.length; i++) {
          var sIt = state.shopping[i], sk = priceKey(sIt.title);
          if (!sk) continue;
          if ((sk === pk || sk.indexOf(pk) === 0 || pk.indexOf(sk) === 0) && (!sIt.store || sIt.store === store || store === 'Другой')) {
            removed = state.shopping.splice(i, 1)[0]; break;
          }
        }
      }
      return { ok: true, tab: 'finance', message: 'Расход ' + C.fmtBYN(kop) + ' · ' + cat + ' · ' + store + (expDate && expDate !== todayKey() ? ' · за ' + C.fmtDateRu(atIso) : '') + (removed ? ' · убрано из списка покупок: ' + removed.title : '') };
    }
    if (d.type === 'shopping') {
      var items = (d.items || []).filter(function (x) { return x && (x.title || x.name); });
      if (!items.length) return { ok: false, error: 'В списке покупок нет товаров — попробуйте переформулировать' };
      var sstore = d.store && C.STORES.indexOf(d.store) !== -1 ? d.store : '';
      var names = [];
      items.forEach(function (it) {
        var t = cap(String(it.title || it.name || '').trim()).slice(0, 100); if (!t) return;
        var qty = Number(it.qty) > 0 ? Number(it.qty) : 1;
        var unit = String(it.unit || 'шт').trim().slice(0, 10) || 'шт';
        var est = it.price_byn != null && it.price_byn > 0 ? C.toKop(it.price_byn) : lastPriceKop(t);
        // если такой товар уже есть в том же магазине — не плодим дубли, увеличиваем количество
        var ex = null;
        for (var j = 0; j < state.shopping.length; j++) {
          var c = state.shopping[j];
          if (priceKey(c.title) === priceKey(t) && (c.store || '') === sstore && (c.unit || 'шт') === unit) { ex = c; break; }
        }
        if (ex) { ex.qty = C.round((Number(ex.qty) || 1) + qty, 2); if (!(ex.estKop > 0) && est > 0) ex.estKop = est; }
        else state.shopping.push({ id: uid(), title: t, qty: qty, unit: unit, store: sstore, estKop: est, createdAt: nowIso, source: tag });
        names.push(t);
      });
      if (!names.length) return { ok: false, error: 'В списке покупок нет товаров — попробуйте переформулировать' };
      return { ok: true, tab: 'shopping', message: 'В список покупок: ' + names.join(', ') };
    }
    if (d.type === 'food') {
      var rawItems = (d.items || []).filter(function (x) { return x && (x.name || x.title) && Number(x.grams) > 0; });
      if (!rawItems.length) return { ok: false, error: 'Не удалось определить продукты — назовите продукт и вес, например «Съел 200 г гречки»' };
      // Единая иерархия и в момент записи: каталог («Мои продукты» -> база) важнее ответа ИИ.
      var resolved = PARSER.resolveFoodItems(rawItems, allProducts());
      if (!resolved.length) return { ok: false, error: 'Не удалось определить продукты — назовите продукт и вес, например «Съел 200 г гречки»' };
      var fitems = resolved.map(function (it) {
        var o = {
          productId: it.productId || null, name: String(it.name || it.title || '').trim().slice(0, 120),
          grams: C.round(C.num(it.grams, 0), 0), source: it.source || (tag === 'ai' ? 'ai' : 'base')
        };
        C.SUM_KEYS.forEach(function (k) { o[k] = Math.max(0, C.round(C.num(it[k], 0), k === 'kcal' ? 0 : 2)); });
        return o;
      });
      var hasAi = fitems.some(function (i) { return i.source === 'ai'; });
      var mealType = C.MEAL_TYPES.indexOf(d.meal_type) !== -1 ? d.meal_type : guessMealType(now);
      var ftitle = String(d.title || '').trim().slice(0, 160) || fitems.map(function (i) { return i.name; }).join(', ');
      state.meals.push({ id: uid(), mealType: mealType, at: nowIso, title: ftitle, items: fitems, estimate: hasAi, source: tag });
      var kcal = fitems.reduce(function (a, i) { return a + (i.kcal || 0); }, 0);
      return { ok: true, tab: 'food', message: 'В дневник (' + mealType + '): ' + ftitle + ' · ' + Math.round(kcal) + ' ккал' + (hasAi ? ' · есть оценка ИИ' : '') };
    }
    return { ok: false, error: 'Неизвестный тип записи' };
  }
  function confirmPreview() {
    if (!pending) return;
    var src = pending.source;
    var res = applyParsed(pending.data, src);
    if (!res || !res.ok) { toast((res && res.error) || 'Не удалось записать', 'warn', 5000); return; }
    pending = null; renderPreview();
    var inp = $('#smart-input'); if (inp) inp.value = '';
    var hint = $('#smart-hint'); if (hint) { hint.classList.remove('is-error'); hint.textContent = 'Записано. ' + (res.message || ''); }
    save(); renderAll();
    if (res.tab) switchTab(res.tab);
    toast(res.message || 'Записано', 'ok', 5000);
  }

  /* ================= Навигация, уведомления, голос, запуск ================= */
  function switchTab(name) {
    if (['today', 'shopping', 'food', 'finance', 'settings'].indexOf(name) === -1) return;
    ui.tab = name;
    Array.prototype.forEach.call(document.querySelectorAll('.tab'), function (b) {
      var on = b.getAttribute('data-tab') === name;
      b.classList.toggle('is-active', on); b.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    ['today', 'shopping', 'food', 'finance', 'settings'].forEach(function (n) {
      var p = document.getElementById('tab-' + n); if (!p) return;
      var on = n === name; p.hidden = !on; p.classList.toggle('is-active', on);
    });
  }
  function scrollToTabs() {
    var t = $('#tabs'); if (t && t.scrollIntoView) { try { t.scrollIntoView({ behavior: 'smooth', block: 'start' }); } catch (e) {} }
  }
  function updateStorageInfo() {
    var el = $('#storage-info'); if (!el) return;
    el.textContent = 'в браузере: дел ' + state.tasks.length + ' · покупок ' + state.shopping.length + ' · приёмов пищи ' + state.meals.length + ' · расходов ' + state.expenses.length;
  }
  function renderAll() {
    renderDashboard(); renderToday(); renderShopping(); renderFood(); renderFinance(); renderProductDatalist(); renderMyProducts(); updateStorageInfo();
  }
  function buildStaticOptions() {
    var act = $('#pf-activity'); if (act) act.innerHTML = C.ACTIVITY.map(function (a) { return '<option value="' + a.value + '">' + esc(a.label) + '</option>'; }).join('');
    var goal = $('#pf-goal'); if (goal) goal.innerHTML = C.GOALS.map(function (g) { return '<option value="' + g.value + '">' + esc(g.label) + '</option>'; }).join('');
    var cat = $('#exp-category'); if (cat) cat.innerHTML = C.EXPENSE_CATEGORIES.map(function (c) { return '<option>' + esc(c) + '</option>'; }).join('');
    var sh = $('#shop-store'); if (sh) sh.innerHTML = storeOptions('', true);
    var es = $('#exp-store'); if (es) es.innerHTML = storeOptions('Другой', false);
    renderProductDatalist();
  }
  function renderProductDatalist() {
    var dl = $('#products-datalist'); if (!dl) return;
    var seen = {};
    dl.innerHTML = allProducts().map(function (p) {
      var k = PARSER.norm(p.name); if (!k || seen[k]) return '';
      seen[k] = true;
      return '<option value="' + esc(p.name) + '"></option>';
    }).join('');
  }

  function updateNotifyBtn() {
    var b = $('#btn-notify'); if (!b) return;
    if (!('Notification' in window)) { b.classList.remove('is-on'); b.title = 'Браузер не поддерживает уведомления — напоминания появятся на странице'; return; }
    if (Notification.permission === 'granted') { b.classList.add('is-on'); b.title = 'Уведомления браузера включены'; }
    else { b.classList.remove('is-on'); b.title = 'Включить уведомления браузера для напоминаний'; }
  }
  function enableNotifications() {
    if (!('Notification' in window)) { toast('Браузер не поддерживает уведомления — напоминания будут появляться внутри страницы', 'warn', 4500); return; }
    if (Notification.permission === 'granted') { toast('Уведомления уже включены'); return; }
    if (Notification.permission === 'denied') { toast('Уведомления запрещены в настройках браузера для этого сайта — напоминания появятся только на странице', 'warn', 5000); return; }
    try {
      var pr = Notification.requestPermission(function (p) { onNotifyPermission(p); });
      if (pr && pr.then) pr.then(onNotifyPermission).catch(function () {});
    } catch (e) { toast('Не удалось запросить разрешение на уведомления', 'warn'); }
  }
  function onNotifyPermission(p) {
    updateNotifyBtn();
    if (p === 'granted') toast('Уведомления включены — напоминания придут, пока открыта эта вкладка', 'ok');
    else if (p === 'denied') toast('Уведомления не разрешены — напоминания появятся на странице', 'warn');
  }

  /* ================= Мост в Telegram-бот и экспорт в календарь ================= */
  /* Кнопка «📤 В бот» видна только внутри Telegram (когда приложение открыто
   * через web_app-кнопку reply-клавиатуры бота): тогда Telegram передаёт initData
   * и разрешает Telegram.WebApp.sendData. Скрипт Telegram грузим только внутри
   * Telegram — обычным пользователям он не нужен и не тормозит загрузку. */
  function tgWebApp() {
    try {
      var tg = window.Telegram && window.Telegram.WebApp;
      if (tg && typeof tg.sendData === 'function' && tg.initData) return tg;
    } catch (e) {}
    return null;
  }
  function updateToBotBtn() {
    var b = $('#btn-to-bot'); if (!b) return;
    // При настроенной синхронизации разовая отправка sendData не нужна — данные уходят сами.
    b.hidden = !tgWebApp() || !!(window.SLA_SYNC && SLA_SYNC.connected());
  }
  function initTelegram() {
    var inside = false;
    try {
      inside = /(?:^|[#?&])tgWebApp/i.test(location.hash + location.search) || /Telegram/i.test(navigator.userAgent || '');
    } catch (e) { inside = false; }
    if (!inside) return;
    var onReady = function () {
      try {
        var tg = window.Telegram && window.Telegram.WebApp;
        if (tg) { if (typeof tg.ready === 'function') tg.ready(); if (typeof tg.expand === 'function') tg.expand(); }
      } catch (e) {}
      updateToBotBtn();
      if (window.SLA_SYNC) SLA_SYNC.tryTelegramAuth(); // авто-вход в синхронизацию по подписи initData
      if (pending) renderPreview();
    };
    if (window.Telegram && window.Telegram.WebApp) { onReady(); return; }
    var s = document.createElement('script');
    s.src = 'https://telegram.org/js/telegram-web-app.js';
    s.async = true;
    s.onload = onReady;
    s.onerror = function () { updateToBotBtn(); };
    document.head.appendChild(s);
  }
  function sendToBot() {
    var tg = tgWebApp();
    if (!tg) { toast('Откройте приложение из бота (кнопка «📲 Открыть в Telegram») — тогда данные можно отправить боту', 'warn', 6000); return; }
    var day = todayKey();
    var meals = (state.meals || []).filter(function (m) { return C.dateKey(m.at) === day; }).map(function (m) {
      var items = m.items || [];
      var sum = function (k) { return items.reduce(function (a, it) { return a + (C.num(it[k], 0) || 0); }, 0); };
      return {
        meal: m.mealType || 'Перекус',
        title: m.title || items.map(function (i) { return i.name; }).join(', '),
        grams: C.round(sum('grams'), 0),
        kcal: Math.round(sum('kcal')),
        p: C.round(sum('p'), 1), f: C.round(sum('f'), 1), c: C.round(sum('c'), 1)
      };
    });
    // Активные дела и напоминания: бот создаст/обновит их у себя и пришлёт напоминания в Telegram.
    var tasks = (state.tasks || []).filter(function (t) { return !t.done && t.title; }).map(function (t) {
      return { id: String(t.id), title: String(t.title), reminderAt: t.reminderAt || null, createdAt: t.createdAt || null };
    });
    tasks.sort(function (a, b) {
      var at = a.reminderAt ? new Date(a.reminderAt).getTime() : Infinity;
      var bt = b.reminderAt ? new Date(b.reminderAt).getTime() : Infinity;
      return at - bt;
    });
    var payload = { type: 'sync', day: day, meals: meals, tasks: tasks };
    // Telegram WebApp.sendData ограничен 4096 БАЙТАМИ (кириллица — 2 байта на символ,
    // поэтому считаем именно байты, а не символы). При переполнении урезаем хвост
    // и помечаем payload.truncated: бот тогда НЕ закрывает дела, которых нет в списке.
    function byteLen(s) {
      if (window.TextEncoder) return new TextEncoder().encode(s).length;
      return encodeURIComponent(s).replace(/%[A-Fa-f0-9]{2}/g, 'x').length; // запасной путь: 1 символ = 1 байт
    }
    var raw = JSON.stringify(payload);
    var truncated = false;
    if (byteLen(raw) > 3900) {
      truncated = true;
      payload.meals = meals.slice(0, 30);
      payload.tasks = tasks.slice(0, 50);
      raw = JSON.stringify(payload);
      while (byteLen(raw) > 3900 && (payload.meals.length || payload.tasks.length)) {
        if (payload.meals.length) payload.meals.pop(); else payload.tasks.pop();
        raw = JSON.stringify(payload);
      }
      payload.truncated = true;
      raw = JSON.stringify(payload);
    }
    try {
      tg.sendData(raw);
      var parts = [];
      if (payload.tasks.length) {
        var withRem = payload.tasks.filter(function (t) { return t.reminderAt; }).length;
        parts.push('дел — ' + payload.tasks.length + (withRem ? ' (с напоминанием ' + withRem + ')' : ''));
      }
      if (payload.meals.length) parts.push('записей о питании за сегодня — ' + payload.meals.length);
      toast(parts.length ? 'Отправлено боту: ' + parts.join(', ') : 'Отправлено боту: ping (активных дел и записей о питании нет)', 'ok', 4500);
      if (truncated) toast('Список был длинным — боту отправлена часть записей, остальное не синхронизировано', 'warn', 6000);
    } catch (e) { toast('Не удалось отправить данные боту', 'err'); }
  }

  function icsEscape(s) {
    return String(s == null ? '' : s).replace(/\\/g, '\\\\').replace(/;/g, '\\;').replace(/,/g, '\\,').replace(/\r?\n/g, '\\n');
  }
  function icsLocalStamp(d) {
    function pad(n) { return (n < 10 ? '0' : '') + n; }
    return d.getFullYear() + pad(d.getMonth() + 1) + pad(d.getDate()) + 'T' + pad(d.getHours()) + pad(d.getMinutes()) + pad(d.getSeconds());
  }
  /* Экспорт активных дел с напоминаниями в файл .ics (RFC 5545): время — локальное,
   * без тайм-зоны, чтобы календарь показал его по своему смещению. */
  function exportICS() {
    var tasks = (state.tasks || []).filter(function (t) {
      return t && !t.done && t.reminderAt && !isNaN(new Date(t.reminderAt).getTime());
    });
    if (!tasks.length) { toast('Нет активных дел с напоминаниями для экспорта', 'warn'); return; }
    var lines = [
      'BEGIN:VCALENDAR', 'VERSION:2.0',
      'PRODID:-//SmartLife BY//Умный день//RU', 'CALSCALE:GREGORIAN',
      'X-WR-CALNAME:Умный день'
    ];
    tasks.forEach(function (t) {
      var at = new Date(t.reminderAt);
      lines.push('BEGIN:VEVENT');
      lines.push('UID:sla-' + t.id + '@smartlife.by');
      lines.push('DTSTAMP:' + icsLocalStamp(new Date()));
      lines.push('DTSTART:' + icsLocalStamp(at));
      lines.push('SUMMARY:' + icsEscape(t.title || 'Дело'));
      lines.push('BEGIN:VALARM');
      lines.push('ACTION:DISPLAY');
      lines.push('DESCRIPTION:' + icsEscape(t.title || 'Дело'));
      lines.push('TRIGGER:PT0M');
      lines.push('END:VALARM');
      lines.push('END:VEVENT');
    });
    lines.push('END:VCALENDAR');
    try {
      var blob = new Blob([lines.join('\r\n') + '\r\n'], { type: 'text/calendar;charset=utf-8' });
      var url = URL.createObjectURL(blob);
      var a = document.createElement('a');
      a.href = url;
      a.download = 'smartlife-reminders.ics';
      document.body.appendChild(a);
      a.click();
      setTimeout(function () { try { URL.revokeObjectURL(url); a.remove(); } catch (e) {} }, 1000);
      toast('Календарь: экспортировано дел с напоминаниями — ' + tasks.length, 'ok');
    } catch (e) { toast('Не удалось создать файл .ics', 'err'); }
  }
  function beep() {
    try {
      var AC = window.AudioContext || window.webkitAudioContext; if (!AC) return;
      var ctx = new AC(), t = ctx.currentTime;
      [0, 0.25].forEach(function (off) {
        var o = ctx.createOscillator(), g = ctx.createGain();
        o.type = 'sine'; o.frequency.value = 880;
        g.gain.setValueAtTime(0.0001, t + off); g.gain.exponentialRampToValueAtTime(0.08, t + off + 0.02); g.gain.exponentialRampToValueAtTime(0.0001, t + off + 0.18);
        o.connect(g); g.connect(ctx.destination); o.start(t + off); o.stop(t + off + 0.2);
      });
      setTimeout(function () { try { ctx.close(); } catch (e) {} }, 900);
    } catch (e) {}
  }
  function fireReminder(t) {
    try {
      if ('Notification' in window && Notification.permission === 'granted') {
        var n = new Notification('⏰ ' + t.title, { body: 'Напоминание · Умный день', tag: 'sla-' + t.id, icon: './icon-192.png' });
        n.onclick = function () { try { window.focus(); } catch (e) {} try { n.close(); } catch (e) {} };
      }
    } catch (e) {}
    toast('⏰ Напоминание: ' + t.title, 'warn', 12000);
    beep();
  }
  function tickReminders() {
    var now = Date.now(), changed = false;
    (state.tasks || []).forEach(function (t) {
      if (!t || t.done || t.reminded || !t.reminderAt) return;
      var at = new Date(t.reminderAt).getTime(); if (isNaN(at) || at > now) return;
      t.reminded = true; changed = true;
      if (now - at > 24 * 60 * 60 * 1000) return; // слишком старое — не беспокоим
      fireReminder(t);
    });
    if (changed) { save(); renderAll(); }
  }

  var recog = null, listening = false;
  function setMicUi(on) {
    var btn = $('#btn-mic'); if (!btn) return;
    btn.classList.toggle('is-rec', !!on);
    btn.title = on ? 'Идёт запись — нажмите, чтобы остановить' : 'Голосовой ввод';
  }
  function toggleMic() {
    var SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    var inp = $('#smart-input'), hint = $('#smart-hint');
    if (!SR) { toast('Голосовой ввод не поддерживается этим браузером. Откройте сайт в Chrome или Edge (нужен интернет).', 'warn', 5500); return; }
    if (listening && recog) { try { recog.stop(); } catch (e) {} return; }
    try {
      recog = new SR(); recog.lang = 'ru-RU'; recog.interimResults = false; recog.continuous = false; recog.maxAlternatives = 1;
      recog.onstart = function () {
        listening = true; setMicUi(true);
        if (hint) { hint.classList.remove('is-error'); hint.textContent = 'Слушаю… Говорите фразу, например: «Съел 200 г гречки».'; }
      };
      recog.onresult = function (ev) {
        try {
          var t = ev.results[0][0].transcript;
          if (inp) inp.value = t;
          if (hint) { hint.classList.remove('is-error'); hint.textContent = 'Распознано: «' + t + '». Проверьте текст и нажмите «Записать».'; }
        } catch (e) {}
      };
      recog.onerror = function (ev) {
        var code = ev && ev.error;
        var msg = (code === 'not-allowed' || code === 'service-not-allowed') ? 'Микрофон запрещён — разрешите доступ в настройках браузера'
          : code === 'no-speech' ? 'Речь не распознана — попробуйте ещё раз'
          : code === 'network' ? 'Голосовой ввод работает только онлайн (сервис распознавания недоступен)'
          : 'Ошибка голосового ввода (' + (code || 'unknown') + ')';
        if (hint) { hint.classList.add('is-error'); hint.textContent = msg + '.'; }
        toast(msg, 'warn', 4500);
      };
      recog.onend = function () { listening = false; setMicUi(false); };
      recog.start();
    } catch (e) { listening = false; setMicUi(false); toast('Не удалось запустить голосовой ввод', 'warn'); }
  }

  /* ================= Установка приложения (PWA) ================= */
  var INSTALL_HIDE_KEY = 'smartlife_by_install_hidden';
  var deferredInstallPrompt = null;

  function isStandalone() {
    try {
      return (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) || window.navigator.standalone === true;
    } catch (e) { return false; }
  }
  function isIos() {
    var ua = navigator.userAgent || '';
    return /iphone|ipad|ipod/i.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  }
  function isAndroid() { return /android/i.test(navigator.userAgent || ''); }
  function installDismissed() {
    try { return localStorage.getItem(INSTALL_HIDE_KEY) === '1'; } catch (e) { return false; }
  }
  function installInstructions() {
    if (isIos()) return 'В Safari нажмите «Поделиться» (квадрат со стрелкой) → «На экран „Домой“» → «Добавить». Иконка «Умный день» появится на домашнем экране, приложение откроется без адресной строки.';
    if (deferredInstallPrompt) return 'Нажмите «Установить» — иконка появится на главном экране или на панели приложений. Приложение открывается без адресной строки и работает офлайн.';
    if (isAndroid()) return 'Откройте меню браузера (⋮) → «Установить приложение» или «Добавить на главный экран». В Chrome также работает кнопка установки в адресной строке.';
    return 'В Chrome или Edge нажмите значок установки в адресной строке (справа) или меню ⋮ → «Установить приложение». В Firefox выберите «Установить» в адресной строке.';
  }
  function renderInstallCard() {
    var card = $('#install-card'), now = $('#btn-install-now'), txt = $('#install-text');
    if (txt) txt.textContent = installInstructions();
    if (now) now.hidden = isIos();
    if (isStandalone() && card) card.hidden = true;
  }
  function showInstallCard(scroll) {
    var card = $('#install-card'); if (!card || isStandalone()) return;
    renderInstallCard();
    card.hidden = false;
    if (scroll && card.scrollIntoView) card.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }
  function hideInstallCard(remember) {
    var card = $('#install-card'); if (card) card.hidden = true;
    if (remember) { try { localStorage.setItem(INSTALL_HIDE_KEY, '1'); } catch (e) {} }
  }
  function doInstall() {
    if (deferredInstallPrompt) {
      var ev = deferredInstallPrompt;
      deferredInstallPrompt = null;
      try { ev.prompt(); } catch (e) { toast('Не удалось открыть окно установки — попробуйте меню браузера', 'warn', 5000); return; }
      var choice = ev.userChoice;
      if (choice && choice.then) choice.then(function (res) {
        if (res && res.outcome === 'accepted') toast('Устанавливаем приложение…', 'ok');
        else toast('Установку можно запустить позже кнопкой 📲 в шапке', '', 4500);
        renderInstallCard();
      }, function () { renderInstallCard(); });
      return;
    }
    if (isIos()) { showInstallCard(true); return; }
    toast('Установка из меню браузера: значок установки в адресной строке или ⋮ → «Установить приложение»', 'warn', 5500);
  }
  function initInstall() {
    var standalone = isStandalone();
    var barBtn = $('#btn-install');
    if (standalone) { renderInstallCard(); if (barBtn) barBtn.hidden = true; return; }
    if (barBtn) {
      barBtn.hidden = false;
      barBtn.addEventListener('click', function () {
        if (deferredInstallPrompt) doInstall(); else showInstallCard(true);
      });
    }
    var now = $('#btn-install-now'); if (now) now.addEventListener('click', doInstall);
    var hide = $('#btn-install-hide'); if (hide) hide.addEventListener('click', function () { hideInstallCard(true); });
    window.addEventListener('beforeinstallprompt', function (e) {
      e.preventDefault();
      deferredInstallPrompt = e;
      renderInstallCard();
      if (!installDismissed() || wantsInstall()) showInstallCard(wantsInstall());
    });
    window.addEventListener('appinstalled', function () {
      deferredInstallPrompt = null;
      hideInstallCard(false);
      if (barBtn) barBtn.hidden = true;
      toast('Приложение установлено — ищите «Умный день» на главном экране', 'ok', 5500);
    });
    try {
      var mq = window.matchMedia ? window.matchMedia('(display-mode: standalone)') : null;
      if (mq && mq.addEventListener) mq.addEventListener('change', function () {
        if (isStandalone()) { hideInstallCard(false); if (barBtn) barBtn.hidden = true; }
      });
    } catch (e) {}
    renderInstallCard();
    if (wantsInstall()) showInstallCard(true);
    else if (isIos() && !installDismissed()) showInstallCard(false);
  }
  function wantsInstall() {
    try {
      var q = new URLSearchParams(location.search);
      return q.get('install') === '1' || location.hash === '#install';
    } catch (e) { return false; }
  }

  function bindEvents() {
    var smartForm = $('#smart-form'); if (smartForm) smartForm.addEventListener('submit', handleSmartSubmit);
    var mic = $('#btn-mic'); if (mic) mic.addEventListener('click', toggleMic);
    Array.prototype.forEach.call(document.querySelectorAll('.chip[data-example]'), function (ch) {
      ch.addEventListener('click', function () { var inp = $('#smart-input'); if (!inp) return; inp.value = ch.getAttribute('data-example') || ''; inp.focus(); });
    });
    var prev = $('#preview');
    if (prev) {
      prev.addEventListener('input', onPreviewEdit);
      prev.addEventListener('change', onPreviewEdit);
      // Enter в поле черновика = подтвердить запись (если черновик готов к записи)
      prev.addEventListener('keydown', function (e) {
        if (e.key !== 'Enter' || !pending) return;
        var t = e.target;
        if (!t || !t.getAttribute || !t.getAttribute('data-pfield')) return;
        if (t.tagName === 'SELECT' || t.tagName === 'BUTTON') return;
        e.preventDefault();
        var btn = prev.querySelector('[data-action="preview-confirm"]');
        if (btn && !btn.disabled) confirmPreview();
      });
    }
    var tabs = $('#tabs'); if (tabs) tabs.addEventListener('click', function (e) {
      var b = e.target.closest ? e.target.closest('.tab') : null;
      if (b && b.getAttribute('data-tab')) { switchTab(b.getAttribute('data-tab')); }
    });
    document.addEventListener('click', function (e) {
      var el = e.target.closest ? e.target.closest('[data-action]') : null; if (!el) return;
      var a = el.getAttribute('data-action'), id = el.getAttribute('data-id');
      if (a === 'toggle-task') toggleTask(id);
      else if (a === 'del-task') delTask(id);
      else if (a === 'buy-shop') openPurchase(id);
      else if (a === 'del-shop') delShopping(id);
      else if (a === 'del-meal') delMeal(id);
      else if (a === 'repeat-meal') repeatMeal(id);
      else if (a === 'edit-meal') openMealEdit(id);
      else if (a === 'del-expense') delExpense(id);
      else if (a === 'del-my-product') delMyProduct(id);
      else if (a === 'modal-close') closeModal();
      else if (a === 'modal-confirm') confirmPurchase();
      else if (a === 'meal-edit-save') confirmMealEdit();
      else if (a === 'goto') { switchTab(el.getAttribute('data-tab')); scrollToTabs(); }
      else if (a === 'preview-confirm') confirmPreview();
      else if (a === 'preview-cancel') cancelPreview();
      else if (a === 'preview-del-item') previewDelItem(Number(el.getAttribute('data-idx')));
      else if (a === 'load-demo') loadDemo();
      else if (a === 'export-data') exportData();
    });
    var taskForm = $('#task-form'); if (taskForm) taskForm.addEventListener('submit', addTaskFromForm);
    var shopForm = $('#shop-form'); if (shopForm) shopForm.addEventListener('submit', addShoppingFromForm);
    var foodForm = $('#food-form'); if (foodForm) foodForm.addEventListener('submit', addFoodFromForm);
    var expForm = $('#expense-form'); if (expForm) expForm.addEventListener('submit', addExpenseFromForm);
    var wb = $('#btn-weight'); if (wb) wb.addEventListener('click', saveWeight);
    var wi = $('#weight-input'); if (wi) wi.addEventListener('keydown', function (e) { if (e.key === 'Enter') { e.preventDefault(); saveWeight(); } });
    var fd = $('#food-date'); if (fd) fd.addEventListener('change', function () { if (fd.value) { ui.foodDate = fd.value; renderFood(); } else fd.value = ui.foodDate; });
    var fm = $('#fin-month'); if (fm) fm.addEventListener('change', function () { if (fm.value) { ui.finMonth = fm.value; renderFinance(); } else fm.value = ui.finMonth; });
    var pf = $('#profile-form'); if (pf) {
      pf.addEventListener('submit', function (e) { e.preventDefault(); saveProfile(); });
      pf.addEventListener('input', renderSettingsPreview);
      pf.addEventListener('change', renderSettingsPreview);
    }
    var sp = $('#btn-save-profile'); if (sp) sp.addEventListener('click', saveProfile);
    var rp = $('#btn-recalc'); if (rp) rp.addEventListener('click', renderSettingsPreview);
    var ex = $('#btn-export'); if (ex) ex.addEventListener('click', exportData);
    var imp = $('#import-file'); if (imp) imp.addEventListener('change', function () { if (imp.files && imp.files[0]) importData(imp.files[0]); });
    var dm = $('#btn-demo'); if (dm) dm.addEventListener('click', loadDemo);
    var rs = $('#btn-reset'); if (rs) rs.addEventListener('click', resetAll);
    var rb = $('#btn-restore-backup'); if (rb) rb.addEventListener('click', restoreBackup);
    var modal = $('#modal');
    if (modal) {
      modal.addEventListener('input', function (e) {
        if (modalState && modalState.type === 'meal-edit') onMealEditInput(e);
      });
      modal.addEventListener('keydown', function (e) {
        if (e.key === 'Escape') { closeModal(); return; }
        if (e.key === 'Tab') {
          // Фокус не выходит из модалки
          var card = $('#modal-card'); if (!card) return;
          var f = Array.prototype.slice.call(card.querySelectorAll('button, input, select, textarea, [href], [tabindex]:not([tabindex="-1"])')).filter(function (el) {
            return !el.disabled && el.tabIndex !== -1 && el.offsetParent !== null;
          });
          if (!f.length) return;
          var first = f[0], last = f[f.length - 1];
          if (e.shiftKey && (document.activeElement === first || !card.contains(document.activeElement))) { e.preventDefault(); last.focus(); }
          else if (!e.shiftKey && (document.activeElement === last || !card.contains(document.activeElement))) { e.preventDefault(); first.focus(); }
          return;
        }
        if (e.key !== 'Enter') return;
        var t = e.target;
        if (!t || t.tagName !== 'INPUT') return; // кнопки/селекты работают сами
        if (modalState && modalState.type === 'purchase') { e.preventDefault(); confirmPurchase(); }
        else if (modalState && modalState.type === 'meal-edit') { e.preventDefault(); confirmMealEdit(); }
      });
    }
    document.addEventListener('keydown', function (e) {
      var m = $('#modal'), p = $('#preview');
      if (e.key === 'Escape' && p && !p.hidden && (!m || m.hidden) && !(e.target && /INPUT|SELECT|TEXTAREA/.test(e.target.tagName))) cancelPreview();
    });
    var nb = $('#btn-notify'); if (nb) nb.addEventListener('click', enableNotifications);
    var tb = $('#btn-to-bot'); if (tb) tb.addEventListener('click', sendToBot);
    var ib = $('#btn-ics'); if (ib) ib.addEventListener('click', exportICS);
    document.addEventListener('visibilitychange', function () { if (!document.hidden) { tickReminders(); } });
    window.addEventListener('online', refreshAiStatus);
    // Другая вкладка сохранила данные: перечитываем, чтобы не затереть их своими старыми
    window.addEventListener('storage', syncFromStorage);
  }

  function syncFromStorage(e) {
    if (e.key !== LS_KEY && e.key !== null) return;
    var before = JSON.stringify([state.profile, state.settings]);
    state = loadState();
    // Форму настроек перезаполняем только если они изменились, чтобы не стирать набранное
    if (JSON.stringify([state.profile, state.settings]) !== before) fillSettingsForm();
    renderAll();
  }

  /* Черновики форм и несохранённый разбор переживают перезагрузку по кнопке «Обновить». */
  var RELOAD_DRAFT_KEY = 'smartlife_reload_drafts';
  var RELOAD_DRAFT_FIELDS = ['smart-input', 'task-title', 'task-time', 'shop-title', 'exp-amount', 'exp-title', 'weight-input'];
  function saveDraftsForReload() {
    try {
      var fields = {};
      RELOAD_DRAFT_FIELDS.forEach(function (id) {
        var el = document.getElementById(id);
        if (el && el.value) fields[id] = el.value;
      });
      var draft = pending ? { data: pending.data, source: pending.source, model: pending.model, rawText: pending.rawText } : null;
      if (!Object.keys(fields).length && !draft) return;
      sessionStorage.setItem(RELOAD_DRAFT_KEY, JSON.stringify({ fields: fields, pending: draft }));
    } catch (e) {}
  }
  function restoreDraftsAfterReload() {
    try {
      var raw = sessionStorage.getItem(RELOAD_DRAFT_KEY);
      if (!raw) return;
      sessionStorage.removeItem(RELOAD_DRAFT_KEY);
      var saved = JSON.parse(raw);
      if (!saved || typeof saved !== 'object') return;
      if (saved.fields && typeof saved.fields === 'object') {
        Object.keys(saved.fields).forEach(function (id) {
          var el = document.getElementById(id);
          if (el && typeof saved.fields[id] === 'string') el.value = saved.fields[id];
        });
      }
      if (saved.pending && saved.pending.data && typeof saved.pending.data === 'object') {
        pending = {
          data: saved.pending.data,
          source: saved.pending.source === 'ai' ? 'ai' : 'local',
          model: String(saved.pending.model || ''),
          rawText: String(saved.pending.rawText || '')
        };
        var hint = $('#smart-hint');
        if (hint) { hint.classList.remove('is-error'); hint.textContent = 'Черновик восстановлен после обновления. Проверьте и нажмите «Записать».'; }
      }
    } catch (e) {}
  }

  /* Обновление PWA: когда новый Service Worker берёт управление, показываем
   * баннер «Доступна новая версия — Обновить» вместо молчаливой подмены файлов. */
  function initSW() {
    if (!('serviceWorker' in navigator) || !/^https?:$/.test(location.protocol)) return;
    var hadController = !!navigator.serviceWorker.controller;
    var bannerShown = false;
    function showBanner() {
      if (bannerShown) return;
      bannerShown = true;
      var box = document.createElement('div');
      box.className = 'sw-update';
      box.setAttribute('role', 'status');
      var txt = document.createElement('span');
      txt.textContent = 'Доступна новая версия приложения.';
      var btn = document.createElement('button');
      btn.type = 'button'; btn.className = 'sw-update__btn'; btn.textContent = 'Обновить';
      btn.addEventListener('click', function () { saveDraftsForReload(); location.reload(); });
      var later = document.createElement('button');
      later.type = 'button'; later.className = 'sw-update__later'; later.textContent = 'Позже';
      later.addEventListener('click', function () { if (box.parentNode) box.parentNode.removeChild(box); });
      box.appendChild(txt); box.appendChild(btn); box.appendChild(later);
      document.body.appendChild(box);
    }
    navigator.serviceWorker.addEventListener('controllerchange', function () {
      if (!hadController) return; // первый запуск — это обычная регистрация, не обновление
      showBanner();
    });
    // Новый SW после activate присылает SW_UPDATED — показываем баннер обновления.
    navigator.serviceWorker.addEventListener('message', function (e) {
      if (e.data && e.data.type === 'SW_UPDATED' && hadController) showBanner();
    });
    navigator.serviceWorker.register('./sw.js').then(function (reg) {
      reg.addEventListener('updatefound', function () {
        var nw = reg.installing;
        if (!nw) return;
        nw.addEventListener('statechange', function () {
          if (nw.state === 'installed' && navigator.serviceWorker.controller) showBanner();
        });
      });
      // Проверяем обновления при возврате на вкладку и раз в 30 минут.
      var check = function () { if (!document.hidden) reg.update().catch(function () {}); };
      document.addEventListener('visibilitychange', check);
      setInterval(check, 30 * 60 * 1000);
    }).catch(function () {});
  }

  function init() {
    purgeLegacyToken();
    state = loadState();
    ui = { tab: 'today', foodDate: todayKey(), finMonth: C.monthKey(new Date()) };
    buildStaticOptions();
    fillSettingsForm();
    bindEvents();
    initInstall();
    renderAll();
    restoreDraftsAfterReload();
    renderPreview();
    updateNotifyBtn();
    updateToBotBtn();
    initTelegram();
    refreshAiStatus();
    tickReminders();
    setInterval(tickReminders, 15000);
    initSW();
    initSync();
  }

  /* --- синхронизация с Telegram-ботом (sync.js) --- */
  function initSync() {
    if (!window.SLA_SYNC) return;
    SLA_SYNC.start({
      getState: function () { return state; },
      toast: toast,
      // Сервер прислал изменения: состояние уже обновлено модулем — сохраняем и перерисовываем.
      commit: function (st2, meta) {
        save();
        renderAll();
        if (meta && meta.profileChanged) fillSettingsForm();
        updateToBotBtn();
      },
      onStatusChange: updateToBotBtn
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
