/* Запуск: node tests/core.test.js (Node 18+, без зависимостей) */
const assert = require('node:assert/strict');
const CORE = require('../docs/core.js');
const P = require('../docs/products.js');
const PARSER = require('../docs/parser.js');
let passed = 0;
function test(name, fn) { try { fn(); passed++; console.log('  ok  ' + name); } catch (e) { console.error('FAIL  ' + name + '\n      ' + e.message); process.exitCode = 1; } }
const NOW = new Date(2026, 11, 27, 14, 0, 0); // 27.12.2026 14:00 локально
function parse(t, now) { return PARSER.parseText(t, now || NOW); }

console.log('Деньги');
test('toKop: строки и числа', () => {
  assert.equal(CORE.toKop('2,50'), 250); assert.equal(CORE.toKop('2.5'), 250); assert.equal(CORE.toKop('15'), 1500);
  assert.equal(CORE.toKop(2.5), 250); assert.equal(CORE.toKop(''), 0); assert.equal(CORE.toKop('0,05'), 5);
  assert.equal(CORE.toKop('1 234,56'), 123456);
});
test('fmtBYN', () => { assert.equal(CORE.fmtBYN(250), '2,50 BYN'); assert.equal(CORE.fmtBYN(5), '0,05 BYN'); assert.equal(CORE.fmtBYN(123456), '1234,56 BYN'); });

console.log('Нормы КБЖУ (Миффлин–Сан Жеор)');
test('мужчина 30 лет, 180 см, 80 кг, 1.55', () => {
  const n = CORE.calcNutrition({ sex: 'male', age: 30, height: 180, weight: 80, activity: 1.55, goal: 'maintain' });
  assert.equal(n.bmr, 1780); assert.equal(n.tdee, 2759); assert.equal(n.kcal, 2760);
  assert.equal(n.protein, 112); assert.equal(n.fat, 72); assert.equal(n.carbs, 416);
});
test('женщина 30 лет, 165 см, 60 кг, 1.375', () => {
  const n = CORE.calcNutrition({ sex: 'female', age: 30, height: 165, weight: 60, activity: 1.375, goal: 'maintain' });
  assert.equal(n.bmr, 1320); assert.equal(n.tdee, 1815); assert.equal(n.kcal, 1820);
  assert.equal(n.protein, 84); assert.equal(n.fat, 54); assert.equal(n.carbs, 250);
  assert.equal(n.norms.Fe, 18); assert.equal(n.norms.C, 90);
});
test('похудение −15% и белок 1,6 г/кг', () => {
  const n = CORE.calcNutrition({ sex: 'male', age: 30, height: 180, weight: 80, activity: 1.55, goal: 'lose' });
  assert.equal(n.kcal, 2350); assert.equal(n.protein, 128); assert.equal(n.fat, 72);
  assert.equal(n.carbs, 298);
});
test('цели: поддержание, похудение −5% / −10% / −15%, набор', () => {
  const vals = CORE.GOALS.map(g => g.value);
  assert.deepEqual(vals, ['maintain', 'lose_5', 'lose_10', 'lose', 'gain']);
  assert.equal(CORE.GOALS.find(g => g.value === 'maintain').label, 'Поддержание веса');
  assert.equal(CORE.GOALS.find(g => g.value === 'lose_5').label, 'Похудение −5% (мягкое)');
  assert.equal(CORE.GOALS.find(g => g.value === 'lose_10').label, 'Похудение −10% (умеренное)');
  assert.equal(CORE.GOALS.find(g => g.value === 'lose').label, 'Похудение −15% (активное)');
  const base = { sex: 'male', age: 30, height: 180, weight: 80, activity: 1.55 };
  const m = CORE.calcNutrition(Object.assign({}, base, { goal: 'maintain' }));
  const l5 = CORE.calcNutrition(Object.assign({}, base, { goal: 'lose_5' }));
  const l10 = CORE.calcNutrition(Object.assign({}, base, { goal: 'lose_10' }));
  const l15 = CORE.calcNutrition(Object.assign({}, base, { goal: 'lose' }));
  assert.equal(m.kcal, 2760);
  assert.equal(l5.kcal, 2620); assert.equal(l5.goalApplied, 'lose_5');
  assert.equal(l5.protein, 128); assert.equal(l5.fat, 72); assert.equal(l5.carbs, 365);
  assert.equal(l10.kcal, 2480); assert.equal(l10.goalApplied, 'lose_10');
  assert.equal(l10.carbs, 330);
  assert.equal(l15.kcal, 2350); assert.equal(l15.goalApplied, 'lose');
  assert.ok(l5.kcal > l10.kcal && l10.kcal > l15.kcal && m.kcal > l5.kcal);
});
test('ИМТ < 18.5: дефицит −5% и −10% тоже отключается', () => {
  for (const goal of ['lose_5', 'lose_10']) {
    const n = CORE.calcNutrition({ sex: 'female', age: 22, height: 170, weight: 50, activity: 1.2, goal });
    assert.ok(n.bmi < 18.5, goal + ': bmi=' + n.bmi);
    assert.equal(n.goalApplied, 'maintain', goal);
    assert.equal(n.kcal, n.tdee, goal);
    assert.ok(n.warnings.some(w => w.indexOf('18,5') !== -1), goal);
  }
});
test('беременность: дефицит отключается', () => {
  const n = CORE.calcNutrition({ sex: 'female', age: 28, height: 168, weight: 62, activity: 1.375, goal: 'lose', special: 'pregnant' });
  assert.equal(n.goalApplied, 'maintain'); assert.ok(n.warnings.length >= 1);
  assert.ok(n.warnings.some(w => w.indexOf('надбавку') !== -1), 'предупреждение о неучтённой надбавке');
});
test('беременность/ГВ: дефицит отключается для всех вариантов похудения', () => {
  for (const special of ['pregnant', 'lactating']) {
    for (const goal of ['lose_5', 'lose_10', 'lose']) {
      const n = CORE.calcNutrition({ sex: 'female', age: 28, height: 168, weight: 62, activity: 1.375, goal, special });
      assert.equal(n.goalApplied, 'maintain', special + '/' + goal);
    }
  }
});
test('ИМТ 18,46 (округлённо 18,5): дефицит всё равно отключается', () => {
  const n = CORE.calcNutrition({ sex: 'female', age: 22, height: 170, weight: 53.35, activity: 1.2, goal: 'lose_5' });
  assert.equal(n.bmi, 18.5); // округлённый ИМТ показывает 18,5
  assert.equal(n.goalApplied, 'maintain'); // но сравнение идёт по неокруглённому 18,46
  assert.ok(n.warnings.some(w => w.indexOf('18,5') !== -1));
});
test('подросток: дефицит отключён для lose_5/lose_10/lose, белок как при поддержании', () => {
  for (const goal of ['lose_5', 'lose_10', 'lose']) {
    const n = CORE.calcNutrition({ sex: 'male', age: 16, height: 175, weight: 65, activity: 1.55, goal });
    assert.equal(n.goalApplied, 'maintain', goal);
    assert.equal(n.kcal, 2590, goal); // TDEE 2586,6 → без дефицита, округление до 10
    assert.equal(n.protein, 91, goal); // 1,4 г/кг × 65 кг
    assert.ok(n.warnings.some(w => w.indexOf('18+') !== -1), goal);
  }
});
test('ИМТ < 18.5: похудение отключается', () => {
  const n = CORE.calcNutrition({ sex: 'female', age: 22, height: 170, weight: 50, activity: 1.2, goal: 'lose' });
  assert.ok(n.bmi < 18.5); assert.equal(n.goalApplied, 'maintain'); assert.equal(n.kcal, n.tdee);
});
test('пол калорий не ниже безопасного минимума', () => {
  const n = CORE.calcNutrition({ sex: 'female', age: 60, height: 150, weight: 45, activity: 1.2, goal: 'lose' });
  assert.ok(n.kcal >= 1110, 'калории: ' + n.kcal); assert.ok(n.warnings.length >= 1);
  const n2 = CORE.calcNutrition({ sex: 'female', age: 35, height: 150, weight: 50, activity: 1.2, goal: 'lose' });
  assert.equal(n2.kcal, 1200); assert.ok(n2.warnings.some(w => w.indexOf('минимум') !== -1), JSON.stringify(n2.warnings));
});
test('нормы витаминов зависят от пола/возраста', () => {
  const m = CORE.calcNutrition({ sex: 'male', age: 35 }).norms, f = CORE.calcNutrition({ sex: 'female', age: 35 }).norms, f60 = CORE.calcNutrition({ sex: 'female', age: 70 }).norms;
  assert.equal(m.D, 15); assert.equal(m.B12, 2.4); assert.equal(m.Fe, 10); assert.equal(m.Ca, 1000);
  assert.equal(f.Fe, 18); assert.equal(f60.Fe, 10); assert.equal(f60.Ca, 1200);
});

