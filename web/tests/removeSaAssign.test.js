import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..', '..');
const read = (rel) => readFileSync(path.join(root, rel), 'utf8');
const kpiPage = read('templates/dashboard/superadmin_kpi.njk');
const base = read('templates/layouts/base.njk');
const kpiJs = read('static/js/superadmin-kpi.js');
const tasksPage = read('templates/dashboard/tasks.njk');

// Zenn's decision (2026-12-02): Super Admin out of task assignment
// completely, UI AND API. Backend 403s bulk-create + single-create for
// SA; this pins the frontend half: no SA assign view, no sidebar row,
// no assign wiring — while the employee/Admin assign modal stays.
describe('SA Assign Tasks removal (frontend)', () => {
  it('SA KPI page has no Assign Tasks view or form in the DOM', () => {
    expect(kpiPage).not.toContain('id="assignments-tab"');
    expect(kpiPage).not.toContain('id="assignmentForm"');
    expect(kpiPage).not.toContain('Assign Tasks to Employees');
    // The three remaining views stay.
    expect(kpiPage).toContain('id="formulas-tab"');
    expect(kpiPage).toContain('id="records-tab"');
    expect(kpiPage).toContain('id="settings-tab"');
  });

  it('sidebar has no Assign Tasks row; the three KPIs rows stay', () => {
    expect(base).not.toContain('/superadmin/kpi?view=assignments');
    expect(base).not.toContain('>Assign Tasks</a>');
    expect(base).toContain('/superadmin/kpi?view=formulas');
    expect(base).toContain('/superadmin/kpi?view=records');
    expect(base).toContain('/superadmin/kpi?view=settings');
  });

  it('superadmin-kpi.js has no assign wiring left', () => {
    expect(kpiJs).not.toContain("'assignments'");
    expect(kpiJs).not.toContain('assignmentForm');
    expect(kpiJs).not.toContain('submitAssignment');
    expect(kpiJs).not.toContain('loadAssignmentOptions');
    expect(kpiJs).not.toContain('loadAssignmentPositions');
    expect(kpiJs).not.toContain('renderAssignmentUsers');
    expect(kpiJs).not.toContain('/api/v1/tasks/bulk-create');
    expect(kpiJs).not.toContain('/api/v1/tasks/categories/for-user');
    // ?view=assignments / ?tab=assignments fall back to the default view.
    expect(kpiJs).toContain("if (view === 'formulas' || view === 'records' || view === 'settings') return view;");
    expect(kpiJs).toContain("if (tab === 'formulas' || tab === 'records' || tab === 'settings') return tab;");
  });

  it('employee/Admin assign UI is unchanged (tasks modal + bulk-create)', () => {
    expect(tasksPage).toContain('id="assignTaskModal"');
    expect(tasksPage).toContain('id="assignTaskForm"');
    expect(tasksPage).toContain('/api/v1/tasks/bulk-create');
  });
});
