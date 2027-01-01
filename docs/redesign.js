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
  function rings() {
    [['kcal', 'kcal'], ['budget', 'money']].forEach(function (m) {
      var fill = dash.querySelector('.bar--' + m[0] + ' > i');
      if (!fill) return;
      var card = fill.closest('.dash-card'); if (!card) return;
      var bar = fill.parentNode, empty = !!(bar && bar.classList.contains('bar--empty'));
      var over = !!(bar && bar.classList.contains('bar--over'));
      card.classList.add('ring', 'ring--' + m[1]);
      card.classList.toggle('ring--empty', empty);
      card.classList.toggle('ring--over', over && !empty);
      card.style.setProperty('--p', empty ? 0 : (parseFloat(fill.style.width) || 0));
    });
  }
  new MutationObserver(rings).observe(dash, { childList: true }); rings();
  var vv = window.visualViewport;
  if (vv) vv.addEventListener('resize', function () {
    hero.style.setProperty('--kb', Math.max(0, window.innerHeight - vv.height - vv.offsetTop) + 'px');
  });
})();
