import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..', '..');
const read = (rel) => readFileSync(path.join(root, rel), 'utf8');
const users = read('templates/dashboard/users.njk');
const profile = read('templates/dashboard/user_profile.njk');
const departments = read('templates/dashboard/departments.njk');

// User position/department/level change (Zenn, 2026-12-15): the Edit
// modal gains the level select (missing from the UI entirely before),
// a reason field + mid-period warning, and a confirm for the silent
// position-clear; the profile gains the employment-history list.
describe('Edit User modal: level, reason, warning, clear-confirm', () => {
  it('has a Level select with L0/L1/L2, defaulting to L2', () => {
    expect(users).toContain('id="userLevel"');
    expect(users).toContain('<option value="L0">L0 (Head)</option>');
    expect(users).toContain('<option value="L1">L1 (Sup)</option>');
    expect(users).toContain('<option value="L2" selected>L2 (Staff)</option>');
  });

  it('pre-fills level from the saved membership and baselines the selects', () => {
    expect(users).toContain('user.departments[0].level');
    expect(users).toContain("document.getElementById('userLevel').value = savedLevel || 'L2';");
    expect(users).toContain('originalEmployment = currentEmployment();');
    expect(users).toContain('originalEmployment.level = savedLevel;');
  });

  it('sends user_level only with a department, reason only on edit', () => {
    // The API 400s on level without a department; sending it always
    // would break edits of department-less users.
    expect(users).toContain('if (payload.department_id) {');
    expect(users).toContain("payload.user_level = document.getElementById('userLevel').value;");
    expect(users).toContain("const reason = document.getElementById('employmentReason').value.trim();");
    expect(users).toContain('if (reason) payload.reason = reason;');
    expect(users).toContain('id="employmentReason" maxlength="500"');
  });

  it('warns mid-period when department/position/level changes', () => {
    expect(users).toContain('id="employmentChangeSection"');
    expect(users).toContain("The current period keeps the old KPI formula");
    expect(users).toContain("document.getElementById('userPosition').addEventListener('change', updateEmploymentChangeUI);");
    expect(users).toContain("document.getElementById('userLevel').addEventListener('change', updateEmploymentChangeUI);");
  });

  it('confirms before a department change silently clears the position', () => {
    expect(users).toContain('originalEmployment.positionId');
    expect(users).toContain('current.departmentId !== originalEmployment.departmentId && !current.positionId');
    expect(users).toContain('{ title: "Position will be cleared", confirmText: "Save anyway" }');
    expect(users).toContain('if (!confirmed) return;');
  });
});

describe('employmentChanged (change detection, run for real)', () => {
  function loadLogic(values) {
    const start = users.indexOf('let originalEmployment = null;');
    const end = users.indexOf('\n    // 🌟 SECURITY FIX', start);
    const code = users.slice(start, end);
    const fields = {
      userDepartment: { value: values.departmentId },
      userPosition: { value: values.positionId },
      userLevel: { value: values.level },
      employmentChangeSection: { classList: { toggle: () => {} } },
    };
    const fakeDocument = { getElementById: (id) => fields[id] || null };
    const factory = new Function(
      'document',
      `${code}\nreturn { setOriginal: (v) => { originalEmployment = v; }, employmentChanged };`,
    );
    return { ...factory(fakeDocument), fields };
  }

  it('no change when the selects match the saved values', () => {
    const { setOriginal, employmentChanged } = loadLogic(
      { departmentId: 'd1', positionId: 'p1', level: 'L1' },
    );
    setOriginal({ departmentId: 'd1', positionId: 'p1', level: 'L1' });
    expect(employmentChanged()).toBe(false);
  });

  it('department, position, and level changes each register', () => {
    const base = { departmentId: 'd1', positionId: 'p1', level: 'L1' };
    for (const changed of [
      { ...base, departmentId: 'd2' },
      { ...base, positionId: '' },
      { ...base, positionId: 'p2' },
      { ...base, level: 'L0' },
    ]) {
      const { setOriginal, employmentChanged } = loadLogic(changed);
      setOriginal(base);
      expect(employmentChanged()).toBe(true);
    }
  });

  it('a department-less user gaining a department registers; level alone does not', () => {
    const noDept = { departmentId: '', positionId: '', level: '' };
    const gained = loadLogic({ departmentId: 'd1', positionId: '', level: 'L2' });
    gained.setOriginal(noDept);
    expect(gained.employmentChanged()).toBe(true);
    // Level select always shows a value; with no saved level and no
    // department picked, that alone is not a change.
    const untouched = loadLogic({ departmentId: '', positionId: '', level: 'L2' });
    untouched.setOriginal(noDept);
    expect(untouched.employmentChanged()).toBe(false);
  });

  it('create mode (no baseline) never registers a change', () => {
    const { employmentChanged } = loadLogic(
      { departmentId: 'd1', positionId: 'p1', level: 'L0' },
    );
    expect(employmentChanged()).toBe(false);
  });
});

