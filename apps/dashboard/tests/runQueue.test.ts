// The dashboard's mock admission queue must behave like the backend's:
// two runs drive at once, the rest wait, and a cancelled or finished run
// hands its slot to the next task. node:test cannot transform TSX, but
// this module is plain TypeScript.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { MockRunQueue } from '../src/mocks/runQueue.ts';
import type { QueueSnapshot } from '../src/types/queue.ts';
import type { TaskStatus } from '../src/types/task.ts';
import type { Workflow, WorkflowStatus } from '../src/types/workflow.ts';

function run(id: string, status: WorkflowStatus = 'RUNNING'): Workflow {
  return {
    id,
    taskId: `task-${id}`,
    title: id,
    projectId: 'proj-1',
    type: 'feature-development',
    status,
    steps: [],
    startedAt: '2026-01-01T00:00:00.000Z',
    updatedAt: '2026-01-01T00:00:00.000Z',
  };
}

function harness(initial: Workflow[]) {
  const runs = [...initial];
  const taskStatus = new Map<string, TaskStatus>(runs.map((r) => [r.taskId, 'NEW']));
  const queue = new MockRunQueue({
    runs: () => runs,
    findRun: (id) => runs.find((r) => r.id === id),
    setTaskStatus: (taskId, status) => taskStatus.set(taskId, status),
  });
  return { runs, queue, taskStatus };
}

test('a run beyond capacity waits and reports QUEUED with a position', () => {
  const { runs, queue, taskStatus } = harness([run('a'), run('b')]);
  const late = run('c');
  runs.push(late);
  queue.admit(late);

  assert.equal(late.status, 'QUEUED');
  assert.equal(taskStatus.get('task-c'), 'QUEUED');
  assert.equal(queue.positionOf('c'), 1);

  const block = queue.decorate(late).queue;
  assert.equal(block?.runId, 'c');
  assert.equal(block?.position, 1);
  assert.equal(block?.state, 'QUEUED');
});

test('a free slot is taken immediately, not after a delay', () => {
  const { runs, queue } = harness([run('a')]);
  const fresh = run('b');
  runs.push(fresh);
  queue.admit(fresh);

  assert.equal(fresh.status, 'RUNNING');
  assert.equal(queue.positionOf('b'), 0);
  assert.equal(queue.decorate(fresh).queue, null);
});

test('waiting runs are dispatched oldest first as slots free up', () => {
  const { runs, queue } = harness([run('a'), run('b')]);
  const waiting = ['c', 'd', 'e'].map((id) => run(id));
  waiting.forEach((w) => {
    runs.push(w);
    queue.admit(w);
  });
  assert.deepEqual(
    queue.snapshot().queued.map((entry) => entry.runId),
    ['c', 'd', 'e'],
  );

  runs[0].status = 'COMPLETED';
  queue.drop('a');

  assert.equal(waiting[0].status, 'RUNNING');
  assert.deepEqual(
    queue.snapshot().queued.map((entry) => entry.runId),
    ['d', 'e'],
  );
});

test('a cancel hands the slot to the next waiting run', () => {
  const { runs, queue } = harness([run('a'), run('b')]);
  const waiting = ['c', 'd'].map((id) => run(id));
  waiting.forEach((w) => {
    runs.push(w);
    queue.admit(w);
  });

  runs[0].status = 'CANCELLED';
  queue.drop('a');
  assert.equal(waiting[0].status, 'RUNNING');

  // Cancelling the one now driving frees its slot too.
  runs[2].status = 'CANCELLED';
  queue.drop('c');
  assert.equal(waiting[1].status, 'RUNNING');
  assert.equal(queue.snapshot().queuedCount, 0);
});

test('cancelling a waiting run leaves the others in place', () => {
  const { runs, queue } = harness([run('a'), run('b')]);
  const waiting = ['c', 'd', 'e'].map((id) => run(id));
  waiting.forEach((w) => {
    runs.push(w);
    queue.admit(w);
  });

  runs[2].status = 'CANCELLED';
  queue.drop('c');
  assert.deepEqual(
    queue.snapshot().queued.map((entry) => entry.runId),
    ['d', 'e'],
  );
  assert.equal(waiting[1].status, 'QUEUED');
});

test('a manual tick promotes the waiting run and keeps the queue moving', () => {
  const { runs, queue } = harness([run('a'), run('b')]);
  const waiting = ['c', 'd'].map((id) => run(id));
  waiting.forEach((w) => {
    runs.push(w);
    queue.admit(w);
  });

  queue.promote(runs[2]);
  assert.equal(runs[2].status, 'RUNNING');
  assert.deepEqual(
    queue.snapshot().queued.map((entry) => entry.runId),
    ['d'],
  );
});

test('the snapshot reports capacity, who drives and who waits', () => {
  const { runs, queue } = harness([run('a'), run('b')]);
  const waiting = run('c');
  runs.push(waiting);
  queue.admit(waiting);

  const snapshot: QueueSnapshot = queue.snapshot();
  assert.equal(snapshot.capacity, 2);
  assert.deepEqual(
    snapshot.active.map((r) => r.runId),
    ['a', 'b'],
  );
  assert.equal(snapshot.queuedCount, 1);
  assert.equal(snapshot.queued[0].taskId, 'task-c');
  assert.equal(snapshot.queued[0].projectId, 'proj-1');
});
