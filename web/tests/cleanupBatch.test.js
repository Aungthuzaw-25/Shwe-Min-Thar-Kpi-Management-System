import { describe, expect, it } from 'vitest';
import { existsSync, readFileSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..', '..');
const read = (rel) => readFileSync(path.join(root, rel), 'utf8');
const base = read('templates/layouts/base.njk');
const employeeBase = read('templates/layouts/employee_base.njk');

describe('cleanup batch (dead code + labels)', () => {
  it('dead files are gone', () => {
    expect(existsSync(path.join(root, 'templates/dashboard/executive_dashboard_content.html'))).toBe(false);
    expect(existsSync(path.join(root, 'app/services/document_service.py'))).toBe(false);
    expect(read('app/modules/kpi/upload_router.py')).not.toContain('_build_legacy_upload_rows');
  });

  it('employee sidebar is one level block, labels preserved per level', () => {
    expect(employeeBase).toContain("{% set nav_heading = 'Director Operations' %}");
    expect(employeeBase).toContain("{% set nav_tasks = 'Submit KPI Task' %}");
    expect(employeeBase.match(/href="\/dashboard"/g)).toHaveLength(1);
    expect(employeeBase.match(/<a href="\/tasks" class="sidebar-link/g)).toHaveLength(1);
  });

  it('renamed labels, URLs unchanged', () => {
    expect(base).toContain('role="menuitem">KPI On/Off by Level</a>');
    expect(base).toContain('href="/superadmin/reports"');
    expect(base).toContain('</svg> Departed Records');
    expect(base).toContain('href="/superadmin/permissions?view=audit" role="menuitem">Permission Audit</a>');
    expect(base).toContain('>KPI Results (View)</a>');
    expect(base).toContain('>KPI Records (Edit)</a>');
    expect(read('templates/dashboard/tasks.njk')).not.toContain('Assign Delegation Task');
    expect(read('templates/dashboard/tasks.njk')).toContain('Assign Task');
  });
});
