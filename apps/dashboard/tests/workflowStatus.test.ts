import assert from 'node:assert/strict';
import { test } from 'node:test';

import { workflowStatusBadge, workflowTraceabilityRows } from '../src/lib/workflowStatus.ts';
import type { Workflow } from '../src/types/workflow.ts';

test('known statuses keep their tone, icon and label', () => {
  assert.deepEqual(workflowStatusBadge('RUNNING'), {
    tone: 'info',
    icon: '◐',
    label: 'Running',
  });
  assert.deepEqual(workflowStatusBadge('FAILED'), {
    tone: 'danger',
    icon: '✕',
    label: 'Failed',
  });
  assert.deepEqual(workflowStatusBadge('BLOCKED'), {
    tone: 'danger',
    icon: '⊘',
    label: 'Blocked',
  });
  assert.deepEqual(workflowStatusBadge('COMPLETED_WITH_WARNINGS'), {
    tone: 'warn',
    icon: '⚠',
    label: 'Completed With Warnings',
  });
});

test('UNKNOWN renders as a warn badge labelled Unknown', () => {
  assert.deepEqual(workflowStatusBadge('UNKNOWN'), {
    tone: 'warn',
    icon: '?',
    label: 'Unknown',
  });
});

test('an arbitrary status string never throws', () => {
  const badge = workflowStatusBadge('SOME_FUTURE_STATUS');
  assert.equal(badge.tone, 'muted');
  assert.equal(badge.icon, '?');
  assert.equal(badge.label, 'Some Future Status');
});

test('workflowTraceabilityRows surfaces branch, commit, CR url, and excludedFiles', () => {
  const wf = {
    branchName: 'asf/task-1-r1',
    targetBranch: 'develop',
    ciVerifiedCommitSha: 'b'.repeat(40),
    lastPushedCommitSha: 'a'.repeat(40),
    teamsReportStatus: 'SENT',
    changeRequestUrl: 'https://gitlab.example.com/mr/1',
    excludedFiles: ['debug.log', 'tmp.bin'],
  } as Workflow;
  const rows = workflowTraceabilityRows(wf);
  assert.deepEqual(rows, [
    { label: 'Branch', value: 'asf/task-1-r1' },
    { label: 'Target branch', value: 'develop' },
    { label: 'CI verified commit', value: 'b'.repeat(40) },
    { label: 'Last pushed commit', value: 'a'.repeat(40) },
    { label: 'Teams report', value: 'SENT' },
    { label: 'Change request', value: 'https://gitlab.example.com/mr/1' },
    { label: 'Excluded files', value: 'debug.log, tmp.bin' },
  ]);
});
