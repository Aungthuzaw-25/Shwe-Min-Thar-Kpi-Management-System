import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';

const root = path.resolve(import.meta.dirname, '..', '..');
const read = (rel) => readFileSync(path.join(root, rel), 'utf8');
const tasks = read('templates/dashboard/tasks.njk');
const bridge = read('static/js/csp-event-bridge.js');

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
  const set = new Set(['bg-slate-100', 'cursor-not-allowed']);
  return {
    add: (...names) => names.forEach((n) => set.add(n)),
    remove: (...names) => names.forEach((n) => set.delete(n)),
    contains: (n) => set.has(n),
  };
}
function fakeSelect() {
  return { disabled: true, innerHTML: '', classList: fakeClassList(), value: '' };
}

const TWO_FORMULAS = [
  { formula_id: 'f-2027', name: 'Sales 2027', version: 1, effective_month: '2027-01', categories: ['Support'] },
  { formula_id: 'f-2026', name: 'Sales 2026', version: 1, effective_month: '2026-01', categories: ['Quality', 'Sales'] },
];

function pickerSandbox(fetchImpl) {
  const formula = fakeSelect();
  const category = fakeSelect();
  const hint = { textContent: '', classList: fakeClassList() };
  const sandbox = {
    document: {
      getElementById: (id) =>
        id === 'assignTaskFormula' ? formula
        : id === 'assignTaskCategory' ? category
        : id === 'assignTaskFormulaHint' ? hint
        : null,
    },
    window: {
      readServerError: async () => 'Server error',
      displayErrorText: (e) => String(e?.message || e),
    },
    fetch: fetchImpl,
    __formula: formula,
    __category: category,
    __hint: hint,
  };
  return sandbox;
}

function pickerScript() {
  const escapeFn = extractFunction(tasks, 'function escapeHTML(str)');
  const lockFn = extractFunction(tasks, 'function lockSelect(select, placeholder)');
  const unlockFn = extractFunction(tasks, 'function unlockSelect(select)');
  const resetFn = extractFunction(tasks, 'function resetAssignFormulaAndCategory()');
  const loadFormulasFn = extractFunction(tasks, 'async function loadFormulasForReceiver(assigneeEl)');
  const loadCategoriesFn = extractFunction(tasks, 'function loadCategoriesForFormula(formulaEl)');
  return [
    'let assignTaskFormulas = [];',
    escapeFn, lockFn, unlockFn, resetFn, loadFormulasFn, loadCategoriesFn,
  ].join('\n');
}

