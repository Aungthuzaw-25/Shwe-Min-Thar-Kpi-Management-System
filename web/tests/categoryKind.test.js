import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..', '..');
const js = readFileSync(path.join(root, 'static/js/superadmin-kpi.js'), 'utf8');

describe('category kind picker', () => {
  it('offers Attendance/Discipline/Target/Custom, Timeliness locked', () => {
    expect(js).toContain("['ATTENDANCE', 'Attendance'], ['DISCIPLINE', 'Discipline'], ['TARGET', 'Target'], ['CUSTOM', 'Custom']");
    expect(js).toContain('<option value="TIMELINESS" selected>Timeliness (system)</option>');
    expect(js).toContain("isTimeliness ? 'disabled' : ''");
  });

  it('stored kind wins; legacy infers TARGET from type else CUSTOM', () => {
    expect(js).toContain('CATEGORY_KINDS.includes(catData.kind)');
    expect(js).toContain("(typeVal === 'TARGET' ? 'TARGET' : 'CUSTOM')");
  });

  it('kind and evaluation type stay in sync both ways', () => {
    const kindFn = js.slice(js.indexOf('function handleKindChange'), js.indexOf('function handleKindChange') + 500);
    expect(kindFn).toContain("selectEl.value === 'TARGET' ? 'TARGET' : 'DEDUCTION'");
    const typeFn = js.slice(js.indexOf('function handleEvalTypeChange'), js.indexOf('function handleKindChange'));
    expect(typeFn).toContain("kindSelect.value = 'TARGET'");
    expect(typeFn).toContain("kindSelect.value = 'CUSTOM'");
  });

  it('save payload includes kind, Timeliness forced', () => {
    expect(js).toContain('kind: cKind,');
    expect(js).toContain("isSystemTimelinessCategoryName(cName)\n                ? 'TIMELINESS'");
  });
});
