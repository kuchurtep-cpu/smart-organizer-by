/* Сборка docs/products.js из единого справочника data/products_base.json.
 *
 * Запуск:
 *   node scripts/build-products.mjs           — перезаписать docs/products.js
 *   node scripts/build-products.mjs --check   — проверить, что docs/products.js актуален
 *
 * Единый источник истины — data/products_base.json: его же читают бэкенд и Telegram-бот.
 * После правки справочника запустите скрипт и поднимите CACHE в docs/sw.js.
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const SRC = path.join(ROOT, 'data', 'products_base.json');
const OUT = path.join(ROOT, 'docs', 'products.js');

function render() {
  const data = JSON.parse(fs.readFileSync(SRC, 'utf8'));
  const json = JSON.stringify(data, null, 2)
    .replace(/\u2028/g, '\\u2028')
    .replace(/\u2029/g, '\\u2029');
  return `/* Сгенерировано из data/products_base.json скриптом scripts/build-products.mjs.
 * НЕ редактируйте вручную: правьте data/products_base.json и пересобирайте файл.
 * Значения на 100 г / 100 мл. state: ready — готовый продукт (по умолчанию),
 * raw — сухой/сырой (только при явном указании «сухой», «сырой», «крупа»), any — не важно.
 * Источники: усреднённые открытые таблицы состава (USDA FoodData Central, таблицы Скурихина,
 * этикетки производителей). Данные справочные — ориентируйтесь на упаковку.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.SLA_PRODUCTS = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  var DATA = ${json};
  return {
    version: DATA.version,
    products: DATA.products,
    keys: DATA.keys,
    categories: Array.from(new Set(DATA.products.map(function (p) { return p.cat; })))
  };
});
`;
}

const expected = render();
if (process.argv.includes('--check')) {
  const current = fs.existsSync(OUT) ? fs.readFileSync(OUT, 'utf8') : '';
  if (current !== expected) {
    console.error('docs/products.js не совпадает с data/products_base.json — запустите: node scripts/build-products.mjs');
    process.exit(1);
  }
  console.log('docs/products.js актуален (' + JSON.parse(fs.readFileSync(SRC, 'utf8')).products.length + ' продуктов)');
} else {
  fs.writeFileSync(OUT, expected, 'utf8');
  console.log('docs/products.js обновлён (' + JSON.parse(fs.readFileSync(SRC, 'utf8')).products.length + ' продуктов)');
}
