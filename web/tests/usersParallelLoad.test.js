import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..', '..');
const read = (rel) => readFileSync(path.join(root, rel), 'utf8');
const users = read('templates/dashboard/users.njk');

// Users page parallel load (slow-data-pages follow-up): the page used to
// fetch roles -> departments -> users one after another, so three remote-DB
// round trips added up (~480ms each on Zenn's stack). All three are
// independent, so they now start together.
describe('users page parallel load', () => {
  it('starts dropdowns + users together instead of awaiting them in sequence', () => {
    expect(users).toContain('await Promise.all([fetchDropdownData(), loadCurrentViewUsers()]);');
    // The old shape awaited the dropdowns, then the view fns, then users.
    expect(users).not.toContain('await fetchDropdownData();\n            canonicalizeUserViewUrl();');
    expect(users).not.toContain('await loadCurrentViewUsers();\n\n            document.getElementById');
  });

  it('runs applyUserView before the fetches fire (it picks the users URL)', () => {
    expect(users.indexOf('applyUserView();')).toBeLessThan(users.indexOf('await Promise.all([fetchDropdownData()'));
  });

  it('fetches roles + departments together inside fetchDropdownData', () => {
    const fn = users.slice(users.indexOf('async function fetchDropdownData()'), users.indexOf('async function onDepartmentChange'));
    expect(fn).toContain('await Promise.all([');
    expect(fn).toContain("fetch('/api/v1/users/roles/list').catch(() => null)");
    expect(fn).toContain("fetch('/api/v1/departments/').catch(() => null)");
    // No sequential await left between the two fetches.
    expect(fn).not.toContain('const roleRes = await fetch(');
    expect(fn).not.toContain('const deptRes = await fetch(');
  });

  it('keeps per-call error handling (one failure does not blank the other)', () => {
    const fn = users.slice(users.indexOf('async function fetchDropdownData()'), users.indexOf('async function onDepartmentChange'));
    // Session expiry still redirects, per response.
    expect(fn).toContain("if (roleRes && (roleRes.status === 401 || roleRes.status === 403)) { window.location.href = '/auth/login'; return; }");
    expect(fn).toContain("if (deptRes && (deptRes.status === 401 || deptRes.status === 403)) { window.location.href = '/auth/login'; return; }");
    // Departments failure still toasts its own server reason.
    expect(fn).toContain('showToast(await window.readServerError(deptRes), "error");');
    // Network failure on either still toasts the same generic line, once.
    expect(fn).toContain('showToast("Failed to load roles and departments data.", "error");');
  });

  it('changes no endpoint (same three URLs, users still via fetchWithTimeout)', () => {
    expect(users).toContain("fetch('/api/v1/users/roles/list')");
    expect(users).toContain("fetch('/api/v1/departments/')");
    expect(users).toContain("fetchWithTimeout('/api/v1/users/?is_active=true')");
    expect(users).toContain("fetchWithTimeout('/api/v1/users/deleted/list')");
  });
});
