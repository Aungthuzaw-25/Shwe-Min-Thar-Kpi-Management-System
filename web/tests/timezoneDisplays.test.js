import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';

const root = path.resolve(import.meta.dirname, '..', '..');
const read = (rel) => readFileSync(path.join(root, rel), 'utf8');
const kpiJs = read('static/js/superadmin-kpi.js');
const departedJs = read('static/js/departed-records.js');
const execJs = read('static/js/superadmin-executive-dashboard.js');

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

function runFunctions(sources, call, globals = {}) {
  const sandbox = { ...globals };
  vm.createContext(sandbox);
  vm.runInContext(`${sources.join('\n')}\n${call}`, sandbox);
  return sandbox.__result;
}

function callWith(fnSources, expression, globals = {}) {
  return runFunctions(fnSources, `__result = ${expression};`, globals);
}

// A Date frozen at a fixed instant, for todayYangon().
function frozenDate(iso) {
  return class extends Date {
    constructor(...args) {
      super(...args.length ? args : [iso]);
    }
    static now() {
      return Date.parse(iso);
    }
  };
}

describe('timezone displays: every instant shows its Yangon date', () => {
  it('formula modal periods: Yangon dates, exclusive end shows its last day', () => {
    const fns = [
      extractFunction(kpiJs, 'function formatYangonDate(value)'),
      extractFunction(kpiJs, 'function formatYangonPeriodEnd(value)'),
    ];
    // Dec 2026: 2026-11-30T17:30:00Z → 2026-12-31T17:30:00Z (exclusive).
    // The start instant IS Dec 1 00:00 Yangon (17:30Z + 6:30), so the
    // Yangon range is 01 Dec 2026 → 31 Dec 2026 — exactly what the
    // KPI Periods page already shows for this period. (The audit's
    // "30 Nov" example took the UTC date part of the start, which is
    // the slice this fix removes.)
    expect(callWith(fns, `formatYangonDate('2026-11-30T17:30:00Z')`)).toBe('01 Dec 2026');
    expect(callWith(fns, `formatYangonPeriodEnd('2026-12-31T17:30:00Z')`)).toBe('31 Dec 2026');
    expect(callWith(fns, `formatYangonDate('')`)).toBe('');
    expect(callWith(fns, `formatYangonDate(null)`)).toBe('');
    expect(callWith(fns, `formatYangonPeriodEnd('')`)).toBe('');
    const render = kpiJs.slice(kpiJs.indexOf('async function loadFormulaPeriods'), kpiJs.indexOf('async function loadFormulaPeriods') + 6000);
    expect(render).toContain('formatYangonDate(p.start_date)');
    expect(render).toContain('formatYangonPeriodEnd(p.end_date)');
    expect(render).not.toContain('p.start_date || ""');
    expect(render).not.toContain('p.end_date || ""');
  });

  it('formula closed badge: 18:00Z close shows the Yangon day, not the UTC day', () => {
    const fns = [extractFunction(kpiJs, 'function formatYangonDate(value)')];
    expect(callWith(fns, `formatYangonDate('2026-11-30T18:00:00Z')`)).toBe('01 Dec 2026');
    expect(callWith(fns, `formatYangonDate('2026-11-30T17:29:00Z')`)).toBe('30 Nov 2026');
    // Naive values are UTC instants.
    expect(callWith(fns, `formatYangonDate('2026-11-30T18:00:00')`)).toBe('01 Dec 2026');
    expect(kpiJs).toContain('const closedDate = formatYangonDate(formula.closed_at);');
    expect(kpiJs).not.toContain('String(formula.closed_at).slice(0, 10)');
  });

  it('departed hub: completed + backup-confirmed dates are Yangon dates', () => {
    const fns = [extractFunction(departedJs, 'function fmtYangonDate(value)')];
    expect(callWith(fns, `fmtYangonDate('2026-11-30T18:00:00Z')`)).toBe('01 Dec 2026');
    expect(callWith(fns, `fmtYangonDate('2026-11-30T18:00:00')`)).toBe('01 Dec 2026');
    expect(callWith(fns, `fmtYangonDate('2026-11-30T17:29:00Z')`)).toBe('30 Nov 2026');
    expect(callWith(fns, `fmtYangonDate('')`)).toBe('');
    expect(departedJs).toContain('fmtYangonDate(t.completed_at)');
    expect(departedJs).toContain('fmtYangonDate(st.backup_confirmed_at)');
  });

  it('departed hub: resigned dates stay on fmtDate (Date-only, never shifted)', () => {
    expect(departedJs).toContain('resignedBadge(date)');
    const badge = extractFunction(departedJs, 'function resignedBadge(date)');
    expect(badge).toContain('fmtDate(date)');
    expect(departedJs).toContain('fmtDate(identity.resigned_at)');
    // The year board shows resigned_at through the same badge.
    expect(departedJs).toContain('resignedBadge(r.resigned_at)');
    expect(departedJs).not.toContain('fmtYangonDate(identity.resigned_at)');
    expect(departedJs).not.toContain('fmtYangonDate(r.resigned_at)');
  });

  it('offboard modal defaults to the Yangon today, even after 17:30 UTC', () => {
    const fns = [extractFunction(departedJs, 'function todayYangon()')];
    // 18:00 UTC is 00:30 the next day in Yangon.
    expect(callWith(fns, 'todayYangon()', { Date: frozenDate('2026-11-30T18:00:00Z') })).toBe('2026-12-01');
    expect(callWith(fns, 'todayYangon()', { Date: frozenDate('2026-11-30T06:00:00Z') })).toBe('2026-11-30');
    expect(departedJs).toContain('dateInput.value = todayYangon();');
    expect(departedJs).not.toContain('.toISOString()');
  });

  it('SA dashboard year filter derives the year in Yangon, not from the UTC date part', () => {
    expect(execJs).not.toContain('slice(0, 4)');
    const fn = extractFunction(execJs, 'function updateYearOptions(periods = [])');
    expect(fn).toContain("timeZone: 'Asia/Yangon'");
    expect(fn).toContain("year: 'numeric'");
    // A January period starting 2025-12-31T17:30:00Z must not leak a
    // "2025" option: its Yangon start is 2026-01-01.
    expect(fn).toContain("if (!item.start_date) return;");
  });
});
