/* Shared shadcn-like Chart.js styling (no React, no Recharts).
 *
 * One clean look for every Chart.js chart in the app: horizontal grid
 * only, no axis lines, no tick lines, small tick margins, rounded bar
 * tops, and a white-card tooltip with a soft shadow and colored dots.
 * Chart COLORS are untouched — every chart keeps its own palette.
 *
 * Pages load this after chart.umd.min.js (defer order) and call
 * window.KpiChartTheme.applyDefaults() before creating charts. The
 * external tooltip is registered as a Chart default, so a chart opts
 * into it with `tooltip: { enabled: false, callbacks: {...} }` — its
 * own label callbacks still format the text; the handler only renders
 * the card around it.
 */
(function () {
  'use strict';

  var TICK_COLOR = '#4E657D';
  var GRID_COLOR = 'rgba(28, 43, 58, .08)';
  var FONT_FAMILY = "Inter, 'Noto Sans Myanmar', system-ui, sans-serif";

  var PALETTE = ['#3B82F6', '#14B8A6', '#10B981', '#F59E0B', '#8B5CF6', '#EC4899'];

  /* Tooltip title/body lines can carry user-controlled names
   * (department, category) — escape before innerHTML so markup in a
   * name renders as text, never as HTML. Same helper shape as
   * department-kpi.js. */
  function escapeHTML(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (char) {
      return {
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;'
      }[char];
    });
  }

  function applyDefaults(color) {
    if (typeof window.Chart !== 'function') return;
    window.Chart.defaults.font.family = FONT_FAMILY;
    window.Chart.defaults.font.size = 12;
    window.Chart.defaults.color = color || TICK_COLOR;
    window.Chart.defaults.borderColor = GRID_COLOR;
    window.Chart.defaults.plugins.tooltip.external = externalTooltip;
  }

  /* White shadcn-style tooltip card. Renders the tooltip model's
   * already-formatted title/body lines (so each chart's callbacks
   * keep working) with a colored dot per body row. */
  function externalTooltip(context) {
    var tooltip = context.tooltip;
    var tooltipEl = document.getElementById('kpi-chart-tooltip');
    if (!tooltipEl) {
      tooltipEl = document.createElement('div');
      tooltipEl.id = 'kpi-chart-tooltip';
      tooltipEl.className = 'kpi-chart-tooltip';
      tooltipEl.setAttribute('role', 'tooltip');
      document.body.appendChild(tooltipEl);
    }
    if (tooltip.opacity === 0) {
      tooltipEl.style.opacity = '0';
      tooltipEl.style.pointerEvents = 'none';
      return;
    }
    var titleLines = (tooltip.title || []).filter(function (line) { return line !== ''; });
    var bodyRows = [];
    (tooltip.body || []).forEach(function (bodyItem, index) {
      var colors = (tooltip.labelColors || [])[index] || {};
      var dot = colors.backgroundColor || colors.borderColor || '#94A3B8';
      (bodyItem.lines || []).forEach(function (line) {
        bodyRows.push(
          '<div class="kpi-chart-tooltip-row"><span class="kpi-chart-tooltip-dot" style="background:' +
          escapeHTML(dot) + '"></span><span>' + escapeHTML(line) + '</span></div>'
        );
      });
    });
    var titleHtml = titleLines.length
      ? '<div class="kpi-chart-tooltip-title">' +
        titleLines.map(escapeHTML).join(' ') + '</div>'
      : '';
    tooltipEl.innerHTML = titleHtml + bodyRows.join('');
    tooltipEl.style.opacity = '1';
    tooltipEl.style.pointerEvents = 'none';

    var canvas = context.chart.canvas;
    var rect = canvas.getBoundingClientRect();
    var caretX = tooltip.caretX || 0;
    var caretY = tooltip.caretY || 0;
    var left = rect.left + window.scrollX + caretX;
    var top = rect.top + window.scrollY + caretY;
    var width = tooltipEl.offsetWidth || 200;
    var height = tooltipEl.offsetHeight || 60;
    var viewportWidth = window.innerWidth || 1280;
    if (left + width + 12 > viewportWidth) left = Math.max(8, left - width - 16);
    if (top + height + 12 > (window.innerHeight || 800) + window.scrollY) {
      top = Math.max(window.scrollY + 8, top - height - 16);
    }
    tooltipEl.style.left = left + 'px';
    tooltipEl.style.top = top + 'px';
  }

  /* Radial ring for a headline percentage (0-100). Returns the chart
   * or null when Chart.js is missing / the value is not a number. */
  function renderRing(canvas, pct, accent) {
    if (typeof window.Chart !== 'function' || !canvas) return null;
    var value = Number(pct);
    if (!Number.isFinite(value)) return null;
    value = Math.max(0, Math.min(value, 100));
    var existing = window.Chart.getChart ? window.Chart.getChart(canvas) : null;
    if (existing) existing.destroy();
    var reduced = window.matchMedia
      && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    return new window.Chart(canvas, {
      type: 'doughnut',
      data: {
        labels: ['Average', 'Remaining'],
        datasets: [{
          data: [value, 100 - value],
          backgroundColor: [accent || '#3B82F6', 'rgba(148, 163, 184, .20)'],
          borderWidth: 0,
          hoverBackgroundColor: [accent || '#3B82F6', 'rgba(148, 163, 184, .20)']
        }]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        cutout: '80%',
        rotation: -Math.PI / 2,
        animation: { duration: reduced ? 0 : 700, easing: 'easeOutQuart' },
        plugins: { legend: { display: false }, tooltip: { enabled: false } }
      }
    });
  }

  /* Category-score radar data (pure function — unit-tested). The detail
   * endpoint returns score / max_score per formula category; the radar
   * plots each category as a percentage of its own max so categories
   * with different maxima stay comparable. A genuine 0 keeps its
   * entry; entries with no usable score are dropped. Returns null
   * when nothing plottable remains. */
  function radarData(scores) {
    var labels = [];
    var values = [];
    var details = [];
    (scores || []).forEach(function (entry) {
      if (!entry || typeof entry !== 'object') return;
      var score = Number(entry.score);
      var maxScore = Number(entry.max_score);
      if (!Number.isFinite(score)) return;
      var pct = Number.isFinite(maxScore) && maxScore > 0
        ? (score / maxScore) * 100
        : 0;
      pct = Math.max(0, Math.min(pct, 100));
      var weight = Number(entry.weight);
      labels.push(String(entry.category == null ? 'Unnamed' : entry.category));
      values.push(pct);
      details.push({
        category: String(entry.category == null ? 'Unnamed' : entry.category),
        score: score,
        maxScore: Number.isFinite(maxScore) ? maxScore : 0,
        weight: Number.isFinite(weight) ? weight : 0
      });
    });
    if (!labels.length) return null;
    return { labels: labels, values: values, details: details };
  }

  /* Radar section markup for an employee detail panel. Returns '' when
   * there is nothing to plot, so callers can fall back to the
   * "Category results unavailable" note. Contains no server data —
   * the canvas id and heading are static. */
  function categoryRadarHtml(scores) {
    if (!radarData(scores)) return '';
    return '<h4>Category scores</h4>'
      + '<div class="kpi-radar-wrap"><canvas id="employeeCategoryRadar" role="img" '
      + 'aria-label="Category scores radar chart"></canvas></div>';
  }

  /* Renders the category-score radar into a canvas (or null when
   * Chart.js is missing / the canvas is missing / nothing is
   * plottable). One shared renderer for both detail panels — the
   * results page and the Admin/employee dashboards call this, never
   * their own copy. Re-renders replace the previous chart. */
  function renderRadar(canvas, scores) {
    if (typeof window.Chart !== 'function' || !canvas) return null;
    var data = radarData(scores);
    if (!data) return null;
    applyDefaults();
    var existing = window.Chart.getChart ? window.Chart.getChart(canvas) : null;
    if (existing) existing.destroy();
    var reduced = window.matchMedia
      && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    return new window.Chart(canvas, {
      type: 'radar',
      data: {
        labels: data.labels,
        datasets: [{
          label: 'Category score',
          data: data.values,
          details: data.details,
          backgroundColor: 'rgba(59, 130, 246, .18)',
          borderColor: '#3B82F6',
          borderWidth: 2,
          pointBackgroundColor: '#3B82F6',
          pointBorderColor: '#ffffff',
          pointRadius: 3
        }]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: { duration: reduced ? 0 : 700, easing: 'easeOutQuart' },
        plugins: {
          legend: { display: false },
          tooltip: {
            enabled: false,
            callbacks: {
              title: function (items) {
                return items && items.length ? items[0].label : '';
              },
              label: function (context) {
                var detail = (context.dataset.details || [])[context.dataIndex] || {};
                var score = Number(detail.score);
                var maxScore = Number(detail.maxScore);
                var weight = Number(detail.weight);
                var scoreText = Number.isFinite(score) ? score.toFixed(2) : '—';
                var maxText = Number.isFinite(maxScore) ? maxScore.toFixed(2) : '—';
                var weightText = Number.isFinite(weight)
                  ? '  ·  weight ' + (weight * 100).toFixed(0) + '%'
                  : '';
                return scoreText + ' / ' + maxText + weightText;
              }
            }
          }
        },
        scales: {
          r: {
            min: 0,
            max: 100,
            ticks: { stepSize: 25, showLabelBackdrop: false, color: TICK_COLOR },
            grid: { color: GRID_COLOR },
            angleLines: { color: GRID_COLOR },
            pointLabels: { color: TICK_COLOR, font: { size: 12 } }
          }
        }
      }
    });
  }

  /* Wraps the headline #currentScore number in a radial ring. The
   * number itself stays in place (same id, same text) — the canvas
   * just sits behind it. Safe to call after every scorecard render;
   * a missing or unavailable number leaves the card untouched. */
  function drawAverageRing() {
    var metric = document.getElementById('currentScore');
    if (!metric) return;
    var raw = (metric.textContent || '').replace(/[% ,]/g, '');
    var pct = Number(raw);
    if (!Number.isFinite(pct)) return;
    var wrap = metric.parentNode
      && metric.parentNode.classList
      && metric.parentNode.classList.contains('kpi-ring-wrap')
      ? metric.parentNode
      : null;
    var canvas;
    if (wrap) {
      canvas = wrap.querySelector('canvas.kpi-ring');
    } else {
      wrap = document.createElement('div');
      wrap.className = 'kpi-ring-wrap';
      metric.parentNode.insertBefore(wrap, metric);
      wrap.appendChild(metric);
      canvas = document.createElement('canvas');
      canvas.className = 'kpi-ring';
      canvas.setAttribute('role', 'img');
      canvas.setAttribute('aria-label', 'Company average ' + pct.toFixed(2) + '%');
      wrap.insertBefore(canvas, metric);
    }
    renderRing(canvas, pct, '#3B82F6');
  }

  /* Department-average scores from the Reports page's existing rows
   * (total_score is out of 5). Sorted best-first; rows without a
   * finite score are ignored. Pure function — unit-tested. */
  function departmentAverages(rows) {
    var byDepartment = new Map();
    (rows || []).forEach(function (row) {
      // Null / missing scores are missing data, not zero — a null must
      // never drag a department average down.
      if (!row || row.total_score === null || row.total_score === undefined || row.total_score === '') return;
      var score = Number(row.total_score);
      if (!Number.isFinite(score)) return;
      var name = (row && row.department_name) || 'N/A';
      var entry = byDepartment.get(name) || { sum: 0, count: 0 };
      entry.sum += score;
      entry.count += 1;
      byDepartment.set(name, entry);
    });
    var result = [];
    byDepartment.forEach(function (entry, name) {
      result.push({ label: name, value: entry.sum / entry.count });
    });
    result.sort(function (a, b) { return b.value - a.value; });
    return result;
  }

  window.KpiChartTheme = {
    PALETTE: PALETTE,
    TICK_COLOR: TICK_COLOR,
    GRID_COLOR: GRID_COLOR,
    applyDefaults: applyDefaults,
    externalTooltip: externalTooltip,
    escapeHTML: escapeHTML,
    renderRing: renderRing,
    renderRadar: renderRadar,
    radarData: radarData,
    categoryRadarHtml: categoryRadarHtml,
    drawAverageRing: drawAverageRing,
    departmentAverages: departmentAverages
  };
})();