describe('Assign Task formula picker', () => {
  it('wires the modal CSP-safe: this, never this.value; no union endpoint left', () => {
    expect(tasks).toContain('onchange="loadFormulasForReceiver(this)"');
    expect(tasks).toContain('onchange="loadCategoriesForFormula(this)"');
    expect(tasks).not.toContain('loadCategoriesForReceiver');
    expect(tasks).not.toContain('categories/for-user');
    // No inline handler anywhere on the page passes a property access.
    const inlineHandlers = [...tasks.matchAll(/on(?:click|submit|change|keydown)\s*=\s*"([^"]*)"/g)]
      .map((m) => m[1]);
    expect(inlineHandlers.length).toBeGreaterThan(0);
    for (const handler of inlineHandlers) {
      expect(handler).not.toContain('this.');
    }
  });

  it('lists the new handlers in the CSP bridge allowlist (and drops the removed one)', () => {
    expect(bridge).toContain('"loadFormulasForReceiver"');
    expect(bridge).toContain('"loadCategoriesForFormula"');
    expect(bridge).not.toContain('"loadCategoriesForReceiver"');
  });

  it('submit sends formula_id from the picked formula', () => {
    const fn = extractFunction(tasks, 'async function submitAssignedTask(e)');
    expect(fn).toContain('const formulaId = document.getElementById("assignTaskFormula").value;');
    expect(fn).toContain('formula_id: formulaId,');
    expect(fn).toContain('Select a formula for this subordinate first.');
  });

  it('self-task modal keeps the merged list (categories/available, untouched)', () => {
    expect(tasks).toContain("fetch(`${API_BASE}/categories/available`)");
  });

  it('two formulas: both listed, category waits for the pick', async () => {
    const calls = [];
    const sandbox = pickerSandbox(async (url) => {
      calls.push(url);
      return { ok: true, json: async () => ({ formulas: TWO_FORMULAS }) };
    });
    vm.createContext(sandbox);
    await vm.runInContext(
      `${pickerScript()}\n(async () => { await loadFormulasForReceiver({ value: 'u-7' }); })()`,
      sandbox,
    );
    expect(calls).toEqual(['/api/v1/tasks/formulas/for-user/u-7']);
    expect(sandbox.__formula.disabled).toBe(false);
    expect(sandbox.__formula.innerHTML).toContain('Sales 2027 · v1 (2027-01)');
    expect(sandbox.__formula.innerHTML).toContain('Sales 2026 · v1 (2026-01)');
    expect(sandbox.__category.disabled).toBe(true);
    expect(sandbox.__category.innerHTML).toContain('Select Formula First');
    // Picking the older formula lists ONLY its categories.
    await vm.runInContext(
      `(async () => { loadCategoriesForFormula({ value: 'f-2026' }); })()`,
      sandbox,
    );
    expect(sandbox.__category.disabled).toBe(false);
    expect(sandbox.__category.innerHTML).toContain('<option value="Quality">Quality</option>');
    expect(sandbox.__category.innerHTML).toContain('<option value="Sales">Sales</option>');
    expect(sandbox.__category.innerHTML).not.toContain('Support');
    // Switching to the newer formula swaps the list (no union, no leftovers).
    await vm.runInContext(
      `(async () => { loadCategoriesForFormula({ value: 'f-2027' }); })()`,
      sandbox,
    );
    expect(sandbox.__category.innerHTML).toContain('<option value="Support">Support</option>');
    expect(sandbox.__category.innerHTML).not.toContain('Quality');
  });

  it('one formula: auto-selected and its categories load at once', async () => {
    const one = [TWO_FORMULAS[0]];
    const sandbox = pickerSandbox(async () => ({
      ok: true, json: async () => ({ formulas: one }),
    }));
    vm.createContext(sandbox);
    await vm.runInContext(
      `${pickerScript()}\n(async () => { await loadFormulasForReceiver({ value: 'u-8' }); })()`,
      sandbox,
    );
    expect(sandbox.__formula.value).toBe('f-2027');
    expect(sandbox.__category.disabled).toBe(false);
    expect(sandbox.__category.innerHTML).toContain('<option value="Support">Support</option>');
  });

  it('no formula: clear message, category stays disabled', async () => {
    const sandbox = pickerSandbox(async () => ({
      ok: true, json: async () => ({ formulas: [] }),
    }));
    vm.createContext(sandbox);
    await vm.runInContext(
      `${pickerScript()}\n(async () => { await loadFormulasForReceiver({ value: 'u-9' }); })()`,
      sandbox,
    );
    expect(sandbox.__formula.innerHTML).toContain('No active formula');
    expect(sandbox.__formula.disabled).toBe(true);
    expect(sandbox.__hint.textContent).toContain('no active formula');
    expect(sandbox.__hint.classList.contains('hidden')).toBe(false);
    expect(sandbox.__category.disabled).toBe(true);
  });

  it('changing the assignee resets formula and category (no stale pick)', async () => {
    const calls = [];
    const sandbox = pickerSandbox(async (url) => {
      calls.push(url);
      return { ok: true, json: async () => ({ formulas: TWO_FORMULAS }) };
    });
    vm.createContext(sandbox);
    await vm.runInContext(
      `${pickerScript()}\n(async () => { await loadFormulasForReceiver({ value: 'u-7' }); })()`,
      sandbox,
    );
    await vm.runInContext(
      `(async () => { loadCategoriesForFormula({ value: 'f-2026' }); })()`,
      sandbox,
    );
    expect(sandbox.__category.innerHTML).toContain('Quality');
    // Pick another assignee: everything resets first, then the new list loads.
    await vm.runInContext(
      `(async () => { await loadFormulasForReceiver({ value: 'u-8' }); })()`,
      sandbox,
    );
    expect(calls).toEqual([
      '/api/v1/tasks/formulas/for-user/u-7',
      '/api/v1/tasks/formulas/for-user/u-8',
    ]);
    expect(sandbox.__formula.innerHTML).toContain('Sales 2027');
    expect(sandbox.__category.innerHTML).not.toContain('Quality');
    // Clearing the assignee locks both selects and fetches nothing more.
    calls.length = 0;
    await vm.runInContext(
      `(async () => { await loadFormulasForReceiver({ value: '' }); })()`,
      sandbox,
    );
    expect(calls).toEqual([]);
    expect(sandbox.__formula.disabled).toBe(true);
    expect(sandbox.__formula.innerHTML).toContain('Select Assignee First');
    expect(sandbox.__category.disabled).toBe(true);
  });
});