console.log('Бюджет');
test('дневной лимит из месячного', () => {
  const p = { monthlyBudget: '3100' };
  assert.equal(CORE.dailyBudgetKop(p, new Date(2026, 11, 27)), 10000); // декабрь: 31 день
  assert.equal(CORE.dailyBudgetKop({ monthlyBudget: '3100', dailyBudget: '80' }, new Date(2026, 11, 27)), 8000);
});
test('статистика месяца', () => {
  const ex = [
    { amountKop: 500, category: 'Продукты', store: 'Евроопт', at: new Date(2026, 11, 1, 10).toISOString() },
    { amountKop: 1500, category: 'Кафе и доставка', store: 'Другой', at: new Date(2026, 11, 27, 12).toISOString() },
    { amountKop: 999, category: 'Транспорт', store: 'Другой', at: new Date(2026, 10, 15, 12).toISOString() }
  ];
  const s = CORE.monthStats(ex, { monthlyBudget: '3100' }, '2026-12');
  assert.equal(s.spent, 2000); assert.equal(s.left, 308000); assert.equal(s.count, 2);
  assert.equal(s.byCategory[0].name, 'Кафе и доставка'); assert.equal(s.byCategory[0].kop, 1500);
  // daysLeft/avgPerDay зависят от реальной текущей даты — считаем ожидание динамически,
  // чтобы тест не «протухал» на следующий день (YYYY-MM сравним лексикографически)
  const nowD = new Date();
  const curMk = nowD.getFullYear() + '-' + String(nowD.getMonth() + 1).padStart(2, '0');
  const dim = 31; // декабрь 2026
  const daysLeft = curMk === '2026-12' ? dim - nowD.getDate() + 1 : (curMk < '2026-12' ? dim : 0);
  // Для прошедшего месяца (curMk > '2026-12') core считает dayOfMonth = dim, для будущего — 0.
  const dayOfMonth = curMk === '2026-12' ? nowD.getDate() : (curMk > '2026-12' ? dim : 0);
  assert.equal(s.daysLeft, daysLeft);
  assert.equal(s.avgPerDay, dayOfMonth > 0 ? Math.round(2000 / dayOfMonth) : 0);
  assert.equal(s.count, 2);
  assert.equal(s.list.length, 2); assert.equal(s.list[0].category, 'Кафе и доставка');
});
test('категории и магазины', () => {
  assert.equal(CORE.detectCategory('такси домой'), 'Транспорт');
  assert.equal(CORE.detectCategory('аптека', ''), 'Здоровье и аптека');
  assert.equal(CORE.detectCategory('молоко', 'Евроопт'), 'Продукты');
  assert.equal(CORE.findStore('купил в Копеечке'), 'Копеечка');
  assert.equal(CORE.findStore('зашёл в Евроопт и Хит'), 'Евроопт');
  assert.equal(CORE.findStore('просто текст'), '');
});

