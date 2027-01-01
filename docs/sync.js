/* Умный день · SmartLife BY — синхронизация с Telegram-ботом.
 * Подключается до app.js, отдаёт window.SLA_SYNC. Зависит только от DOM и fetch.
 *
 * Модель: сервер (бот) — источник истины; localStorage — офлайн-кэш.
 * Протокол: POST /sync {base_rev, base_profile_rev, changes, tombstones, profile}
 *           -> {rev, profile_rev, full, changes, tombstones, profile}.
 * Клиент хранит «отпечатки» (fp) списков: по изменению отпечатка определяется,
 * какие сущности отправлять и какие записи считать удалёнными (tombstones).
 * Токен сессии живёт в state.sync.token (localStorage); в экспорт JSON не попадает. */
(function () {
  'use strict';

  var ENTITIES = ['tasks', 'shopping', 'meals', 'expenses', 'userProducts'];
  // Имя сущности в протоколе -> ключ в state приложения (в PWA «Мои продукты» — myProducts).
  var STATE_KEY = { tasks: 'tasks', shopping: 'shopping', meals: 'meals', expenses: 'expenses', userProducts: 'myProducts' };
  function stateKey(k) { return STATE_KEY[k] || k; }
  // Поля, которые знает только клиент: при слиянии сохраняем их из локальной записи.
  var CLIENT_EXTRA = {
    tasks: ['store', 'source'],
    shopping: ['source'],
    meals: ['source'],
    expenses: ['source'],
    userProducts: ['cat', 'state', 'piece', 'source']
  };

  var getState = null, toastFn = null, commitFn = null, onStatusChange = null;
  var applying = false;      // пока true — save() приложения не должен запускать sync
  var timer = null, syncing = false, queued = false;
  var lastError = '';
  var failures = 0;
  var SYNC_TIMEOUT_MS = 20000;

  function st() {
    var s = getState && getState();
    if (!s) return null;
    if (!s.sync || typeof s.sync !== 'object') {
      s.sync = { url: '', token: '', userId: 0, rev: 0, profileRev: 0, fp: {}, profileHash: '', lastSyncAt: '' };
    }
    var c = s.sync;
    if (!c.fp || typeof c.fp !== 'object') c.fp = {};
    return c;
  }
  function connected() { var c = st(); return !!(c && c.url && c.token); }
  function normUrl(u) {
    u = String(u || '').trim().replace(/\/+$/, '');
    if (!u) return '';
    if (!/^https?:\/\//i.test(u)) u = 'https://' + u;
    return u;
  }
  function isMixedUrl(u) {
    try { return typeof location !== 'undefined' && location.protocol === 'https:' && /^http:\/\//i.test(String(u || '').trim()); }
    catch (e) { return false; }
  }
  function canon(v) {
    // Детерминированный JSON: ключи объектов отсортированы -> сопоставимые отпечатки.
    if (v === null || typeof v !== 'object') return JSON.stringify(v === undefined ? null : v);
    if (Array.isArray(v)) return '[' + v.map(canon).join(',') + ']';
    var keys = Object.keys(v).sort();
    var out = [];
    for (var i = 0; i < keys.length; i++) out.push(JSON.stringify(keys[i]) + ':' + canon(v[keys[i]]));
    return '{' + out.join(',') + '}';
  }
  function fpOf(list) {
    var m = {};
    (list || []).forEach(function (r) {
      if (r && r.id) m[String(r.id)] = canon(r);
    });
    return m;
  }
  function fpAll(state) {
    var out = {};
    ENTITIES.forEach(function (k) { out[k] = fpOf(state[stateKey(k)]); });
    return out;
  }

  /* --- что отправить на сервер: изменённые записи + удалённые (tombstones) --- */
  function collectChanges(state) {
    var c = st();
    var changes = {}, tomb = {};
    var hasAny = false;
    ENTITIES.forEach(function (k) {
      var list = state[stateKey(k)] || [];
      var cur = fpOf(list);
      var prev = (c.fp && c.fp[k]) || {};
      var recs = [], dels = {};
      list.forEach(function (r) {
        if (!r || !r.id) return;
        var h = cur[String(r.id)];
        if (prev[String(r.id)] !== h) recs.push(r);
      });
      Object.keys(prev).forEach(function (id) {
        if (!(id in cur)) { dels[id] = new Date().toISOString(); }
      });
      if (recs.length) { changes[k] = recs; hasAny = true; }
      if (Object.keys(dels).length) { tomb[k] = dels; hasAny = true; }
    });
    return hasAny ? { changes: changes, tombstones: tomb } : null;
  }

  /* --- применение ответа сервера --- */
  function mergeRecord(k, rec, local) {
    var out = Object.assign({}, rec);
    var extras = CLIENT_EXTRA[k] || [];
    if (local) {
      extras.forEach(function (f) { if (local[f] !== undefined && out[f] === undefined) out[f] = local[f]; });
    }
    return out;
  }
  // Нормализация имени продукта (как shared.products.norm): для поиска дублей по имени.
  function normName(s) {
    return String(s || '').toLowerCase().replace(/ё/g, 'е').replace(/[«»"„“”]/g, ' ')
      .replace(/\u00a0/g, ' ').replace(/\s+/g, ' ').trim();
  }
  function applyResponse(state, res) {
    var changed = false, profileChanged = false;
    var changes = res.changes || {}, tomb = res.tombstones || {};
    ENTITIES.forEach(function (k) {
      var sk = stateKey(k);
      if (res.full) {
        // полный снимок: заменяем список целиком (tombstones сервер уже учёл),
        // но клиентские поля (store/source/cat/state/piece/...) сохраняем из локальных записей.
        var prevList = state[sk] || [];
        var prevById = {}, prevByName = {};
        prevList.forEach(function (r) {
          if (!r) return;
          if (r.id) prevById[String(r.id)] = r;
          if (k === 'userProducts') {
            var nn = normName(r.name);
            if (nn && !(nn in prevByName)) prevByName[nn] = r;
          }
        });
        var nextList = (changes[k] || []).map(function (rec) {
          var local = rec && rec.id ? prevById[String(rec.id)] || null : null;
          // Продукт мог сменить id (сервер усыновил uid другого устройства) — ищем по имени.
          if (!local && k === 'userProducts' && rec) local = prevByName[normName(rec.name)] || null;
          return mergeRecord(k, rec, local);
        });
        if (canon(nextList) !== canon(prevList)) changed = true;
        state[sk] = nextList;
        return;
      }
      var list = (state[sk] || []).slice();
      var byId = {};
      list.forEach(function (r, i) { if (r && r.id) byId[String(r.id)] = i; });
      (changes[k] || []).forEach(function (rec) {
        if (!rec || !rec.id) return;
        var id = String(rec.id);
        // userProducts уникальны по нормализованному имени: если сервер прислал продукт
        // с тем же именем, но другим id (создан на другом устройстве) — заменяем локальный дубль.
        if (k === 'userProducts') {
          var nn = normName(rec.name);
          var dup = -1;
          list.forEach(function (r, i) {
            if (dup < 0 && r && r.id && String(r.id) !== id && normName(r.name) === nn) dup = i;
          });
          if (dup >= 0) {
            list.splice(dup, 1);
            byId = {};
            list.forEach(function (r, i) { if (r && r.id) byId[String(r.id)] = i; });
            changed = true;
          }
        }
        if (id in byId) list[byId[id]] = mergeRecord(k, rec, list[byId[id]]);
        else { list.push(mergeRecord(k, rec, null)); byId[id] = list.length - 1; }
        changed = true;
      });
      var dels = tomb[k] || {};
      var delIds = Object.keys(dels);
      if (delIds.length) {
        var delSet = {};
        delIds.forEach(function (id) { delSet[id] = true; });
        var before = list.length;
        list = list.filter(function (r) { return !(r && r.id && delSet[String(r.id)]); });
        if (list.length !== before) changed = true;
      }
      state[sk] = list;
    });
    if (res.profile && res.profile.data && typeof res.profile.data === 'object') {
      state.profile = Object.assign({}, state.profile, res.profile.data);
      profileChanged = true;
    }
    return { changed: changed, profileChanged: profileChanged };
  }

  /* --- статус-чип --- */
  function renderStatus() {
    var el = document.getElementById('sync-status');
    if (!el) return;
    var c = st();
    if (!c || !c.url) { el.hidden = true; return; }
    el.hidden = false;
    var dot = el.querySelector('i'), txt = el.querySelector('span');
    if (!c.token) {
      el.className = 'status status--warn';
      if (txt) txt.textContent = 'Синхронизация: не подключена';
      el.title = 'Укажите URL сервера и введите код из команды /link в боте';
    } else if (lastError) {
      el.className = 'status status--warn';
      if (txt) txt.textContent = 'Синхронизация: ошибка';
      el.title = lastError;
    } else if (syncing) {
      el.className = 'status';
      if (txt) txt.textContent = 'Синхронизация…';
      el.title = '';
    } else {
      el.className = 'status status--ai';
      if (txt) txt.textContent = 'Синхронизировано';
      el.title = c.lastSyncAt ? 'Последняя синхронизация: ' + new Date(c.lastSyncAt).toLocaleString('ru-RU') : '';
    }
  }

  function notify(msg, kind) { if (toastFn) toastFn(msg, kind || ''); }

  /* fetch с таймаутом: «полумёртвая» сеть не должна вешать синхронизацию навсегда. */
  function fetchWithTimeout(url, opts, ms) {
    opts = opts || {};
    var ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    var t = null;
    if (ctrl) {
      opts.signal = ctrl.signal;
      t = setTimeout(function () { try { ctrl.abort(); } catch (e) {} }, ms || SYNC_TIMEOUT_MS);
    }
    return fetch(url, opts).then(function (res) {
      if (t) clearTimeout(t);
      return res;
    }, function (e) {
      if (t) clearTimeout(t);
      if (e && e.name === 'AbortError') throw new Error('Сервер синхронизации не ответил вовремя');
      throw e;
    });
  }

  /* --- главный цикл --- */
  function run() {
    if (!connected()) { renderStatus(); return Promise.resolve(); }
    if (syncing) { queued = true; return Promise.resolve(); }
    syncing = true; lastError = '';
    renderStatus();
    var c = st();
    var state = getState();
    var tokenSent = c.token;
    var retry = false;
    var payload = {
      base_rev: c.rev || null,
      base_profile_rev: c.profileRev || 0,
      changes: {},
      tombstones: {},
      profile: null
    };
    var d = collectChanges(state);
    if (d) { payload.changes = d.changes; payload.tombstones = d.tombstones; }
    var profileJson = canon(state.profile || {});
    if (profileJson !== c.profileHash) payload.profile = state.profile;
    var sentFp = fpAll(state);

    return fetchWithTimeout(c.url + '/sync', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + c.token },
      body: JSON.stringify(payload)
    }, SYNC_TIMEOUT_MS).then(function (res) {
      if (res.status === 401) {
        // токен отозван/истёк — выходим из подключения, данные остаются локально
        if (c.token === tokenSent) {
          disconnect(true);
          notify('Сессия синхронизации истекла — подключите устройство заново (команда /link в боте)', 'warn', true);
        }
        return null;
      }
      if (!res.ok) {
        return res.json().catch(function () { return null; }).then(function (b) {
          throw new Error((b && b.error) || 'Сервер синхронизации ответил ошибкой (' + res.status + ')');
        });
      }
      return res.json();
    }).then(function (res) {
      if (!res) return;
      // Пока запрос был в пути, состояние могли заменить (импорт/сброс) или переподключить аккаунт.
      if (getState() !== state || !c.token || c.token !== tokenSent) { queued = true; return; }
      // Правки/удаления, сделанные во время запроса, нельзя терять. Запоминаем их до
      // применения ответа, а отпечатки возвращаем к отправленным — тогда следующий sync
      // отправит эти правки/надгробия на сервер (а не пометит их как уже сохранённые).
      var diff = ENTITIES.map(function (k) {
        var list = state[stateKey(k)] || [], now = fpOf(list);
        return {
          k: k,
          edited: list.filter(function (r) { return r && r.id && now[String(r.id)] !== sentFp[k][String(r.id)]; }),
          deleted: Object.keys(sentFp[k] || {}).filter(function (id) { return !(id in now); })
        };
      });
      var profileEdited = canon(state.profile || {}) !== profileJson;
      if (profileEdited) res.profile = null; // не затираем профиль, изменённый во время запроса
      var r = applyResponse(state, res);
      c.rev = typeof res.rev === 'number' ? res.rev : c.rev;
      c.profileRev = typeof res.profile_rev === 'number' ? res.profile_rev : c.profileRev;
      var fp = fpAll(state);
      var hadLocal = false;
      diff.forEach(function (d) {
        var sk = stateKey(d.k), drop = {};
        d.edited.forEach(function (x) { drop[String(x.id)] = 1; });
        d.deleted.forEach(function (id) { drop[id] = 1; });
        if (d.edited.length || d.deleted.length) hadLocal = true;
        if (d.edited.length || d.deleted.length) {
          state[sk] = (state[sk] || []).filter(function (x) { return !(x && x.id && drop[String(x.id)]); }).concat(d.edited);
        }
        d.edited.forEach(function (x) {
          var id = String(x.id);
          if (sentFp[d.k] && sentFp[d.k][id] !== undefined) fp[d.k][id] = sentFp[d.k][id];
          else if (fp[d.k]) delete fp[d.k][id];
        });
        d.deleted.forEach(function (id) {
          if (sentFp[d.k] && sentFp[d.k][id] !== undefined) fp[d.k][id] = sentFp[d.k][id];
        });
      });
      c.fp = fp;
      c.profileHash = profileEdited ? profileJson : canon(state.profile || {});
      if (hadLocal) { r.changed = true; queued = true; }
      c.lastSyncAt = new Date().toISOString();
      failures = 0;
      applying = true;
      try { if (commitFn) commitFn(state, r); } finally { applying = false; }
      renderStatus();
    }).catch(function (e) {
      lastError = String((e && e.message) || e);
      failures += 1;
      retry = true;
      renderStatus();
    }).then(function () {
      syncing = false;
      if (queued) { queued = false; return schedule(0); }
      if (retry && connected()) {
        // Экспоненциальный бэкофф при сетевых сбоях/ошибках сервера (до 60 с).
        var delay = Math.min(60000, 2000 * Math.pow(2, Math.min(failures - 1, 5)));
        return schedule(delay);
      }
    });
  }
  function schedule(delay) {
    if (timer) clearTimeout(timer);
    timer = setTimeout(function () { timer = null; run(); }, delay || 0);
  }
  function syncNow() { return schedule(0); }
  function onLocalChange() {
    if (applying || !connected()) return;
    schedule(1500); // дебаунс: пачка правок -> один запрос
  }

  /* --- подключение/отключение --- */
  function post(path, body, withToken) {
    var c = st();
    var headers = { 'Content-Type': 'application/json' };
    if (withToken && c.token) headers['Authorization'] = 'Bearer ' + c.token;
    return fetchWithTimeout(c.url + path, { method: 'POST', headers: headers, body: JSON.stringify(body || {}) }, SYNC_TIMEOUT_MS)
      .then(function (res) {
        return res.json().catch(function () { return null; }).then(function (b) {
          if (!res.ok) {
            if (b && b.error) throw new Error(b.error);
            if (res.status === 405) {
              throw new Error('по адресу ' + c.url + ' нет Sync API бота (ответ 405). Укажите адрес сервера синхронизации — например http://127.0.0.1:8085, — а не адрес самого приложения');
            }
            throw new Error('Ошибка сервера (' + res.status + ')');
          }
          return b || {};
        });
      });
  }
  // Приняли новый токен. Если это тот же аккаунт на том же сервере (повторная привязка
  // после 401/отключения) — сохраняем курсор синхронизации (rev/отпечатки/профиль):
  // клиент догонит дельту с сервера, а правки/удаления без связи не потеряются.
  function adoptToken(c, res, prevUrl, url) {
    var sameAccount = !!(prevUrl && prevUrl === url && c.userId && c.userId === (res.user_id || 0) && c.rev > 0);
    c.token = res.token || '';
    c.userId = res.user_id || 0;
    if (!sameAccount) {
      // новое устройство/аккаунт/сервер — начинаем с чистого курсора и полного снимка
      c.rev = 0; c.profileRev = 0; c.fp = {}; c.profileHash = ''; c.lastSyncAt = '';
    }
  }
  function connect(urlRaw, code) {
    var c = st();
    var url = normUrl(urlRaw);
    if (!url) { notify('Укажите URL сервера синхронизации', 'warn'); return Promise.resolve(false); }
    if (isMixedUrl(url)) { notify('Страница открыта по HTTPS — браузер заблокирует HTTP-адрес синхронизации. Укажите https://', 'warn', 6500); return Promise.resolve(false); }
    code = String(code || '').trim().toUpperCase();
    if (code.length !== 6) { notify('Код привязки — 6 символов из команды /link в боте', 'warn'); return Promise.resolve(false); }
    var prevUrl = c.url;
    c.url = url;
    return post('/auth/pair', { code: code, device: navigator.userAgent.slice(0, 80) }, false).then(function (res) {
      adoptToken(c, res, prevUrl, url);
      notify('Устройство подключено — данные синхронизируются', 'ok');
      fillUI(); updateToBot();
      return syncNow();
    }).catch(function (e) {
      notify('Не удалось подключить: ' + ((e && e.message) || e), 'err');
      return false;
    });
  }
  function disconnect(silent) {
    var c = st();
    if (c && c.token) {
      // отзываем токен на сервере «в лучшем порядке» — локально чистим в любом случае
      try { post('/auth/unlink', {}, true).catch(function () {}); } catch (e) {}
    }
    if (c) {
      // Курсор (userId, rev, profileRev, fp, profileHash, lastSyncAt) сохраняем:
      // при повторной привязке того же аккаунта не будет повторной отправки всех записей
      // и не потеряются удаления, сделанные без связи.
      c.token = '';
    }
    lastError = '';
    if (!silent) { notify('Синхронизация отключена — данные остаются в этом браузере', ''); }
    fillUI(); updateToBot(); renderStatus();
  }
  function tryTelegramAuth() {
    try {
      var tg = window.Telegram && window.Telegram.WebApp;
      if (!tg || !tg.initData) return;
      var c = st();
      if (!c.url) { notify('Откройте этот бот с кнопкой приложения и повторите — синхронизация включится автоматически', 'warn', true); return; }
      if (c.token) return; // уже подключены
      post('/auth/telegram', { initData: tg.initData }, false).then(function (res) {
        adoptToken(c, res, c.url, c.url);
        notify('Telegram-приложение подключено к синхронизации', 'ok');
        fillUI(); updateToBot();
        return syncNow();
      }).catch(function () { /* вне Telegram initData нет — тихо выходим */ });
    } catch (e) {}
  }

  /* --- UI --- */
  function $(sel) { return document.querySelector(sel); }
  function fillUI() {
    var c = st();
    var urlEl = $('#sync-url'), codeEl = $('#sync-code'), info = $('#sync-info'), disc = $('#btn-sync-disconnect');
    if (urlEl && c && !urlEl.value) urlEl.value = c.url || '';
    if (info) {
      if (c && c.url && c.token) {
        info.hidden = false;
        info.textContent = 'Подключено' + (c.userId ? ' · пользователь ' + c.userId : '') +
          (c.lastSyncAt ? ' · последняя синхронизация: ' + new Date(c.lastSyncAt).toLocaleString('ru-RU') : '');
      } else info.hidden = true;
    }
    if (disc) disc.hidden = !(c && c.url);
    var codeWrap = $('#sync-code-wrap');
    if (codeWrap) codeWrap.hidden = !!(c && c.token);
  }
  function updateToBot() {
    // если синхронизация настроена — app.js скрывает кнопку «📤 В бот» (разовая отправка sendData)
    if (onStatusChange) { try { onStatusChange(); } catch (e) {} }
  }
  function bindUI() {
    var connectBtn = $('#btn-sync-connect'), discBtn = $('#btn-sync-disconnect'), nowBtn = $('#btn-sync-now');
    if (connectBtn) connectBtn.addEventListener('click', function () {
      connect($('#sync-url') ? $('#sync-url').value : '', $('#sync-code') ? $('#sync-code').value : '');
    });
    if (discBtn) discBtn.addEventListener('click', function () { disconnect(false); });
    if (nowBtn) nowBtn.addEventListener('click', function () {
      if (!connected()) { notify('Сначала подключите устройство (код из /link в боте)', 'warn'); return; }
      notify('Синхронизация…', ''); syncNow();
    });
    var codeEl = $('#sync-code');
    if (codeEl) codeEl.addEventListener('keydown', function (e) { if (e.key === 'Enter') { e.preventDefault(); if (connectBtn) connectBtn.click(); } });
  }

  /* --- запуск --- */
  function start(opts) {
    getState = opts.getState;
    toastFn = opts.toast;
    commitFn = opts.commit;
    onStatusChange = opts.onStatusChange || null;
    bindUI();
    fillUI();
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden && connected()) schedule(0);
    });
    window.addEventListener('online', function () { if (connected()) schedule(0); });
    setInterval(function () { if (connected() && !document.hidden) schedule(0); }, 60000);
    if (connected()) schedule(300);
    renderStatus();
  }

  window.SLA_SYNC = {
    start: start,
    onLocalChange: onLocalChange,
    syncNow: syncNow,
    connected: connected,
    connect: connect,
    disconnect: disconnect,
    tryTelegramAuth: tryTelegramAuth,
    fillUI: fillUI,
    renderStatus: renderStatus,
    isApplying: function () { return applying; }
  };
})();
