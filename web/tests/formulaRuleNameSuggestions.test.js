import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..', '..');
const js = readFileSync(path.join(root, 'static/js/superadmin-kpi.js'), 'utf8');
const css = readFileSync(path.join(root, 'static/css/superadmin-kpi-glass.css'), 'utf8');

describe('Formula Builder rule-name suggestions', () => {
  it('loads grouped rule names from the endpoint, keyed by standardized category', () => {
    expect(js).toContain('`${API_BASE}/rules/available`');
    expect(js).toContain('function buildRuleGroupMap(groups)');
    expect(js).toContain('ruleSuggestions.get(standardizeCategoryName(categoryName))');
    // The endpoint returns {groups: [{category, rules}]}, not a flat list.
    expect(js).toContain('Array.isArray(data.groups) ? data.groups : []');
  });

  it('fetches the endpoint ONCE on Formula Builder load', () => {
    const initAt = js.indexOf('function initializeKpiPage');
    const initBody = js.slice(initAt, js.indexOf('function initializeFormulaCardActions'));
    expect(initBody).toContain('loadRuleSuggestions();');
    // Single flight: a second call while loading (or after load) is a no-op.
    const loadAt = js.indexOf('async function loadRuleSuggestions');
    const loadBody = js.slice(loadAt, js.indexOf('function rulesForCategory'));
    expect(loadBody).toContain('if (ruleSuggestions !== null || ruleSuggestionsLoading) return;');
    expect(loadBody).toContain('ruleSuggestionsFromServer = true;');
  });

  it('shows chips only for the picked category, none without a matching group', () => {
    const renderAt = js.indexOf('function renderRuleSuggestions');
    const renderBody = js.slice(renderAt, js.indexOf('function addCategory'));
    // Context comes from the enclosing category block's name field.
    expect(renderBody).toContain("input.closest('.cat-block')");
    expect(renderBody).toContain("catBlock?.querySelector('.cat-name')?.value");
    expect(renderBody).toContain('const rules = rulesForCategory(catName);');
    expect(renderBody).toContain('if (!rules.length) return;');
    // Typed text filters, an exact match hides its own chip, max 8.
    expect(renderBody).toContain('if (typed && key === typed) return false;');
    expect(renderBody).toContain('.slice(0, 8)');
    // Readonly/disabled metric inputs never get a dropdown.
    expect(renderBody).toContain('input.readOnly || input.disabled');
    // Renaming the category closes a stale rule dropdown.
    const catRenderAt = js.indexOf('renderCategorySuggestions(input);');
    expect(js.slice(catRenderAt, catRenderAt + 300)).toContain('closeRuleSuggestions();');
  });

  it('shows a click-to-fill dropdown on the metric name field', () => {
    expect(js).toContain('kg-rule-suggest');
    expect(js).toContain('kg-suggest-chip');
    expect(js).toContain('data-suggest-name');
    // Chips are wired by delegated addEventListener, never inline onclick.
    const renderAt = js.indexOf('function renderRuleSuggestions');
    expect(js.slice(renderAt, renderAt + 1800)).not.toContain('onclick=');
    // A rule chip fills the metric name and closes only the rule dropdown.
    const clickAt = js.indexOf('if (!chip || !chip.closest(".kg-rule-suggest")) return;');
    expect(js.slice(clickAt, clickAt + 600)).toContain('input.value = chip.dataset.suggestName');
    expect(js.slice(clickAt, clickAt + 600)).toContain('closeRuleSuggestions();');
    // Rule chips never reach the category-chip handler.
    expect(js).toContain('if (!chip || chip.closest(".kg-rule-suggest")) return;');
  });

  it('warns on save for unknown rule names without blocking the save', () => {
    const saveAt = js.indexOf('async function saveFormula()');
    const warnAt = js.indexOf('const unknownRules = ', saveAt);
    const fetchAt = js.indexOf('const fId = document.getElementById("fId").value', saveAt);
    expect(warnAt).toBeGreaterThan(-1);
    expect(warnAt).toBeLessThan(fetchAt);
    // Warn only when the server list actually loaded (no false alarms).
    const guardAt = js.lastIndexOf('ruleSuggestionsFromServer', warnAt);
    expect(guardAt).toBeGreaterThan(saveAt);
    const warnBlock = js.slice(guardAt, fetchAt);
    expect(warnBlock).toContain("showToast(");
    expect(warnBlock).toContain("'warning'");
    expect(warnBlock).not.toContain('return;');
    // Timeliness metrics are system-driven — never warned.
    expect(warnBlock).toContain('isSystemTimelinessCategoryName(cat.name)');
    // The known set is flat across groups (validity is the name itself).
    expect(warnBlock).toContain('[...ruleSuggestions.values()].flat()');
  });

  it('styles the dropdown as an anchored overlay, not an inline style', () => {
    expect(css).toContain('.kg-modal .kg-metric-name-field{position:relative}');
    expect(css).toContain('.kg-rule-suggest{position:absolute');
  });

  it('flips the dropdown above the field when there is no room below', () => {
    // Deferred from the rule-name branch: the helper + --above CSS
    // already exist on the UI polish branch, so the rule renderer calls
    // it exactly like the category renderer does.
    const renderAt = js.indexOf('function renderRuleSuggestions');
    const renderBody = js.slice(renderAt, js.indexOf('function addCategory'));
    const appendAt = renderBody.indexOf('field.appendChild(box);');
    expect(appendAt).toBeGreaterThan(-1);
    expect(renderBody.slice(appendAt)).toContain('placeSuggestBox(box, field);');
    expect(css).toContain('.kg-category-suggest.kg-suggest--above,.kg-rule-suggest.kg-suggest--above{top:auto;bottom:100%;margin-top:0;margin-bottom:4px}');
  });

  it('leaves the existing category chips untouched', () => {
    expect(js).toContain('kg-category-suggest');
    expect(js).toContain("`${API_BASE}/categories/available`");
    expect(js).toContain("'Attendance, Punctuality & Support'");
  });
});
