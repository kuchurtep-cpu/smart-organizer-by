#!/usr/bin/env node
/* Паритет веб-парсера с фикстурами tests/parity/cases.json.
 * Запуск: node tests/parity/run_web.js (TZ=UTC ставится ниже до первого Date).
 * known.web = задокументированное расхождение → KNOWN. Если оно исчезло — FAIL:
 * реестр долга обязан оставаться честным. */
process.env.TZ = 'UTC';
const fs = require('fs');
const path = require('path');
const PARSER = require('../../docs/parser.js');
const cases = JSON.parse(fs.readFileSync(path.join(__dirname, 'cases.json'), 'utf8'));
function normStore(v, type) {
  const s = v == null ? '' : String(v);
  return (s === '' && type === 'expense') ? 'Другой' : s;
}
function actualOf(text, now) {
  const r = PARSER.parseText(text, new Date(now));
  if (!r) return { type: null };
  return {
    type: r.type, amount_byn: r.amount_byn == null ? null : r.amount_byn,
    store: normStore(r.store, r.type), category: r.category == null ? null : r.category,
    date: r.date == null ? null : r.date, meal_type: r.meal_type == null ? null : r.meal_type,
    reminder_local: r.reminder_time ? new Date(r.reminder_time).toISOString().slice(0, 16) : null,
    items: (r.items || []).map(i => ({ name: i.title || i.name, qty: i.qty, unit: i.unit, grams: i.grams }))
  };
}
function mismatches(expect, actual) {
  const out = [];
  for (const k of Object.keys(expect)) {
    if (k === 'items') {
      const e = expect.items, a = actual.items || [];
      if (e.length !== a.length) { out.push(`items: ожидалось ${e.length}, получено ${a.length}`); continue; }
      e.forEach((ei, idx) => {
        for (const f of Object.keys(ei)) {
          const av = a[idx][f], ev = ei[f];
          const same = f === 'name' ? String(av || '').toLowerCase() === String(ev).toLowerCase()
            : (f === 'qty' || f === 'grams') ? Math.abs(Number(av) - Number(ev)) < 1e-9 : av === ev;
          if (!same) out.push(`items[${idx}].${f}: ожидалось ${JSON.stringify(ev)}, получено ${JSON.stringify(av)}`);
        }
      });
    } else {
      const av = actual[k], ev = expect[k];
      const same = (k === 'amount_byn' && ev != null && av != null) ? Math.abs(av - ev) < 1e-9 : av === ev;
      if (!same) out.push(`${k}: ожидалось ${JSON.stringify(ev)}, получено ${JSON.stringify(av)}`);
    }
  }
  return out;
}
let ok = 0, known = 0, fail = 0;
for (const c of cases) {
  const diffs = mismatches(c.expect, actualOf(c.text, c.now));
  const flag = c.known && c.known.web;
  if (!diffs.length && !flag) { ok++; console.log(`  ok    ${c.id}`); }
  else if (diffs.length && flag) { known++; console.log(`  KNOWN ${c.id} — ${flag}`); }
  else if (!diffs.length && flag) { fail++; console.error(`  FAIL  ${c.id} — расхождение исправлено, уберите known.web из кейса`); }
  else { fail++; console.error(`  FAIL  ${c.id} «${c.text}»\n        ${diffs.join('\n        ')}`); }
}
console.log(`\nweb-паритет: ok=${ok}, известных расхождений=${known}, ошибок=${fail}`);
process.exit(fail ? 1 : 0);
