import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..', '..');
const users = readFileSync(path.join(root, 'templates/dashboard/users.njk'), 'utf8');

function fnBody(name) {
  const start = users.indexOf(`async function ${name}(`);
  const next = users.indexOf('async function ', start + 1);
  const endFn = users.indexOf('\n    function ', start + 1);
  const end = next === -1 ? endFn : Math.min(next, endFn === -1 ? next : endFn);
  return users.slice(start, end);
}

describe('Users delete/restore/permanent-delete error toasts', () => {
  it('reads the error body through the shared helper (never res.json) in all three functions', () => {
    // No page-local readServerError copy: it shadowed the shared
    // exact-reason helper (notifications.js) with weaker behavior.
    expect(users).not.toContain('async function readServerError(res)');
    for (const name of ['deleteUser', 'restoreUser', 'permanentDeleteUser']) {
      const body = fnBody(name);
      expect(body).toContain('window.readServerError(res)');
      expect(body).not.toContain('res.json()');
    }
  });

  it('shows the server detail for JSON errors and the status otherwise', () => {
    // That behavior now lives in the shared helper; its exact-reason
    // cases (string detail, validation-422 list, technical guard) are
    // pinned in errorReasonExact.test.js. Here: the page must not
    // reintroduce a local variant.
    expect(users).not.toContain('Error: ${err.detail}');
    expect(users).toContain('window.readServerError');
  });

  it('keeps "Network error" only for fetch itself throwing', () => {
    for (const [name, message] of [
      ['deleteUser', 'Network error while deleting user.'],
      ['restoreUser', 'Network error while restoring user.'],
      ['permanentDeleteUser', 'Network error while permanently deleting user.'],
    ]) {
      const body = fnBody(name);
      expect(body).toContain(`catch (err) { showToast("${message}", "error"); }`);
    }
  });

  it('keeps success toasts, auth redirects and confirms unchanged', () => {
    expect(users).toContain('User disabled and moved to trash.');
    expect(users).toContain('User restored and activated successfully.');
    expect(users).toContain('User permanently deleted from database.');
    expect(users).toContain("Are you sure you want to disable and move this user to trash?");
    expect(users).toContain('This will permanently delete the user and cannot be undone.');
  });

  it('save/reset error paths use the shared helper (error-reason branch owns them)', () => {
    // Since main merged the project-wide error-reason work, save/reset
    // no longer use the old `err.detail || 'Validation failed'` pattern:
    // they read the reason through the shared window.readServerError.
    expect(users).not.toContain("err.detail || 'Validation failed'");
    expect(fnBody('saveUser')).toContain('window.readServerError(res)');
    expect(fnBody('confirmResetPassword')).toContain('window.readServerError(res)');
  });
});
