import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';

const root = path.resolve(import.meta.dirname, '..', '..');
const read = (rel) => readFileSync(path.join(root, rel), 'utf8');
const themeSrc = read('static/js/shared-utils.js') + read('static/js/chart-theme.js');

class StubEl {
  constructor(tag = 'div') {
    this.tagName = tag.toUpperCase();
    this.style = {};
    this.children = [];
    this.parentNode = null;
    this._classes = new Set();
    this.attributes = {};
    this.innerHTML = '';
    this.textContent = '';
    const self = this;
    this.classList = {
      add(c) { self._classes.add(c); },
      remove(c) { self._classes.delete(c); },
      contains(c) { return self._classes.has(c); },
    };
    Object.defineProperty(this, 'className', {
      get: () => [...self._classes].join(' '),
      set: (value) => {
        self._classes = new Set(String(value || '').split(/\s+/).filter(Boolean));
      },
    });
    Object.defineProperty(this, 'offsetWidth', { get: () => 200 });
    Object.defineProperty(this, 'offsetHeight', { get: () => 60 });
  }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  getAttribute(k) { return this.attributes[k] ?? null; }
  appendChild(node) { node.parentNode = this; this.children.push(node); return node; }
  insertBefore(node, ref) {
    node.parentNode = this;
    const index = ref ? this.children.indexOf(ref) : -1;
    if (index >= 0) this.children.splice(index, 0, node);
    else this.children.push(node);
    return node;
  }
  querySelector(sel) {
    if (sel === 'canvas.kpi-ring') {
      return this.children.find((child) => child._classes.has('kpi-ring')) || null;
    }
    return null;
  }
}

function loadTheme({ chartExisting = null } = {}) {
  const byId = {};
  const body = new StubEl('body');
  const document = {
    body,
    createElement: (tag) => new StubEl(tag),
    getElementById: (id) => byId[id] || body.children.find((child) => child.id === id) || null,
  };
  const created = [];
  const origCreate = document.createElement;
  document.createElement = (tag) => { const el = origCreate(tag); created.push(el); return el; };
  class ChartStub {
    constructor(canvas, config) { this.canvas = canvas; this.config = config; ChartStub.last = this; }
  }
  ChartStub.defaults = { font: {}, plugins: { tooltip: {} } };
  ChartStub.getChart = () => chartExisting;
  ChartStub.last = null;
  const win = {
    innerWidth: 1280,
    innerHeight: 900,
    scrollX: 0,
    scrollY: 0,
    matchMedia: () => ({ matches: false }),
  };
  const ctx = vm.createContext({ window: win, document, Chart: undefined });
  ctx.window.Chart = ChartStub;
  vm.runInContext(themeSrc, ctx, { filename: 'chart-theme.js' });
  return { theme: ctx.window.KpiChartTheme, ChartStub, document, byId, body, win, created };
}

