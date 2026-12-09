import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import { isLiveRunStatus, workflowStatusBadge, workflowTraceabilityRows } from '../src/lib/workflowStatus.ts';
import type { Workflow, WorkflowStatus } from '../src/types/workflow.ts';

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

test('isLiveRunStatus stays true across AI_REVIEWING -> RUNNING and on ESCALATED/WAITING_RETRY', () => {
  const liveStatuses: WorkflowStatus[] = ['AI_REVIEWING', 'RUNNING', 'WAITING_RETRY', 'ESCALATED'];
  for (const status of liveStatuses) {
    assert.equal(isLiveRunStatus(status), true);
  }
  const terminalOrIdle: Array<WorkflowStatus | undefined> = [
    undefined,
    'QUEUED',
    'WAITING_APPROVAL',
    'PAUSED',
    'BLOCKED',
    'COMPLETED',
    'COMPLETED_WITH_WARNINGS',
    'FAILED',
    'CANCELLED',
  ];
  for (const status of terminalOrIdle) {
    assert.equal(isLiveRunStatus(status), false);
  }

  const taskPageSrc = readFileSync(new URL('../src/pages/Tasks/TaskDetailPage.tsx', import.meta.url), 'utf8');
  const workflowPageSrc = readFileSync(
    new URL('../src/pages/Workflows/WorkflowDetailPage.tsx', import.meta.url),
    'utf8',
  );
  assert.match(taskPageSrc, /useRunLiveRefetch\([^)]*isLiveRunStatus\(workflowStatus\)/);
  assert.match(workflowPageSrc, /useRunLiveRefetch\([^)]*isLiveRunStatus\(workflowStatus\)/);
});
