// Movement only: the page works the same without this file. It reads what app.js and market.js already
// mark (aria-pressed, aria-selected, the order of the table) and never changes a choice or a figure.
// The timings and curves are in style.css, adapted from transitions.dev (tabs sliding, table sort
// reorder, menu dropdown).
(function () {
  "use strict";
  if (typeof MutationObserver !== "function" || typeof document.querySelector !== "function") { return; }

  function still() { return window.matchMedia("(prefers-reduced-motion: reduce)").matches; }

  // ---- one highlight that slides between the buttons of a row

  function slide(row, mark) {
    if (!row) { return; }
    var pill = document.createElement("span");
    pill.className = "slide-pill";
    pill.setAttribute("aria-hidden", "true");
    var last = null, until = 0;

    function place(animate) {
      var on = row.querySelector("[" + mark + '="true"]');
      if (!on) {
        if (pill.parentNode) { row.removeChild(pill); }
        row.classList.remove("slides");
        last = null;
        return;
      }
      if (pill.parentNode !== row) { row.insertBefore(pill, row.firstChild); }
      row.classList.add("slides");
      var go = animate && last && !still();
      if (go) { until = Date.now() + 250; } else { pill.style.transition = "none"; }
      pill.style.transform = "translate(" + on.offsetLeft + "px, " + on.offsetTop + "px)";
      pill.style.width = on.offsetWidth + "px";
      pill.style.height = on.offsetHeight + "px";
      if (!go) { void pill.offsetWidth; pill.style.transition = ""; }
      last = on;
    }

    new MutationObserver(function (changes) {
      // the highlight's own arrival is not a change of the row
      var real = changes.some(function (c) {
        return c.type === "attributes" || [].concat([].slice.call(c.addedNodes), [].slice.call(c.removedNodes))
          .some(function (n) { return n !== pill; });
      });
      if (real) { place(changes.some(function (c) { return c.type === "attributes"; })); }
    }).observe(row, { childList: true, subtree: true, attributes: true, attributeFilter: [mark] });
    // the chosen button's words turn bold, which can change the row's width in the middle of a slide
    if (typeof ResizeObserver === "function") { new ResizeObserver(function () { place(Date.now() < until); }).observe(row); }
    place(false);
  }

  slide(document.getElementById("view-switch"), "aria-pressed");
  slide(document.getElementById("range-buttons"), "aria-pressed");
  slide(document.getElementById("theme-switch"), "aria-pressed");
  slide(document.getElementById("panel-tabs"), "aria-selected");

  // ---- the screener's rows glide to their new place when a column sorts them

  var before = null;

  function rows() { return [].slice.call(document.querySelectorAll("#view-screener .sc-table tbody tr")); }

  // market.js redraws the table inside the click, so the old places are read on the way down and the
  // new ones on the way up
  document.addEventListener("click", function (e) {
    before = null;
    if (still() || !e.target.closest || !e.target.closest(".sc-sort")) { return; }
    before = {};
    rows().forEach(function (r) { before[r.getAttribute("data-ticker")] = r.getBoundingClientRect().top; });
  }, true);

  document.addEventListener("click", function () {
    if (!before) { return; }
    var was = before, high = window.innerHeight;
    before = null;
    var moves = rows().map(function (r) {
      var top = r.getBoundingClientRect().top, old = was[r.getAttribute("data-ticker")];
      return { row: r, top: top, old: old };
    }).filter(function (m) {
      // rows outside the window, before and after, have nothing to show
      return m.top < high && m.top > -60 || (m.old !== undefined && m.old < high && m.old > -60);
    });
    moves.forEach(function (m) {
      if (m.old === undefined) { m.row.classList.add("row-new"); return; }
      if (Math.abs(m.old - m.top) >= 0.5) { m.row.style.translate = "0 " + (m.old - m.top) + "px"; }
    });
    void document.body.offsetWidth;
    moves.forEach(function (m) {
      m.row.classList.add("row-moving");
      m.row.style.translate = "";
    });
    setTimeout(function () {
      moves.forEach(function (m) { m.row.classList.remove("row-moving", "row-new"); });
    }, 400);
  });
})();
