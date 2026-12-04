/** Live map wire types: mirror src/asf/contracts/map_events.py (camelCase). */

export type MapStationId =
  | 'core'
  | 'operator'
  | 'model'
  | 'files'
  | 'shell'
  | 'network'
  | 'agents'
  | 'skills'
  | 'store'
  | 'gates';

export type MapEventType = 'agent' | 'model' | 'step' | 'gate' | 'run' | 'tool';
export type MapPhase = 'start' | 'end' | 'moment';
export type MapStatus = 'running' | 'ok' | 'error' | 'blocked';
export type MapAction =
  | 'read'
  | 'list'
  | 'create'
  | 'modify'
  | 'delete'
  | 'run'
  | 'test'
  | 'think'
  | 'fetch'
  | 'gate'
  | 'commit';

export interface MapEvent {
  id: string;
  ts: string;
  runId: string;
  spanId: string;
  type: MapEventType;
  station: MapStationId;
  phase: MapPhase;
  status: MapStatus;
  label: string;
  taskId?: string | null;
  projectId?: string | null;
  agentId?: string | null;
  parentId?: string | null;
  stepId?: string | null;
  model?: string | null;
  durationMs?: number | null;
  promptTokens?: number | null;
  completionTokens?: number | null;
  attempt?: number | null;
  promptChars?: number | null;
  errorCode?: string | null;
  action?: MapAction | null;
  linesAdded?: number | null;
  linesRemoved?: number | null;
  progress?: number | null;
  testsPassed?: number | null;
  testsFailed?: number | null;
  testsSkipped?: number | null;
  testsTotal?: number | null;
  commandIndex?: number | null;
  commandTotal?: number | null;
  timeoutSeconds?: number | null;
  metadataUpdate?: boolean | null;
  droppedEvents?: number | null;
  droppedProtectedEvents?: number | null;
  outcomeUnknown?: boolean | null;
}

export interface MapBudget {
  usedTokens: number;
  limitTokens: number | null;
  usedCalls: number;
  limitCalls: number | null;
  partial?: boolean | null;
}

export interface MapCounters {
  stations: Record<string, number>;
  agents: Record<string, number>;
  errors: Record<string, number>;
}

export interface MapHosting {
  url: string;
  number: string;
}

export interface MapSnapshot {
  runId: string;
  status: string;
  tracked: boolean;
  partial?: boolean | null;
  reason?: string | null;
  budget: MapBudget;
  counters: MapCounters;
  hosting: MapHosting | null;
  events: MapEvent[];
  droppedEvents?: number | null;
  droppedProtectedEvents?: number | null;
  telemetryPaused?: boolean | null;
}
