import { useState } from 'react';
import { Link } from 'react-router-dom';
import { useTaskQueue } from '../../features/task-queue';
import { cancelWorkflow, driveWorkflow } from '../../features/workflow-monitoring';
import type { QueueActiveRun } from '../../types/queue';
import type { Workflow } from '../../types/workflow';
import { clock, elapsed } from '../../utils/format';
import { Card } from '../common/Layout';

function ActiveHolderRow({
  holder,
  busyId,
  onCancel,
}: {
  holder: QueueActiveRun;
  busyId: string | undefined;
  onCancel: (runId: string) => void;
}) {
  const held = typeof holder.heldSeconds === 'number' ? `${Math.round(holder.heldSeconds)}s` : '';
  return (
    <li className="list-row">
      <Link to={`/workflows/${holder.runId}`}>{holder.runId}</Link>
      {holder.stage ? <span className="chip">{holder.stage}</span> : null}
      {holder.activity ? <span className="muted small">{holder.activity}</span> : null}
      {held ? <span className="muted small">{held}</span> : null}
      {holder.longHeld ? <span className="badge badge-warn">long held</span> : null}
      <span className="spacer" />
      <button
        type="button"
        className="btn"
        disabled={busyId === holder.runId}
        onClick={() => onCancel(holder.runId)}
      >
        {busyId === holder.runId ? 'Cancelling…' : 'Cancel'}
      </button>
    </li>
  );
}

function useSlotCancel(reloadQueue: () => void, onChanged: () => void) {
  const [busyId, setBusyId] = useState<string | undefined>(undefined);
  const cancelHolder = async (runId: string) => {
    setBusyId(runId);
    try {
      await cancelWorkflow(runId);
      reloadQueue();
      onChanged();
    } finally {
      setBusyId(undefined);
    }
  };
  return { busyId, cancelHolder };
}

function SlotHoldersBody({
  active,
  warnings,
  busyId,
  onCancel,
}: {
  active: QueueActiveRun[];
  warnings: string[];
  busyId: string | undefined;
  onCancel: (runId: string) => void;
}) {
  return (
    <>
      {warnings.map((w, idx) => (
        <p key={idx} className="alert" role="alert">{w}</p>
      ))}
      {active.length > 0 && (
        <ul className="list-rows">
          {active.map((holder) => (
            <ActiveHolderRow key={holder.runId} holder={holder} busyId={busyId} onCancel={onCancel} />
          ))}
        </ul>
      )}
    </>
  );
}

export function SlotHoldersCard({
  workflow,
  onChanged,
}: {
  workflow: Workflow;
  onChanged: () => void;
}) {
  const isQueued = workflow.status === 'QUEUED' || workflow.waiting?.kind === 'QUEUED';
  const queue = useTaskQueue();
  const { busyId, cancelHolder } = useSlotCancel(queue.reload, onChanged);
  if (!isQueued || !queue.data) {
    return null;
  }
  const active = queue.data.active;
  return (
    <Card title={`Queued — ${active.length} of ${queue.data.capacity} drive slots busy`}>
      {workflow.waiting?.reason ? <p>{workflow.waiting.reason}</p> : null}
      <SlotHoldersBody
        active={active}
        warnings={queue.data.warnings ?? []}
        busyId={busyId}
        onCancel={cancelHolder}
      />
    </Card>
  );
}

function useAdoptAction(workflowId: string, onAdopted: () => void) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | undefined>(undefined);
  const adopt = async () => {
    setBusy(true);
    setError(undefined);
    try {
      await driveWorkflow(workflowId);
      onAdopted();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Adopt failed');
    } finally {
      setBusy(false);
    }
  };
  return { busy, error, adopt };
}

function StalledActions({
  busy,
  cancelBusy,
  onAdopt,
  onCancel,
}: {
  busy: boolean;
  cancelBusy?: boolean;
  onAdopt: () => void;
  onCancel?: () => void;
}) {
  return (
    <div className="filters">
      <button type="button" className="btn btn-primary" disabled={busy} onClick={onAdopt}>
        {busy ? 'Adopting…' : 'Adopt'}
      </button>
      {onCancel && (
        <button type="button" className="btn" disabled={busy || cancelBusy} onClick={onCancel}>
          {cancelBusy ? 'Cancelling…' : 'Cancel'}
        </button>
      )}
    </div>
  );
}

function stalledReasonText(waiting: NonNullable<Workflow['waiting']>): string {
  const reasonText = waiting.reason || 'No drive is advancing this run';
  const stopSuffix =
    waiting.lastStopReason && !reasonText.includes(waiting.lastStopReason)
      ? ` (${waiting.lastStopReason})`
      : '';
  return `${reasonText}${stopSuffix}`;
}

export function StalledAlert({
  workflow,
  onAdopted,
  onCancel,
  cancelBusy,
}: {
  workflow: Workflow;
  onAdopted: () => void;
  onCancel?: () => void;
  cancelBusy?: boolean;
}) {
  const { busy, error, adopt } = useAdoptAction(workflow.id, onAdopted);
  const waiting = workflow.waiting;
  if (waiting?.kind !== 'STALLED') {
    return null;
  }
  const heartbeatAt = workflow.currentActivity?.lastEventAt ?? waiting.since;
  return (
    <div className="alert alert-danger" role="alert">
      <div><strong>Stalled</strong> — {stalledReasonText(waiting)}</div>
      <div className="muted small">
        Last heartbeat: {elapsed(heartbeatAt)} ago ({clock(heartbeatAt, true)})
      </div>
      {error && <p>{error}</p>}
      <StalledActions busy={busy} cancelBusy={cancelBusy} onAdopt={adopt} onCancel={onCancel} />
    </div>
  );
}
