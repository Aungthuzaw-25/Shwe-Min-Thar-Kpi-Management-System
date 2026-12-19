import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..', '..');
const js = readFileSync(path.join(root, 'static/js/superadmin-kpi.js'), 'utf8');
const njk = readFileSync(path.join(root, 'templates/dashboard/superadmin_kpi.njk'), 'utf8');

// Pull the pure normalizer out of the IIFE and run it directly.
const fnAt = js.indexOf('const MYANMAR_DIGITS');
const fnEnd = js.indexOf('function initializeKpiPage', fnAt);
const normalizeBuilderNumber = new Function(
  js.slice(fnAt, fnEnd) + '; return normalizeBuilderNumber;'
)();

describe('Formula Builder number inputs', () => {
  it('weight/count/deduct are text inputs with a decimal keypad', () => {
    // type="number" silently rejects Myanmar digits (၃၀): a Burmese
    // keyboard could not type into these fields at all.
    expect(js).toContain('<input type="text" inputmode="decimal" autocomplete="off" id="cat_weight_${cId}"');
    expect(js).toContain('<input type="text" inputmode="decimal" autocomplete="off" aria-label="Condition threshold"');
    expect(js).toContain('<input type="text" inputmode="decimal" autocomplete="off" aria-label="Deduction score"');
    expect(js).not.toContain('<input type="number" id="cat_weight_');
    expect(js).not.toContain('<input type="number" step="0.1" aria-label="Condition threshold"');
    expect(js).not.toContain('<input type="number" step="0.1" max="5.0" min="0" aria-label="Deduction score"');
  });

  it('normalizes Myanmar digits to ASCII while typing', () => {
    expect(normalizeBuilderNumber('၃၀')).toBe('30');
    expect(normalizeBuilderNumber('၀.၅')).toBe('0.5');
    expect(normalizeBuilderNumber('၉၅')).toBe('95');
    expect(normalizeBuilderNumber('3၀')).toBe('30');
  });

  it('allows empty and partial values while typing', () => {
    expect(normalizeBuilderNumber('')).toBe('');
    expect(normalizeBuilderNumber('0.')).toBe('0.');
    expect(normalizeBuilderNumber('.5')).toBe('.5');
    expect(normalizeBuilderNumber('-')).toBe('-');
  });

  it('drops junk, extra dots, and stray minus signs', () => {
    expect(normalizeBuilderNumber('3a0')).toBe('30');
    expect(normalizeBuilderNumber('1.2.3')).toBe('1.23');
    expect(normalizeBuilderNumber('3-0')).toBe('30');
    expect(normalizeBuilderNumber('--5')).toBe('-5');
    expect(normalizeBuilderNumber(' 30 %')).toBe('30');
  });

  it('wires normalization by delegation and refreshes the weight total', () => {
    expect(js).toContain('closest?.(".cat-weight, .rule-val, .rule-score")');
    expect(js).toContain('if (input.classList.contains("cat-weight")) updateTotalWeightIndicator();');
  });

  it('metric name helper says the name becomes the template column', () => {
    // Template headers are generated FROM formula metric names; the
    // old "(Must match Excel)" wording had it backwards.
    expect(js).toContain('အမှတ်ဖြတ်စည်းမျဉ်း အမည် (Rule Name)');
    expect(js).toContain('This name becomes the Excel template column');
    expect(js).not.toContain('(Must match Excel)');
  });

  it('intervention value field gets the same Myanmar-digit fix', () => {
    expect(njk).toContain('<input type="text" inputmode="decimal" autocomplete="off" id="intervValue"');
    expect(njk).not.toContain('<input type="number" step="0.1" id="intervValue"');
    expect(js).toContain('document.getElementById("intervValue")?.addEventListener("input"');
    expect(js).toContain('const val = Number.parseFloat(document.getElementById("intervValue").value);');
  });

  it('keeps save-time validation unchanged', () => {
    expect(js).toContain('const cWeightRaw = Number.parseFloat(cat.querySelector(".cat-weight").value || 0);');
    expect(js).toContain('const rVal = Number.parseFloat(r.querySelector(".rule-val").value);');
    expect(js).toContain('const rScore = Number.parseFloat(r.querySelector(".rule-score").value);');
    expect(js).toContain('"All conditions and scores must be valid numbers."');
  });
});
