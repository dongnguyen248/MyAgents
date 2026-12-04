import { useMemo } from 'react';
import type { AgentFilter, LogEntry, Pulse } from '../../../types/commandLog';
import { groupConsecutiveEvents, toLogEntry } from '../utils/commandLogUtils';

const ENTRY_LIMIT = 50;

/**
 * Filters, groups, sanitizes, sorts, and caps command entries (REQ-1,2,3,5,7,8,9,13).
 */
export function useCommandLogEntries(
  pulses: Pulse[],
  agentFilter: AgentFilter,
  runId: string,
): LogEntry[] {
  return useMemo(() => {
    if (!runId) {
      return [];
    }
    const filtered = pulses
      .filter((pulse) => agentFilter === null || pulse.agentId === agentFilter)
      .slice()
      .sort((left, right) => Date.parse(left.startedAt) - Date.parse(right.startedAt));
    return groupConsecutiveEvents(filtered)
      .map(toLogEntry)
      .sort((left, right) => Date.parse(right.startTime) - Date.parse(left.startTime))
      .slice(0, ENTRY_LIMIT);
  }, [pulses, agentFilter, runId]);
}