console.log('Справочник продуктов');
test('целостность базы', () => {
  assert.ok(P.products.length >= 110, 'продуктов: ' + P.products.length);
  const names = new Set();
  P.products.forEach(p => {
    assert.ok(!names.has(p.name), 'дубль имени: ' + p.name); names.add(p.name);
    CORE.SUM_KEYS.forEach(k => { assert.equal(typeof p.per100[k], 'number', p.name + '.' + k); assert.ok(p.per100[k] >= 0, p.name + '.' + k + ' < 0'); });
    assert.ok(p.aliases.length >= 1, p.name);
  });
});
test('поиск продукта по словоформам', () => {
  assert.equal(PARSER.matchProduct('2 яйца').name, 'Яйцо куриное');
  assert.equal(PARSER.matchProduct('куриной грудки').name, 'Куриная грудка (готовая)');
  assert.equal(PARSER.matchProduct('200 г гречки').name, 'Гречка варёная');
  assert.equal(PARSER.matchProduct('стакан кефира').name, 'Кефир 2,5%');
  assert.equal(PARSER.matchProduct('кофе с молоком').name, 'Кофе с молоком без сахара');
  assert.equal(PARSER.matchProduct('яблоко').name, 'Яблоко');
  assert.equal(PARSER.matchProduct('творог 5%').name, 'Творог 5%');
});
test('каталог: 123 продукта и явные сырые/сухие позиции', () => {
  assert.equal(P.products.length, 123);
  assert.equal(P.keys.length, 20);
  const raw = P.products.filter(p => p.state === 'raw').map(p => p.name);
  ['Гречка сухая крупа', 'Рис сухой', 'Куриная грудка (сырая)', 'Макароны сухие', 'Овсяные хлопья (сухие)'].forEach(n => assert.ok(raw.includes(n), 'нет сырого продукта: ' + n));
  P.products.forEach(p => assert.ok(['ready', 'raw', 'any'].includes(p.state), p.name + ': state=' + p.state));
});
test('синонимы и морфология продуктов', () => {
  assert.equal(PARSER.matchProduct('гречка').name, 'Гречка варёная');
  assert.equal(PARSER.matchProduct('гречневая каша').name, 'Гречка варёная');
  assert.equal(PARSER.matchProduct('гречневой каши').name, 'Гречка варёная');
  assert.equal(PARSER.matchProduct('яйцо').name, 'Яйцо куриное');
  assert.equal(PARSER.matchProduct('яйца').name, 'Яйцо куриное');
  assert.equal(PARSER.matchProduct('куриная грудка').name, 'Куриная грудка (готовая)');
  assert.equal(PARSER.matchProduct('филе куриное').name, 'Куриная грудка (готовая)');
  assert.equal(PARSER.matchProduct('творог 5%').name, 'Творог 5%');
});
test('хлебец: отдельный продукт, piece=10 г, граммы важнее штуки', () => {
  assert.equal(PARSER.matchProduct('хлебец').name, 'Хлебец');
  assert.equal(PARSER.matchProduct('хлебцев').name, 'Хлебец');
  assert.equal(PARSER.matchProduct('2 хлебца').name, 'Хлебец');
  assert.equal(PARSER.matchProduct('45 г хлеба').name, 'Хлеб ржаной');
  const r1 = parse('Съел 2 хлебца');
  assert.equal(r1.items[0].name, 'Хлебец');
  assert.equal(r1.items[0].grams, 20); // 2 × 10 г
  const r2 = parse('Съел 18 г хлебцев');
  assert.equal(r2.items[0].name, 'Хлебец');
  assert.equal(r2.items[0].grams, 18); // явные граммы перебивают вес штуки
  const r3 = parse('Съел 45 г хлеба');
  assert.equal(r3.items[0].name, 'Хлеб ржаной');
  assert.equal(r3.items[0].grams, 45);
});
test('сырое и готовое: по умолчанию готовый продукт, «сухой/сырой/крупа» — сырой', () => {
  const food = (t) => { const r = parse(t); assert.equal(r && r.type, 'food', t); return r; };
  let r = food('Съел 200 г гречки');
  assert.equal(r.items[0].name, 'Гречка варёная'); assert.equal(r.calories, 220); assert.equal(r.items[0].source, 'base');
  r = food('Съел 200 г сухой гречки');
  assert.equal(r.items[0].name, 'Гречка сухая крупа'); assert.equal(r.calories, 658);
  assert.equal(food('Съел 200 г гречки сухой').items[0].name, 'Гречка сухая крупа');
  assert.equal(food('Съел 200 г риса').calories, 260);
  r = food('Съел 200 г сухого риса');
  assert.equal(r.items[0].name, 'Рис сухой'); assert.equal(r.calories, 688);
  assert.equal(food('Съел 200 г куриной грудки').calories, 330);
  r = food('Съел 200 г сырой куриной грудки');
  assert.equal(r.items[0].name, 'Куриная грудка (сырая)'); assert.equal(r.calories, 240);
  assert.equal(food('Съел 200 г овсянки').items[0].name, 'Овсянка на воде');
  assert.equal(food('Съел 200 г овсянки').calories, 176);
  r = food('Съел 200 г сухой овсянки');
  assert.equal(r.items[0].name, 'Овсяные хлопья (сухие)'); assert.equal(r.calories, 704);
  assert.equal(food('Съел 200 г макарон').calories, 300);
  r = food('Съел 200 г сухих макарон');
  assert.equal(r.items[0].name, 'Макароны сухие'); assert.equal(r.calories, 688);
  assert.equal(food('Съел 150 г гречневой каши').items[0].name, 'Гречка варёная');
  // Маркер в скобках (так называют позиции ИИ) и «с сыром» (это не сырой продукт)
  assert.equal(PARSER.matchProduct('Куриная грудка (сырая)').name, 'Куриная грудка (сырая)');
  assert.equal(PARSER.matchProduct('Макароны (сухие)').name, 'Макароны сухие');
  assert.equal(PARSER.matchProduct('Куриная грудка с сыром').name, 'Куриная грудка (готовая)');
  const rawItems = PARSER.resolveFoodItems([{ name: 'Куриная грудка (сырая)', grams: 200, calories: 220, protein: 46.2, fat: 3.8, carbs: 0 }], P.products);
  assert.equal(rawItems[0].name, 'Куриная грудка (сырая)'); assert.equal(rawItems[0].source, 'base'); assert.equal(rawItems[0].kcal, 240);
});
test('itemPer100 и иерархия «Мои продукты -> база -> ИИ»', () => {
  const per = PARSER.itemPer100({ grams: 250, kcal: 200, p: 10, f: 8, c: 20 });
  assert.equal(per.kcal, 80); assert.equal(per.p, 4); assert.equal(per.f, 3.2); assert.equal(per.c, 8);
  // без «Моих продуктов» — значения базового справочника
  let items = PARSER.resolveFoodItems([{ name: 'Гречка', grams: 200, kcal: 999, p: 99, f: 99, c: 99 }], P.products);
  assert.equal(items[0].source, 'base'); assert.equal(items[0].name, 'Гречка варёная'); assert.equal(items[0].kcal, 220);
  // «Мои продукты» важнее базы (150 ккал/100 г -> 300 ккал на 200 г)
  const my = [{ id: 'my-1', name: 'Гречка', cat: 'Мои продукты', state: 'any', piece: 0, per100: { kcal: 150, p: 5, f: 1, c: 30 }, aliases: ['гречка'], source: 'my' }];
  const catalog = my.concat(P.products);
  items = PARSER.resolveFoodItems([{ name: 'Гречка', grams: 200, kcal: 999 }], catalog);
  assert.equal(items[0].source, 'my'); assert.equal(items[0].name, 'Гречка'); assert.equal(items[0].kcal, 300);
  // неизвестное блюдо — округлённая оценка ИИ с source='ai'
  items = PARSER.resolveFoodItems([{ name: 'Авторское блюдо шефа', grams: 250, calories: 512, protein: 25.5, fat: 20.2, carbs: 44.4 }], catalog);
  assert.equal(items.length, 1); assert.equal(items[0].source, 'ai'); assert.equal(items[0].kcal, 512); assert.equal(items[0].p, 25.5);
  // смешанный набор: каталог + ИИ
  items = PARSER.resolveFoodItems([
    { name: 'Гречка', grams: 200, kcal: 999 },
    { name: 'Авторское блюдо шефа', grams: 250, calories: 512, protein: 25.5, fat: 20.2, carbs: 44.4 }
  ], catalog);
  assert.deepEqual(items.map(i => i.source), ['my', 'ai']);
  assert.equal(items[0].kcal + items[1].kcal, 812);
});
test('локальный парсер учитывает «Мои продукты»', () => {
  const my = [
    { id: 'my-1', name: 'Мой протеиновый батончик', cat: 'Мои продукты', state: 'any', piece: 60, per100: { kcal: 380, p: 30, f: 12, c: 35 }, aliases: ['протеиновый батончик'], source: 'my' },
    { id: 'my-2', name: 'Гречка', cat: 'Мои продукты', state: 'any', piece: 0, per100: { kcal: 150, p: 5, f: 1, c: 30 }, aliases: ['гречка'], source: 'my' }
  ];
  const catalog = my.concat(P.products);
  let r = PARSER.parseText('Съел протеиновый батончик', NOW, { products: catalog });
  assert.equal(r.items[0].name, 'Мой протеиновый батончик'); assert.equal(r.items[0].source, 'my');
  assert.equal(r.items[0].grams, 60); assert.equal(r.items[0].kcal, 228);
  r = PARSER.parseText('Съел 200 г гречки', NOW, { products: catalog });
  assert.equal(r.items[0].name, 'Гречка'); assert.equal(r.items[0].source, 'my'); assert.equal(r.items[0].kcal, 300);
  // без «Моих продуктов» та же фраза считается по базе
  r = PARSER.parseText('Съел 200 г гречки', NOW);
  assert.equal(r.items[0].name, 'Гречка варёная'); assert.equal(r.items[0].kcal, 220);
});

