import type { MapEntry } from '../lib/mapBoard';
import type { MapStatus } from './map';

/**
 * Live map command data is derived from MapEntry, which is built from
 * MapEvent in the backend wire contract. A MapEvent has id, ts, runId,
 * spanId, type, station, phase, status, label, and optional agentId,
 * durationMs, and errorCode fields. LiveMapPage supplies the selected run
 * separately, so entries in this feature are already scoped to one run.
 */
export type Pulse = MapEntry;
export type AgentFilter = string | null;

export interface LogEntry {
  id: string;
  nodeId: string;
  description: string;
  startTime: string;
  endTime: string | null;
  status: MapStatus;
  durationMs: number | null;
  groupCount: number;
  agentId: string | null;
  pulseIds: string[];
  outcomeUnknown?: boolean;
}

export interface CommandLogProps {
  pulses: Pulse[];
  agentFilter: AgentFilter;
  runId: string;
  onSelectEntry: (entryId: string) => void;
}
