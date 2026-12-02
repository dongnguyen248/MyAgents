import test from 'node:test';
import assert from 'node:assert/strict';
import {
  createBranchLoader,
  defaultTargetBranch,
  isBranchSelectionValid,
  type BranchLoadState,
} from '../src/lib/taskBranchSelection.ts';
import { batchInputs } from '../src/lib/batchTasks.ts';
import type { ProjectBranches } from '../src/types/project.ts';

test('defaultTargetBranch selects currentBranch when present and leaves detached HEAD empty', () => {
  assert.equal(
    defaultTargetBranch({
      projectId: 'p1',
      isGitRepo: true,
      branches: ['feature-x', 'master'],
      currentBranch: 'master',
    }),
    'master',
  );
  assert.equal(
    defaultTargetBranch({
      projectId: 'p1',
      isGitRepo: true,
      branches: ['master'],
      currentBranch: null,
    }),
    '',
  );
  assert.equal(
    defaultTargetBranch({
      projectId: 'p2',
      isGitRepo: false,
      branches: [],
      currentBranch: null,
    }),
    '',
  );
});

test('createBranchLoader discards stale responses when switching projects mid-request', async () => {
  let resolveA!: (v: ProjectBranches) => void;
  let resolveB!: (v: ProjectBranches) => void;
  const states: BranchLoadState[] = [];
  const load = createBranchLoader(
    (id) =>
      new Promise<ProjectBranches>((resolve) => {
        if (id === 'proj-a') {
          resolveA = resolve;
        } else {
          resolveB = resolve;
        }
      }),
    (s) => states.push(s),
  );

  const pA = load('proj-a');
  const pB = load('proj-b');
  resolveB({
    projectId: 'proj-b',
    isGitRepo: true,
    branches: ['develop'],
    currentBranch: 'develop',
  });
  await pB;
  resolveA({
    projectId: 'proj-a',
    isGitRepo: true,
    branches: ['master'],
    currentBranch: 'master',
  });
  await pA;

  const last = states[states.length - 1];
  assert.equal(last.summary?.projectId, 'proj-b');
  assert.equal(last.targetBranch, 'develop');
});

test('isBranchSelectionValid requires explicit choice on Git repos and batchInputs carries targetBranch', () => {
  const gitSummary: ProjectBranches = {
    projectId: 'p1',
    isGitRepo: true,
    branches: ['master'],
    currentBranch: null,
  };
  assert.equal(isBranchSelectionValid(gitSummary, ''), false);
  assert.equal(isBranchSelectionValid(gitSummary, 'master'), true);
  assert.equal(
    isBranchSelectionValid(
      { projectId: 'p2', isGitRepo: false, branches: [], currentBranch: null },
      '',
    ),
    true,
  );

  const bulk = batchInputs('Task one\nTask two', {
    projectId: 'p1',
    priority: 'MEDIUM',
    workflowType: 'feature-development',
    targetBranch: 'master',
    skipApprovals: [],
  });
  assert.equal(bulk.length, 2);
  assert.equal(bulk[0].targetBranch, 'master');
  assert.equal(bulk[1].targetBranch, 'master');
});
