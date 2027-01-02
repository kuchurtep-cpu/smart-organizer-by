/* Ядро SmartLife BY: чистые функции без DOM.
 * Используется и в браузере (window.SLA_CORE), и в Node-тестах (require). */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.SLA_CORE = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var STORES = ['Евроопт', 'Копеечка', 'Доброном', 'Санта', 'Гиппо', 'Алми', 'ProStore', 'Green', 'Белмаркет', 'OSTROV', 'Мила', 'Рублёвский', 'Соседи', 'Хит!', 'Другой'];
  var STORE_ALIASES = [
    ['Евроопт', 'евроопт,евроопт хит,хит,корона,грошык,евроопт-хит'],
    ['Копеечка', 'копеечка,копейка,копеечку,копеечке'],
    ['Доброном', 'доброном,добро ном'],
    ['Санта', 'санта,санта ритейл'],
    ['Гиппо', 'гиппо,hippo'],
    ['Алми', 'алми,almi'],
    ['ProStore', 'prostore,просторе,простор,pro store'],
    ['Green', 'green,грин,green ретейл'],
    ['Белмаркет', 'белмаркет,бел маркет'],
    ['OSTROV', 'ostrov,остров,остров чистоты'],
    ['Мила', 'мила,мила маркет'],
    ['Рублёвский', 'рублевский,рублёвский,рублевский квартал'],
    ['Соседи', 'соседи,соседушка'],
    ['Хит!', 'хит!,магазин хит']
  ];
  var EXPENSE_CATEGORIES = ['Продукты', 'Кафе и доставка', 'Транспорт', 'Жильё и ЖКХ', 'Здоровье и аптека', 'Одежда и обувь', 'Развлечения', 'Связь и интернет', 'Быт и товары', 'Дети', 'Другое'];
  var CATEGORY_RULES = [
    ['Кафе и доставка', 'кафе,кофе,пицц,шаурм,бургер,обед,ужин,завтрак,доставк,ресторан,бар,суши,столов,вафл,мороженое,блин,выпечк,булочн,макдональдс,кфс,пиццери'],
    ['Транспорт', 'такси,автобус,метро,троллейбус,трамвай,бензин,топлив,заправк,парковк,мойк,автомобил,машину,проезд,жд,поезд,электричк,самокат,каршер'],
    ['Связь и интернет', 'интернет,мобильн,мтс,life,связь,тариф,сим-карт,мобильную связь'],
    ['Жильё и ЖКХ', 'квартплат,коммунал,жкх,аренд,квартир,свет,электричеств,газ,вода,отоплен,водоканал'],
    ['Здоровье и аптека', 'аптек,лекарств,витамин,врач,поликлиник,стоматолог,анализ,таблетк,маск,лечен,больниц,медицин'],
    ['Одежда и обувь', 'одежд,куртк,джинс,футболк,кроссовк,обув,ботинк,платье,рубашк,носк,белье,шапк,сумк,рюкзак'],
    ['Развлечения', 'кино,театр,концерт,музей,игр,подписк,netflix,spotify,боулинг,каток,бассейн,спортзал,фитнес,тренажерн,отдых,отпуск,подарок'],
    ['Быт и товары', 'порошок,мыло,шампун,паста,бумаг,бытов,хими,посуда,лампочк,батарейк,корм,наполнитель,косметик,крем,духи,хозтов'],
    ['Дети', 'детск,школ,садик,игрушк,подгузник,памперс,смесь,книг,тетрад,формы,секци,кружок'],
    ['Продукты', 'продукт,евроопт,копеечк,доброном,санта,гиппо,алми,prostore,green,белмаркет,ostrov,мила,рублевск,соседи,молоко,хлеб,мяс,куриц,сыр,творог,яйц,овощ,фрукт,магазин,универсам,гипермаркет']
  ];
  var MEAL_TYPES = ['Завтрак', 'Обед', 'Ужин', 'Перекус'];
  var MICRO_KEYS = ['fib', 'C', 'D', 'B12', 'Fe', 'Ca', 'Mg', 'K', 'Zn', 'Fol', 'A', 'E', 'B1', 'B2', 'B6', 'PP'];
  var SUM_KEYS = ['kcal', 'p', 'f', 'c'].concat(MICRO_KEYS);
  var MICRO_META = {
    fib: { label: 'Клетчатка', unit: 'г' }, C: { label: 'Витамин C', unit: 'мг' }, D: { label: 'Витамин D', unit: 'мкг' },
    B12: { label: 'Витамин B12', unit: 'мкг' }, Fe: { label: 'Железо', unit: 'мг' }, Ca: { label: 'Кальций', unit: 'мг' },
    Mg: { label: 'Магний', unit: 'мг' }, K: { label: 'Калий', unit: 'мг' }, Zn: { label: 'Цинк', unit: 'мг' },
    Fol: { label: 'Фолат (B9)', unit: 'мкг' }, A: { label: 'Витамин A', unit: 'мкг РЭ' }, E: { label: 'Витамин E', unit: 'мг' },
    B1: { label: 'Витамин B1', unit: 'мг' }, B2: { label: 'Витамин B2', unit: 'мг' }, B6: { label: 'Витамин B6', unit: 'мг' }, PP: { label: 'Витамин PP (B3)', unit: 'мг' }
  };
  var ACTIVITY = [
    { value: 1.2, label: 'Минимальная — сидячая работа, без тренировок' },
    { value: 1.375, label: 'Низкая — 1–3 лёгкие тренировки в неделю' },
    { value: 1.55, label: 'Средняя — 3–5 тренировок в неделю' },
    { value: 1.725, label: 'Высокая — 6–7 тренировок в неделю' },
    { value: 1.9, label: 'Очень высокая — физический труд + спорт' }
  ];
  /* Ключ 'lose' сохранён для обратной совместимости со старыми профилями (это −15%). */
  var GOALS = [
    { value: 'maintain', label: 'Поддержание веса' },
    { value: 'lose_5', label: 'Похудение −5% (мягкое)' },
    { value: 'lose_10', label: 'Похудение −10% (умеренное)' },
    { value: 'lose', label: 'Похудение −15% (активное)' },
    { value: 'gain', label: 'Набор массы (+10% калорий)' }
  ];
  var DEFAULT_PROFILE = {
    name: '', sex: 'male', age: 30, height: 180, weight: 80, activity: 1.55, goal: 'maintain', special: 'none',
    monthlyBudget: '', dailyBudget: '', telegram: ''
  };

  function clamp(v, a, b) { return Math.min(b, Math.max(a, v)); }
  function round(x, d) { var m = Math.pow(10, d || 0); return Math.round((Number(x) || 0) * m) / m; }
  function num(v, fallback) { if (v === null || v === undefined || v === '') return fallback; var n = typeof v === 'number' ? v : parseFloat(String(v).replace(',', '.')); return isFinite(n) ? n : fallback; }

  /* Деньги: только целые копейки. "2,50" -> 250, "2.5" -> 250, 15 -> 1500 (если число).
   * "1.250,50" / "1 250,50" -> 125050: при наличии запятой точки — разделители тысяч. */
  function toKop(value) {
    if (value === null || value === undefined || value === '') return 0;
    if (typeof value === 'number') return Math.round(value * 100);
    var s = String(value).trim().replace(/\s+/g, '');
    if (s.indexOf(',') > -1) s = s.replace(/\./g, '').replace(',', '.');
    else if (/^-?\d{1,3}(\.\d{3})+$/.test(s)) s = s.replace(/\./g, '');
    s = s.replace(/[^\d.\-]/g, '');
    if (!s || s === '-' || s === '.') return 0;
    var neg = s.charAt(0) === '-'; if (neg) s = s.slice(1);
    var parts = s.split('.');
    var whole = parseInt(parts[0] || '0', 10) || 0;
    var frac = (parts[1] || '') + '00';
    var kop = whole * 100 + parseInt(frac.slice(0, 2), 10);
    return neg ? -kop : kop;
  }
  function kopToStr(kop) {
    var n = Math.round(Math.abs(Number(kop) || 0));
    var s = Math.floor(n / 100) + ',' + ('0' + (n % 100)).slice(-2);
    return (kop < 0 ? '−' : '') + s;
  }
  function fmtBYN(kop) { return kopToStr(kop) + ' BYN'; }
  /* Число BYN с десятичной точкой для <input type="number"> */
  function kopToInput(kop) { return (Math.round(Number(kop) || 0) / 100).toFixed(2); }
  function fmtNum(v, d) {
    var n = round(v, d === undefined ? 1 : d);
    return String(n).replace('.', ',').replace('-', '−');
  }

  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function dateKey(d) { d = d instanceof Date ? d : new Date(d); return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()); }
  function monthKey(d) { d = d instanceof Date ? d : new Date(d); return d.getFullYear() + '-' + pad(d.getMonth() + 1); }
  function daysInMonth(monthKeyStr) { var p = monthKeyStr.split('-'); return new Date(Number(p[0]), Number(p[1]), 0).getDate(); }
  function addDays(d, n) { var x = new Date(d.getTime()); x.setDate(x.getDate() + n); return x; }
  function timeHM(d) { d = new Date(d); return pad(d.getHours()) + ':' + pad(d.getMinutes()); }
  function fmtDateRu(d) {
    d = new Date(d);
    var months = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря'];
    return d.getDate() + ' ' + months[d.getMonth()];
  }
  function fmtDateTimeRu(iso) {
    var d = new Date(iso); var now = new Date();
    var base = timeHM(d);
    if (dateKey(d) === dateKey(now)) return 'сегодня, ' + base;
    if (dateKey(d) === dateKey(addDays(now, 1))) return 'завтра, ' + base;
    return d.getDate() + '.' + pad(d.getMonth() + 1) + ', ' + base;
  }

  /* Нормы КБЖУ и микронутриентов (ориентир для взрослых, среднесуточные). */
  function calcNutrition(inputProfile) {
    var p = Object.assign({}, DEFAULT_PROFILE, inputProfile || {});
    var sex = p.sex === 'female' ? 'female' : 'male';
    var age = clamp(Math.round(num(p.age, 30)), 14, 100);
    var height = clamp(num(p.height, 170), 120, 230);
    var weight = clamp(num(p.weight, 70), 30, 300);
    var act = clamp(num(p.activity, 1.55), 1.1, 2.2);
    var special = p.special || 'none';
    var goal = p.goal || 'maintain';
    var warnings = [];
    var bmiRaw = weight / Math.pow(height / 100, 2), bmi = round(bmiRaw, 1);
    if (age < 18) warnings.push('Расчёт предназначен для взрослых 18+. Подросткам нормы подбирает врач.');
    if (special !== 'none') {
      if (goal !== 'maintain') warnings.push('При беременности или грудном вскармливании дефицит калорий не рассчитывается — цель переключена на поддержание.');
      goal = 'maintain';
      warnings.push('Норма не учитывает надбавку на беременность или грудное вскармливание — уточните калорийность у врача.');
    }
    var isLose = goal === 'lose' || goal === 'lose_5' || goal === 'lose_10';
    if (isLose && age < 18) { goal = 'maintain'; isLose = false; }
    if (isLose && bmiRaw < 18.5) { goal = 'maintain'; warnings.push('ИМТ ниже 18,5 — снижение веса не рекомендуется, цель переключена на поддержание.'); }
    var bmr = 10 * weight + 6.25 * height - 5 * age + (sex === 'female' ? -161 : 5);
    var tdee = bmr * act;
    var delta = goal === 'lose_5' ? -0.05 : goal === 'lose_10' ? -0.10 : goal === 'lose' ? -0.15 : goal === 'gain' ? 0.10 : 0;
    if (age < 18) delta = 0;
    var kcalRaw = tdee * (1 + delta);
    var floor = sex === 'female' ? 1200 : 1500;
    if (delta < 0 && kcalRaw < Math.min(floor, tdee)) {
      kcalRaw = Math.min(tdee, floor);
      warnings.push('Дефицит ограничен безопасным минимумом (' + floor + ' ккал). Не снижайте калорийность сильнее без наблюдения врача.');
    }
    var kcal = Math.round(kcalRaw / 10) * 10;
    var proteinPerKg = goal === 'maintain' ? 1.4 : 1.6;
    var protein = proteinPerKg * weight;
    var fat = 0.9 * weight;
    if (protein * 4 > kcal * 0.35) protein = kcal * 0.35 / 4;
    if (protein * 4 + fat * 9 > kcal * 0.9) fat = Math.max(0.5 * weight, (kcal * 0.9 - protein * 4) / 9);
    if (fat * 9 > kcal * 0.4) fat = kcal * 0.4 / 9;
    var carbs = Math.max(0, (kcal - protein * 4 - fat * 9) / 4);
    var norms = {
      fib: 30,
      C: 90,
      D: 15,
      B12: 2.4,
      Fe: (sex === 'female' && age < 51) ? 18 : 10,
      Ca: age >= 65 ? 1200 : 1000,
      Mg: sex === 'female' ? 310 : 400,
      K: 3500,
      Zn: sex === 'female' ? 8 : 11,
      Fol: 400,
      A: sex === 'female' ? 800 : 900,
      E: 15,
      B1: sex === 'female' ? 1.1 : 1.2,
      B2: sex === 'female' ? 1.1 : 1.3,
      B6: 1.8,
      PP: sex === 'female' ? 14 : 16
    };
    return {
      bmr: Math.round(bmr), tdee: Math.round(tdee), kcal: kcal, protein: Math.round(protein), fat: Math.round(fat), carbs: Math.round(carbs),
      goalApplied: goal, bmi: bmi, warnings: warnings, norms: norms, water: Math.round(weight * 30 / 50) * 50,
      proteinPerKg: proteinPerKg
    };
  }

  function sumMeals(meals, dayKey) {
    var t = {}; SUM_KEYS.forEach(function (k) { t[k] = 0; });
    (meals || []).forEach(function (m) {
      if (dayKey && dateKey(m.at) !== dayKey) return;
      (m.items || []).forEach(function (it) {
        SUM_KEYS.forEach(function (k) { t[k] += num(it[k], 0); });
      });
    });
    SUM_KEYS.forEach(function (k) { t[k] = round(t[k], k === 'kcal' ? 0 : 1); });
    return t;
  }
  function sumExpenses(expenses, dayKey) {
    return (expenses || []).reduce(function (s, e) { return (!dayKey || dateKey(e.at) === dayKey) ? s + (e.amountKop || 0) : s; }, 0);
  }
  /* Пересчёт КБЖУ и микронутриентов порции при изменении веса.
   * Поля, которые пользователь не правил (edited не содержит ключ или значение не число),
   * масштабируются пропорционально новому весу; явно введённые значения сохраняются как есть. */
  function scalePortion(item, newGrams, edited) {
    var src = item || {};
    var g0 = num(src.grams, 100); if (!(g0 > 0)) g0 = 100;
    var g = num(newGrams, g0); if (!(g > 0)) g = g0;
    g = round(g, 0); if (!(g > 0)) g = g0;
    var ratio = g / g0;
    var ed = edited || {};
    var out = Object.assign({}, src, { grams: g });
    SUM_KEYS.forEach(function (k) {
      var manual = ed[k] !== undefined && ed[k] !== null && ed[k] !== '' && isFinite(ed[k]) && ed[k] >= 0;
      var val = manual ? Number(ed[k]) : num(src[k], 0) * ratio;
      out[k] = round(Math.max(0, val), k === 'kcal' ? 0 : (k === 'p' || k === 'f' || k === 'c' ? 1 : 2));
    });
    return out;
  }
  function dailyBudgetKop(profile, date) {
    var p = profile || {};
    var d = toKop(p.dailyBudget);
    if (d > 0) return d;
    var m = toKop(p.monthlyBudget);
    if (m > 0) { var mk = monthKey(date || new Date()); return Math.round(m / daysInMonth(mk)); }
    return 0;
  }
  function monthBudgetKop(profile) { return toKop((profile || {}).monthlyBudget); }

  function monthStats(expenses, profile, mk) {
    mk = mk || monthKey(new Date());
    var dim = daysInMonth(mk);
    var list = (expenses || []).filter(function (e) { return monthKey(e.at) === mk; });
    var spent = 0, byCat = {}, byStore = {};
    list.forEach(function (e) {
      spent += e.amountKop || 0;
      var c = e.category || 'Другое', s = e.store || 'Другой';
      byCat[c] = (byCat[c] || 0) + (e.amountKop || 0);
      byStore[s] = (byStore[s] || 0) + (e.amountKop || 0);
    });
    var now = new Date();
    var curMk = monthKey(now);
    var dayOfMonth = mk === curMk ? now.getDate() : (mk < curMk ? dim : 0);
    var daysLeft = mk === curMk ? dim - now.getDate() + 1 : (mk > curMk ? dim : 0);
    var budget = monthBudgetKop(profile);
    var avg = dayOfMonth > 0 ? Math.round(spent / dayOfMonth) : 0;
    var forecast = avg * dim;
    var toArr = function (obj) { return Object.keys(obj).map(function (k) { return { name: k, kop: obj[k] }; }).sort(function (a, b) { return b.kop - a.kop; }); };
    return {
      month: mk, dim: dim, spent: spent, budget: budget, left: budget - spent, avgPerDay: avg, forecast: forecast,
      daysLeft: daysLeft, safePerDay: daysLeft > 0 ? Math.max(0, Math.round((budget - spent) / daysLeft)) : 0,
      byCategory: toArr(byCat), byStore: toArr(byStore), count: list.length, list: list.slice().sort(function (a, b) { return new Date(b.at) - new Date(a.at); })
    };
  }

  function detectCategory(text, store) {
    var s = String(text || '').toLowerCase().replace(/ё/g, 'е');
    for (var i = 0; i < CATEGORY_RULES.length; i++) {
      var words = CATEGORY_RULES[i][1].split(',');
      for (var j = 0; j < words.length; j++) {
        // Совпадение только с начала слова: «магазин» не содержит «газ» (ЖКХ),
        // а «каждый» и «дождевик» — не «жд» (Транспорт).
        var w = words[j].trim();
        if (w && new RegExp('(^|[^а-яa-z0-9])' + w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).test(s)) return CATEGORY_RULES[i][0];
      }
    }
    if (store && store !== 'Другой') return 'Продукты';
    return 'Другое';
  }
  function findStore(text) {
    var s = ' ' + String(text || '').toLowerCase().replace(/ё/g, 'е') + ' ';
    for (var i = 0; i < STORE_ALIASES.length; i++) {
      var al = STORE_ALIASES[i][1].split(',');
      for (var j = 0; j < al.length; j++) {
        var a = al[j].toLowerCase().replace(/ё/g, 'е');
        var re = new RegExp('(^|[^а-яa-z0-9])' + a.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '[а-яa-z]*([^а-яa-z0-9]|$)', 'i');
        if (re.test(s)) return STORE_ALIASES[i][0];
      }
    }
    return '';
  }

  function numOrNull(v) { var n = num(v, null); return n === null ? null : n; }
  function str(v) { return v === null || v === undefined ? '' : String(v).trim(); }
  /* Приводит ответ ИИ (или локального парсера) к единому виду. Бросает ошибку, если type некорректен. */
  function normalizeParsed(raw, now) {
    if (!raw || typeof raw !== 'object') throw new Error('Пустой ответ');
    var map = { food: 'food', meal: 'food', nutrition: 'food', expense: 'expense', transaction: 'expense', shopping: 'shopping', shopping_item: 'shopping', task: 'task', reminder: 'task' };
    var rawType = str(raw.type).toLowerCase();
    if (!map[rawType]) throw new Error('Неизвестный тип: ' + rawType);
    var type = map[rawType];
    var out = {
      type: type, title: str(raw.title).slice(0, 160), amount_byn: numOrNull(raw.amount_byn),
      store: str(raw.store), category: str(raw.category),
      weight_grams: numOrNull(raw.weight_grams),
      calories: numOrNull(raw.calories), protein: numOrNull(raw.protein), fat: numOrNull(raw.fat), carbs: numOrNull(raw.carbs),
      vitamins: {}, reminder_time: null, items: [], meal_type: str(raw.meal_type), confidence: numOrNull(raw.confidence),
      has_ai_estimate: raw.has_ai_estimate === true, date: null
    };
    var rawDate = str(raw.date || raw.spent_at || raw.spentAt || '');
    if (/^\d{4}-\d{2}-\d{2}$/.test(rawDate)) {
      var dparts = rawDate.split('-').map(Number);
      var dd = new Date(dparts[0], dparts[1] - 1, dparts[2]);
      if (dd.getFullYear() === dparts[0] && dd.getMonth() === dparts[1] - 1 && dd.getDate() === dparts[2]) out.date = rawDate;
    }
    if (raw._reminderDefault === true) out._reminderDefault = true;
    if (out.amount_byn !== null && out.amount_byn < 0) out.amount_byn = null;
    if (out.amount_byn !== null && out.amount_byn > 1e7) out.amount_byn = null;
    if (out.weight_grams !== null) out.weight_grams = clamp(out.weight_grams, 0, 20000);
    ['calories', 'protein', 'fat', 'carbs'].forEach(function (k) { if (out[k] !== null && out[k] < 0) out[k] = null; });
    var v = raw.vitamins && typeof raw.vitamins === 'object' ? raw.vitamins : {};
    [['C', ['C', 'c', 'vitamin_c', 'vc']], ['D', ['D', 'd', 'vitamin_d', 'vd']], ['B12', ['B12', 'b12', 'B_12']], ['Fe', ['Fe', 'fe', 'iron', 'iron_mg', 'железо']]].forEach(function (pair) {
      for (var i = 0; i < pair[1].length; i++) { var x = num(v[pair[1][i]], null); if (x !== null && x >= 0) { out.vitamins[pair[0]] = x; break; } }
    });
    if (out.vitamins.Fe !== undefined) out.vitamins.iron = out.vitamins.Fe;
    if (raw.reminder_time !== null && raw.reminder_time !== undefined && str(raw.reminder_time) !== '') {
      var rt = str(raw.reminder_time);
      if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(rt)) { var rd = new Date(rt); if (!isNaN(rd.getTime())) out.reminder_time = rd.toISOString(); }
      else if (/^\d{1,2}:\d{2}$/.test(rt)) {
        var hm = rt.split(':'); var base = now ? new Date(now) : new Date();
        var d2 = new Date(base.getFullYear(), base.getMonth(), base.getDate(), Number(hm[0]), Number(hm[1]), 0, 0);
        if (d2.getTime() <= base.getTime()) d2.setDate(d2.getDate() + 1);
        out.reminder_time = d2.toISOString();
      }
    }
    if (type === 'food' && Array.isArray(raw.items)) {
      out.items = raw.items.map(function (it) {
        if (!it || typeof it !== 'object') return null;
        var g = num(it.grams, num(it.weight_grams, 100));
        return {
          name: str(it.name || it.title || it.product).slice(0, 120), grams: clamp(g, 0, 20000), productId: it.productId || null,
          kcal: Math.max(0, num(it.kcal, num(it.calories, 0))), p: Math.max(0, num(it.protein, num(it.p, 0))),
          f: Math.max(0, num(it.fat, num(it.f, 0))), c: Math.max(0, num(it.carbs, num(it.c, 0))),
          fib: Math.max(0, num(it.fib, num(it.fiber, 0))),
          C: Math.max(0, num(it.C, 0)), D: Math.max(0, num(it.D, 0)), B12: Math.max(0, num(it.B12, 0)), Fe: Math.max(0, num(it.Fe, num(it.iron, 0))),
          source: (it.source === 'my' || it.source === 'base' || it.source === 'ai') ? it.source : null
        };
      }).filter(function (x) { return x && x.name; });
    }
    if (type === 'shopping') {
      var src = Array.isArray(raw.items) && raw.items.length ? raw.items : (out.title ? [{ title: out.title, qty: raw.qty, unit: raw.unit, price_byn: raw.amount_byn }] : []);
      out.items = src.map(function (it) {
        if (typeof it === 'string') return { title: str(it).slice(0, 100), qty: 1, unit: 'шт', price_byn: null };
        if (!it || typeof it !== 'object') return null;
        var q = num(it.qty, num(it.quantity, 1));
        return { title: str(it.title || it.name || it.product).slice(0, 100), qty: q > 0 ? q : 1, unit: str(it.unit) || 'шт', price_byn: numOrNull(it.price_byn !== undefined ? it.price_byn : it.price) };
      }).filter(function (x) { return x && x.title; });
    }
    if (!out.store && raw.store === null) out.store = '';
    if (out.store && STORES.indexOf(out.store) === -1) { var st = findStore(out.store); out.store = st || 'Другой'; }
    return out;
  }

  return {
    STORES: STORES, EXPENSE_CATEGORIES: EXPENSE_CATEGORIES, MEAL_TYPES: MEAL_TYPES, MICRO_KEYS: MICRO_KEYS, SUM_KEYS: SUM_KEYS,
    MICRO_META: MICRO_META, ACTIVITY: ACTIVITY, GOALS: GOALS, DEFAULT_PROFILE: DEFAULT_PROFILE,
    clamp: clamp, round: round, num: num, toKop: toKop, kopToStr: kopToStr, fmtBYN: fmtBYN, kopToInput: kopToInput, fmtNum: fmtNum,
    dateKey: dateKey, monthKey: monthKey, daysInMonth: daysInMonth, addDays: addDays, timeHM: timeHM, fmtDateRu: fmtDateRu, fmtDateTimeRu: fmtDateTimeRu,
    calcNutrition: calcNutrition, sumMeals: sumMeals, sumExpenses: sumExpenses, scalePortion: scalePortion, dailyBudgetKop: dailyBudgetKop, monthBudgetKop: monthBudgetKop,
    monthStats: monthStats, detectCategory: detectCategory, findStore: findStore, normalizeParsed: normalizeParsed
  };
});
