import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..', '..');
const page = readFileSync(path.join(root, 'templates/dashboard/tasks.njk'), 'utf8');

describe('review-batch per-task UI', () => {
  it('checkbox select with count + approve/reject selected buttons', () => {
    expect(page).toContain('class="review-task-check');
    expect(page).toContain('data-task-id="${escapeHTML(t.id)}"');
    expect(page).toContain('id="reviewSelectedCount"');
    expect(page).toContain('id="approveSelectedBtn"');
    expect(page).toContain('id="rejectSelectedBtn"');
  });

  it('posts per-task items to review-batch with rule on reject', () => {
    expect(page).toContain('fetch(`${API_BASE}/review-batch`');
    expect(page).toContain("item.deduction_rule = deductionRule");
    expect(page).toContain('[KPI Deduction: ${deductionRule}]');
  });

  it('shows batch progress counts from the response', () => {
    expect(page).toContain('id="reviewBatchProgress"');
    expect(page).toContain('showReviewBatchProgress(data.batch_progress)');
    expect(page).toContain('Batch progress — ');
  });

  it('no selection keeps the whole-batch decision path', () => {
    expect(page).toContain('if (selectedReviewTaskIds().length)');
    expect(page).toContain('fetch(`${API_BASE}/batch/${batchId}/review`');
  });
});
