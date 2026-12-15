import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';

const root = path.resolve(import.meta.dirname, '..', '..');
const read = (rel) => readFileSync(path.join(root, rel), 'utf8');
const tracking = read('templates/dashboard/process_tracking.njk');
const login = read('templates/auth/login.njk');
const changePassword = read('templates/auth/change_password.njk');

// Same brace-matching extractor as submenuViewsLikeUsers.test.js.
function extractFunction(source, signature) {
  const start = source.indexOf(signature);
  if (start < 0) throw new Error(`missing ${signature}`);
  const brace = source.indexOf('{', start);
  let depth = 0;
  for (let i = brace; i < source.length; i++) {
    if (source[i] === '{') depth++;
    else if (source[i] === '}') {
      depth--;
      if (depth === 0) return source.slice(start, i + 1);
    }
  }
  throw new Error(`unbalanced braces in ${signature}`);
}

function fakeClassList() {
  const set = new Set();
  return {
    add: (...names) => names.forEach((n) => set.add(n)),
    remove: (...names) => names.forEach((n) => set.delete(n)),
    contains: (n) => set.has(n),
  };
}

function fakeSelect() {
  return { disabled: true, innerHTML: '', classList: fakeClassList() };
}

describe('CSP bridge this-value handlers', () => {
  it('process-tracking scope passes this (not this.value) and the handler reads .value', () => {
    expect(tracking).toContain('onchange="switchScope(this)"');
    expect(tracking).not.toContain('switchScope(this.value)');
    const fn = extractFunction(tracking, 'async function switchScope(scope)');
    expect(fn).toContain('typeof scope === "string" ? scope : (scope ? scope.value : "")');
    // The init call still passes the plain string.
    expect(tracking).toContain("switchScope('department');");
  });

  it('login + change-password toast dismiss stays the bridge special case (not a handler)', () => {
    // The bridge special-cases exactly this expression (see
    // cspBridgeAllowlist.test.js), so these two buttons were never
    // dead — they stay as they are, no new handler name.
    expect(login).toContain('onclick="this.parentElement.remove()"');
    expect(changePassword).toContain('onclick="this.parentElement.remove()"');
  });

  it('switching scope loads the right targets for element and string callers', async () => {
    const escapeFn = extractFunction(tracking, 'function escapeHTML(str)');
    const fn = extractFunction(tracking, 'async function switchScope(scope)');
    const calls = [];
    const dropdown = fakeSelect();
    const sandbox = {
      document: { getElementById: (id) => (id === 'realTargetDropdown' ? dropdown : null) },
      window: { location: { href: '' } },
      currentScope: 'department',
      fetch: async (url) => {
        calls.push(url);
        if (url === '/api/v1/departments/') {
          return { ok: true, json: async () => [{ id: 'd1', name: 'Administration' }] };
        }
        return { ok: true, json: async () => [{ id: 'u-1', first_name: 'Test', last_name: 'User' }] };
      },
    };
    vm.createContext(sandbox);
    // The element the bridge passes (this).
    await vm.runInContext(
      `${escapeFn}\n${fn}\n(async () => { await switchScope({ value: 'user' }); })()`,
      sandbox,
    );
    expect(calls).toEqual(['/api/v1/users/']);
    expect(sandbox.currentScope).toBe('user');
    expect(dropdown.innerHTML).toContain('<option value="u-1">Test User</option>');
    // The plain-string init call.
    calls.length = 0;
    await vm.runInContext(
      `(async () => { await switchScope('department'); })()`,
      sandbox,
    );
    expect(calls).toEqual(['/api/v1/departments/']);
    expect(sandbox.currentScope).toBe('department');
    expect(dropdown.innerHTML).toContain('<option value="d1">Administration</option>');
  });
});
