/* dr2.js — DiRT Rally 2.0-style focus and option rows for dr2-ui.css
   - One lit item per group: put data-dr2-group on a container; rows, buttons,
     tiles and table rows inside share ONE focus (class .is-focused).
     data-dr2-group="horizontal" uses Left/Right to move instead of Up/Down.
   - The mouse moves the focus (pointer enter), exactly like the game: hover is
     not a second highlight. The last focused item stays lit when the page loses
     focus: a DR2 screen always has one item selected.
   - Option rows: <div class="dr2-row" data-values='["Off","On"]' data-i="0" data-def="0">
     Left/Right (or a click on the arrows) changes the value at once, no wrap;
     the unavailable arrow dims; a value different from data-def shows the dot.
   - Focus moves instantly (no transition), like the game. */
(function () {
  var SEL = '.dr2-row:not([aria-disabled="true"]), .dr2-btn:not([disabled]), .dr2-tile, .dr2-table tbody tr';

  function groupOf(el) { return el.closest('[data-dr2-group]'); }
  function items(g) {
    return Array.prototype.filter.call(g.querySelectorAll(SEL), function (el) { return groupOf(el) === g; });
  }
  function light(el) {
    var g = groupOf(el); if (!g) return;
    items(g).forEach(function (x) { x.classList.toggle('is-focused', x === el); });
    g.dispatchEvent(new CustomEvent('dr2focus', { detail: el }));
  }

  /* ---- option rows ---------------------------------------------------- */
  function renderRow(r) {
    var vals = JSON.parse(r.dataset.values), i = +r.dataset.i;
    var v = r.querySelector('.dr2-row__value');
    if (r.dataset.type === 'slider') {
      var pct = (i / (vals.length - 1)) * 100;
      r.querySelector('.dr2-slider__value').textContent = vals[i];
      r.querySelector('.dr2-slider__fill').style.width = pct + '%';
      r.querySelector('.dr2-slider__nub').style.left = pct + '%';
    } else if (v) {
      v.textContent = vals[i];
    }
    var a = r.querySelectorAll('.dr2-arrow');
    if (a.length === 2) {
      a[0].toggleAttribute('data-off', i === 0);
      a[1].toggleAttribute('data-off', i === vals.length - 1);
    }
    if (r.dataset.def !== undefined) r.toggleAttribute('data-changed', i !== +r.dataset.def);
  }
  function step(r, d) {
    if (!r.dataset.values) return;
    var n = JSON.parse(r.dataset.values).length, i = +r.dataset.i + d;
    if (i < 0 || i >= n) return;                 /* no wrap: the dim arrow told you */
    r.dataset.i = i; renderRow(r);
    r.dispatchEvent(new CustomEvent('dr2change', { bubbles: true, detail: i }));
  }

  document.addEventListener('pointerover', function (e) {
    var el = e.target.closest(SEL);
    if (!el || !groupOf(el) || el.classList.contains('is-focused')) return;
    el.focus({ preventScroll: true }); light(el);
  });
  document.addEventListener('focusin', function (e) {
    var el = e.target.closest && e.target.closest(SEL); if (el) light(el);
  });
  document.addEventListener('click', function (e) {
    var a = e.target.closest('.dr2-arrow'), r = a && a.closest('.dr2-row');
    if (!r) return;
    var arrows = r.querySelectorAll('.dr2-arrow');
    step(r, a === arrows[0] ? -1 : 1);
  });
  document.addEventListener('keydown', function (e) {
    var el = document.activeElement && document.activeElement.closest && document.activeElement.closest(SEL);
    if (!el) return;
    var g = groupOf(el); if (!g) return;
    var horizontal = g.dataset.dr2Group === 'horizontal';
    var next = horizontal ? 'ArrowRight' : 'ArrowDown', prev = horizontal ? 'ArrowLeft' : 'ArrowUp';
    if (!horizontal && el.dataset.values && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) {
      e.preventDefault(); step(el, e.key === 'ArrowLeft' ? -1 : 1); return;
    }
    if (e.key !== next && e.key !== prev) return;
    e.preventDefault();
    var list = items(g), i = list.indexOf(el) + (e.key === next ? 1 : -1);
    if (i < 0 || i >= list.length) return;        /* clamp at the ends */
    list[i].focus({ preventScroll: true });
    list[i].scrollIntoView({ block: 'nearest' });
  });

  function init(root) {
    (root || document).querySelectorAll('[data-dr2-group]').forEach(function (g) {
      items(g).forEach(function (el) {
        if (!el.hasAttribute('tabindex') && !/^(BUTTON|A)$/.test(el.tagName)) el.tabIndex = 0;
        if (el.dataset.values) renderRow(el);
      });
      var first = g.querySelector('.is-focused') || items(g)[0];
      if (first) light(first);
    });
  }
  window.dr2 = { init: init, light: light, step: step };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', function () { init(); });
  else init();
})();