console.log('Локальный парсер: расходы');
test('Купил молоко в Евроопте за 2.50', () => {
  const r = parse('Купил молоко в Евроопте за 2.50');
  assert.equal(r.type, 'expense'); assert.equal(r.amount_byn, 2.5); assert.equal(r.store, 'Евроопт');
  assert.equal(r.title, 'Молоко'); assert.equal(r.category, 'Продукты');
});
test('2 руб 50 коп', () => {
  const r = parse('Купил хлеб в Копеечке за 2 руб 50 коп');
  assert.equal(r.type, 'expense'); assert.equal(r.amount_byn, 2.5); assert.equal(r.store, 'Копеечка'); assert.equal(r.title, 'Хлеб');
});
test('Потратил 15 рублей на такси', () => {
  const r = parse('Потратил 15 рублей на такси');
  assert.equal(r.type, 'expense'); assert.equal(r.amount_byn, 15); assert.equal(r.category, 'Транспорт'); assert.equal(r.title, 'Такси');
});
test('Обед в кафе за 12,40', () => {
  const r = parse('Обед в кафе за 12,40');
  assert.equal(r.type, 'expense'); assert.equal(r.amount_byn, 12.4); assert.equal(r.category, 'Кафе и доставка');
});
test('Купил 2 литра молока за 5 рублей', () => {
  const r = parse('Купил 2 литра молока за 5 рублей');
  assert.equal(r.type, 'expense'); assert.equal(r.amount_byn, 5);
});
test('Купил молоко в Евроопте (без суммы) — черновик расхода без суммы', () => {
  const r = parse('Купил молоко в Евроопте');
  assert.equal(r.type, 'expense'); assert.equal(r.title, 'Молоко'); assert.equal(r.amount_byn, null); assert.equal(r.store, 'Евроопт'); assert.equal(r.category, 'Продукты');
});
test('Купил хлеб в Копеечке без суммы — расход, сумму попросит превью', () => {
  const r = parse('Купил хлеб в Копеечке');
  assert.equal(r.type, 'expense'); assert.equal(r.title, 'Хлеб'); assert.equal(r.amount_byn, null); assert.equal(r.store, 'Копеечка');
});
test('Обед в кафе за 15 рублей — расход, а не еда', () => {
  const r = parse('Обед в кафе за 15 рублей');
  assert.equal(r.type, 'expense'); assert.equal(r.amount_byn, 15); assert.equal(r.category, 'Кафе и доставка');
});
test('Молоко в Евроопте за 2.50 без глагола — расход', () => {
  const r = parse('Молоко в Евроопте за 2.50');
  assert.equal(r.type, 'expense'); assert.equal(r.amount_byn, 2.5); assert.equal(r.store, 'Евроопт'); assert.equal(r.title, 'Молоко');
});

