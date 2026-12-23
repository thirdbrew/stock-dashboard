"""Shared pieces of the node harnesses: a tiny fake DOM, a fake chart library, and the page's
common script written to a file. A plain module (not a test file); `tests/test_panels.py` and
`tests/test_focus_chart.py` both import it.
"""

from panels import COMMON_JS

# The fake DOM: a Node type with the few methods the page code uses, and helpers that walk it.
# The text sets `globalThis.window` and a `document` that makes nodes.
FAKE_DOM_JS = r"""
function Node(tag) { this.tagName = tag; this.children = []; this.className = ""; this.parentNode = null; this._text = ""; }
Node.prototype.appendChild = function (c) { c.parentNode = this; this.children.push(c); return c; };
Node.prototype.removeChild = function (c) {
  var i = this.children.indexOf(c);
  if (i < 0) { throw new Error("not a child"); }
  this.children.splice(i, 1); c.parentNode = null; return c;
};
Object.defineProperty(Node.prototype, "firstChild", { get: function () { return this.children.length ? this.children[0] : null; } });
Object.defineProperty(Node.prototype, "textContent", {
  get: function () { return this._text; },
  set: function (v) { this._text = String(v); this.children = []; }
});
function collect(node, pred, out) {
  node.children.forEach(function (c) { if (pred(c)) { out.push(c); } collect(c, pred, out); });
  return out;
}
Node.prototype.querySelector = function (sel) {
  var cls = sel.slice(1);
  return collect(this, function (n) { return n.className.split(" ").indexOf(cls) >= 0; }, [])[0] || null;
};
function allText(node) {
  return node._text + " " + node.children.map(allText).join(" ");
}
function count(node) { return 1 + node.children.reduce(function (a, c) { return a + count(c); }, 0); }

globalThis.window = globalThis;
globalThis.document = { createElement: function (t) { return new Node(t); } };
"""

# The fake chart library: it keeps every chart made and checks the config it is given.
FAKE_CHART_JS = r"""
function FakeChart(canvas, config) {
  if (!config || !config.data || !Array.isArray(config.data.datasets)) { throw new Error("bad chart config"); }
  config.data.datasets.forEach(function (d) { if (!Array.isArray(d.data)) { throw new Error("dataset without data"); } });
  this.config = config; this.destroyed = false; FakeChart.made.push(this);
}
FakeChart.made = [];
FakeChart.prototype.destroy = function () { this.destroyed = true; };
"""


def write_common(tmp_path):
    """Write the page's common script to a file and return its path."""
    common = tmp_path / "common.js"
    common.write_text(COMMON_JS, encoding="utf-8")
    return common