describe('User profile: employment history list', () => {
  it('has the history card and loads the endpoint', () => {
    expect(profile).toContain('Employment History');
    expect(profile).toContain('id="employmentHistoryList"');
    expect(profile).toContain('/employment-history`');
    expect(profile).toContain('loadEmploymentHistory(userId);');
  });

  it('renders old → new lines, initial assignment, reason, and changer', () => {
    expect(profile).toContain('historyChangeLine("Department", entry.old_department_name, entry.new_department_name)');
    expect(profile).toContain('historyChangeLine("Position", entry.old_position_name, entry.new_position_name)');
    expect(profile).toContain('historyChangeLine("Level", entry.old_user_level, entry.new_user_level)');
    expect(profile).toContain('Initial assignment');
    expect(profile).toContain('entry.reason');
    expect(profile).toContain('Changed by ${escapeHTML(entry.changed_by_name)}');
    expect(profile).toContain('No employment changes recorded yet.');
  });

  it('shows history times in Asia/Yangon (timezone standard)', () => {
    expect(profile).toContain("timeZone: 'Asia/Yangon'");
    expect(profile).toContain('formatHistoryTime(entry.created_at)');
  });
});

// Scope addition (Zenn, 2026-12-15): promotion/transfer in the
// department Workspace modal must include position.
describe('Department workspace: position in assign + row change', () => {
  it('assign form has a position select fed by the department positions', () => {
    expect(departments).toContain('id="assignPositionSelect"');
    expect(departments).toContain('fetch(`/api/v1/positions/department/${deptId}`)');
    expect(departments).toContain('currentDeptPositions');
    expect(departments).toContain('"-- No positions in this department --"');
  });

  it('assign sets a chosen position through PUT /users/{id} after assigning', () => {
    // The assign endpoint (AssignUserRequest) takes no position_id, so
    // the position goes through the validated, history-recorded PUT
    // path; a failure there is reported honestly, not hidden.
    expect(departments).toContain('const positionId = document.getElementById("assignPositionSelect").value;');
    expect(departments).toContain('body: JSON.stringify({ position_id: positionId })');
    expect(departments).toContain('Employee assigned, but the position could not be set.');
  });

  it('employee rows carry a Change Position action opening the mini modal', () => {
    expect(departments).toContain('data-member-action="position"');
    expect(departments).toContain('title="Change Position"');
    expect(departments).toContain('openMiniActionModal("position", user.id, user.name, deptId, user.position_id)');
    expect(departments).toContain('position_id: user.position?.id');
    expect(departments).toContain('"Change Employee Position"');
    expect(departments).toContain('btn.onclick = submitChangePosition;');
  });

  it('change position PUTs position_id (empty clears) and refreshes', () => {
    expect(departments).toContain('async function submitChangePosition()');
    expect(departments).toContain('body: JSON.stringify({ position_id: newPositionId || null })');
    expect(departments).toContain('"Position changed successfully."');
  });

  it('empty employee dropdown explains itself instead of a silent blank', () => {
    expect(departments).toContain('"-- No employees available to assign --"');
    expect(departments).toContain('id="assignEmptyHint"');
    expect(departments).toContain('Everyone is already assigned to this department');
    expect(departments).toContain('select.disabled = assignEmpty;');
  });
});

