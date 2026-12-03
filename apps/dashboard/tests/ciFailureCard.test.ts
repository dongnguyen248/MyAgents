import assert from 'node:assert/strict';
import test from 'node:test';
import { escalationButtonsFor, isCiEscalation } from '../src/lib/escalationActions.ts';
import type { Workflow } from '../src/types/workflow.ts';

function makeCiEscalatedWorkflow(): Workflow {
  return {
    id: 'run-ci-1',
    taskId: 'T-1',
    title: 'Fix CI',
    projectId: 'p1',
    type: 'feature',
    status: 'ESCALATED',
    steps: [],
    startedAt: '2026-12-03T10:00:00Z',
    updatedAt: '2026-12-03T10:05:00Z',
    waiting: {
      kind: 'ESCALATED',
      stage: 'CI_ESCALATED',
      reason: 'CI failed (CONFIG): waiting for operator',
      suggestedActions: ['retrigger_ci', 'recheck_ci', 'send_to_fix', 'cancel'],
      ciReport: {
        commitSha: 'a'.repeat(40),
        pipelineUrl: 'https://ci.example/runs/42',
        classification: 'CONFIG',
        evidence: ['yaml syntax error in .github/workflows/ci.yml'],
        checks: [{ name: 'lint', status: 'completed', conclusion: 'failure' }],
        failedJobs: [
          {
            id: 'j1',
            name: 'lint',
            failureReason: 'yaml syntax error',
            logTail: 'line 1\nBearer [REDACTED]',
          },
        ],
      },
    },
    ciHistory: [
      {
        commitSha: 'a'.repeat(40),
        pipelineUrl: 'https://ci.example/runs/42',
        classification: 'CONFIG',
        evidence: ['yaml syntax error'],
        timestamp: '2026-12-03T10:05:00Z',
      },
    ],
  };
}

test('CI_ESCALATED offers retrigger_ci, recheck_ci, send_to_fix, and cancel', () => {
  const wf = makeCiEscalatedWorkflow();
  assert.equal(isCiEscalation(wf), true);
  assert.deepEqual(escalationButtonsFor(wf.waiting), [
    'retrigger_ci',
    'recheck_ci',
    'send_to_fix',
    'cancel',
  ]);
  assert.equal(wf.waiting?.ciReport?.classification, 'CONFIG');
  assert.equal(wf.ciHistory?.length, 1);
});
