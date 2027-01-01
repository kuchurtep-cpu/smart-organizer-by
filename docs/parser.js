/* Локальный разбор естественных фраз (работает без ИИ и без бэкенда).
 * Возвращает объект того же вида, что и ИИ-бэкенд, либо null, если фразу не удалось понять. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory(require('./core.js'), require('./products.js'));
  else root.SLA_PARSER = factory(root.SLA_CORE, root.SLA_PRODUCTS);
})(typeof self !== 'undefined' ? self : this, function (CORE, PRODUCTS) {
  'use strict';
  var ENDINGS = ['иями', 'ями', 'ами', 'ого', 'его', 'ому', 'ему', 'ыми', 'ими', 'ых', 'их', 'ым', 'им', 'ою', 'ею', 'ую', 'юю', 'ая', 'яя', 'ое', 'ее', 'ые', 'ие', 'ой', 'ей', 'ий', 'ый', 'ов', 'ев', 'ам', 'ям', 'ах', 'ях', 'ом', 'ем', 'а', 'я', 'о', 'е', 'у', 'ю', 'ы', 'и', 'ь'];
  function norm(s) { return String(s || '').toLowerCase().replace(/ё/g, 'е').replace(/[«»"„“”]/g, ' ').replace(/\u00a0/g, ' ').replace(/\s+/g, ' ').trim(); }
  function capitalize(s) { s = String(s || '').trim(); return s ? s.charAt(0).toUpperCase() + s.slice(1) : s; }
  function stem(w) {
    if (!w || /^\d/.test(w) || w.length < 3) return w || '';
    for (var i = 0; i < ENDINGS.length; i++) {
      var e = ENDINGS[i];
      if (w.length - e.length >= 2 && w.slice(-e.length) === e) return w.slice(0, -e.length);
    }
    return w;
  }
  function tokens(s) { return norm(s).split(/[^a-zа-я0-9%,.]+/).filter(Boolean); }
  /* Деление перечисления на позиции: запятая внутри числа («2,5%», «1,5 кг») не разделитель. */
  function splitList(s) {
    var t = String(s || '').replace(/(\d),(\d)/g, '$1\u0001$2');
    return t.split(/\s*[,;+]\s*|\s+и\s+/).map(function (x) { return x.replace(/\u0001/g, ',').trim(); }).filter(Boolean);
  }
  /* Убирает пунктуацию, но сохраняет запятую внутри чисел («2,5%»). */
  function cleanPunct(s, dash) {
    var t = String(s || '').replace(/(\d),(\d)/g, '$1\u0001$2');
    t = dash ? t.replace(/[.,:;!?\-–—]+/g, ' ') : t.replace(/[.,:;!?]+/g, ' ');
    return t.replace(/\u0001/g, ',').replace(/\s+/g, ' ').trim();
  }
  var NUMWORDS = { 'один': 1, 'одна': 1, 'одно': 1, 'два': 2, 'две': 2, 'три': 3, 'четыре': 4, 'пять': 5, 'шесть': 6, 'семь': 7, 'восемь': 8, 'девять': 9, 'десять': 10, 'полтора': 1.5 };

  /* Явное указание сухого/сырого продукта (по словам, поэтому «(сырая)» тоже подходит).
   * Обычный «сыр»/«сыром»/«сыра» сюда не попадает. */
  var RAW_MARKER_RE = /^(?:сух[а-я]*|сыр(?:ой|ая|ое|ые|ым|ую|ого|ых|ыми|ою)|круп(?:а|ы|у|е|ой|ою)|суш[её]н[а-я]*)$/;
  function hasRawMarker(text) {
    return tokens(text).some(function (w) { return RAW_MARKER_RE.test(w); });
  }

  /* Индекс продуктов: алиасы -> основы слов. Строится один раз для массива products.
   * Приоритет строгий: продукты с source==='my' («Мои продукты») важнее базового справочника. */
  var indexCache = null, indexFor = null;
  function buildIndex(products) {
    var idx = [];
    products.forEach(function (p) {
      var isMy = p.source === 'my';
      (p.aliases || [p.name]).forEach(function (a) {
        var st = tokens(a).map(stem);
        if (st.length) idx.push({ p: p, stems: st, len: a.length, my: isMy });
      });
    });
    return idx;
  }
  function matchProductInfo(text, products) {
    if (!products) products = PRODUCTS.products;
    if (indexFor !== products) { indexCache = buildIndex(products); indexFor = products; }
    var t = tokens(text).map(stem);
    if (!t.length) return null;
    var rawMark = hasRawMarker(text);
    var tSet = {};
    for (var q = 0; q < t.length; q++) tSet[t[q]] = true;
    var best = null, bestScore = -1, bestLen = 0;
    for (var i = 0; i < indexCache.length; i++) {
      var a = indexCache[i];
      // Сухие/сырые продукты — только при явном указании «сухой», «сырой», «крупа»;
      // по умолчанию берётся готовый (варёный/жареный/запечённый) вариант.
      if (a.p.state === 'raw' && !rawMark) continue;
      if (a.stems.length > t.length) continue;
      var baseScore = (a.my ? 1000000000 : 0) + a.stems.length * 100 + a.len;
      var score = -1;
      // 1) точное вхождение подряд (слова в том же порядке) — небольшой бонус
      for (var j = 0; j + a.stems.length <= t.length; j++) {
        var ok = true;
        for (var k = 0; k < a.stems.length; k++) if (t[j + k] !== a.stems[k]) { ok = false; break; }
        if (ok) { score = baseScore + 50; break; }
      }
      // 2) составное название (2+ слов) — все основы алиаса есть в запросе в любом порядке:
      //    «сухих макарон» = «макароны сухие», «гречки сухой» = «сухая гречка».
      if (score < 0 && a.stems.length >= 2) {
        var all = true;
        for (var s = 0; s < a.stems.length; s++) if (!tSet[a.stems[s]]) { all = false; break; }
        if (all) score = baseScore;
      }
      if (score > bestScore) { bestScore = score; best = a.p; bestLen = a.stems.length; }
    }
    return best ? { p: best, aliasTokens: bestLen, score: bestScore } : null;
  }
  function matchProduct(text, products) { var r = matchProductInfo(text, products); return r ? r.p : null; }
  var MEASURE_WORDS = { 'г': 1, 'гр': 1, 'мл': 1, 'л': 1, 'кг': 1, 'шт': 1, 'ст': 1, 'ч': 1, 'ложка': 1, 'ложки': 1, 'стакан': 1, 'стакана': 1, 'чашка': 1, 'кружка': 1, 'тарелка': 1, 'порция': 1 };
  function contentTokenCount(text) {
    return tokens(text).filter(function (w) { return !/^\d/.test(w) && !MEASURE_WORDS[w]; }).length;
  }
  function findProductById(products, id) { for (var i = 0; i < products.length; i++) if (products[i].id === id) return products[i]; return null; }

  /* ---------- Время и напоминания ---------- */
  var DAY_WORDS = { 'сегодня': 0, 'завтра': 1, 'послезавтра': 2 };
  var DAY_PARTS = { 'утром': 9, 'днем': 13, 'вечером': 19, 'ночью': 23 };
  var WEEKDAY_NAMES = [['воскресень', 0], ['понедельник', 1], ['вторник', 2], ['сред', 3], ['четверг', 4], ['пятниц', 5], ['суббот', 6]];
  /* Без lookbehind-конструкций: старые Safari (iOS < 16.4) падают с SyntaxError на всём файле.
   * Границу слова слева берём группой (^|[^а-яa-z]). */
  var WEEKDAY_RE = /(^|[^а-яa-z])(воскресень[ея]|понедельник|вторник|сред(?:а|у|ы|ой)|четверг|пятниц(?:а|у|ы)?|суббот(?:а|у|ы)?)(?![а-яa-z])/;
  function weekdayDow(word) {
    for (var i = 0; i < WEEKDAY_NAMES.length; i++) if (String(word).indexOf(WEEKDAY_NAMES[i][0]) === 0) return WEEKDAY_NAMES[i][1];
    return null;
  }
  function extractReminder(text, now) {
    var s = ' ' + norm(text) + ' ';
    var when = null, explicitDay = false, hasClock = false;
    var m = s.match(/через\s+(полчаса|пол\s*часа|неделю)(?![а-яa-z])/);
    if (m) {
      var plusMin = /пол/.test(m[1]) ? 30 : 7 * 24 * 60;
      when = new Date(now.getTime() + plusMin * 60000);
      hasClock = true; explicitDay = true;
    }
    if (!when) {
      m = s.match(/через\s+(\d+(?:[.,]\d+)?|полтора|один|два|три)\s*(минут[аыу]?|мин|час[аов]*|ч|день|дня|дней|недел[юиь]?)(?![а-яa-z])/);
      if (m) {
        var n = m[1] === 'полтора' ? 1.5 : (NUMWORDS[m[1]] || parseFloat(m[1].replace(',', '.')));
        var unit = m[2];
        var mult = /^мин/.test(unit) ? 60000 : /^(час|ч)/.test(unit) ? 3600000 : /^недел/.test(unit) ? 7 * 86400000 : 86400000;
        when = new Date(now.getTime() + Math.round(n * mult));
        hasClock = true; explicitDay = true;
      }
    }
    if (!when) {
      var time = null;
      var tm = s.match(/(?:^|\s)в\s+(\d{1,2})(?::(\d{2}))?\s*(утра|вечера|дня|ночи)?(?=[\s,.!?]|$)/) || s.match(/(?:^|\s)(\d{1,2}):(\d{2})(?=[\s,.!?]|$)/);
      if (tm) {
        var h = parseInt(tm[1], 10), min = tm[2] ? parseInt(tm[2], 10) : 0;
        var part = tm[3] || '';
        if (part === 'вечера' && h < 12) h += 12;
        if (part === 'дня' && h < 12 && h !== 12) h += 12;
        if (part === 'ночи' && h === 12) h = 0;
        if (h >= 0 && h <= 23 && min >= 0 && min <= 59) { time = { h: h, min: min }; hasClock = true; }
      }
      var off = null;
      var w = s.match(/(?:^|[^а-яa-z])(сегодня|завтра|послезавтра)(?![а-яa-z])/);
      if (w) { off = DAY_WORDS[w[1]]; explicitDay = true; }
      var targetDow = null;
      var wd = s.match(WEEKDAY_RE);
      if (wd) { targetDow = weekdayDow(wd[2]); if (targetDow !== null) explicitDay = true; }
      if (!time && !explicitDay) {
        var dp = s.match(/(?:^|[^а-яa-z])(утром|днем|вечером|ночью)(?![а-яa-z])/);
        if (dp) { time = { h: DAY_PARTS[dp[1]], min: 0 }; hasClock = true; }
      }
      if (time || off !== null || targetDow !== null) {
        var base = new Date(now.getTime());
        var dayOff = off || 0;
        if (targetDow !== null) {
          dayOff = (targetDow - base.getDay() + 7) % 7;
          if (dayOff === 0) dayOff = 7; // «в пятницу» в пятницу — следующая неделя
        }
        if (time) {
          var cand = new Date(base.getFullYear(), base.getMonth(), base.getDate() + dayOff, time.h, time.min, 0, 0);
          if (off === null && targetDow === null && cand.getTime() <= now.getTime()) cand.setDate(cand.getDate() + 1);
          when = cand;
        } else {
          var d2 = new Date(base.getFullYear(), base.getMonth(), base.getDate() + dayOff, 9, 0, 0, 0);
          if (off === null && targetDow === null && d2.getTime() <= now.getTime()) d2.setDate(d2.getDate() + 1);
          if (off === 0 && targetDow === null && d2.getTime() <= now.getTime()) d2 = new Date(now.getTime() + 3600000);
          when = d2;
        }
      }
    }
    return { when: when, hasClock: hasClock, explicitDay: explicitDay };
  }
  function stripReminderWords(text) {
    return (' ' + norm(text) + ' ')
      .replace(/^\s*(?:пожалуйста\s+)?напомн(?:и|ите|ишь|ить)?(?:\s+мне)?\s*/i, ' ')
      .replace(/через\s+(?:полчаса|пол\s*часа|неделю)(?![а-яa-z])/gi, ' ')
      .replace(/через\s+(?:\d+(?:[.,]\d+)?|полтора|один|два|три)\s*(?:минут[аыу]?|мин|час[аов]*|ч|день|дня|дней|недел[юиь]?)(?![а-яa-z])/gi, ' ')
      .replace(/(^|\s)(?:сегодня|завтра|послезавтра)(?![а-яa-z])/gi, '$1 ')
      .replace(/(?:^|\s)(?:в|во)\s+(?:понедельник|вторник|сред(?:а|у|ы|ой)|четверг|пятниц(?:а|у|ы)?|суббот(?:а|у|ы)?|воскресень[ея])(?![а-яa-z])/gi, ' ')
      .replace(/(^|\s)(?:понедельник|вторник|сред(?:а|у|ы|ой)|четверг|пятниц(?:а|у|ы)?|суббот(?:а|у|ы)?|воскресень[ея])(?![а-яa-z])/gi, '$1 ')
      .replace(/(?:^|\s)в\s+\d{1,2}(?::\d{2})?\s*(?:утра|вечера|дня|ночи)?(?=[\s,.!?]|$)/gi, ' ')
      .replace(/(^|[^а-яa-z\d])\d{1,2}:\d{2}(?![а-яa-z\d])/g, '$1 ')
      .replace(/(^|\s)(?:утром|днем|вечером|ночью)(?![а-яa-z])/gi, '$1 ')
      .replace(/\s+/g, ' ').trim();
  }
  function cleanTaskTitle(text) {
    var s = ' ' + norm(text) + ' ';
    s = s.replace(/(^|\s)(?:пожалуйста|мне|надо|нужно|срочно|добавь|добавить|запиши|внеси)(?![а-яa-z])/g, '$1 ');
    s = cleanPunct(s);
    return capitalize(s);
  }

  /* ---------- Деньги ---------- */
  /* «1 200», «1,250.50», «1.250,50» -> число без разделителей тысяч.
   * Пробел убираем только там, где это точно сумма (есть копейки, валюта или слово перед числом):
   * «iPhone 15 128 гб» склеивать нельзя. */
  var NOT_UNIT = /^\s*(?:%|(?:кг|г|гр|гб|л|литр[а-я]*|мл|шт[а-я]*)(?![а-яa-z]))/i;
  var MONEY_AFTER = /^\s*(?:руб|р(?![а-яa-z])|бел|byn|₽)/i;
  var MONEY_BEFORE = /(?:^|[^а-яёa-z])(?:за|на|потратил[аи]?|заплатил[аи]?|оплатил[аи]?|истратил[аи]?|цена|стоит|стоило|вышло|обошлось|всего|итого|чек)\s*:?\s*$/i;
  function normalizeNumbers(text) {
    return String(text || '')
      .replace(/(^|[^\d.,])(\d{1,3}(?:,\d{3})+\.\d{1,2})(?!\d)/g, function (_, p, n) { return p + n.replace(/,/g, ''); })
      .replace(/(^|[^\d.,])(\d{1,3}(?:\.\d{3})+,\d{1,2})(?!\d)/g, function (_, p, n) { return p + n.replace(/\./g, ''); })
      .replace(/(^|[^\d.,])(\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d{1,2})?)(?!\d)/g, function (all, p, n, offset, str) {
        var before = str.slice(0, offset + p.length), after = str.slice(offset + all.length);
        var isMoney = !NOT_UNIT.test(after) && (/[.,]/.test(n) || MONEY_AFTER.test(after) || MONEY_BEFORE.test(before));
        return isMoney ? p + n.replace(/[ \u00a0\u202f]/g, '') : all;
      });
  }
  /* «молоко за 2,5 и хлеб за 1,2»: сумма в каждой части -> общий итог. Иначе null. */
  var PART_AMOUNT = /(?:(?:^|[^а-яa-z])за\s+\d+(?:[.,]\d{1,2})?(?:\s*(?:руб[а-я]*|р\.?|byn))?|\d+(?:[.,]\d{1,2})?\s*(?:руб[а-я]*|р\.?|byn))(?:\s*\d{1,2}\s*коп[а-я]*)?\s*[.!]?\s*$/;
  function sumParts(text) {
    var found = [];
    norm(normalizeNumbers(text)).replace(/₽/g, ' руб ').split(/\s+и\s+|\s*;\s*|,(?!\d)\s*/).forEach(function (part) {
      var m = part.match(PART_AMOUNT), money = m && extractMoney(m[0]);
      if (money) found.push({ kop: money.kop, raw: m[0].trim() });
    });
    if (found.length < 2) return null;
    return { kop: found.reduce(function (a, x) { return a + x.kop; }, 0), raws: found.map(function (x) { return x.raw; }) };
  }
  /* Сумма из фразы. Числа с единицами количества/веса («2 кг», «2 л», «2,5%») суммой не считаются;
   * «2 руб 50 коп» -> 2.5; «Купил молоко 2 л за 5 рублей» -> 5 (а не 2). */
  function extractMoney(text) {
    var s = norm(normalizeNumbers(text)).replace(/₽/g, ' руб ').replace(/\s+/g, ' ');
    // «-5 рублей» / «−5 руб» — не доход и не расход: минус, приклеенный к числу, отбрасываем.
    // Дефис-разделитель с пробелом («молоко - 5 рублей») под это правило не попадает.
    if (/(^|[\s(])[-−–]\d/.test(s)) return null;
    var m = s.match(/(\d+)\s*(?:руб[а-я]*|р\.?|бр)\s*(\d{1,2})\s*(?:коп[а-я]*|к\.?)(?![а-я])/);
    if (m) return { kop: CORE.toKop(m[1] + '.' + ((m[2] + '00').slice(0, 2))), raw: m[0] };
    var patterns = [
      /(\d+(?:[.,]\d{1,2})?)\s*(?:руб[а-я]*|р\.(?![а-яa-z])|byn|бел\.?\s*руб[а-я]*)/,
      /(?:за|на|потратил[аи]?|заплатил[аи]?|оплатил[аи]?|истратил[аи]?|цена|стоит|стоило|вышло|обошлось|всего|итого|чек)\s*:?\s*(\d+(?:[.,]\d{1,2})?)(?!\s*(?:%|кг|г|гр|л|литр|мл|шт))/,
      /(\d+[.,]\d{1,2})(?!\s*(?:%|кг|г|гр|л|литр|мл|шт))/
    ];
    for (var i = 0; i < patterns.length; i++) {
      var mm = s.match(patterns[i]);
      if (mm) { var kop = CORE.toKop(mm[1].replace(',', '.')); if (kop > 0) return { kop: kop, raw: mm[0] }; }
    }
    return null;
  }
  function stripStoreCores(text, store) {
    if (!store) return text;
    var s = ' ' + text + ' ';
    // убираем «в Евроопте», «из Копеечки», «магазин Санта» и т.п. по известным алиасам магазина
    var aliasSets = {
      'Евроопт': ['евроопт', 'хит', 'корона', 'грошык'], 'Копеечка': ['копеечк', 'копейк'], 'Доброном': ['доброном'],
      'Санта': ['санта'], 'Гиппо': ['гиппо', 'hippo'], 'Алми': ['алми', 'almi'], 'ProStore': ['prostore', 'простор'], 'Green': ['green'],
      'Белмаркет': ['белмаркет'], 'OSTROV': ['ostrov', 'остров'], 'Мила': ['мила'], 'Рублёвский': ['рублевск', 'рублёвск'], 'Соседи': ['сосед'], 'Хит!': ['хит']
    };
    var list = aliasSets[store] || [store.toLowerCase()];
    list.forEach(function (a) {
      var stemA = norm(a).split(' ').map(stem).join('[а-яa-z]*');
      s = s.replace(new RegExp('(?:^|\\s)(?:в|во|из|у|магазине|супермаркете|маркете|тц|гипермаркете)?\\s*' + stemA + '[а-яa-z]*', 'gi'), ' ');
    });
    return s.replace(/\s+/g, ' ').trim();
  }
  function cleanTitle(text) {
    var s = ' ' + norm(text) + ' ';
    var W = '(^|[^а-яa-z])', E = '(?![а-яa-z])';
    s = s.replace(new RegExp(W + '(?:пожалуйста|мне|надо|нужно|сегодня|завтра|вчера|позавчера|срочно)' + E, 'g'), '$1 ');
    s = s.replace(new RegExp(W + '(?:купил[аи]?|потратил[аи]?|заплатил[аи]?|оплатил[аи]?|истратил[аи]?|покупка|расход|потрачено|добавь|добавить|запиши|внеси|в список покупок|в покупки|в список|купить|куплю|напомни|напомнить|съел[аи]?|съели|поел[аи]?|перекусил[аи]?|выпил[аи]?)' + E, 'g'), '$1 ');
    s = s.replace(new RegExp(W + '(?:за|на|в|во|из|у|по|руб[а-я]*|р|byn|коп[а-я]*|бел[а-я]*|шт[а-я]*)' + E, 'g'), '$1 ');
    s = cleanPunct(s, true);
    return capitalize(s);
  }
  /* Дата расхода: «вчера»/«позавчера»/«сегодня» -> YYYY-MM-DD, иначе null. */
  function extractDate(text, now) {
    var s = norm(text);
    var m = s.match(/(?:^|[^а-яa-z])(сегодня|вчера|позавчера)(?![а-яa-z])/);
    if (!m) return null;
    var off = m[1] === 'вчера' ? -1 : m[1] === 'позавчера' ? -2 : 0;
    var d = new Date(now.getFullYear(), now.getMonth(), now.getDate() + off);
    return d.getFullYear() + '-' + ('0' + (d.getMonth() + 1)).slice(-2) + '-' + ('0' + d.getDate()).slice(-2);
  }

  /* ---------- Питание ---------- */
  var FOOD_TRIG = /(?:^|\s)(съел[аи]?|съели|поел[аи]?|перекусил[аи]?|выпил[аи]?|ел|ела|ем|пью|завтрак[ае]?|обед[ае]?|ужин[ае]?|перекус[ае]?|на завтрак|на обед|на ужин)(?=\s|:|,|$)/;
  var FOOD_TRIG_STRIP = /^\s*(?:на\s+)?(?:съел[аи]?|съели|поел[аи]?|перекусил[аи]?|выпил[аи]?|ел|ела|ем|пью|завтрак[ае]?|обед[ае]?|ужин[ае]?|перекус[ае]?|утром|днем|вечером)(?![а-яa-z])[\s:,.-]*/;
  function wordsToDigits(s) {
    var keys = Object.keys(NUMWORDS).join('|');
    return s.replace(new RegExp('(^|\\s)(' + keys + ')(?=\\s|$)', 'g'), function (_, sp, w) { return sp + String(NUMWORDS[w]).replace('.', ','); });
  }
  function defaultMealType(text, now) {
    var s = norm(text);
    if (/завтрак|утром/.test(s)) return 'Завтрак';
    if (/обед|днем/.test(s)) return 'Обед';
    if (/ужин|вечером/.test(s)) return 'Ужин';
    if (/перекус|снек/.test(s)) return 'Перекус';
    var h = now.getHours();
    if (h >= 5 && h < 11) return 'Завтрак';
    if (h >= 11 && h < 16) return 'Обед';
    if (h >= 16 && h < 22) return 'Ужин';
    return 'Перекус';
  }
  function extractQuantity(seg, product) {
    // возвращает { grams, cleaned } или null
    var s = wordsToDigits(norm(seg));
    var cleaned = s, grams = null;
    var m = s.match(/(\d+(?:[.,]\d+)?)\s*(?:кг|килограмм(?:ов|а)?)(?![а-яa-z])/);
    if (m) { grams = parseFloat(m[1].replace(',', '.')) * 1000; cleaned = s.replace(m[0], ' '); }
    if (grams === null) m = s.match(/(\d+(?:[.,]\d+)?)\s*(?:г|гр|грамм(?:ов|а)?)(?![а-яa-z])/);
    if (m) { grams = parseFloat(m[1].replace(',', '.')); cleaned = s.replace(m[0], ' '); }
    if (grams === null) {
      m = s.match(/(\d+(?:[.,]\d+)?)\s*(мл|ml|л|литр(?:ов|а)?)(?![а-яa-z])/);
      if (m) { var g = parseFloat(m[1].replace(',', '.')); grams = /^л/.test(m[2]) ? g * 1000 : g; cleaned = s.replace(m[0], ' '); }
    }
    if (grams === null) {
      m = s.match(/(?:(\d+(?:[.,]\d+)?)\s*)?(ст\.?\s*л\.?|столов(?:ая|ых|ой|ую)\s+ложк[а-я]*|ч\.?\s*л\.?|чайн(?:ая|ых|ой|ую)\s+ложк[а-я]*|стакан(?:ов|а)?|тарелк[а-я]*|порци[а-я]*|ломт[а-я]*|кусоч[а-я]*|кусок)/);
      if (m) {
        var cnt = m[1] ? parseFloat(m[1].replace(',', '.')) : 1, u = m[2];
        var per = /^(ст\.|столов)/.test(u) ? 15 : /^(ч\.|чайн)/.test(u) ? 5 : /^стакан/.test(u) ? 200 : /^(тарелк|порци)/.test(u) ? 250 : ((product && product.piece) || 30);
        grams = cnt * per; cleaned = s.replace(m[0], ' ');
      }
    }
    if (grams === null) {
      m = s.match(/(\d+(?:[.,]\d+)?)\s*(шт[а-я]*|штук[а-я]*)?/);
      if (m) {
        var n = parseFloat(m[1].replace(',', '.'));
        var isPieces = !!m[2] || (product && product.piece > 0 && n <= 20);
        grams = isPieces ? n * ((product && product.piece) || 100) : n;
        cleaned = s.replace(m[0], ' ');
      }
    }
    // Количество не указано вовсе — берём порцию по умолчанию. Явный ноль
    // («съел 0 г гречки») — это ноль, а не 100 г: такой приём пищи не записываем.
    if (grams === null) grams = (product && product.piece) || 100;
    if (!(grams > 0)) grams = 0;
    return { grams: Math.round(grams), cleaned: cleaned.replace(/\s+/g, ' ').trim() };
  }
  function makeFoodItem(p, grams) {
    var it = { productId: p.id, name: p.name, grams: grams, source: p.source === 'my' ? 'my' : 'base' };
    CORE.SUM_KEYS.forEach(function (k) { it[k] = CORE.round(((p.per100 && p.per100[k]) || 0) * grams / 100, k === 'kcal' ? 0 : 2); });
    return it;
  }
  function itemPer100(it) {
    var g = CORE.num(it && it.grams, 0); if (!(g > 0)) g = 100;
    var per100 = {};
    CORE.SUM_KEYS.forEach(function (k) { per100[k] = CORE.round(CORE.num(it && it[k], 0) * 100 / g, k === 'kcal' ? 0 : 2); });
    return per100;
  }
  function nonNeg(v, d) { return Math.max(0, CORE.round(CORE.num(v, 0), d)); }
  /* Применяет иерархию «Мои продукты -> Базовый справочник -> ИИ» к позициям еды
   * (например, после ответа ИИ или при сохранении). Для найденных в каталоге позиций
   * КБЖУ берутся из каталога; для остальных — округлённая оценка ИИ с source='ai'. */
  function resolveFoodItems(items, products) {
    if (!products) products = PRODUCTS.products;
    var out = [];
    (items || []).forEach(function (it) {
      if (!it || typeof it !== 'object') return;
      var name = String(it.name || it.title || '').trim().slice(0, 120);
      if (!name) return;
      var grams = Math.round(CORE.num(it.grams, 100));
      if (!(grams > 0)) grams = 100;
      var p = matchProduct(name, products);
      if (p) { out.push(makeFoodItem(p, grams)); return; }
      var v = it.vitamins && typeof it.vitamins === 'object' ? it.vitamins : {};
      var pick = function (a, b, c) { return a !== undefined && a !== null ? a : (b !== undefined && b !== null ? b : c); };
      out.push({
        productId: null, name: name, grams: grams, source: 'ai',
        kcal: Math.round(Math.max(0, CORE.num(pick(it.kcal, it.calories, 0), 0))),
        p: nonNeg(pick(it.p, it.protein, 0), 1),
        f: nonNeg(pick(it.f, it.fat, 0), 1),
        c: nonNeg(pick(it.c, it.carbs, 0), 1),
        fib: nonNeg(pick(it.fib, it.fiber, 0), 1),
        C: nonNeg(pick(it.C, null, null) !== null ? it.C : v.C, 2),
        D: nonNeg(pick(it.D, null, null) !== null ? it.D : v.D, 2),
        B12: nonNeg(pick(it.B12, null, null) !== null ? it.B12 : v.B12, 2),
        Fe: nonNeg(pick(it.Fe, null, null) !== null ? it.Fe : pick(it.iron, v.iron, v.Fe), 2)
      });
    });
    return out;
  }
  function parseFoodSegment(seg, products, unknown) {
    seg = seg.replace(/^\s*(?:и|а|ещё|еще|плюс)\s+/i, '').replace(/[.!?]+$/, '').trim();
    if (!seg) return [];
    var p = matchProduct(seg, products);
    if (!p) {
      var words = seg.split(/\s+/).filter(function (w) { return w.length > 2 && !/^\d/.test(w); });
      if (words.length >= 1 && unknown) unknown.push(capitalize(words.join(' ')));
      return [];
    }
    var q = extractQuantity(seg, p);
    if (!(q.grams > 0)) return []; // явный ноль — не добавляем позицию
    return [makeFoodItem(p, q.grams)];
  }
  function parseFood(text, now, products) {
    var s = norm(text), rest = s, guard = 0;
    while (FOOD_TRIG_STRIP.test(rest) && guard++ < 5) rest = rest.replace(FOOD_TRIG_STRIP, '');
    rest = rest.replace(/\s+/g, ' ').trim();
    if (!rest) return null;
    var unknown = [], items = [];
    var parts = splitList(rest);
    parts.forEach(function (part) {
      // "гречка с котлетой": делим по " с "/" со ", если выражение не является одним составным продуктом ("кофе с молоком")
      var info = matchProductInfo(part, products);
      var wholeIsProduct = info && info.aliasTokens >= contentTokenCount(part);
      if (!wholeIsProduct && /\s+со?\s+/i.test(part)) {
        part.split(/\s+со?\s+/i).forEach(function (sub) { items = items.concat(parseFoodSegment(sub, products, unknown)); });
      } else {
        items = items.concat(parseFoodSegment(part, products, unknown));
      }
    });
    if (!items.length) return null;
    return {
      type: 'food', title: items.map(function (i) { return i.name; }).join(', '), meal_type: defaultMealType(text, now),
      items: items, weight_grams: items.reduce(function (a, i) { return a + i.grams; }, 0),
      calories: items.reduce(function (a, i) { return a + i.kcal; }, 0),
      protein: CORE.round(items.reduce(function (a, i) { return a + i.p; }, 0), 1),
      fat: CORE.round(items.reduce(function (a, i) { return a + i.f; }, 0), 1),
      carbs: CORE.round(items.reduce(function (a, i) { return a + i.c; }, 0), 1),
      vitamins: {
        C: CORE.round(items.reduce(function (a, i) { return a + (i.C || 0); }, 0), 1),
        D: CORE.round(items.reduce(function (a, i) { return a + (i.D || 0); }, 0), 2),
        B12: CORE.round(items.reduce(function (a, i) { return a + (i.B12 || 0); }, 0), 2),
        iron: CORE.round(items.reduce(function (a, i) { return a + (i.Fe || 0); }, 0), 1)
      },
      _unknown: unknown, _source: 'local', _estimate: false
    };
  }

  /* ---------- Покупки ---------- */
  function parseShopping(text, now, products, opts) {
    opts = opts || {};
    var s = norm(text), store = CORE.findStore(text);
    var rest = ' ' + s + ' ';
    rest = rest.replace(/^\s*(?:пожалуйста\s+)?(?:добавь|добавить|запиши|внеси|закажи|заказать|надо|нужно)?\s*(?:в\s+список\s+покупок|в\s+покупки|в\s+список|список\s+покупок)?\s*/i, ' ');
    rest = rest.replace(/(^|[^а-яa-z])(?:купить|куплю|купим|надо купить|нужно купить|в список покупок|в покупки|в список)(?![а-яa-z])/gi, '$1 ');
    rest = stripStoreCores(rest, store);
    var money = /(руб|byn|коп|₽|(?:^|\s)р\.)/.test(s) || /(?:^|[^а-яa-z])за\s+\d/.test(s) ? extractMoney(s) : null;
    if (money) rest = rest.replace(money.raw, ' ');
    rest = rest.replace(/\s+/g, ' ').trim();
    if (!rest) return null;
    var items = [];
    splitList(rest).forEach(function (part) {
      part = part.trim(); if (!part) return;
      var qty = 1, unit = 'шт', title = part;
      var m = part.match(/(\d+(?:[.,]\d+)?)\s*(л|литр(?:ов|а)?|мл|кг|г|гр|шт[а-я]*|штук[а-я]*|уп[а-я]*|упаков[а-я]*|пач[а-я]*|пакет[а-я]*|бутыл[а-я]*|банк[а-я]*)(?![а-яa-z])/);
      if (m) {
        qty = parseFloat(m[1].replace(',', '.'));
        var u = m[2];
        unit = /^л/.test(u) ? 'л' : /^мл/.test(u) ? 'мл' : /^кг/.test(u) ? 'кг' : /^г/.test(u) ? 'г' : /^уп|^упак/.test(u) ? 'упак' : /^пач/.test(u) ? 'пач' : /^пакет/.test(u) ? 'пакет' : /^бут/.test(u) ? 'бут' : /^банк/.test(u) ? 'банк' : 'шт';
        title = part.replace(m[0], ' ');
      }
      title = capitalize(title.replace(/(^|[^а-яa-z])(?:пожалуйста|мне|надо|нужно)(?![а-яa-z])/g, '$1 ').replace(/(\d),(\d)/g, '$1\u0001$2').replace(/[.,:;!?]+/g, ' ').replace(/\u0001/g, ',').replace(/\s+/g, ' ').trim());
      if (title) items.push({ title: title, qty: qty, unit: unit, price_byn: (items.length === 0 && money && rest.indexOf(' и ') === -1) ? money.kop / 100 : null });
    });
    if (!items.length) return null;
    return { type: 'shopping', title: items.map(function (i) { return i.title; }).join(', '), store: store || '', items: items, _source: 'local' };
  }

  /* ---------- Расход ---------- */
  var EXPENSE_VERB = /(?:^|[^а-яa-z])(?:купил[аи]?|потратил[аи]?|заплатил[аи]?|оплатил[аи]?|истратил[аи]?|покупка|расход|потрачено|цена|стоило|вышло|обошлось)(?![а-яa-z])/;
  /* Существительные-поводы для траты без глагола: «Такси 15 рублей» -> расход «Транспорт». */
  var EXPENSE_NOUN = /(?:^|[^а-яa-z])(?:такси|метро|автобус|маршрутк[а-я]*|бензин|заправк[а-я]*|парковк[а-я]*|кафе|ресторан|доставк[а-я]*|аптек[а-я]*|лекарств[а-я]*|кино|театр|концерт)(?![а-яa-z])/;
  var HAS_MONEY_WORD = /(руб|byn|коп|₽|(?:^|\s)р\.)/;
  function parseExpense(text, now) {
    var money = extractMoney(text);
    var store = CORE.findStore(text);
    var s = ' ' + norm(text) + ' ';
    var parts = sumParts(text);
    if (parts) money = { kop: parts.kop, raw: parts.raws[0] };
    var t = money ? s.replace(money.raw, ' ') : s;
    if (parts) parts.raws.slice(1).forEach(function (raw) { t = t.replace(raw, ' '); });
    if (store) t = stripStoreCores(t, store);
    var title = cleanTitle(t);
    if (!title || /^[\d\s.,−–-]+$/.test(title)) title = store && store !== 'Другой' ? 'Покупка' : 'Расход';
    var cat = CORE.detectCategory(norm(text) + ' ' + title, store);
    return {
      type: 'expense', title: title, amount_byn: money ? money.kop / 100 : null, store: store || 'Другой', category: cat,
      date: extractDate(text, now || new Date()), _source: 'local'
    };
  }

  /* ---------- Главная функция ---------- */
  function parseText(text, now, opts) {
    now = now instanceof Date ? now : new Date();
    opts = opts || {};
    var products = opts.products || PRODUCTS.products;
    var raw = normalizeNumbers(String(text || '').trim());
    if (!raw) return null;
    var s = norm(raw), store = CORE.findStore(raw);

    // 1. Напоминание
    var isRemind = /(?:^|[^а-яa-z])напомн(?:и|ите|ишь|ить)?(?![а-яa-z])/.test(s);
    var rem = extractReminder(raw, now);
    if (isRemind || (rem.when && rem.explicitDay && rem.hasClock)) {
      var when = rem.when || null;
      var title = cleanTaskTitle(stripStoreCores(stripReminderWords(raw), store));
      if (!title) title = 'Напоминание';
      return { type: 'task', title: title, store: store || '', reminder_time: when ? when.toISOString() : null, _source: 'local', _reminderDefault: !rem.when && isRemind };
    }

    // 2. Покупки (инфинитив «купить», «в покупки»)
    var shopTrigger = /(^|\s)(купить|куплю|купим)(\s|$)/.test(s) || /(в покупки|в список покупок|список покупок)/.test(s) || (/(?:^|[^а-яa-z])(?:добавь|добавить|запиши|внеси)(?![а-яa-z])/.test(s) && /(?:^|[^а-яa-z])(?:покупк|список)/.test(s));
    if (shopTrigger) {
      var sh = parseShopping(raw, now, products, opts);
      if (sh) return sh;
    }

    // 3. Расход по явному глаголу («купил», «потратил», «заплатил»…) или по сумме с поводом
    var money = extractMoney(raw);
    var expVerb = EXPENSE_VERB.test(s);
    var expenseByContext = money && ((store && /(?:^|[^а-яa-z])за(?![а-яa-z])/.test(s)) || /(?:^|[^а-яa-z])за\s+\d/.test(s) || EXPENSE_NOUN.test(s));
    if (expVerb || expenseByContext) {
      var ex = parseExpense(raw, now);
      if (ex) return ex;
    }

    // 4. Питание (если есть триггер еды, но продукты не распознаны — возвращаем null, чтобы UI дал подсказку;
    //    исключение — фраза с суммой вроде «Обед в кафе за 15 рублей»: её запишем как расход)
    if (FOOD_TRIG.test(s)) {
      var f = parseFood(raw, now, products);
      if (f) return f;
      if (money && (store || /(?:^|[^а-яa-z])за\s+\d/.test(s))) { var ex2 = parseExpense(raw, now); if (ex2) return ex2; }
      return null;
    }

    // 5. Задача (по умолчанию)
    var taskTitle = cleanTaskTitle(stripStoreCores(raw, store));
    if (!taskTitle) return null;
    return { type: 'task', title: taskTitle, store: store || '', reminder_time: null, _source: 'local' };
  }

  return { parseText: parseText, matchProduct: matchProduct, matchProductInfo: matchProductInfo, makeFoodItem: makeFoodItem, extractQuantity: extractQuantity,
    resolveFoodItems: resolveFoodItems, itemPer100: itemPer100, hasRawMarker: hasRawMarker, stem: stem, extractReminder: extractReminder, extractMoney: extractMoney, norm: norm, splitList: splitList };
});