describe('shared chart theme', () => {
  it('applies shadcn-like defaults without touching chart colors', () => {
    const { theme, ChartStub } = loadTheme();
    theme.applyDefaults();
    expect(ChartStub.defaults.font.family).toContain('Inter');
    expect(ChartStub.defaults.color).toBe('#4E657D');
    expect(ChartStub.defaults.borderColor).toBe('rgba(28, 43, 58, .08)');
    expect(typeof ChartStub.defaults.plugins.tooltip.external).toBe('function');
    expect(theme.PALETTE).toEqual(['#3B82F6', '#14B8A6', '#10B981', '#F59E0B', '#8B5CF6', '#EC4899']);
  });

  it('builds the tooltip card content and flips it inside the viewport', () => {
    const { theme, document, body } = loadTheme();
    const canvas = new StubEl('canvas');
    canvas.getBoundingClientRect = () => ({ left: 1000, top: 100 });
    theme.externalTooltip({
      tooltip: {
        opacity: 1,
        title: ['Engineering'],
        body: [{ lines: [' Average: 4.20 / 5.0'] }],
        labelColors: [{ backgroundColor: '#3B82F6' }],
        caretX: 100,
        caretY: 50,
      },
      chart: { canvas },
    });
    const el = body.children.find((child) => child.id === 'kpi-chart-tooltip');
    expect(el).toBeTruthy();
    expect(el.innerHTML).toContain('Engineering');
    expect(el.innerHTML).toContain('Average: 4.20 / 5.0');
    expect(el.innerHTML).toContain('background:#3B82F6');
    // 1000 + 100 caret + 200 wide would overflow 1280 -> flipped left.
    expect(el.style.left).toBe('884px');
    expect(el.style.opacity).toBe('1');

    theme.externalTooltip({
      tooltip: { opacity: 0, title: [], body: [], labelColors: [], caretX: 0, caretY: 0 },
      chart: { canvas },
    });
    expect(el.style.opacity).toBe('0');
  });

  it('skips an empty tooltip title (no duplicated label)', () => {
    const { theme, body } = loadTheme();
    const canvas = new StubEl('canvas');
    canvas.getBoundingClientRect = () => ({ left: 10, top: 10 });
    theme.externalTooltip({
      tooltip: {
        opacity: 1,
        title: [''],
        body: [{ lines: ['Tasks: 12 (40.0%)'] }],
        labelColors: [{ backgroundColor: '#EC4899' }],
        caretX: 10,
        caretY: 10,
      },
      chart: { canvas },
    });
    const el = body.children.find((child) => child.id === 'kpi-chart-tooltip');
    expect(el.innerHTML).not.toContain('kpi-chart-tooltip-title');
    expect(el.innerHTML).toContain('Tasks: 12 (40.0%)');
  });

  it('escapes markup in tooltip title/body (user-controlled names)', () => {
    const { theme, body } = loadTheme();
    const canvas = new StubEl('canvas');
    canvas.getBoundingClientRect = () => ({ left: 10, top: 10 });
    const hostile = '<img src=x onerror=alert(1)>';
    theme.externalTooltip({
      tooltip: {
        opacity: 1,
        title: [hostile],
        body: [{ lines: [' ' + hostile + ': 4.20 / 5.0'] }],
        labelColors: [{ backgroundColor: '#3B82F6' }],
        caretX: 10,
        caretY: 10,
      },
      chart: { canvas },
    });
    const el = body.children.find((child) => child.id === 'kpi-chart-tooltip');
    expect(el.innerHTML).not.toContain('<img');
    expect(el.innerHTML).toContain('&lt;img src=x onerror=alert(1)&gt;');
    // Normal text and the dot color still render.
    expect(el.innerHTML).toContain('4.20 / 5.0');
    expect(el.innerHTML).toContain('background:#3B82F6');
    expect(theme.escapeHTML('a & "b"')).toBe('a &amp; &quot;b&quot;');
  });

  it('draws a radial ring around the headline number and clamps it', () => {
    const { theme, ChartStub } = loadTheme();
    const canvas = new StubEl('canvas');
    const chart = theme.renderRing(canvas, 132, '#3B82F6');
    expect(chart.config.type).toBe('doughnut');
    expect(chart.config.data.datasets[0].data).toEqual([100, 0]);
    expect(chart.config.options.cutout).toBe('80%');
    expect(chart.config.options.plugins.tooltip.enabled).toBe(false);
    expect(theme.renderRing(canvas, 'not-a-number')).toBeNull();
    expect(ChartStub.last).toBe(chart);
  });

  it('destroys a previous ring before redrawing', () => {
    let destroyed = false;
    const { theme } = loadTheme({ chartExisting: { destroy() { destroyed = true; } } });
    theme.renderRing(new StubEl('canvas'), 55);
    expect(destroyed).toBe(true);
  });

  it('wraps #currentScore in a ring and leaves an unavailable number alone', () => {
    const { theme, document, byId } = loadTheme();
    const card = new StubEl('section');
    const metric = new StubEl('strong');
    metric.textContent = '82.50%';
    metric.setAttribute('id', 'currentScore');
    card.appendChild(metric);
    byId.currentScore = metric;
    theme.drawAverageRing();
    const wrap = metric.parentNode;
    expect(wrap._classes.has('kpi-ring-wrap')).toBe(true);
    expect(wrap.children[0].tagName).toBe('CANVAS');
    expect(wrap.children[0].getAttribute('aria-label')).toContain('82.50%');
    expect(metric.getAttribute('id')).toBe('currentScore');

    const card2 = new StubEl('section');
    const metric2 = new StubEl('strong');
    metric2.textContent = '—';
    metric2.setAttribute('id', 'currentScore');
    card2.appendChild(metric2);
    byId.currentScore = metric2;
    theme.drawAverageRing();
    expect(metric2.parentNode).toBe(card2);
    expect(card2.children).toHaveLength(1);
  });

  it('averages department scores best-first and ignores bad rows', () => {
    const { theme } = loadTheme();
    expect(theme.departmentAverages([
      { department_name: 'Ops', total_score: 4 },
      { department_name: 'Ops', total_score: 2 },
      { department_name: 'Sales', total_score: 5 },
      { department_name: 'Sales', total_score: 'nope' },
      { department_name: null, total_score: 3 },
      { total_score: null },
    ])).toEqual([
      { label: 'Sales', value: 5 },
      { label: 'Ops', value: 3 },
      { label: 'N/A', value: 3 },
    ]);
    expect(theme.departmentAverages([])).toEqual([]);
  });

  it('plots each category as a percentage of its own max (genuine 0 kept)', () => {
    const { theme } = loadTheme();
    expect(theme.radarData([
      { category: 'Quality', score: 4.5, max_score: 5, weight: 0.6 },
      { category: 'Support', score: 0, max_score: 4, weight: 0.25 },
      { category: 'Sales', score: 3, max_score: 3, weight: 0.15 },
    ])).toEqual({
      labels: ['Quality', 'Support', 'Sales'],
      values: [90, 0, 100],
      details: [
        { category: 'Quality', score: 4.5, maxScore: 5, weight: 0.6 },
        { category: 'Support', score: 0, maxScore: 4, weight: 0.25 },
        { category: 'Sales', score: 3, maxScore: 3, weight: 0.15 },
      ],
    });
    // Clamps out-of-range percentages; a zero max scores 0, not NaN.
    expect(theme.radarData([
      { category: 'Over', score: 9, max_score: 5, weight: 0.5 },
      { category: 'NoMax', score: 2, max_score: 0, weight: 0.5 },
    ]).values).toEqual([100, 0]);
    // Nothing plottable -> null (callers fall back to the note).
    expect(theme.radarData(null)).toBeNull();
    expect(theme.radarData([])).toBeNull();
    expect(theme.radarData([{ category: 'Bad', score: 'nope', max_score: 5 }])).toBeNull();
  });

  it('builds the radar section only when scores exist', () => {
    const { theme } = loadTheme();
    const html = theme.categoryRadarHtml([
      { category: 'Quality', score: 4, max_score: 5, weight: 0.6 },
    ]);
    expect(html).toContain('<h4>Category scores</h4>');
    expect(html).toContain('id="employeeCategoryRadar"');
    expect(html).toContain('class="kpi-radar-wrap"');
    expect(theme.categoryRadarHtml(null)).toBe('');
    expect(theme.categoryRadarHtml([])).toBe('');
  });

  it('renders one radar chart with score/max/weight tooltips', () => {
    const { theme, ChartStub } = loadTheme();
    const canvas = new StubEl('canvas');
    const chart = theme.renderRadar(canvas, [
      { category: 'Quality', score: 4.5, max_score: 5, weight: 0.6 },
      { category: 'Support', score: 2, max_score: 4, weight: 0.4 },
    ]);
    expect(chart).not.toBeNull();
    expect(chart.config.type).toBe('radar');
    expect(chart.config.data.labels).toEqual(['Quality', 'Support']);
    expect(chart.config.data.datasets[0].data).toEqual([90, 50]);
    expect(chart.config.options.scales.r.min).toBe(0);
    expect(chart.config.options.scales.r.max).toBe(100);
    expect(chart.config.options.plugins.legend.display).toBe(false);
    expect(chart.config.options.plugins.tooltip.enabled).toBe(false);
    const label = chart.config.options.plugins.tooltip.callbacks.label;
    expect(label({
      dataset: { details: [{ score: 4.5, maxScore: 5, weight: 0.6 }] },
      dataIndex: 0,
    })).toBe('4.50 / 5.00  ·  weight 60%');
    expect(label({
      dataset: { details: [{ score: 0, maxScore: 4, weight: 0.25 }] },
      dataIndex: 0,
    })).toBe('0.00 / 4.00  ·  weight 25%');
    expect(ChartStub.last).toBe(chart);
  });

  it('destroys a previous radar before redrawing, and renders nothing without data', () => {
    let destroyed = false;
    const { theme } = loadTheme({ chartExisting: { destroy() { destroyed = true; } } });
    const canvas = new StubEl('canvas');
    theme.renderRadar(canvas, [{ category: 'Quality', score: 1, max_score: 5, weight: 1 }]);
    expect(destroyed).toBe(true);
    expect(theme.renderRadar(canvas, null)).toBeNull();
    expect(theme.renderRadar(null, [{ category: 'Quality', score: 1, max_score: 5, weight: 1 }])).toBeNull();
  });
});