console.log('Локальный парсер: питание');
test('Съел 200г гречки', () => {
  const r = parse('Съел 200г гречки');
  assert.equal(r.type, 'food'); assert.equal(r.items.length, 1); assert.equal(r.items[0].name, 'Гречка варёная');
  assert.equal(r.items[0].grams, 200); assert.equal(r.items[0].kcal, 220); assert.equal(r.meal_type, 'Обед');
});
test('Съел 2 яйца и гречку 200 г', () => {
  const r = parse('Съел 2 яйца и гречку 200 г');
  assert.equal(r.items.length, 2); assert.equal(r.items[0].name, 'Яйцо куриное'); assert.equal(r.items[0].grams, 110);
  assert.equal(r.items[1].grams, 200); assert.equal(r.calories, 173 + 220);
});
test('Съел 150 г куриной грудки и 200 г риса', () => {
  const r = parse('Съел 150 г куриной грудки и 200 г риса');
  assert.equal(r.items.length, 2); assert.equal(r.items[0].name, 'Куриная грудка (готовая)');
  assert.ok(Math.abs(r.items[0].kcal - 248) <= 1); assert.equal(r.items[1].kcal, 260); assert.equal(r.items[1].grams, 200);
});
test('Выпил стакан кефира', () => {
  const r = parse('Выпил стакан кефира');
  assert.equal(r.items[0].name, 'Кефир 2,5%'); assert.equal(r.items[0].grams, 200); assert.equal(r.meal_type, 'Обед');
});
test('На завтрак съел овсянку 250 г', () => {
  const r = parse('На завтрак съел овсянку 250 г');
  assert.equal(r.items[0].name, 'Овсянка на воде'); assert.equal(r.items[0].grams, 250); assert.equal(r.meal_type, 'Завтрак');
});
test('Съел банан и 2 ст.л. растительного масла', () => {
  const r = parse('Съел банан и 2 ст.л. растительного масла');
  assert.equal(r.items.length, 2); assert.equal(r.items[0].grams, 100); assert.equal(r.items[1].name, 'Масло растительное'); assert.equal(r.items[1].grams, 30);
});
test('Съел гречку с котлетой', () => {
  const r = parse('Съел гречку с котлетой');
  assert.equal(r.items.length, 2);
});
test('Неизвестный продукт → null', () => { assert.equal(parse('Съел 200 г волшебного зелья'), null); });
test('Кофе с молоком не распадается на два продукта', () => {
  const r = parse('Выпил кофе с молоком');
  assert.equal(r.items.length, 1); assert.equal(r.items[0].grams, 200);
});

