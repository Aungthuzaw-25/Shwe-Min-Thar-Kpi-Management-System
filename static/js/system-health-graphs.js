'use strict';

// System Health history graphs (Super Admin only page).
// Mirrors the executive dashboards: vendored Chart.js via window.Chart,
// same default colours, and a plain-text fallback when Chart is absent.
// The status timeline below the charts is plain HTML, so it renders
// even when Chart is unavailable.
(function () {
    var root = document.getElementById('healthGraphs');
    if (!root) return; // Non-SA render has no graphs markup and must not fetch.

    var HISTORY_URL = '/api/v1/system/health/history';
    var RANGES = ['1h', '24h', '7d'];

    var TIMELINE_COMPONENTS = [
        { key: 'overall', title: 'Overall' },
        { key: 'db', title: 'Database' },
        { key: 'data_integrity', title: 'Data correctness' },
        { key: 'data_flow', title: 'Data flow' },
        { key: 'security', title: 'Security' },
        { key: 'user_activity', title: 'User activity' },
        { key: 'minio', title: 'File storage' },
        { key: 'redis', title: 'Cache' },
        { key: 'scheduler', title: 'Scheduler' }
    ];

    var STATUS_COLORS = {
        ok: '#3CB78F',
        warning: '#F2A93B',
        fail: '#EE7186',
        disabled: '#CBD5E1'
    };

    if (typeof window.Chart === 'function') {
        window.Chart.defaults.color = '#4E657D';
        window.Chart.defaults.borderColor = 'rgba(28, 43, 58, .07)';
    }

    var rangeButtons = Array.prototype.slice.call(root.querySelectorAll('[data-range]'));
    var errorEl = document.getElementById('healthGraphsError');
    var emptyEl = document.getElementById('healthGraphsEmpty');
    var unavailableEl = document.getElementById('healthGraphsUnavailable');
    var timelineEl = document.getElementById('healthTimeline');

    var currentRange = '24h';
    var charts = {};
    var requestSeq = 0;

    function esc(value) {
        return String(value == null ? '' : value)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function statusKey(status) {
        return (status || 'disabled').toLowerCase();
    }

    function statusColor(status) {
        return STATUS_COLORS[statusKey(status)] || STATUS_COLORS.disabled;
    }

    // Bucket labels: clock time for 1h/24h, short date + time for 7d.
    function bucketLabel(iso, range) {
        if (!iso) return '';
        var date = new Date(iso);
        if (isNaN(date.getTime())) return String(iso);
        if (range === '7d') {
            return date.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
                + ' ' + date.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
        }
        return date.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
    }

    function seriesValues(buckets, pick) {
        return buckets.map(function (bucket) {
            var value = pick(bucket);
            return value == null ? null : Number(value);
        });
    }

    function gauge(bucket, key) {
        var gauges = bucket.gauges || {};
        return gauges[key] == null ? null : gauges[key];
    }

    function showError(message) {
        if (!errorEl) return;
        errorEl.textContent = message;
        errorEl.hidden = false;
    }

    function clearError() {
        if (!errorEl) return;
        errorEl.hidden = true;
        errorEl.textContent = '';
    }

    function destroyCharts() {
        Object.keys(charts).forEach(function (key) {
            if (charts[key]) charts[key].destroy();
            charts[key] = null;
        });
    }

    function lineChart(canvasId, labels, datasets) {
        var canvas = document.getElementById(canvasId);
        if (!canvas || typeof window.Chart !== 'function') return null;
        return new window.Chart(canvas, {
            type: 'line',
            data: { labels: labels, datasets: datasets },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                interaction: { mode: 'index', intersect: false },
                plugins: { legend: { display: datasets.length > 1, labels: { boxWidth: 12 } } },
                scales: { y: { beginAtZero: true }, x: { ticks: { maxTicksLimit: 12 } } },
                elements: { line: { tension: 0.3 }, point: { radius: 4, hoverRadius: 6 } }
            }
        });
    }

    function renderCharts(byComponent, range) {
        if (typeof window.Chart !== 'function') {
            if (unavailableEl) unavailableEl.hidden = false;
            return;
        }
        if (unavailableEl) unavailableEl.hidden = true;
        destroyCharts();
        var anyData = Object.keys(byComponent).some(function (k) { return byComponent[k] && byComponent[k].buckets && byComponent[k].buckets.length; });
        var grid = document.querySelector('.health-graphs__grid');
        if (grid) grid.style.display = anyData ? '' : 'none';
        if (emptyEl) emptyEl.hidden = anyData;
        if (!anyData) return;

        var dbBuckets = (byComponent.db && byComponent.db.buckets) || [];
        var labels = dbBuckets.map(function (bucket) { return bucketLabel(bucket.bucket_start, range); });
        charts.dbLatency = lineChart('healthDbLatencyChart', labels, [{
            label: 'Response time (ms)', data: seriesValues(dbBuckets, function (b) { return b.latency_avg_ms; }),
            borderColor: '#6B9BD2', backgroundColor: '#6B9BD2'
        }]);
        charts.pool = lineChart('healthPoolChart', labels, [{
            label: 'Pool in use (%)', data: seriesValues(dbBuckets, function (b) { return gauge(b, 'pool_checked_out_pct'); }),
            borderColor: '#4A7FA7', backgroundColor: '#4A7FA7'
        }]);

        var minioBuckets = (byComponent.minio && byComponent.minio.buckets) || [];
        var redisBuckets = (byComponent.redis && byComponent.redis.buckets) || [];
        var storageLabels = minioBuckets.map(function (bucket) { return bucketLabel(bucket.bucket_start, range); });
        charts.storageLatency = lineChart('healthStorageLatencyChart', storageLabels, [
            { label: 'File storage (ms)', data: seriesValues(minioBuckets, function (b) { return b.latency_avg_ms; }), borderColor: '#3FBFB2', backgroundColor: '#3FBFB2' },
            { label: 'Cache (ms)', data: seriesValues(redisBuckets, function (b) { return b.latency_avg_ms; }), borderColor: '#9D84D8', backgroundColor: '#9D84D8' }
        ]);

        var flowBuckets = (byComponent.data_flow && byComponent.data_flow.buckets) || [];
        var flowLabels = flowBuckets.map(function (bucket) { return bucketLabel(bucket.bucket_start, range); });
        // Flow totals are sliding-window gauges (LAST per bucket), plotted
        // as recorded — never summed across buckets.
        charts.flow = lineChart('healthFlowChart', flowLabels, [
            { label: 'New in last hour', data: seriesValues(flowBuckets, function (b) { return gauge(b, 'last_1h_total'); }), borderColor: '#3CB78F', backgroundColor: '#3CB78F' },
            { label: 'New in last 24 hours', data: seriesValues(flowBuckets, function (b) { return gauge(b, 'last_24h_total'); }), borderColor: '#6B9BD2', backgroundColor: '#6B9BD2' }
        ]);

        var activityBuckets = (byComponent.user_activity && byComponent.user_activity.buckets) || [];
        var activityLabels = activityBuckets.map(function (bucket) { return bucketLabel(bucket.bucket_start, range); });
        charts.integrity = lineChart('healthIntegrityChart', labels, [{label:'Failed checks',data:seriesValues((byComponent.data_integrity&&byComponent.data_integrity.buckets)||[],function(b){return gauge(b,'failed_probes_count');}),borderColor:'#EE7186',backgroundColor:'#EE7186'}]);
        charts.security = lineChart('healthSecurityChart', labels, [{label:'Failed logins (1h)',data:seriesValues((byComponent.security&&byComponent.security.buckets)||[],function(b){return gauge(b,'failed_logins_1h');}),borderColor:'#F2A93B',backgroundColor:'#F2A93B'},{label:'Locked',data:seriesValues((byComponent.security&&byComponent.security.buckets)||[],function(b){return gauge(b,'locked_accounts');}),borderColor:'#EE7186',backgroundColor:'#EE7186'}]);
        charts.scheduler = lineChart('healthSchedulerChart', labels, [{label:'Failed jobs',data:seriesValues((byComponent.scheduler&&byComponent.scheduler.buckets)||[],function(b){return gauge(b,'failed_jobs_count');}),borderColor:'#9D84D8',backgroundColor:'#9D84D8'}]);
        charts.activity = lineChart('healthActivityChart', activityLabels, [
            { label: 'Active sessions', data: seriesValues(activityBuckets, function (b) { return gauge(b, 'active_sessions'); }), borderColor: '#F2A93B', backgroundColor: '#F2A93B' },
            { label: 'Logins (24 hours)', data: seriesValues(activityBuckets, function (b) { return gauge(b, 'logins_24h'); }), borderColor: '#6B9BD2', backgroundColor: '#6B9BD2' },
            { label: 'Active users (24 hours)', data: seriesValues(activityBuckets, function (b) { return gauge(b, 'active_users_24h'); }), borderColor: '#3CB78F', backgroundColor: '#3CB78F' }
        ]);
    }

    function renderTimeline(byComponent, range) {
        if (!timelineEl) return;
        var anyBuckets = TIMELINE_COMPONENTS.some(function (meta) {
            var data = byComponent[meta.key];
            return data && data.buckets && data.buckets.length > 0;
        });
        if (emptyEl) emptyEl.hidden = anyBuckets;
        if (!anyBuckets) {
            timelineEl.innerHTML = '';
            return;
        }
        timelineEl.innerHTML = TIMELINE_COMPONENTS.map(function (meta) {
            var data = byComponent[meta.key];
            var buckets = (data && data.buckets) || [];
            var segments = buckets.map(function (bucket) {
                var title = bucketLabel(bucket.bucket_start, range) + ' — ' + (bucket.status || 'disabled')
                    + (bucket.latency_avg_ms != null ? ' — ' + bucket.latency_avg_ms + ' ms' : '');
                return '<span class="health-timeline__segment health-timeline__segment--' + statusKey(bucket.status)
                    + '" title="' + esc(title) + '"></span>';
            }).join('');
            return '<div class="health-timeline__row"><span class="health-timeline__label">' + esc(meta.title) + '</span>'
                + '<div class="health-timeline__strip">' + (segments || '<span class="health-timeline__none">No data yet</span>') + '</div></div>';
        }).join('');
    }

    async function fetchHistory(component, range) {
        var url = HISTORY_URL + '?component=' + encodeURIComponent(component) + '&range=' + encodeURIComponent(range);
        var response = await fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
        if (response.status === 401) {
            window.location.href = '/auth/login';
            throw new Error('signed out');
        }
        if (response.status === 403) throw new Error('forbidden');
        if (!response.ok) throw new Error(await window.readServerError(response));
        return response.json();
    }

    async function liveFallback(range) {
        var r = await fetch('/api/v1/system/health', { credentials: 'same-origin' });
        if (!r.ok) return null;
        var data = await r.json(), comps = data.components || {}, by = {}, now = data.checked_at || new Date().toISOString();
        TIMELINE_COMPONENTS.forEach(function (meta) {
            var c = comps[meta.key] || (meta.key === 'overall' ? { status: data.overall } : null);
            if (!c) return;
            var d = c.details || {}, gauges = {};
            if (d.pool) gauges.pool_checked_out_pct = d.pool.checked_out_pct;
            if (d.last_1h) gauges.last_1h_total = d.last_1h.total;
            if (d.last_24h) gauges.last_24h_total = d.last_24h.total;
            gauges.failed_probes_count=(d.failed_probes||[]).length; gauges.failed_logins_1h=d.failed_logins_1h; gauges.locked_accounts=d.locked_accounts; gauges.failed_jobs_count=(d.jobs||[]).filter(function(j){return j.status==='FAIL';}).length; gauges.active_sessions = d.active_sessions; gauges.logins_24h = d.logins_24h; gauges.active_users_24h = d.active_users_24h;
            by[meta.key] = { component: meta.key, buckets: [{ bucket_start: now, status: c.status, latency_avg_ms: c.latency_ms != null ? c.latency_ms : null, gauges: gauges }] };
        });
        return by;
    }
    document.addEventListener('health-live',function(){ if(currentRange==='1h') loadHistory(currentRange); });
    async function loadHistory(range) {
        var seq = ++requestSeq;
        try {
            var results = await Promise.all(TIMELINE_COMPONENTS.map(function (meta) {
                return fetchHistory(meta.key, range);
            }));
            if (seq !== requestSeq) return; // A newer range request won; drop stale data.
            var byComponent = {};
            results.forEach(function (data) { byComponent[data.component] = data; });
            var has = Object.keys(byComponent).some(function(k){return byComponent[k].buckets && byComponent[k].buckets.length;});
            if (!has) { var live = await liveFallback(range); if (live) byComponent = live; }
            clearError();
            renderCharts(byComponent, range);
            renderTimeline(byComponent, range);
        } catch (error) {
            if (seq !== requestSeq) return;
            var live2 = await liveFallback(range).catch(function(){return null;});
            if (live2) { clearError(); renderCharts(live2, range); renderTimeline(live2, range); return; }
            if (error && error.message === 'forbidden') {
                showError('You do not have access to system health history.');
            } else if (error && error.message !== 'signed out') {
                showError(window.displayErrorText ? window.displayErrorText(error) : 'Could not load health history. The live status above is still updating.');
            }
        }
    }

    // Refresh (from system-health.js) reloads the current range after the
    // fresh live probe lands. The 15s live poll does not touch the charts.
    window.refreshHealthGraphs = function () {
        return loadHistory(currentRange);
    };

    rangeButtons.forEach(function (button) {
        button.addEventListener('click', function () {
            var range = button.getAttribute('data-range');
            if (!range || RANGES.indexOf(range) === -1 || range === currentRange) return;
            currentRange = range;
            rangeButtons.forEach(function (other) {
                other.classList.toggle('health-range__button--active', other === button);
                other.setAttribute('aria-pressed', other === button ? 'true' : 'false');
            });
            loadHistory(range);
        });
    });

    loadHistory(currentRange);
})();
