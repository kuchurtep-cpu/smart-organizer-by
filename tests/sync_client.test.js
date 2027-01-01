/* Тесты клиента синхронизации docs/sync.js (без браузера: Node 18+, стабы DOM и fetch).
 * Запуск: node tests/sync_client.test.js */
const assert = require('node:assert/strict');
const path = require('node:path');

let fetchHandler = async () => { throw new Error('fetch не настроен'); };
const calls = [];

global.window = globalThis;
global.document = {
  hidden: false,
  addEventListener() {},
  querySelector() { return null; },
  getElementById() { return null; }
};
if (typeof global.addEventListener !== 'function') global.addEventListener = () => {};
if (!global.navigator || !global.navigator.userAgent) {
  Object.defineProperty(global, 'navigator', { value: { userAgent: 'node-test' }, configurable: true });
}
global.setInterval = () => 0; // фоновый таймер sync.js в тестах не нужен
global.fetch = async (url, opts) => {
  const body = opts && opts.body ? JSON.parse(opts.body) : null;
  calls.push({ url: String(url), method: (opts && opts.method) || 'GET', headers: (opts && opts.headers) || {}, body });
  return fetchHandler(String(url), opts, body);
};

require(path.join(__dirname, '..', 'docs', 'sync.js'));
const SYNC = window.SLA_SYNC;
assert.ok(SYNC, 'docs/sync.js должен выставить window.SLA_SYNC');

function jsonResponse(status, data) {
  return { ok: status >= 200 && status < 300, status, json: async () => data };
}
const wait = (ms = 25) => new Promise((resolve) => setTimeout(resolve, ms));

function freshState() {
  return {
    profile: {},
    tasks: [],
    shopping: [],
    meals: [],
    expenses: [],
    myProducts: [],
    settings: { backendUrl: 'http://localhost:8000', apiToken: '' },
    sync: { url: '', token: '', userId: 0, rev: 0, profileRev: 0, fp: {}, profileHash: '', lastSyncAt: '' }
  };
}

let state = freshState();
let commits = [];
SYNC.start({
  getState: () => state,
  toast: () => {},
  commit: (st, meta) => { commits.push(meta || {}); },
  onStatusChange: () => {}
});

let passed = 0;
const failures = [];
async function test(name, fn) {
  calls.length = 0;
  try {
    await fn();
    passed++;
    console.log('  ok  ' + name);
  } catch (e) {
    failures.push(name);
    console.error('FAIL  ' + name + '\n      ' + ((e && e.stack) || e));
    process.exitCode = 1;
  }
}

