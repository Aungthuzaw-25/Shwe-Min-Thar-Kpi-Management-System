import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..', '..');
const css = readFileSync(path.join(root, 'static/css/kp-profile.css'), 'utf8');

// Regression: the profile success banner's CSS checkmark rendered as ">"
// (2026-12-01). The mark is an L (right + bottom borders) rotated -45deg,
// which points right; rotate(45deg) with a tall box is the standard check
// — the same pattern the requirement-list check (:158) and the modal
// checkbox (superadmin-kpi-glass.css) already use.
describe('profile success banner checkmark', () => {
  it('draws a checkmark, not a ">"', () => {
    const line = css.split('\n').find((l) => l.includes('.acct-banner--success::before') && l.includes('transform:'));
    expect(line).toBeDefined();
    expect(line).toContain('transform: rotate(45deg)');
    expect(line).not.toContain('rotate(-45deg)');
    // Tall box: the rotated right edge is the long arm, the rotated
    // bottom edge the short arm. A wide box inverts the proportions.
    const width = Number(/width:\s*(\d+)px/.exec(line)[1]);
    const height = Number(/height:\s*(\d+)px/.exec(line)[1]);
    expect(width).toBeLessThan(height);
  });

  it('has no rotate(-45deg) left in the file', () => {
    expect(css).not.toContain('rotate(-45deg)');
  });

  it('keeps the error variant as "!" in its circle', () => {
    // The shared base rule also names the error ::before (with
    // content: ""), so match the override line that sets the "!".
    const line = css.split('\n').find((l) => l.includes('.acct-banner--error::before') && l.includes('content: "!"'));
    expect(line).toBeDefined();
    expect(line).toContain('content: "!"');
  });
});
