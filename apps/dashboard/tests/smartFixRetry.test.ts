import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  clampExtraFixes,
  escalationButtonsFor,
  fixStepBadgeLabel,
} from '../src/lib/escalationActions.ts';
import type { WorkflowWaiting } from '../src/types/workflow.ts';

function waiting(partial: Partial<WorkflowWaiting>): WorkflowWaiting {
  return {
    kind: 'ESCALATED',
    since: '2026-12-10T00:00:00Z',
    suggestedActions: [],
    ...partial,
  };
}

test('escalationButtonsFor includes rewind_plan and rewind_implement when offered', () => {
  const buttons = escalationButtonsFor(
    waiting({ suggestedActions: ['rewind_plan', 'rewind_implement', 'cancel'] }),
  );
  assert.deepEqual(buttons, ['rewind_plan', 'rewind_implement', 'cancel']);
});

test('clampExtraFixes bounds values between 1 and 20 with default 2', () => {
  assert.equal(clampExtraFixes(Number.NaN), 2);
  assert.equal(clampExtraFixes(0), 1);
  assert.equal(clampExtraFixes(5.8), 5);
  assert.equal(clampExtraFixes(50), 20);
});

test('fixStepBadgeLabel falls back to step label for legacy runs and formats live progress', () => {
  assert.equal(fixStepBadgeLabel('Fix code · fix 2/3', null), 'Fix code · fix 2/3');
  assert.equal(fixStepBadgeLabel('Fix code · fix 2/3', undefined), 'Fix code · fix 2/3');
  assert.equal(
    fixStepBadgeLabel('Fix code · fix 4/6', {
      used: 4,
      effectiveMax: 6,
      lastOutcome: 'PROGRESS',
    }),
    'Fix code · 4/6 · PROGRESS',
  );
  assert.equal(
    fixStepBadgeLabel('Fix code · fix 1/3', {
      used: 1,
      effectiveMax: 3,
      lastOutcome: null,
    }),
    'Fix code · 1/3',
  );
});
