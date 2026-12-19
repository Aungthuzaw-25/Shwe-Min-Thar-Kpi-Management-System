import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..', '..');
const js = readFileSync(path.join(root, 'static/js/i18n.js'), 'utf8');
const base = readFileSync(path.join(root, 'templates/layouts/base.njk'), 'utf8');
const employee = readFileSync(path.join(root, 'templates/layouts/employee_base.njk'), 'utf8');

describe('language switch', () => {
  it('loaded in both layouts with per-user stamp', () => {
    expect(base).toContain('/static/js/i18n.js');
    expect(employee).toContain('/static/js/i18n.js');
    expect(base).toContain('data-user-id="{{ user_id }}"');
    expect(employee).toContain('data-user-id="{{ user_id }}"');
  });

  it('persisted per user', () => {
    expect(js).toContain('"smt-lang-" + userId');
    expect(js).toContain('localStorage.setItem(KEY, lang)');
  });

  it('dictionary covers nav + main pages, both directions', () => {
    expect(js).toContain('"Dashboard": "ဒက်ရှ်ဘုတ်"');
    expect(js).toContain('"Create Formula": "Formula ဖန်တီးမယ်"');
    expect(js).toContain('"Personal Task": "ကိုယ်ပိုင်တာဝန်"');
    expect(js).toContain('REVERSE[DICT[en]] = en');
  });

  it('dynamic DOM translated via MutationObserver', () => {
    expect(js).toContain('MutationObserver');
    expect(js).toContain('data-lang-toggle');
  });
});
