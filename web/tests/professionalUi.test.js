import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..', '..');
const css = readFileSync(path.join(root, 'static/css/professional-ui.css'), 'utf8');
const base = readFileSync(path.join(root, 'templates/layouts/base.njk'), 'utf8');
const employee = readFileSync(path.join(root, 'templates/layouts/employee_base.njk'), 'utf8');
const bundles = JSON.parse(readFileSync(path.join(root, 'static/css/bundles.json'), 'utf8'));

describe('professional UI layer', () => {
  it('loads last in both layouts and both tail bundles', () => {
    for (const layout of [base, employee]) {
      expect(layout.indexOf('professional-ui.css'))
        .toBeGreaterThan(layout.indexOf('role-themes.css'));
    }
    for (const bundle of ['base-tail', 'portal-tail']) {
      const files = bundles.bundles[bundle].files;
      expect(files[files.length - 1]).toBe('dark-mode.css');
      expect(files[files.length - 2]).toBe('professional-ui.css');
    }
  });

  it('flat surfaces, restrained radius, no glass blur', () => {
    expect(css).toContain('--pro-radius: 10px');
    expect(css).toContain('backdrop-filter: none');
    expect(css).toContain('background-image: none');
  });

  it('typography hierarchy without black weights', () => {
    expect(css).toContain('.font-black { font-weight: 700; }');
    expect(css).toContain('letter-spacing: -0.015em');
    expect(css).toContain('tabular-nums');
  });

  it('premium refinement: layered shadows + typography (colors unchanged)', () => {
    expect(css).not.toContain('--pro-gold');
    expect(css).toContain('--pro-shadow-lg');
    expect(css).toContain('letter-spacing: -0.025em');
  });

  it('pro-max checklist (cursor, focus-visible), no color tokens', () => {
    expect(css).not.toContain('--color-primary');
    expect(css).not.toContain('--color-accent');
    expect(css).toContain(':focus-visible');
    expect(css).toContain('cursor: pointer');
  });

  it('micro-interactions: transform/opacity, reduced-motion tiered', () => {
    expect(css).toContain('cubic-bezier(0.16, 1, 0.3, 1)');
    expect(css).toContain('transform: scale(0.97)');
    expect(css).toContain('@media (prefers-reduced-motion: no-preference)');
    expect(css).toContain('@media (prefers-reduced-motion: reduce)');
    expect(css).not.toContain('transition: width');
    expect(css).not.toContain('transition: height');
    expect(css).not.toContain('transition: top');
    expect(css).not.toContain('transition: left');
  });

  it('dense hairline tables, calm buttons', () => {
    expect(css).toContain('border-collapse: collapse');
    expect(css).toContain('text-transform: none');
  });
});

describe('color rule (Zenn 2026-12-19)', () => {
  it('premium layer declares no colors outside box-shadow', () => {
    const css = readFileSync(path.join(root, 'static/css/professional-ui.css'), 'utf8');
    const offending = css.split('\n').filter((line) => {
      const s = line.trim();
      if (s.startsWith('box-shadow') || s.startsWith('--pro-shadow')) return false;
      if (s.startsWith('/*') || s.startsWith('*')) return false;
      return /#[0-9a-fA-F]{3,8}\b/.test(line) || /rgba?\(/.test(line);
    });
    expect(offending).toEqual([]);
  });
});
