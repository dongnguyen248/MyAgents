import { memo } from 'react';
import type { CommandLogProps, LogEntry } from '../../../../types/commandLog';
import { formatDuration } from '../../utils/commandLogUtils';
import { useCommandLogEntries } from '../../hooks/useCommandLogEntries';
import './CommandLog.css';

function statusText(entry: LogEntry): string {
  if (entry.outcomeUnknown) {
    return 'Unknown';
  }
  if (entry.status === 'running') {
    return 'running';
  }
  return formatDuration(entry.durationMs) ?? entry.status;
}

function statusIndicator(entry: LogEntry): string {
  if (entry.outcomeUnknown) {
    return '?';
  }
  return entry.status === 'running' ? '●' : '·';
}

function EntryIndicator({ entry }: { entry: LogEntry }) {
  return (
    <span
      className={`command-log-indicator ${entry.outcomeUnknown ? 'unknown' : entry.status}`}
      aria-hidden="true"
    >
      {statusIndicator(entry)}
    </span>
  );
}

function EntryList({
  entries,
  onSelectEntry,
}: {
  entries: LogEntry[];
  onSelectEntry: (entryId: string) => void;
}) {
  return (
    <ul className="command-log-list">
      {entries.map((entry) => (
        <li key={entry.id}>
          <button type="button" className="command-log-row" onClick={() => onSelectEntry(entry.id)}>
            <EntryIndicator entry={entry} />
            <span className="command-log-node">{entry.nodeId}</span>
            <span className="command-log-description">{entry.description}</span>
            <span
              className={`command-log-status ${entry.outcomeUnknown ? 'unknown' : entry.status}`}
            >
              {statusText(entry)}
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}

function CommandLogView({ pulses, agentFilter, runId, onSelectEntry }: CommandLogProps) {
  const entries = useCommandLogEntries(pulses, agentFilter, runId);
  const current = entries[0];
  return (
    <section className="command-log" aria-label="Command log">
      <header className="command-log-header">
        {current ? `${current.nodeId}: ${current.description}` : 'No commands yet for this run.'}
      </header>
      {entries.length === 0 ? (
        <p className="command-log-empty">No commands yet for this run.</p>
      ) : (
        <EntryList entries={entries} onSelectEntry={onSelectEntry} />
      )}
    </section>
  );
}

/** Renders a memoized, selectable command log (REQ-1,4,6,10,12). */
export const CommandLog = memo(CommandLogView);
