#!/usr/bin/env node
/* Проверка: если в docs/ изменились файлы приложения, версия CACHE в docs/sw.js должна быть поднята.
 *
 * Запуск:  node scripts/check-sw-cache.mjs <base-ref>
 * Примеры: node scripts/check-sw-cache.mjs HEAD~1
 *          node scripts/check-sw-cache.mjs origin/main
 *
 * В GitHub Actions скрипт вызывается из workflow .github/workflows/ci.yml:
 *  - push:         base = github.event.before (если это не первичная заливка ветки)
 *  - pull_request: base = origin/<base_ref>
 *
 * Код возврата: 0 — всё хорошо или проверка неприменима; 1 — версию кэша забыли поднять.
 * Требуется git и полная история до базовой точки (actions/checkout с fetch-depth: 0).
 */
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const baseArg = process.argv[2];

function git(args) {
  return execFileSync('git', args, { cwd: root, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim();
}

function fail(message) {
  console.error('❌ ' + message);
  process.exit(1);
}

if (!baseArg) {
  console.error('Использование: node scripts/check-sw-cache.mjs <base-ref>');
  process.exit(2);
}

let base;
try {
  base = git(['merge-base', baseArg, 'HEAD']);
} catch {
  console.log(`⚠️  Не удалось найти базовую точку «${baseArg}» (нужна история git). Проверка пропущена.`);
  process.exit(0);
}
const head = git(['rev-parse', 'HEAD']);
if (base === head) {
  console.log('ℹ️  Изменений относительно базы нет — проверка не требуется.');
  process.exit(0);
}

const changed = git(['diff', '--name-only', base, 'HEAD', '--', 'docs']).split(/\r?\n/).filter(Boolean);
// Файлы, которые реально отдаются браузеру и кэшируются service worker.
const APP_FILES = new Set([
  'docs/index.html', 'docs/style.css', 'docs/redesign.css', 'docs/products.js', 'docs/core.js', 'docs/parser.js',
  'docs/sync.js', 'docs/app.js', 'docs/redesign.js', 'docs/manifest.webmanifest', 'docs/icon.svg', 'docs/sw.js',
  'docs/icon-192.png', 'docs/icon-512.png', 'docs/icon-maskable-512.png', 'docs/icon-maskable.svg',
  'docs/apple-touch-icon.png'
]);
const touched = changed.filter((f) => APP_FILES.has(f.replace(/\\/g, '/')));
// Сам по себе sw.js без изменения версии CACHE — не повод падать (например, правка комментариев).
const assetChanged = touched.filter((f) => !f.endsWith('docs/sw.js'));

const readCache = (rev) => {
  const src = git(['show', `${rev}:docs/sw.js`]);
  const m = src.match(/const\s+CACHE\s*=\s*['"]([^'"]+)['"]/);
  return m ? m[1] : null;
};

const oldVersion = readCache(base);
const newVersion = readCache(head);
if (!newVersion) {
  fail('В docs/sw.js не найдена строка вида const CACHE = \'smartlife-by-vN\'.');
}

if (assetChanged.length === 0) {
  if (oldVersion !== newVersion) {
    console.log(`✅ Файлы приложения не менялись; версия CACHE поднята: ${oldVersion || '(нет)'} → ${newVersion}.`);
  } else {
    console.log('✅ Файлы приложения в docs/ не менялись — версию CACHE поднимать не нужно.');
  }
  process.exit(0);
}

if (oldVersion === newVersion) {
  fail(
    'В docs/ изменились файлы приложения (' + assetChanged.join(', ') + '), ' +
    `но версия CACHE в docs/sw.js осталась «${newVersion}».\n` +
    '   Поднимите её (например, smartlife-by-v3) и закоммитьте — иначе у пользователей останется старый кэш.'
  );
}
console.log(`✅ Версия CACHE поднята: ${oldVersion || '(нет)'} → ${newVersion}. Изменены: ${assetChanged.join(', ')}.`);