console.log('Локальный парсер: напоминания, покупки, задачи');
test('Напомни в 18:30 купить хлеб в Копеечке', () => {
  const r = parse('Напомни в 18:30 купить хлеб в Копеечке');
  assert.equal(r.type, 'task'); assert.equal(r.title, 'Купить хлеб'); assert.equal(r.store, 'Копеечка');
  const d = new Date(r.reminder_time); assert.equal(d.getDate(), 27); assert.equal(d.getHours(), 18); assert.equal(d.getMinutes(), 30);
});
test('Напомни в 9 утра — время уже прошло → завтра', () => {
  const r = parse('Напомни в 9 утра позвонить врачу');
  const d = new Date(r.reminder_time); assert.equal(d.getDate(), 28); assert.equal(d.getHours(), 9); assert.equal(r.title, 'Позвонить врачу');
});
test('Напомни завтра в 9 вечера выключить духовку', () => {
  const r = parse('Напомни завтра в 9 вечера выключить духовку');
  const d = new Date(r.reminder_time); assert.equal(d.getDate(), 28); assert.equal(d.getHours(), 21);
});
test('Напомни через 30 минут позвонить', () => {
  const r = parse('Напомни через 30 минут позвонить');
  assert.equal(new Date(r.reminder_time).getTime(), NOW.getTime() + 30 * 60000); assert.equal(r.title, 'Позвонить');
});
test('Напомни через 2 часа', () => {
  const r = parse('Напомни через 2 часа выключить духовку');
  assert.equal(new Date(r.reminder_time).getTime(), NOW.getTime() + 120 * 60000);
});
test('завтра в 9 позвонить врачу (без слова «напомни»)', () => {
  const r = parse('завтра в 9 позвонить врачу');
  assert.equal(r.type, 'task'); assert.ok(r.reminder_time); assert.equal(new Date(r.reminder_time).getHours(), 9);
});
test('Добавь в покупки молоко 2 л, хлеб и яйца 10 шт', () => {
  const r = parse('Добавь в покупки молоко 2 л, хлеб и яйца 10 шт');
  assert.equal(r.type, 'shopping'); assert.equal(r.items.length, 3);
  assert.deepEqual([r.items[0].title, r.items[0].qty, r.items[0].unit], ['Молоко', 2, 'л']);
  assert.deepEqual([r.items[1].title, r.items[1].qty, r.items[1].unit], ['Хлеб', 1, 'шт']);
  assert.deepEqual([r.items[2].title, r.items[2].qty, r.items[2].unit], ['Яйца', 10, 'шт']);
});
test('Купить хлеб в Евроопте за 2,50', () => {
  const r = parse('Купить хлеб в Евроопте за 2,50');
  assert.equal(r.type, 'shopping'); assert.equal(r.store, 'Евроопт'); assert.equal(r.items[0].title, 'Хлеб'); assert.equal(r.items[0].price_byn, 2.5);
});
test('Задача по умолчанию', () => {
  const r = parse('Позвонить маме');
  assert.equal(r.type, 'task'); assert.equal(r.title, 'Позвонить маме'); assert.equal(r.reminder_time, null);
});
test('Пустая строка → null', () => { assert.equal(parse('   '), null); });

console.log('Нормализация ответа ИИ');
test('сырой ответ приводится к каноническому виду', () => {
  const n = CORE.normalizeParsed({ type: 'expense', title: '  Молоко ', amount_byn: '2.50', store: 'евроопт', vitamins: { c: 5, iron: 1 } });
  assert.equal(n.type, 'expense'); assert.equal(n.title, 'Молоко'); assert.equal(n.amount_byn, 2.5); assert.equal(n.store, 'Евроопт');
  const f = CORE.normalizeParsed({ type: 'food', title: 'Гречка', weight_grams: 200, calories: 220, protein: 25, vitamins: { C: 0, D: 0, B12: 0, iron: 2.6 } });
  assert.equal(f.weight_grams, 200); assert.equal(f.calories, 220); assert.equal(f.vitamins.iron, 2.6);
  const s = CORE.normalizeParsed({ type: 'shopping', items: ['Молоко', { name: 'Хлеб', qty: '2', unit: 'шт' }] });
  assert.equal(s.items.length, 2); assert.equal(s.items[1].qty, 2);
  assert.throws(() => CORE.normalizeParsed({ type: 'hack' }));
});
test('reminder_time HH:MM → ближайшее будущее время', () => {
  const n = CORE.normalizeParsed({ type: 'task', title: 'X', reminder_time: '13:00' }, NOW);
  assert.equal(new Date(n.reminder_time).getDate(), 28);
});
test('normalizeParsed переносит дату расхода и флаг «время не распознано»', () => {
  const e = CORE.normalizeParsed({ type: 'expense', title: 'Такси', amount_byn: 20, date: '2026-12-26' });
  assert.equal(e.date, '2026-12-26');
  assert.equal(CORE.normalizeParsed({ type: 'expense', title: 'X', date: '2026-02-31' }).date, null);
  assert.equal(CORE.normalizeParsed({ type: 'expense', title: 'X', date: 'вчера' }).date, null);
  const t = CORE.normalizeParsed({ type: 'task', title: 'Позвонить', reminder_time: null, _reminderDefault: true });
  assert.equal(t.reminder_time, null); assert.equal(t._reminderDefault, true);
});

