import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..', '..');
const js = readFileSync(path.join(root, 'static/js/page-transition.js'), 'utf8');
const css = readFileSync(path.join(root, 'static/css/professional-ui.css'), 'utf8');
const base = readFileSync(path.join(root, 'templates/layouts/base.njk'), 'utf8');
const employee = readFileSync(path.join(root, 'templates/layouts/employee_base.njk'), 'utf8');

describe('page transition (MPA)', () => {
  it('loaded in both layouts', () => {
    expect(base).toContain('/static/js/page-transition.js');
    expect(employee).toContain('/static/js/page-transition.js');
  });

  it('never intercepts or delays navigation', () => {
    expect(js).not.toContain('preventDefault()');
    expect(js).not.toContain('setTimeout');
    expect(js).toContain('page-exit');
  });

  it('guards: modifiers, _blank, download, external, /api/, same page', () => {
    expect(js).toContain('event.metaKey');
    expect(js).toContain('link.target');
    expect(js).toContain('download');
    expect(js).toContain('url.origin !== window.location.origin');
    expect(js).toContain('/api/');
  });

  it('reduced-motion safe + bfcache restore clears exit', () => {
    expect(js).toContain('prefers-reduced-motion: reduce');
    expect(js).toContain('pageshow');
    expect(css).toContain('main.page-exit');
  });
});
