// Registering many tasks at once is pure text handling: one requirement
// per line, one unique task id per line. The form itself cannot be
// imported here (the node:test runner does not transform JSX).
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { batchInputs, batchLines, slugOf } from '../src/lib/batchTasks.ts';

const DEFAULTS = {
  projectId: 'proj-1',
  priority: 'MEDIUM' as const,
  workflowType: 'feature-development' as const,
  skipApprovals: ['spec'],
};

test('a line becomes a slug id, trimmed and dasherised', () => {
  assert.equal(slugOf('  Build a Calculator Module!  '), 'build-a-calculator-module');
  assert.equal(slugOf('***'), '');
  assert.equal(slugOf('a'.repeat(200)).length, 60);
});

test('blank lines are ignored so a pasted list registers only real tasks', () => {
  assert.deepEqual(batchLines('one\n\n  \ntwo\n'), ['one', 'two']);
  assert.equal(batchInputs('one\n\n\ntwo', DEFAULTS).length, 2);
  assert.deepEqual(batchInputs('   \n\n', DEFAULTS), []);
});

test('every task in a batch gets a unique id even when the text repeats', () => {
  const inputs = batchInputs('Add login\nAdd login\nadd login', DEFAULTS);
  assert.deepEqual(
    inputs.map((input) => input.taskId),
    ['add-login', 'add-login-2', 'add-login-3'],
  );
  assert.equal(new Set(inputs.map((input) => input.taskId)).size, 3);
});

test('a batch carries the shared defaults and its own requirement', () => {
  const [first, second] = batchInputs('First task\nSecond task', DEFAULTS);
  assert.equal(first.projectId, 'proj-1');
  assert.equal(first.priority, 'MEDIUM');
  assert.equal(first.workflowType, 'feature-development');
  assert.deepEqual(first.skipApprovals, ['spec']);
  assert.equal(first.requirement, 'First task');
  assert.equal(first.title, 'First task');
  assert.equal(second.requirement, 'Second task');
  // The arrays are copies: one task's skip list is not another's.
  assert.notEqual(first.skipApprovals, second.skipApprovals);
});

test('a requirement with no usable characters still gets a stable id', () => {
  const [input] = batchInputs('###', DEFAULTS);
  assert.equal(input.taskId, 'task-1');
  assert.equal(input.requirement, '###');
});
