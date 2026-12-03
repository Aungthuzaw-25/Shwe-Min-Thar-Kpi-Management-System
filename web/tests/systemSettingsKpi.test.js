import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..', '..');
const read = (rel) => readFileSync(path.join(root, rel), 'utf8');

const template = read('templates/dashboard/system_settings.njk');
const base = read('templates/layouts/base.njk');
const routes = read('web/src/routes/dashboard.js');

describe('System Settings KPI section (Phase 1)', () => {
  it('renders a KPI view server-side, inside the view whitelist', () => {
    expect(template).toContain("{% if settings_view == 'kpi' %}");
    expect(template).toContain('id="content-kpi"');
    expect(routes).toContain('"kpi"');
  });

  it('keeps the KPI section ABSENT from the DOM for non-SA roles', () => {
    // Same double protection as the User Security section: the route
    // is SA-only AND the section is wrapped in a server conditional,
    // never merely CSS-hidden.
    const kpiAt = template.indexOf("{% if settings_view == 'kpi' %}");
    const sectionAt = template.indexOf('id="content-kpi"');
    const saAt = template.indexOf('{% if user_role == "Super Admin" %}', kpiAt);
    expect(saAt).toBeGreaterThan(kpiAt);
    expect(saAt).toBeLessThan(sectionAt);
    const section = template.slice(sectionAt, template.indexOf('{% endif %}', sectionAt));
    expect(section).not.toContain('display:none');
    expect(section).not.toContain('hidden');
  });

  it('has both toggles, default OFF, with the one-month hint and the Phase 2 note', () => {
    expect(template).toContain('id="kpiAllowCustomPeriodUpload"');
    expect(template).toContain('Allow template upload for custom periods');
    expect(template).toContain('A custom period must sit inside one calendar month.');
    expect(template).toContain('id="kpiSystemAttendanceEnabled"');
    expect(template).toContain('System-calculated attendance');
    expect(template).toContain('Phase 2 — reserved, no behaviour yet.');
    // Default OFF: neither checkbox carries a checked attribute.
    const section = template.slice(
      template.indexOf('id="content-kpi"'),
      template.indexOf('id="kpiSettingsStatus"'),
    );
    expect(section).not.toContain('checked');
    // Same real toggle switch as the UI polish batch (44px track +
    // knob): the bordered label row stays, the checkbox is wrapped in
    // .app-switch — same id, same .checked, same change events.
    // (The lockout row on this branch still uses the old checkbox;
    // its own conversion rides the UI polish branch.)
    expect(template).toContain('id="superadminLockoutEnabled"');
    expect(section).toContain('<span class="app-switch">');
    expect(section).toContain('<input id="kpiAllowCustomPeriodUpload" type="checkbox">');
    expect(section).toContain('<input id="kpiSystemAttendanceEnabled" type="checkbox">');
  });

  it('loads the current values from the generic settings list, missing row = OFF', () => {
    const loadAt = template.indexOf('async function loadSettings()');
    const loadBody = template.slice(loadAt, template.indexOf('async function upsertSetting'));
    expect(loadBody).toContain("setting.key === 'kpi.allow_custom_period_upload'");
    expect(loadBody).toContain("setting.key === 'kpi.system_attendance_enabled'");
    // Only a real stored `true` turns a toggle ON (Backend fail-safe).
    const setAt = template.indexOf('function setKpiToggle(');
    expect(template.slice(setAt, setAt + 200)).toContain('el.checked = enabled === true');
  });

  it('saves a flip through the generic upsert (PUT first, POST on 404), value {enabled}', () => {
    // No dedicated endpoint: the only settings URLs are the generic ones.
    const bindAt = template.indexOf('function bindKpiToggles()');
    const bindBody = template.slice(bindAt, template.indexOf('async function saveAllSettings()'));
    expect(bindBody).toContain('upsertSetting(key, { enabled })');
    expect(bindBody).toContain("addEventListener('change'");
    expect(bindBody).not.toContain('/rules/');
    expect(bindBody).not.toContain('kpi/settings');
    // A failed save puts the switch back where it was.
    expect(bindBody).toContain('checkbox.checked = !enabled;');
    // Toggles are bound only after the current values have loaded, so
    // a flip can never be overwritten by the load.
    expect(template).toContain("if (SETTINGS_VIEW === 'kpi') settingsLoaded.then(bindKpiToggles);");
  });

  it('hides Save All on the KPI view (the toggles save themselves on flip)', () => {
    expect(template).toContain("{% if settings_view != 'user-security' and settings_view != 'kpi' %}");
  });

  it('lists KPI Settings in the SA-only System Settings submenu', () => {
    const panelStart = base.indexOf('id="sidebar-submenu-system_settings"');
    const panel = base.slice(panelStart, base.indexOf('</div>', panelStart));
    expect(panel).toContain('/system-settings?view=kpi');
    expect(panel).toContain('>KPI Settings<');
  });
});