console.log('Пересчёт порции при смене веса');
test('scalePortion масштабирует КБЖУ и микронутриенты', () => {
  const item = { grams: 100, kcal: 200, p: 10, f: 5, c: 20, fib: 4, C: 10, D: 1, B12: 2, Fe: 3 };
  const s = CORE.scalePortion(item, 150, null);
  assert.equal(s.grams, 150); assert.equal(s.kcal, 300); assert.equal(s.p, 15); assert.equal(s.f, 7.5); assert.equal(s.c, 30);
  assert.equal(s.fib, 6); assert.equal(s.C, 15); assert.equal(s.Fe, 4.5);
  assert.equal(item.grams, 100); assert.equal(item.kcal, 200); // исходный объект не мутируется
});
test('scalePortion не трогает поля, введённые вручную', () => {
  const item = { grams: 100, kcal: 200, p: 10, f: 5, c: 20, fib: 4 };
  const s = CORE.scalePortion(item, 200, { kcal: 450, p: 12 });
  assert.equal(s.kcal, 450); assert.equal(s.p, 12); assert.equal(s.f, 10); assert.equal(s.c, 40); assert.equal(s.fib, 8);
});
test('scalePortion: некорректный новый вес не портит запись', () => {
  const s = CORE.scalePortion({ grams: 100, kcal: 200 }, -5, null);
  assert.equal(s.grams, 100); assert.equal(s.kcal, 200);
});

console.log('Локальный парсер: исправления');
test('Съел 3 блина со сметаной — два продукта с весами', () => {
  const r = parse('Съел 3 блина со сметаной');
  assert.equal(r.type, 'food'); assert.equal(r.items.length, 2);
  assert.equal(r.items[0].name, 'Блины'); assert.equal(r.items[0].grams, 150);
  assert.equal(r.items[1].name, 'Сметана 15%'); assert.equal(r.items[1].grams, 15);
});
test('Единицы веса и объёма не становятся суммой', () => {
  assert.equal(parse('Купил 2 кг картошки').amount_byn, null);
  assert.equal(parse('Купил 2 кг картошки за 3 рубля').amount_byn, 3);
  const m = parse('Купил молоко 2 л за 5 рублей');
  assert.equal(m.type, 'expense'); assert.equal(m.amount_byn, 5);
});
test('Запятая внутри числа не режет список покупок', () => {
  const r = parse('Купить молоко 2,5%, хлеб и яйца');
  assert.equal(r.type, 'shopping'); assert.equal(r.items.length, 3);
  assert.deepEqual(r.items.map(i => i.title), ['Молоко 2,5%', 'Хлеб', 'Яйца']);
  assert.equal(parse('Добавь в покупки молоко 2,5% и хлеб').items.length, 2);
});
test('Такси 15 рублей — расход в категорию Транспорт', () => {
  const r = parse('Такси 15 рублей');
  assert.equal(r.type, 'expense'); assert.equal(r.amount_byn, 15); assert.equal(r.category, 'Транспорт');
});
test('Купил хлеб в Копеечке за 2 руб 50 коп → 2.5', () => {
  const r = parse('Купил хлеб в Копеечке за 2 руб 50 коп');
  assert.equal(r.type, 'expense'); assert.equal(r.amount_byn, 2.5); assert.equal(r.store, 'Копеечка');
});
test('Обед в кафе за 12,40 — расход 12.4', () => {
  const r = parse('Обед в кафе за 12,40');
  assert.equal(r.type, 'expense'); assert.equal(r.amount_byn, 12.4); assert.equal(r.category, 'Кафе и доставка');
});
test('Вчера и позавчера — дата расхода', () => {
  const a = parse('Вчера потратил 20 рублей на такси');
  assert.equal(a.type, 'expense'); assert.equal(a.amount_byn, 20); assert.equal(a.category, 'Транспорт'); assert.equal(a.date, '2026-12-26');
  const b = parse('Позавчера купил билеты за 30 рублей');
  assert.equal(b.type, 'expense'); assert.equal(b.amount_byn, 30); assert.equal(b.date, '2026-12-25');
  assert.equal(parse('Купил хлеб за 2 рубля').date, null);
});
test('Напоминание: день недели и время', () => {
  const r = parse('Напомни в пятницу в 10:00 позвонить маме');
  assert.equal(r.type, 'task'); assert.equal(r.title, 'Позвонить маме');
  const d = new Date(r.reminder_time);
  assert.equal(d.getFullYear(), 2027); assert.equal(d.getMonth(), 0); assert.equal(d.getDate(), 1); assert.equal(d.getHours(), 10);
  const w = parse('Напомни в среду купить торт');
  assert.equal(w.title, 'Купить торт');
  const wd = new Date(w.reminder_time); assert.equal(wd.getDate(), 30); assert.equal(wd.getHours(), 9);
});
test('Напоминание: через неделю, полчаса, утром', () => {
  assert.equal(new Date(parse('Напомни через неделю проверить отчёт').reminder_time).getTime(), NOW.getTime() + 7 * 24 * 3600 * 1000);
  assert.equal(new Date(parse('Напомни через полчаса позвонить').reminder_time).getTime(), NOW.getTime() + 30 * 60000);
  const tm = new Date(parse('Напомни завтра утром выпить таблетку').reminder_time);
  assert.equal(tm.getDate(), 28); assert.equal(tm.getHours(), 9);
  const m = new Date(parse('Напомни утром выпить таблетку').reminder_time);
  assert.equal(m.getDate(), 28); assert.equal(m.getHours(), 9); // 14:00 → утро уже прошло, значит завтра
});
test('«Напомни» без времени — без напоминания и с предупреждением', () => {
  const r = parse('Напомни позвонить маме');
  assert.equal(r.type, 'task'); assert.equal(r.reminder_time, null); assert.equal(r._reminderDefault, true);
  assert.ok(!parse('Позвонить маме')._reminderDefault);
});

