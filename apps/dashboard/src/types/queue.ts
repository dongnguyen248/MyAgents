/** The task admission queue: what is driving now and what waits for a slot. */

export type QueueLane = 'new' | 'resume';

/** Why a run is waiting: at capacity, or continuing work (review/rework). */
export type QueueReason = 'capacity' | 'resume' | 'rework';

/** One waiting run, as GET /queue (and a workflow's `queue` block) reports it. */
export interface QueueEntry {
  runId: string;
  taskId: string;
  projectId: string;
  lane: QueueLane;
  reason: QueueReason | string;
  /** The agent its next step will occupy, when the backend can tell. */
  agentType?: string | null;
  note?: string | null;
  /** 1-based place in the dispatch order. */
  position: number;
  enqueuedAt?: string;
  waitingSeconds?: number | null;
  /** QUEUED = still waiting; DISPATCHED = claimed by a worker a moment ago. */
  state?: 'QUEUED' | 'DISPATCHED';
}

/** One run a worker is driving right now. */
export interface QueueActiveRun {
  runId: string;
  taskId: string;
  projectId: string;
  title?: string;
  stage?: string | null;
  agentType?: string | null;
  activity?: 'model' | 'testing' | 'driving' | string;
  heldSeconds?: number;
  longHeld?: boolean;
}

export interface QueueSnapshot {
  /** How many runs may drive at once (execution.maxConcurrentRuns). */
  capacity: number;
  active: QueueActiveRun[];
  testActive?: QueueActiveRun[];
  queued: QueueEntry[];
  queuedCount: number;
  slotWarnSeconds?: number;
  warnings?: string[];
}
