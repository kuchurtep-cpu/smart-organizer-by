/* Bento-редизайн: FAB + bottom-sheet умного ввода, кольца калорий/бюджета,
 * скрытие дашборда и дел на других вкладках. Работает поверх app.js. */
(function () {
  var $ = function (s) { return document.querySelector(s); }, body = document.body;
  var hero = $('.hero'), input = $('#smart-input'), preview = $('#preview'), dash = $('#dashboard'), tabs = $('#tabs');
  if (!hero || !input || !preview || !dash || !tabs) return;
  function el(cls, text, label) {
    var b = document.createElement('button'); b.type = 'button'; b.className = cls;
    b.textContent = text; b.setAttribute('aria-label', label); return body.appendChild(b);
  }
  var scrim = el('scrim', '', 'Закрыть'), fab = el('fab', '+', 'Быстрая запись');
  fab.setAttribute('aria-haspopup', 'dialog');
  function toggle(open, focus) {
    var was = body.classList.contains('sheet-open');
    body.classList.toggle('sheet-open', open); scrim.hidden = !open; fab.hidden = open;
    fab.setAttribute('aria-expanded', open ? 'true' : 'false');
    try {
      if (open && focus !== false) input.focus({ preventScroll: true });
      else { input.blur(); if (was && !open) fab.focus({ preventScroll: true }); }
    } catch (e) {}
  }
  fab.onclick = function () { toggle(true); };
  scrim.onclick = function () { toggle(false); };
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape') return;
    var modal = $('#modal'); if (modal && !modal.hidden) return; // модалка главнее шторки
    if (body.classList.contains('sheet-open')) toggle(false);
  });
  /* Tab не должен уводить фокус на страницу под шторкой. */
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Tab' || !body.classList.contains('sheet-open')) return;
    var nodes = hero.querySelectorAll('input, select, textarea, button, [href], [tabindex]:not([tabindex="-1"])');
    var list = [];
    for (var i = 0; i < nodes.length; i++) {
      if (!nodes[i].disabled && nodes[i].getClientRects().length) list.push(nodes[i]);
    }
    if (!list.length) return;
    var first = list[0], last = list[list.length - 1];
    if (e.shiftKey && (document.activeElement === first || !hero.contains(document.activeElement))) {
      e.preventDefault(); last.focus();
    } else if (!e.shiftKey && (document.activeElement === last || !hero.contains(document.activeElement))) {
      e.preventDefault(); first.focus();
    }
  });
  var had = !preview.hidden;
  toggle(had, false);                                       // шторка могла открыться до редизайна (восстановленный черновик)
  new MutationObserver(function () {
    var now = !preview.hidden; if (now === had) return; had = now;
    if (now) toggle(true, false);                           // черновик: клавиатуру прячем
    else if (!$('#smart-hint.is-error')) toggle(false);     // ошибку разбора не прячем
  }).observe(preview, { attributes: true, attributeFilter: ['hidden'] });
  function view() { var t = tabs.querySelector('.is-active'); body.dataset.view = t ? t.dataset.tab : 'today'; }
  new MutationObserver(view).observe(tabs, { subtree: true, attributes: true, attributeFilter: ['class'] }); view();
  function isDark() { return !!(window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches); }
  /* Цвет кольца по реальному проценту заполнения (не обрезанному до 100). */
  function ringColor(kind, pct) {
    var dark = isDark();
    if (kind === 'kcal') {
      if (pct < 50) return dark ? '#60a5fa' : '#3b82f6';   // синий
      if (pct < 90) return dark ? '#34d399' : '#10b981';   // изумрудный
      if (pct <= 105) return dark ? '#fbbf24' : '#f59e0b'; // янтарный
      return dark ? '#f87171' : '#ef4444';                 // кораллово-красный
    }
    if (pct < 70) return dark ? '#3fd3a6' : '#0b8f6a';     // изумрудный
    if (pct <= 100) return dark ? '#fbbf24' : '#f59e0b';   // янтарный
    return dark ? '#f87171' : '#ef4444';                   // кораллово-красный
  }
  function rings() {
    var cards = dash.querySelectorAll('.dash-card');
    [['kcal', 'kcal', 0], ['budget', 'money', 1]].forEach(function (m) {
      var fill = dash.querySelector('.bar--' + m[0] + ' > i');
      var bar = fill ? fill.parentNode : null;
      var card = fill ? fill.closest('.dash-card') : null;
      // Если у бюджета нет .bar--budget (лимит не задан) — берём вторую карточку дашборда.
      if (!card) card = cards[m[2]];
      if (!card) return;
      var empty = !bar || bar.classList.contains('bar--empty');
      var over = !!(bar && bar.classList.contains('bar--over'));
      var pct = parseFloat(card.getAttribute('data-pct'));
      if (!isFinite(pct)) pct = empty ? 0 : (parseFloat(fill.style.width) || 0);
      card.classList.add('ring', 'ring--' + m[1]);
      card.classList.toggle('ring--empty', empty);
      card.classList.toggle('ring--over', over && !empty);
      card.style.setProperty('--p', empty ? 0 : Math.max(0, Math.min(100, pct)));
      if (empty) card.style.removeProperty('--ring-color');
      else card.style.setProperty('--ring-color', ringColor(m[1], pct));
    });
  }
  new MutationObserver(rings).observe(dash, { childList: true });
  if (window.matchMedia) {
    var mq = window.matchMedia('(prefers-color-scheme: dark)');
    if (mq.addEventListener) mq.addEventListener('change', rings);
    else if (mq.addListener) mq.addListener(rings);
  }
  rings();
  var vv = window.visualViewport;
  function fit() {
    hero.style.setProperty('--kb', Math.max(0, window.innerHeight - vv.height - vv.offsetTop) + 'px');
    hero.style.setProperty('--vvh', vv.height + 'px');
  }
  if (vv) { vv.addEventListener('resize', fit); vv.addEventListener('scroll', fit); fit(); }
  /* Статус «нужен токен» на телефоне (в шапке он скрыт) */
  var ai = $('#ai-status');
  if (ai) {
    var note = el('link-btn ai-note', '', 'Настроить ИИ');
    note.removeAttribute('aria-label'); note.dataset.action = 'goto'; note.dataset.tab = 'settings';
    hero.insertBefore(note, hero.firstChild);
    note.addEventListener('click', function () { toggle(false); });
    var syncAi = function () { note.hidden = !ai.classList.contains('status--warn'); note.textContent = ai.textContent.trim() + ' · настроить'; };
    new MutationObserver(syncAi).observe(ai, { attributes: true, childList: true, subtree: true }); syncAi();
  }
})();
