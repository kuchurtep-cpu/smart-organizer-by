/* Service Worker «Умный день · SmartLife BY».
 *
 * Стратегия: network-first для файлов своего origin — при наличии сети пользователь
 * сразу получает свежую версию приложения, а кэш служит запасным вариантом для офлайна.
 * На «полумёртвой» сети через 4 секунды отдаём кэш, не дожидаясь бесконечного запроса.
 *
 * Запросы к ИИ-бэкенду и любым внешним адресам не перехватываются и не кэшируются:
 * у них другой origin, и обработчик их пропускает.
 *
 * ВАЖНО: при изменении файлов в docs/ поднимайте версию CACHE (например, v2 -> v3) —
 * это удаляет устаревшие записи из кэша браузера. Забыть поможет проверка
 * `node scripts/check-sw-cache.mjs <base-ref>` и job sw-cache в GitHub Actions.
 */
const CACHE = 'smartlife-by-v21';
const CACHE_PREFIX = 'smartlife-by-';
const NETWORK_TIMEOUT_MS = 4000;
const ASSETS = [
  './', './index.html', './style.css', './redesign.css', './products.js', './core.js', './parser.js',
  './sync.js', './app.js', './redesign.js',
  './manifest.webmanifest', './icon.svg',
  './icon-192.png', './icon-512.png', './icon-maskable-512.png', './apple-touch-icon.png'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE)
      .then((cache) => cache.addAll(ASSETS.map((u) => new Request(u, { cache: 'reload' }))))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      // Чужие кэши того же origin не трогаем — удаляем только свои устаревшие.
      .then((keys) => Promise.all(
        keys.filter((k) => k.startsWith(CACHE_PREFIX) && k !== CACHE).map((k) => caches.delete(k))
      ))
      .then(() => self.clients.claim())
      .then(() => self.clients.matchAll({ type: 'window', includeUncontrolled: true }))
      .then((clients) => clients.forEach((client) => client.postMessage({ type: 'SW_UPDATED', version: CACHE })))
  );
});

async function cachedFallback(request) {
  const cache = await caches.open(CACHE);
  // Для переходов между страницами игнорируем query-строку (?ai=1, UTM-метки и т.п.),
  // затем пробуем отдать кэшированный index.html.
  if (request.mode === 'navigate') {
    const page = await cache.match(request, { ignoreSearch: true });
    return page || cache.match('./index.html');
  }
  return cache.match(request);
}

function cacheResponse(request, res) {
  if (!res || !res.ok || res.type !== 'basic') return;
  const copy = res.clone();
  caches.open(CACHE).then((cache) => cache.put(request, copy)).catch(() => {});
}

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  // Служебные файлы и запросы с заголовком Range не кэшируем и не подменяем.
  if (url.pathname.endsWith('/sw.js') || req.headers.has('range')) return;

  event.respondWith((async () => {
    const net = fetch(req.url, { cache: 'no-cache', credentials: 'same-origin' });
    let timer = null;
    const timeout = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error('network timeout')), NETWORK_TIMEOUT_MS);
    });
    try {
      const res = await Promise.race([net, timeout]);
      if (timer) clearTimeout(timer);
      cacheResponse(req, res);
      return res;
    } catch (err) {
      if (timer) clearTimeout(timer);
      // Сеть медленная/недоступна — пробуем кэш; если его нет, дожидаемся сети.
      const cached = await cachedFallback(req);
      if (cached) {
        net.then((res) => cacheResponse(req, res)).catch(() => {});
        return cached;
      }
      try {
        const res = await net;
        cacheResponse(req, res);
        return res;
      } catch (netErr) {
        throw netErr || err;
      }
    }
  })());
});
