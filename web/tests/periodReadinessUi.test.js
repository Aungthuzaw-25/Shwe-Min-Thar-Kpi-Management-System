import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..', '..');
const js = readFileSync(path.join(root, 'static/js/superadmin-kpi.js'), 'utf8');
const tpl = readFileSync(path.join(root, 'templates/dashboard/superadmin_kpi.njk'), 'utf8');

describe('period readiness UI', () => {
  it('card with period select on the formulas view', () => {
    expect(tpl).toContain('id="periodReadinessCard"');
    expect(tpl).toContain('id="readinessPeriodSelect"');
    expect(tpl).toContain('Period အသင့်ဖြစ်မှု (Readiness)');
  });

  it('fetches readiness and shows counts + percent', () => {
    expect(js).toContain('/readiness`');
    expect(js).toContain('data.readiness_percent');
    expect(js).toContain('Formula ရပြီး ${data.with_formula}');
    expect(js).toContain('မရသေး ${data.without_formula}');
  });

  it('missing employee list, all-ready state', () => {
    expect(js).toContain('data.missing_employees');
    expect(js).toContain('Formula မရသေးတဲ့ ဝန်ထမ်း');
    expect(js).toContain('ဝန်ထမ်းအားလုံး formula ရပြီးသားပါ');
  });
});
