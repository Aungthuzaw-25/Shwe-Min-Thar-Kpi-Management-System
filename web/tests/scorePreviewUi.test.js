import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..', '..');
const js = readFileSync(path.join(root, 'static/js/superadmin-kpi.js'), 'utf8');

describe('score preview UI', () => {
  it('menu item opens the simulator for any formula', () => {
    expect(js).toContain('data-score-preview=');
    expect(js).toContain('စမ်းတွက်ကြည့် (Score Preview)');
    expect(js).toContain('openScorePreview(button.dataset.scorePreview)');
  });

  it('inputs per category/metric, Myanmar-digit safe', () => {
    expect(js).toContain('data-preview-input=');
    expect(js).toContain('inputmode="decimal"');
    expect(js).toContain('normalizeBuilderNumber(input.value)');
    expect(js).toContain('ရရှိတန်ဖိုး (Actual)');
  });

  it('posts inputs and renders score/max/weight/total/% table', () => {
    expect(js).toContain('/score-preview`');
    expect(js).toContain('JSON.stringify({ inputs })');
    expect(js).toContain('${c.score} / ${c.max_score}');
    expect(js).toContain('စုစုပေါင်း ${data.total_score} / ${data.max_total} = ${data.percentage}%');
    expect(js).toContain('ဘာမှ မသိမ်းပါဘူး');
  });
});