describe('radar wiring (templates + both detail renderers)', () => {
  it('loads the shared theme on executive dashboards', () => {
    for (const layout of ['templates/layouts/base.njk', 'templates/layouts/employee_base.njk']) {
      const src = read(layout);
      const block = src.slice(
        src.indexOf('{% if dashboard_variant == "executive" %}'),
        src.indexOf('{% endif %}', src.indexOf('{% if dashboard_variant == "executive" %}'))
      );
      expect(block).toContain('<script src="/static/vendor/chart.umd.min.js" defer></script>');
      expect(block).toContain('<link rel="stylesheet" href="/static/css/chart-theme.css">');
      expect(block).toContain('<script src="/static/js/chart-theme.js" defer></script>');
      expect(block.indexOf('chart-theme.js')).toBeGreaterThan(block.indexOf('chart.umd.min.js'));
    }
    expect(read('static/css/chart-theme.css')).toContain('.kpi-radar-wrap');
  });

  it('loads Chart.js + the theme on the SA results page (no dashboard_variant there)', () => {
    const page = read('templates/dashboard/employee_kpi_results.njk');
    expect(page).not.toContain('dashboard_variant = "executive"');
    const scripts = page.slice(page.indexOf('{% block scripts %}'));
    expect(scripts).toContain('<script src="/static/vendor/chart.umd.min.js" defer></script>');
    expect(scripts).toContain('<script src="/static/js/chart-theme.js" defer></script>');
    expect(scripts).toContain('<script src="/static/js/employee-kpi-results.js" defer></script>');
    expect(scripts.indexOf('chart-theme.js')).toBeLessThan(scripts.indexOf('employee-kpi-results.js'));
    expect(page).toContain('<link rel="stylesheet" href="/static/css/chart-theme.css">');
  });

  it('both detail renderers use the ONE shared radar (no second copy)', () => {
    for (const file of ['static/js/employee-kpi-results.js', 'static/js/executive-dashboard.js']) {
      const src = read(file);
      expect(src).toContain('window.KpiChartTheme');
      expect(src).toContain('categoryRadarHtml(detail.category_scores)');
      expect(src).toContain("renderRadar(document.getElementById('employeeCategoryRadar'), detail.category_scores)");
      // The "unavailable" note only shows when there is no radar.
      expect(src).toContain('const categoryNote = radarHtml');
      expect(src).not.toContain("new Chart(");
      expect(src).not.toContain("type: 'radar'");
    }
    // The health graphs are deferred: this branch must not restyle them.
    expect(themeSrc).not.toContain('health');
  });
});
