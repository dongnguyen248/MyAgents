import assert from 'node:assert/strict';
import test from 'node:test';
import { operatorActionsFor } from '../src/lib/operatorActions.ts';
import type { Workflow } from '../src/types/workflow.ts';

function makeWorkflow(partial: Partial<Workflow>): Workflow {
  return {
    id: 'run-1',
    taskId: 'T1',
    title: 'Task',
    projectId: 'p1',
    type: 'feature',
    status: 'RUNNING',
    steps: [],
    startedAt: '2026-12-03T10:00:00Z',
    updatedAt: '2026-12-03T10:00:00Z',
    ...partial,
  };
}

test('QUEUED workflow at position > 1 offers prioritize and cancel, never pause', () => {
  const wf = makeWorkflow({
    status: 'QUEUED',
    queue: { runId: 'run-1', taskId: 'T1', projectId: 'p1', lane: 'new', reason: 'capacity', position: 2 },
    waiting: {
      kind: 'QUEUED',
      since: '2026-12-03T10:00:00Z',
      reason: 'Waiting for a free drive slot (position 2)',
      retryAt: null,
      budget: null,
      suggestedActions: ['cancel', 'prioritize'],
    },
  });
  assert.deepEqual(
    operatorActionsFor(wf).map((a) => a.id),
    ['prioritize', 'cancel'],
  );
});

test('STALLED workflow offers Adopt (restart-driver) action', () => {
  const wf = makeWorkflow({
    status: 'RUNNING',
    waiting: {
      kind: 'STALLED',
      since: '2026-12-03T10:00:00Z',
      reason: 'No drive is advancing this run',
      retryAt: null,
      budget: null,
      suggestedActions: ['adopt', 'cancel'],
    },
  });
  const actions = operatorActionsFor(wf);
  const adopt = actions.find((a) => a.id === 'restart-driver');
  assert.ok(adopt);
  assert.match(adopt.label, /Adopt/);
});
