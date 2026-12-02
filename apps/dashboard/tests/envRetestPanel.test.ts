import assert from 'node:assert/strict';
import test from 'node:test';
import { isEnvFailureStop } from '../src/lib/escalationActions.ts';
import { runRetest, testStopViewModel } from '../src/lib/testStopActions.ts';
import type { Workflow } from '../src/types/workflow.ts';

function envWorkflow(reason: 'ENV_FAILURE' | 'PROVIDER_UNREACHABLE'): Workflow {
  return {
    id: 'run-r5',
    taskId: 'T1',
    projectId: 'myagent',
    status: 'ESCALATED',
    stage: 'SPEC_ESCALATED',
    startedAt: '2026-12-01T00:00:00Z',
    updatedAt: '2026-12-01T00:00:00Z',
    steps: [],
    waiting: {
      kind: 'ESCALATED',
      since: '2026-12-01T00:00:00Z',
      escalationReason: reason,
      missingModules: reason === 'ENV_FAILURE' ? ['fastapi'] : undefined,
      interpreter: reason === 'ENV_FAILURE' ? '/venv/bin/python' : undefined,
      hostPort: reason === 'PROVIDER_UNREACHABLE' ? '127.0.0.1:11434' : undefined,
      suggestedActions: ['resume', 'cancel'],
    },
  };
}

test('isEnvFailureStop and testStopViewModel recognize ENV_FAILURE and PROVIDER_UNREACHABLE', () => {
  for (const reason of ['ENV_FAILURE', 'PROVIDER_UNREACHABLE'] as const) {
    const wf = envWorkflow(reason);
    assert.equal(isEnvFailureStop(wf), true);
    assert.equal(testStopViewModel(wf).envFailure, true);
  }
});

test('runRetest calls retestEscalation instead of resumeEscalation', async () => {
  let retestCalled = 0;
  let resumeCalled = 0;
  let changed = false;
  let error: string | undefined;
  let busy: string | undefined;
  await runRetest({
    workflowId: 'run-r5',
    onChanged: () => {
      changed = true;
    },
    form: {
      reason: 'Installed .[api,mariadb]',
      commandsText: '',
      error: undefined,
      busy: undefined,
      setReason: () => {},
      setCommandsText: () => {},
      setError: (v) => {
        error = v;
      },
      setBusy: (v) => {
        busy = v;
      },
    },
    gateway: {
      skipTests: async () => ({}),
      resumeEscalation: async () => {
        resumeCalled += 1;
        return {};
      },
      retestEscalation: async (_id, r) => {
        retestCalled += 1;
        assert.equal(r, 'Installed .[api,mariadb]');
        return {};
      },
      replaceTestCommands: async () => ({}),
      validateReason: () => undefined,
      parseCommands: () => [],
      validateCommands: () => undefined,
    },
  });
  assert.equal(retestCalled, 1);
  assert.equal(resumeCalled, 0);
  assert.equal(changed, true);
  assert.equal(error, undefined);
  assert.equal(busy, undefined);
});