console.log('Регрессии: суммы и справочник');
[['купил хлеб за 1 200 рублей', 1200], ['заплатил 1 250,50 за квартиру', 1250.5], ['заплатил 1,250.50 за ремонт', 1250.5],
 ['заплатил 1.250,50 за ремонт', 1250.5], ['купил диван за 1 200', 1200], ['купил молоко за 2,5 и хлеб за 1,2', 3.7],
 ['купил телефон 15 128 гб за 900 рублей', 900], ['купил хлеб и молоко за 5 рублей', 5], ['купил 2 билета за 30 рублей', 30]
].forEach(([phrase, sum]) => test(phrase + ' → ' + sum, () => assert.equal(parse(phrase).amount_byn, sum)));
test('две суммы не остаются в названии расхода', () => assert.doesNotMatch(parse('купил молоко за 2,5 и хлеб за 1,2').title, /\d/));
test('белок варёной гречки — не как у сухой крупы', () => {
  const g = P.products.find(p => p.name === 'Гречка варёная');
  assert.ok(g.per100.p > 2 && g.per100.p < 6, String(g.per100.p));
});
test('интернет и мобильная связь — категория «Связь и интернет»', () => {
  assert.equal(CORE.detectCategory('оплата интернета за декабрь'), 'Связь и интернет');
  assert.equal(CORE.detectCategory('пополнить мобильный аботу мтс'), 'Связь и интернет');
  assert.equal(CORE.detectCategory('квартплата и коммунальные'), 'Жильё и ЖКХ');
});
test('категории: совпадение только с начала слова (магазин/каждый/дождевик)', () => {
  assert.equal(parse('Купил молоко в магазине за 5 рублей').category, 'Продукты');
  assert.notEqual(CORE.detectCategory('каждый день кофе'), 'Транспорт');
  assert.notEqual(CORE.detectCategory('купил дождевик за 20 рублей'), 'Транспорт');
  assert.equal(CORE.detectCategory('заправка на газпромнефть'), 'Транспорт');
});
test('деньги: 1.250,50 и 1 250,50 — это 1250,50, а не 1,25', () => {
  assert.equal(parse('Купил молоко за 1.250,50').amount_byn, 1250.5);
  assert.equal(parse('Купил молоко за 1 250,50').amount_byn, 1250.5);
  assert.equal(CORE.toKop('1.250.500'), 125050000);
});
test('отрицательная сумма не превращается в расход', () => {
  const r = parse('Потратил -5 рублей');
  assert.equal(r.type, 'expense');
  assert.equal(r.amount_byn, null, '«-5 рублей» — не +5');
  assert.equal(r.title, 'Расход');
  assert.equal(PARSER.extractMoney('-5 рублей'), null);
  assert.equal(PARSER.extractMoney('−5 руб'), null);
  // дефис-разделитель с пробелом — это обычная сумма
  assert.equal(parse('Купил молоко - 5 рублей').amount_byn, 5);
});
test('нулевые граммы не превращаются в порцию 100 г', () => {
  const product = P.products.find(p => p.name === 'Гречка варёная');
  assert.equal(PARSER.extractQuantity('0 г', product).grams, 0);
  assert.equal(parse('Съел 0 г гречки'), null, 'нулевой приём пищи не записываем');
  assert.equal(parse('Съел 0 г гречки, 100 г риса').items.length, 1);
  assert.equal(parse('Съел гречку').items[0].grams, 100, 'без количества — порция по умолчанию');
});
test('«в воскресенье» в воскресенье — следующая неделя', () => {
  // NOW = вс, 27.12.2026 14:00
  const r = parse('Напомни в воскресенье в 10:00 позвонить');
  const d = new Date(r.reminder_time);
  assert.deepEqual([d.getFullYear(), d.getMonth(), d.getDate(), d.getHours()], [2027, 0, 3, 10]);
});
test('parser.js и остальные скрипты без lookbehind (совместимость с iOS < 16.4)', () => {
  const fs = require('node:fs');
  const path = require('node:path');
  for (const name of ['parser.js', 'core.js', 'sync.js', 'app.js', 'redesign.js']) {
    const src = fs.readFileSync(path.join(__dirname, '..', 'docs', name), 'utf8');
    assert.doesNotMatch(src, /\(\?<[=!]/, name + ' содержит lookbehind (?<…)');
  }
});

console.log('\nПройдено тестов: ' + passed);
