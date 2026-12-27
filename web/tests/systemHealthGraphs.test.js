import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..', '..');
const read = (rel) => readFileSync(path.join(root, rel), 'utf8');
const template = read('templates/dashboard/system_health.njk');
const graphs = read('static/js/system-health-graphs.js');
const health = read('static/js/system-health.js');
const css = read('static/css/system-health.css');
const saBlock = template.split('{% if user_role == "Super Admin" %}')[1].split('{% else %}')[0];

describe('system health graphs', () => {
  it('renders the graphs section only inside the Super Admin block', () => {
    expect(saBlock).toContain('id="healthGraphs"');
    expect(saBlock).toContain('id="healthDbLatencyChart"');
    expect(saBlock).toContain('id="healthPoolChart"');
    expect(saBlock).toContain('id="healthStorageLatencyChart"');
    expect(saBlock).toContain('id="healthFlowChart"');
    expect(saBlock).toContain('id="healthActivityChart"');
    expect(saBlock).toContain('id="healthTimeline"');
    expect(template.split('{% else %}')[1]).not.toContain('healthGraphs');
  });

  it('has a 1h / 24h / 7d range selector defaulting to 24h', () => {
    for (const range of ['1h', '24h', '7d']) expect(saBlock).toContain(`data-range="${range}"`);
    expect(saBlock).toContain('data-range="24h" aria-pressed="true"');
    expect(graphs).toContain("currentRange = '24h'");
  });

  it('fetches history per component and range', () => {
    expect(graphs).toContain("'/api/v1/system/health/history'");
    expect(graphs).toContain("'?component=' + encodeURIComponent(component) + '&range=' + encodeURIComponent(range)");
    for (const key of ['overall', 'db', 'data_integrity', 'data_flow', 'security', 'user_activity', 'minio', 'redis']) {
      expect(graphs).toContain(`key: '${key}'`);
    }
  });

  it('maps latency, pool, flow and activity series from buckets and gauges', () => {
    expect(graphs).toContain('b.latency_avg_ms');
    expect(graphs).toContain("gauge(b, 'pool_checked_out_pct')");
    expect(graphs).toContain("gauge(b, 'last_1h_total')");
    expect(graphs).toContain("gauge(b, 'last_24h_total')");
    expect(graphs).toContain("gauge(b, 'active_sessions')");
    expect(graphs).toContain("gauge(b, 'logins_24h')");
    expect(graphs).toContain("gauge(b, 'active_users_24h')");
    expect(graphs).toContain('never summed');
  });

  it('colors the status timeline by status', () => {
    for (const [status, color] of [['ok', '#3CB78F'], ['warning', '#F2A93B'], ['fail', '#EE7186'], ['disabled', '#CBD5E1']]) {
      expect(graphs).toContain(`${status}: '${color}'`);
      expect(css).toContain(`.health-timeline__segment--${status}`);
    }
  });

  it('guards Chart and falls back to text when it is absent', () => {
    expect(graphs).toContain("typeof window.Chart === 'function'");
    expect(graphs).toContain('healthGraphsUnavailable');
    expect(template).toContain('id="healthGraphsUnavailable"');
    expect(template).toContain('<script src="/static/vendor/chart.umd.min.js" defer></script>');
  });

  it('drops stale history responses when the range changes mid-flight', () => {
    expect(graphs).toContain('requestSeq');
    expect(graphs).toContain('if (seq !== requestSeq) return;');
  });

  it('refreshes with a fresh probe plus a real loading state', () => {
    expect(health).toContain("API_URL + '?fresh=true'");
    expect(health).toContain('refreshBtn.disabled = true');
    expect(health).toContain("refreshBtn.textContent = 'Refreshing…'");
    expect(health).toContain('window.refreshHealthGraphs');
    const refreshFn = health.split('async function refreshNow()')[1].split('if (refreshBtn)')[0];
    expect(refreshFn).toContain('finally');
    expect(refreshFn).toContain('refreshBtn.disabled = false');
    expect(css).toContain('.health-refresh--loading');
  });

  it('keeps the 15s poll on the plain endpoint without touching the button', () => {
    expect(health).toContain('setInterval(fetchHealth, POLL_MS)');
    expect(health).not.toContain('setInterval(refreshNow');
  });

  it('adds no inline styles to the template', () => {
    expect(saBlock).not.toContain('style="');
  });
});
