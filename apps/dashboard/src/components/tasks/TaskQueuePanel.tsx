import { Link } from 'react-router-dom';
import type { QueueActiveRun, QueueEntry, QueueSnapshot } from '../../types/queue';

function laneChip(entry: QueueEntry) {
  if (entry.reason === 'rework') {
    return <span className="chip">rework — jumps the queue</span>;
  }
  return <span className="chip">{entry.lane === 'resume' ? 'resuming' : 'new'}</span>;
}

function QueuedRow({ entry }: { entry: QueueEntry }) {
  return (
    <li className="list-row">
      <span className="mono muted">#{entry.position}</span>
      <Link to={`/tasks/${entry.taskId}`}>{entry.taskId}</Link>
      {laneChip(entry)}
      {entry.agentType && <span className="muted small">next: {entry.agentType} agent</span>}
      <span className="spacer" />
      {typeof entry.waitingSeconds === 'number' && (
        <span className="muted small">{Math.round(entry.waitingSeconds)}s waiting</span>
      )}
    </li>
  );
}

function ActiveRow({ run }: { run: QueueActiveRun }) {
  const held = typeof run.heldSeconds === 'number' ? `${Math.round(run.heldSeconds)}s` : null;
  return (
    <li className="list-row">
      <span className="badge badge-info">driving</span>
      <Link to={`/tasks/${run.taskId}`}>{run.title || run.taskId}</Link>
      {run.stage && <span className="chip">{run.stage}</span>}
      {run.activity && <span className="muted small">{run.activity}</span>}
      {held && <span className="muted small">{held}</span>}
      {run.longHeld && <span className="badge badge-warn">long held</span>}
    </li>
  );
}

function QueuedList({ queued }: { queued: QueueEntry[] }) {
  if (!queued.length) {
    return <p className="note">Nothing waiting — every registered task has a slot.</p>;
  }
  return (
    <ul className="list-rows">
      {queued.map((entry) => (
        <QueuedRow key={entry.runId} entry={entry} />
      ))}
    </ul>
  );
}

function Summary({ queue }: { queue: QueueSnapshot }) {
  return (
    <p className="note">
      {queue.active.length} of {queue.capacity} slots busy · {queue.queuedCount} waiting. Tasks
      start in registration order as slots free up; a task coming back from review (rework) goes
      ahead of new ones.
    </p>
  );
}

/** Who is driving now and who waits next. */
export function TaskQueuePanel({ queue }: { queue: QueueSnapshot }) {
  return (
    <div className="stack-sm">
      <Summary queue={queue} />
      {queue.active.length > 0 && (
        <ul className="list-rows">
          {queue.active.map((run) => (
            <ActiveRow key={run.runId} run={run} />
          ))}
        </ul>
      )}
      <QueuedList queued={queue.queued} />
    </div>
  );
}
