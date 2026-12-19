// Shared UI helpers (dedupe Batch A): one escapeHTML, one showToast.
// Load this before page scripts that use them.
(function () {
  window.escapeHTML = function escapeHTML(value) {
    return String(value ?? '').replace(/[&<>"']/g, (char) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;',
    }[char]));
  };
  window.escapeHtml = window.escapeHTML;

  window.showToast = function showToast(message, type = 'success', duration = 4500) {
    if (!document.body) return;
    let container = document.getElementById('toastContainer');
    if (!container) {
      container = document.createElement('div');
      container.id = 'toastContainer';
      container.className = 'fixed top-5 right-5 z-[9999] flex flex-col gap-2 max-w-[90%] sm:max-w-md w-full items-end';
      document.body.appendChild(container);
    }
    const toast = document.createElement('div');
    const config = type === 'success' ? 'bg-emerald-50 text-emerald-800 border-emerald-500' : type === 'warning' ? 'bg-amber-50 text-amber-800 border-amber-500' : type === 'info' ? 'bg-slate-50 text-slate-800 border-slate-500' : 'bg-red-50 text-red-800 border-red-500';
    toast.className = `flex items-start px-4 py-3 sm:px-5 sm:py-4 rounded-xl shadow-lg border-l-4 ${config} text-xs sm:text-sm font-semibold animate-fade-in-up w-full bg-white`;
    toast.textContent = String(message ?? '');
    container.appendChild(toast);
    setTimeout(() => toast.remove(), duration);
  };
  // Localization (System Settings timezone + date_format): loaded
  // once, formatDateLocalized honors the configured values.
  window.__localization = { timezone: 'Asia/Yangon', date_format: 'DD-MM-YYYY' };
  let localizationRequested = false;
  function requestLocalization() {
    if (localizationRequested || typeof fetch !== 'function') return;
    localizationRequested = true;
    fetch('/api/v1/system/localization', { credentials: 'same-origin' })
      .then((r) => (r.ok ? r.json() : null))
      .then((loc) => { if (loc) window.__localization = loc; })
      .catch(() => { /* defaults stay */ });
  }
  window.formatDateLocalized = function formatDateLocalized(value) {
    requestLocalization();
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return '';
    const parts = new Intl.DateTimeFormat('en-GB', {
      timeZone: window.__localization.timezone,
      day: '2-digit', month: '2-digit', year: 'numeric',
    }).formatToParts(date);
    const get = (type) => parts.find((part) => part.type === type).value;
    const day = get('day'); const month = get('month'); const year = get('year');
    if (window.__localization.date_format === 'MM-DD-YYYY') return month + '-' + day + '-' + year;
    if (window.__localization.date_format === 'YYYY-MM-DD') return year + '-' + month + '-' + day;
    return day + '-' + month + '-' + year;
  };
})();