async function main() {
  await test('полный снимок сохраняет клиентские поля (store/source/cat/state/piece)', async () => {
    state = freshState();
    commits = [];
    Object.assign(state.sync, { url: 'https://sync.example', token: 'tok', userId: 7, rev: 5, profileRev: 5 });
    state.tasks = [{ id: 't1', title: 'Хлеб', done: false, reminderAt: null, createdAt: '2026-12-30T10:00:00.000Z', store: 'Евроопт', source: 'manual' }];
    state.myProducts = [{ id: 'p1', name: 'Творог', per100: { kcal: 120 }, aliases: [], cat: 'Молочное', state: 'raw', piece: 15, source: 'my' }];
    state.shopping = [{ id: 'old', title: 'Старое', qty: 1, unit: 'шт', source: 'manual' }];
    fetchHandler = async (url) => {
      if (url.endsWith('/sync')) {
        return jsonResponse(200, {
          ok: true, rev: 11, profile_rev: 5, full: true, profile: null, tombstones: {},
          changes: {
            tasks: [{ id: 't1', title: 'Хлеб', done: false, reminded: false, reminderAt: null, createdAt: '2026-12-30T10:00:00Z', updatedAt: '2026-12-30T11:00:00Z' }],
            userProducts: [{ id: 'p1', name: 'Творог', per100: { kcal: 120 }, aliases: [], updatedAt: '2026-12-30T11:00:00Z' }]
          }
        });
      }
      throw new Error('unexpected ' + url);
    };
    SYNC.syncNow();
    await wait();
    assert.equal(state.tasks.length, 1);
    assert.equal(state.tasks[0].store, 'Евроопт', 'store из клиентской записи сохранён');
    assert.equal(state.tasks[0].source, 'manual');
    assert.equal(state.myProducts.length, 1);
    assert.equal(state.myProducts[0].state, 'raw', 'state из клиентской записи сохранён');
    assert.equal(state.myProducts[0].piece, 15, 'piece (вес штуки) сохранён');
    assert.equal(state.myProducts[0].cat, 'Молочное');
    assert.equal(state.myProducts[0].source, 'my');
    assert.equal(state.shopping.length, 0, 'запись, которой нет в полном снимке, удаляется локально');
    assert.equal(commits.length, 1);
    assert.equal(state.sync.rev, 11);
  });

  await test('дельта: userProducts с тем же именем, но другим id заменяет локальный дубль', async () => {
    state = freshState();
    Object.assign(state.sync, { url: 'https://sync.example', token: 'tok', userId: 7, rev: 5, profileRev: 5 });
    state.myProducts = [{ id: 'old-up', name: 'Творог', per100: { kcal: 100 }, aliases: [], state: 'raw', source: 'my' }];
    fetchHandler = async (url) => {
      if (url.endsWith('/sync')) {
        return jsonResponse(200, {
          ok: true, rev: 6, profile_rev: 5, full: false, profile: null, tombstones: {},
          changes: { userProducts: [{ id: 'new-up', name: 'творог', per100: { kcal: 150 }, aliases: [], updatedAt: '2026-12-30T11:00:00Z' }] }
        });
      }
      throw new Error('unexpected ' + url);
    };
    SYNC.syncNow();
    await wait();
    assert.equal(state.myProducts.length, 1, 'дубль по имени не появляется');
    assert.equal(state.myProducts[0].id, 'new-up');
    assert.equal(state.myProducts[0].per100.kcal, 150);
  });

  await test('полный снимок: продукт сменил id (усыновлён uid) — клиентские поля сохраняются по имени', async () => {
    state = freshState();
    commits = [];
    Object.assign(state.sync, { url: 'https://sync.example', token: 'tok', userId: 7, rev: 5, profileRev: 5 });
    state.myProducts = [{ id: 'old-id', name: 'Творог', per100: { kcal: 100 }, aliases: [], cat: 'Молочное', state: 'raw', piece: 15, source: 'my' }];
    fetchHandler = async (url) => {
      if (url.endsWith('/sync')) {
        return jsonResponse(200, {
          ok: true, rev: 12, profile_rev: 5, full: true, profile: null, tombstones: {},
          changes: { userProducts: [{ id: 'server-id', name: 'творог', per100: { kcal: 120 }, aliases: [], updatedAt: '2026-12-30T11:00:00Z' }] }
        });
      }
      throw new Error('unexpected ' + url);
    };
    SYNC.syncNow();
    await wait();
    assert.equal(state.myProducts.length, 1);
    assert.equal(state.myProducts[0].id, 'server-id');
    assert.equal(state.myProducts[0].piece, 15, 'piece сохранён по совпадению имени');
    assert.equal(state.myProducts[0].cat, 'Молочное');
    assert.equal(state.myProducts[0].source, 'my');
    // Повторный sync после полного снимка ничего не отправляет: отпечатки сняты с нового id,
    // а старый id не уходит надгробием (его не было в отпечатках).
    calls.length = 0;
    SYNC.syncNow();
    await wait();
    const syncCall = calls.find((x) => x.url.endsWith('/sync'));
    assert.ok(syncCall);
    assert.deepEqual(syncCall.body.changes, {}, 'после полного снимка расхождений нет');
    assert.deepEqual(syncCall.body.tombstones, {});
  });

  await test('отключение сохраняет курсор; удаление без связи уходит надгробием после повторной привязки', async () => {
    state = freshState();
    Object.assign(state.sync, { url: 'https://sync.example', token: 'tok1', userId: 7, rev: 7, profileRev: 7 });
    state.shopping = [{ id: 's1', title: 'Молоко', qty: 1, unit: 'л', bought: false, createdAt: '2026-12-30T10:00:00Z', estKop: 200 }];
    const serverRec = { id: 's1', title: 'Молоко', qty: 1, unit: 'л', estKop: 200, bought: false, store: null, createdAt: '2026-12-30T10:00:00Z', updatedAt: '2026-12-30T10:00:00Z' };
    fetchHandler = async (url) => {
      if (url.endsWith('/sync')) {
        return jsonResponse(200, { ok: true, rev: 7, profile_rev: 7, full: true, profile: null, tombstones: {}, changes: { shopping: [serverRec] } });
      }
      return jsonResponse(200, { ok: true });
    };
    SYNC.syncNow();
    await wait();
    assert.equal(state.sync.rev, 7);
    assert.ok(state.sync.fp.shopping && state.sync.fp.shopping.s1, 'отпечатки заполнены после синхронизации');

    SYNC.disconnect(false);
    await wait();
    assert.equal(state.sync.token, '');
    assert.equal(SYNC.connected(), false);
    assert.equal(state.sync.userId, 7, 'userId (курсор) сохранён');
    assert.equal(state.sync.rev, 7, 'rev сохранён');
    assert.ok(state.sync.fp.shopping.s1, 'отпечатки сохранены');

    // Без связи удаляем запись локально, затем привязываем тот же аккаунт заново.
    state.shopping = [];
    calls.length = 0;
    fetchHandler = async (url) => {
      if (url.endsWith('/auth/pair')) return jsonResponse(200, { ok: true, token: 'tok2', user_id: 7 });
      if (url.endsWith('/sync')) return jsonResponse(200, { ok: true, rev: 8, profile_rev: 7, full: false, profile: null, changes: {}, tombstones: {} });
      return jsonResponse(200, { ok: true });
    };
    await SYNC.connect('https://sync.example/', 'ABC123');
    await wait();
    const syncCall = calls.find((c) => c.url.endsWith('/sync'));
    assert.ok(syncCall, 'после привязки должен уйти /sync');
    assert.equal(syncCall.body.base_rev, 7, 'курсор rev передан на сервер');
    assert.ok(syncCall.body.tombstones.shopping && syncCall.body.tombstones.shopping.s1, 'удаление без связи отправлено как надгробие');
    assert.equal(state.sync.token, 'tok2');
    assert.equal(state.sync.userId, 7);
  });

  await test('привязка другого аккаунта сбрасывает курсор и отправляет локальные записи', async () => {
    state = freshState();
    Object.assign(state.sync, { url: 'https://sync.example', token: 'tok1', userId: 7, rev: 8, profileRev: 8 });
    state.shopping = [{ id: 's2', title: 'Хлеб', qty: 1, unit: 'шт', bought: false, createdAt: '2026-12-30T10:00:00Z', estKop: 100 }];
    calls.length = 0;
    fetchHandler = async (url) => {
      if (url.endsWith('/auth/pair')) return jsonResponse(200, { ok: true, token: 'tok3', user_id: 8 });
      if (url.endsWith('/sync')) return jsonResponse(200, { ok: true, rev: 1, profile_rev: 0, full: true, profile: null, changes: {}, tombstones: {} });
      return jsonResponse(200, { ok: true });
    };
    await SYNC.connect('https://sync.example', 'XYZ789');
    await wait();
    const syncCall = calls.find((c) => c.url.endsWith('/sync'));
    assert.ok(syncCall);
    assert.equal(syncCall.body.base_rev, null, 'для нового аккаунта — полный снимок');
    assert.ok(syncCall.body.changes.shopping && syncCall.body.changes.shopping[0].id === 's2', 'локальные записи уходят на сервер');
    assert.equal(state.sync.userId, 8);
    assert.equal(state.sync.rev, 1);
  });

  await test('правки и удаления во время запроса не теряются и уходят следующим sync', async () => {
    state = freshState();
    commits = [];
    Object.assign(state.sync, { url: 'https://sync.example', token: 'tok', userId: 7, rev: 5, profileRev: 5 });
    state.tasks = [
      { id: 't1', title: 'Старое', done: false, reminderAt: null, createdAt: '2026-12-30T10:00:00.000Z' },
      { id: 't2', title: 'Удалить', done: false, reminderAt: null, createdAt: '2026-12-30T10:00:00.000Z' }
    ];
    state.profile = { name: 'Старое имя' };
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    let callNo = 0;
    fetchHandler = async (url, opts, body) => {
      if (!url.endsWith('/sync')) throw new Error('unexpected ' + url);
      callNo += 1;
      if (callNo === 1) {
        await gate;
        return jsonResponse(200, {
          ok: true, rev: 6, profile_rev: 6, full: false, tombstones: {},
          changes: { tasks: [{ id: 't1', title: 'Старое', done: false, reminded: false, reminderAt: null, createdAt: '2026-12-30T10:00:00Z', updatedAt: '2026-12-30T11:00:00Z' }] },
          profile: { rev: 6, data: { name: 'Старое имя', city: 'Минск' } }
        });
      }
      // Повторный (автоматический) sync после применения ответа: принимаем правки клиента.
      return jsonResponse(200, {
        ok: true, rev: 7, profile_rev: 7, full: false, tombstones: {},
        changes: { tasks: body.changes.tasks || [] },
        profile: { rev: 7, data: body.profile || null }
      });
    };
    SYNC.syncNow();
    await wait();
    // Пока запрос в пути: редактируем t1, удаляем t2 и меняем профиль.
    state.tasks[0].title = 'Новое';
    state.tasks = state.tasks.filter((t) => t.id !== 't2');
    state.profile = { name: 'Новое имя' };
    release();
    await wait(60);
    // Клиент сам отправил повторный sync с правками/удалением/профилем (без ручного syncNow).
    const syncCalls = calls.filter((x) => x.url.endsWith('/sync'));
    assert.ok(syncCalls.length >= 2, 'после локальных правок во время запроса должен уйти повторный sync');
    const second = syncCalls[1];
    assert.equal(second.body.base_rev, 6);
    assert.equal(second.body.changes.tasks.length, 1);
    assert.equal(second.body.changes.tasks[0].title, 'Новое', 'правка, сделанная во время запроса, ушла на сервер');
    assert.ok(second.body.tombstones.tasks && second.body.tombstones.tasks.t2, 'удаление ушло надгробием');
    assert.equal(second.body.profile && second.body.profile.name, 'Новое имя', 'изменённый профиль ушёл на сервер');
    // Итог: ответ сервера применён (rev 7), но локальные правки не потеряны.
    assert.equal(state.sync.rev, 7);
    assert.equal(state.tasks.length, 1);
    assert.equal(state.tasks[0].id, 't1');
    assert.equal(state.tasks[0].title, 'Новое', 'правка, сделанная во время запроса, сохранена');
    assert.equal(state.profile.name, 'Новое имя', 'профиль, изменённый во время запроса, не затёрт ответом');
  });

  await test('устаревший ответ не применяется, если состояние заменили во время запроса', async () => {
    const oldState = freshState();
    state = oldState;
    commits = [];
    Object.assign(oldState.sync, { url: 'https://sync.example', token: 'tok', userId: 7, rev: 5, profileRev: 5 });
    oldState.tasks = [{ id: 't1', title: 'Старое', done: false, reminderAt: null, createdAt: '2026-12-30T10:00:00.000Z' }];
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    fetchHandler = async (url) => {
      if (url.endsWith('/sync')) {
        await gate;
        return jsonResponse(200, {
          ok: true, rev: 99, profile_rev: 99, full: true, profile: null, tombstones: {},
          changes: { tasks: [{ id: 'server', title: 'С сервера', done: false, reminderAt: null, createdAt: '2026-12-30T10:00:00Z' }] }
        });
      }
      throw new Error('unexpected ' + url);
    };
    SYNC.syncNow();
    await wait();
    // Импорт/сброс подменил объект состояния, пока запрос был в пути.
    const newState = freshState();
    newState.tasks = [{ id: 'imported', title: 'Из файла', done: false, reminderAt: null, createdAt: '2026-12-30T10:00:00.000Z' }];
    state = newState;
    release();
    await wait(40);
    assert.equal(commits.length, 0, 'ответ не должен применяться к подменённому состоянию');
    assert.deepEqual(newState.tasks.map((t) => t.id), ['imported'], 'новое состояние не изменено');
    assert.equal(newState.sync.rev, 0);
    assert.deepEqual(oldState.tasks.map((t) => t.id), ['t1'], 'старое состояние тоже не изменено');
  });

  await test('таймаут сети: понятная ошибка, бэкофф ~2 с, успех сбрасывает серию ошибок', async () => {
    state = freshState();
    commits = [];
    Object.assign(state.sync, { url: 'https://sync.example', token: 'tok', userId: 7, rev: 5, profileRev: 5 });
    const statusEl = { hidden: false, className: '', title: '', textContent: '', querySelector() { return { textContent: '' }; } };
    const origGetById = document.getElementById;
    document.getElementById = (id) => (id === 'sync-status' ? statusEl : null);
    try {
      calls.length = 0;
      fetchHandler = async () => {
        const err = new Error('The operation was aborted');
        err.name = 'AbortError';
        throw err;
      };
      const t0 = Date.now();
      SYNC.syncNow();
      await wait(60);
      assert.equal(calls.filter((c) => c.url.endsWith('/sync')).length, 1);
      assert.equal(statusEl.title, 'Сервер синхронизации не ответил вовремя', 'таймаут показан понятным сообщением');
      // Сразу после ошибки повтора нет — ждём экспоненциальный бэкофф (первая задержка 2 с).
      await wait(300);
      assert.equal(calls.filter((c) => c.url.endsWith('/sync')).length, 1, 'повтор не должен уходить мгновенно');
      // По истечении ~2 с уходит повторная попытка — на этот раз успешная.
      fetchHandler = async (url) => {
        if (url.endsWith('/sync')) {
          return jsonResponse(200, { ok: true, rev: 6, profile_rev: 5, full: false, profile: null, tombstones: {}, changes: {} });
        }
        throw new Error('unexpected ' + url);
      };
      while (Date.now() - t0 < 2400 && calls.filter((c) => c.url.endsWith('/sync')).length < 2) {
        await wait(50);
      }
      const n = calls.filter((c) => c.url.endsWith('/sync')).length;
      assert.ok(n >= 2, 'после бэкоффа должна быть повторная попытка');
      const elapsed = Date.now() - t0;
      assert.ok(elapsed >= 1900, 'повторная попытка не раньше ~2 с (прошло ' + elapsed + ' мс)');
      await wait(80);
      assert.equal(state.sync.rev, 6, 'успешная повторная попытка применила ответ');
      assert.notEqual(statusEl.title, 'Сервер синхронизации не ответил вовремя', 'ошибка сброшена после успеха');
    } finally {
      document.getElementById = origGetById;
    }
  });

  console.log('\nJS sync-клиент: пройдено ' + passed + ', провалено ' + failures.length);
  process.exit(failures.length ? 1 : 0);
}

main().catch((e) => { console.error(e); process.exit(1); });
