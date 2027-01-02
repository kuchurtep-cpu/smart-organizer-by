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
  function toggle(open) {
    body.classList.toggle('sheet-open', open); scrim.hidden = !open; fab.hidden = open;
    if (open) { try { input.focus(); } catch (e) {} } else { try { input.blur(); } catch (e) {} }
  }
  fab.onclick = function () { toggle(true); };
  scrim.onclick = function () { toggle(false); };
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') toggle(false); });
  toggle(false);
  var had = !preview.hidden;
  new MutationObserver(function () {
    var now = !preview.hidden; if (now !== had) { had = now; toggle(now); }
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
  if (vv) vv.addEventListener('resize', function () {
    hero.style.setProperty('--kb', Math.max(0, window.innerHeight - vv.height - vv.offsetTop) + 'px');
  });
})();
