/**
 * Mock task admission queue.
 *
 * Mirrors the backend's RunQueue: at most CAPACITY runs drive at once,
 * the rest wait in registration order, and a run that is continuing
 * work (review/rework/resume) is dispatched before fresh tasks. The
 * dashboard demo therefore shows the same behaviour as the real API
 * without a server.
 */
import type { QueueEntry, QueueSnapshot } from '../types/queue';
import type { TaskStatus } from '../types/task';
import type { Workflow } from '../types/workflow';

/** Runs the mock drives at once; mirrors execution.maxConcurrentRuns. */
const CAPACITY = 2;
const TERMINAL = ['COMPLETED', 'FAILED', 'CANCELLED'];
const MS_PER_SECOND = 1000;

type Lane = 'new' | 'resume';

interface Entry {
  runId: string;
  lane: Lane;
  reason: string;
  note: string | null;
  at: number;
  seq: number;
}

/** What the queue needs from the mock store. */
export interface QueueHost {
  runs(): Workflow[];
  findRun(runId: string): Workflow | undefined;
  setTaskStatus(taskId: string, status: TaskStatus): void;
}

/** resume (0) before new (1): a rework task keeps its turn. */
function laneRank(lane: Lane): number {
  return lane === 'resume' ? 0 : 1;
}

function entryView(entry: Entry, run: Workflow | undefined, position: number): QueueEntry {
  return {
    runId: entry.runId,
    taskId: run?.taskId ?? '',
    projectId: run?.projectId ?? '',
    lane: entry.lane,
    reason: entry.reason,
    agentType: null,
    note: entry.note,
    position,
    enqueuedAt: new Date(entry.at).toISOString(),
    waitingSeconds: Math.round((Date.now() - entry.at) / MS_PER_SECOND),
    state: 'QUEUED',
  };
}

export class MockRunQueue {
  private entries: Entry[] = [];
  private seq = 0;
  private readonly host: QueueHost;

  constructor(host: QueueHost) {
    this.host = host;
  }

  private active(): Workflow[] {
    return this.host.runs().filter((w) => w.status !== 'QUEUED' && !TERMINAL.includes(w.status));
  }

  private ordered(): Entry[] {
    return [...this.entries].sort((a, b) => laneRank(a.lane) - laneRank(b.lane) || a.seq - b.seq);
  }

  /** The turn a waiting run would take, 1-based; 0 when it is not waiting. */
  positionOf(runId: string): number {
    return this.ordered().findIndex((e) => e.runId === runId) + 1;
  }

  private start(run: Workflow): void {
    run.status = 'RUNNING';
    run.updatedAt = new Date().toISOString();
    this.host.setTaskStatus(run.taskId, 'NEW');
  }

  private hold(run: Workflow, lane: Lane, reason: string): void {
    this.seq += 1;
    this.entries.push({ runId: run.id, lane, reason, note: null, at: Date.now(), seq: this.seq });
    run.status = 'QUEUED';
    this.host.setTaskStatus(run.taskId, 'QUEUED');
  }

  /** Fills free slots, oldest first — this is the gradual hand-out. */
  private dispatch(): void {
    while (this.active().length < CAPACITY) {
      const next = this.ordered()[0];
      if (!next) {
        return;
      }
      this.entries.splice(this.entries.indexOf(next), 1);
      const run = this.host.findRun(next.runId);
      if (run && run.status === 'QUEUED') {
        this.start(run);
      }
    }
  }

  /** A new run: it drives now when a slot is free, otherwise it waits. */
  admit(run: Workflow): void {
    if (this.active().length > CAPACITY) {
      this.hold(run, 'new', 'capacity');
    }
    this.dispatch();
  }

  /** A manual tick takes a waiting run over; its slot goes to the next task. */
  promote(run: Workflow): void {
    const index = this.entries.findIndex((e) => e.runId === run.id);
    if (index >= 0) {
      this.entries.splice(index, 1);
      this.start(run);
    }
    this.dispatch();
  }

  /** A cancel frees the slot the run held or was waiting for. */
  drop(runId: string): void {
    const index = this.entries.findIndex((e) => e.runId === runId);
    if (index >= 0) {
      this.entries.splice(index, 1);
    }
    this.dispatch();
  }

  /** The queue block on a workflow view; null unless the run is waiting. */
  decorate(run: Workflow): Workflow {
    const entry = this.entries.find((e) => e.runId === run.id);
    if (!entry) {
      return { ...run, queue: null };
    }
    return { ...run, queue: entryView(entry, run, this.positionOf(run.id)) };
  }

  snapshot(): QueueSnapshot {
    return {
      capacity: CAPACITY,
      active: this.active().map((run) => ({
        runId: run.id,
        taskId: run.taskId,
        projectId: run.projectId,
        title: run.title,
        agentType: null,
      })),
      queued: this.ordered().map((entry, index) =>
        entryView(entry, this.host.findRun(entry.runId), index + 1),
      ),
      queuedCount: this.entries.length,
    };
  }
}
