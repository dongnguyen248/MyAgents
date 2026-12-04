import type { LogEntry, Pulse } from '../../../types/commandLog';

const GROUP_GAP_MS = 100;
const DESCRIPTION_LIMIT = 50;
const MS_PER_SECOND = 1000;
const SENSITIVE_VALUE = '***';

function canGroup(previous: Pulse, current: Pulse, gap: number): boolean {
  return (
    previous.station === current.station &&
    previous.type === current.type &&
    previous.outcomeUnknown === current.outcomeUnknown &&
    gap >= 0 &&
    gap <= GROUP_GAP_MS
  );
}

/** Groups adjacent same-node events within 100ms (REQ-2). */
export function groupConsecutiveEvents(pulses: Pulse[]): Pulse[][] {
  const groups: Pulse[][] = [];
  for (const pulse of pulses) {
    const previous = groups.at(-1);
    const previousPulse = previous?.at(-1);
    const gap = previousPulse
      ? Date.parse(pulse.startedAt) - Date.parse(previousPulse.startedAt)
      : Number.POSITIVE_INFINITY;
    if (previous && previousPulse && canGroup(previousPulse, pulse, gap)) {
      previous.push(pulse);
    } else {
      groups.push([pulse]);
    }
  }
  return groups;
}

/** Formats completed durations in milliseconds or seconds (REQ-3). */
export function formatDuration(durationMs: number | null): string | null {
  if (durationMs === null) {
    return null;
  }
  return durationMs < MS_PER_SECOND
    ? `${durationMs} ms`
    : `${(durationMs / MS_PER_SECOND).toFixed(1)} s`;
}

/** Truncates display text without changing short descriptions (REQ-13). */
export function truncateDescription(description: string): string {
  return description.length > DESCRIPTION_LIMIT
    ? `${description.slice(0, DESCRIPTION_LIMIT - 1)}…`
    : description;
}

/** Masks common credential-like values before display (REQ-13). */
export function maskSensitiveData(description: string): string {
  return description.replace(
    /(\b(?:token|password|api_key)\s*=\s*)[^\s,;]+/gi,
    `$1${SENSITIVE_VALUE}`,
  );
}

/** Creates a display entry from a grouped pulse set. */
export function toLogEntry(group: Pulse[]): LogEntry {
  const first = group[0];
  const last = group.at(-1) ?? first;
  const description = maskSensitiveData(truncateDescription(first.label));
  const durationMs = last.endedAt ? Date.parse(last.endedAt) - Date.parse(first.startedAt) : null;
  return {
    id: first.spanId,
    nodeId: first.station,
    description: group.length > 1 ? `${description} +${group.length - 1}` : description,
    startTime: first.startedAt,
    endTime: last.endedAt,
    status: last.status,
    durationMs,
    groupCount: group.length,
    agentId: first.agentId,
    pulseIds: group.map((pulse) => pulse.spanId),
    outcomeUnknown: last.outcomeUnknown,
  };
}
