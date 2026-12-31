/* Service Worker «Умный день · SmartLife BY».
 *
 * Стратегия: network-first для файлов своего origin — при наличии сети пользователь
 * сразу получает свежую версию приложения, а кэш служит запасным вариантом для офлайна.
 * (Раньше здесь был stale-while-revalidate, из-за которого после обновления фронтенда
 *  первый визит отдавал старые файлы.)
 *
 * Запросы к ИИ-бэкенду и любым внешним адресам не перехватываются и не кэшируются:
 * у них другой origin, и обработчик их пропускает.
 *
 * ВАЖНО: при изменении файлов в docs/ поднимайте версию CACHE (например, v2 -> v3) —
 * это удаляет устаревшие записи из кэша браузера. Забыть поможет проверка
 * `node scripts/check-sw-cache.mjs <base-ref>` и job sw-cache в GitHub Actions.
 */
const CACHE = 'smartlife-by-v19';
const ASSETS = [
  './', './index.html', './style.css', './products.js', './core.js', './parser.js', './sync.js', './app.js',
  './manifest.webmanifest', './icon.svg',
  './icon-192.png', './icon-512.png', './icon-maskable-512.png', './apple-touch-icon.png'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE).then((cache) => cache.addAll(ASSETS)).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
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

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  // Служебные файлы и запросы с заголовком Range не кэшируем и не подменяем.
  if (url.pathname.endsWith('/sw.js') || req.headers.has('range')) return;

  event.respondWith((async () => {
    try {
      const res = await fetch(req);
      if (res && res.ok && res.type === 'basic') {
        const copy = res.clone();
        caches.open(CACHE).then((cache) => cache.put(req, copy)).catch(() => {});
      }
      return res;
    } catch (err) {
      const cached = await cachedFallback(req);
      if (cached) return cached;
      throw err;
    }
  })());
});