// Scope clarification (Zenn, 2026-12-15): the workspace Change Level
// and Transfer modals must change position in the same modal, one PUT.
describe('Department workspace: level/transfer modals carry position', () => {
  it('level modal has a pre-filled position select and one-PUT submit', () => {
    expect(departments).toContain('id="actionPositionValue"');
    expect(departments).toContain('positionSel.value = extraData?.positionId || "";');
    expect(departments).toContain(
      'const payload = { user_level: newLevel, position_id: newPositionId || null };');
    // The old level-only endpoint is no longer called from the page.
    expect(departments).not.toContain('/level`');
  });

  it('transfer modal loads target positions and requires one', () => {
    expect(departments).toContain('Position in New Department');
    expect(departments).toContain('-- Select department first --');
    expect(departments).toContain('A position in the new department is required');
    expect(departments).toContain(
      '"Please select a position in the new department."');
    expect(departments).toContain('id="actionLevelValue"');
  });

  it('transfer sends department + position + level in one PUT', () => {
    expect(departments).toContain('department_id: newDeptId,');
    expect(departments).toContain('position_id: newPositionId,');
    expect(departments).toContain('user_level: newLevel,');
    // The old transfer endpoint (position left stranded) is gone.
    expect(departments).not.toContain('transfer-user');
  });

  it('transfer targets exclude departments the employee already belongs to', () => {
    expect(departments).toContain('memberDeptIds');
    expect(departments).toContain('!memberDeptIds.has(String(d.id))');
  });

  it('both modals offer an optional reason recorded on the history row', () => {
    expect(departments.match(/id="actionReasonValue"/g).length).toBe(2);
    expect(departments.match(/if \(reason\) payload\.reason = reason;/g).length).toBe(2);
  });
});

// KPI timing rule (Zenn, 2026-12-15): mid-period promotion/transfer
// keeps the OLD formula for the current period; the change carries an
// effective-from date (default Yangon today, future allowed).
describe('Effective-from date on employment changes', () => {
  it('edit modal warns current period keeps the old formula', () => {
    expect(users).toContain('id="employmentEffectiveFrom"');
    expect(users).toContain('type="date" id="employmentEffectiveFrom"');
    expect(users).toContain(
      'the new formula applies from the next period, or this period if the effective date is the period start or earlier');
    expect(users).not.toContain("current period's KPI formula will change");
  });

  it('edit modal defaults to Yangon today and sends effective_from', () => {
    expect(users).toContain('function yangonToday()');
    expect(users).toContain("timeZone: 'Asia/Yangon'");
    expect(users.match(/employmentEffectiveFrom'\)\.value = yangonToday\(\)/g).length).toBe(2);
    expect(users).toContain('if (effectiveFrom) payload.effective_from = effectiveFrom;');
  });

  it('level and transfer modals carry the date field and timing hint', () => {
    expect(departments.match(/id="actionEffectiveFrom"/g).length).toBe(2);
    expect(departments.match(/Current period keeps the old KPI formula/g).length).toBe(2);
    expect(departments).toContain('effectiveFromInput.value = yangonToday()');
    expect(departments.match(/if \(effectiveFrom\) payload\.effective_from = effectiveFrom;/g).length).toBe(2);
  });

  it('no min/max on the date inputs (backdating and future allowed)', () => {
    expect(users).not.toMatch(/id="employmentEffectiveFrom"[^>]*\b(min|max)=/);
    expect(departments).not.toMatch(/id="actionEffectiveFrom"[^>]*\b(min|max)=/);
  });
});
