import { useState } from 'react';
import {
  resumeEscalation,
  retriggerCiEscalation,
  sendCiToFix,
} from '../../features/workflow-monitoring';
import { escalationButtonsFor, type EscalationButtonId } from '../../lib/escalationActions';
import type { CiHistoryEntry, CiReportView, Workflow } from '../../types/workflow';
import { Card } from '../common/Layout';

const SHORT_SHA_LEN = 12;

interface Props {
  workflow: Workflow;
  onChanged: () => void;
  onCancel: () => void;
  cancelBusy: boolean;
}

type CiAction = 'retrigger_ci' | 'recheck_ci' | 'send_to_fix';

const CI_BUTTONS: { id: CiAction; label: string; busy: string; primary?: boolean }[] = [
  { id: 'retrigger_ci', label: 'Retrigger', busy: 'Retriggering…', primary: true },
  { id: 'recheck_ci', label: 'Resume', busy: 'Resuming…' },
  { id: 'send_to_fix', label: 'Send to Fix', busy: 'Sending…' },
];

function safePipelineUrl(raw: string | undefined): string | null {
  if (!raw) {
    return null;
  }
  const trimmed = raw.trim();
  if (trimmed.startsWith('https://') || trimmed.startsWith('http://')) {
    return trimmed;
  }
  return null;
}

function CiReportHeader({ report }: { report: CiReportView }) {
  const link = safePipelineUrl(report.pipelineUrl);
  const failedChecks = (report.checks ?? [])
    .filter((c) => c.conclusion && c.conclusion !== 'success')
    .map((c) => c.name || 'check');
  return (
    <p>
      Classification: <strong>{report.classification}</strong>
      {report.commitSha ? (
        <>
          {' · '}Commit <code>{report.commitSha.slice(0, SHORT_SHA_LEN)}</code>
        </>
      ) : null}
      {failedChecks.length > 0 ? <> · Checks: {failedChecks.join(', ')}</> : null}
      {link ? (
        <>
          {' · '}
          <a href={link} target="_blank" rel="noreferrer">
            Open pipeline
          </a>
        </>
      ) : null}
    </p>
  );
}

function CiReportBody({ report }: { report: CiReportView }) {
  const jobs = report.failedJobs ?? [];
  return (
    <div>
      <CiReportHeader report={report} />
      {report.classificationReason ? <p className="muted small">{report.classificationReason}</p> : null}
      {report.logsUnavailable ? <p>CI job logs unavailable from provider.</p> : null}
      {report.evidence.length > 0 ? (
        <ul>
          {report.evidence.map((line, idx) => (
            <li key={idx}>
              <code>{line}</code>
            </li>
          ))}
        </ul>
      ) : null}
      {jobs.map((job) => (
        <details key={job.id}>
          <summary>
            {job.name} {job.failureReason ? `— ${job.failureReason}` : ''}
          </summary>
          {job.logTail ? <pre>{job.logTail}</pre> : <p>No log tail captured.</p>}
        </details>
      ))}
    </div>
  );
}

interface ButtonsProps {
  buttons: EscalationButtonId[];
  busy: CiAction | undefined;
  cancelBusy: boolean;
  onAction: (action: CiAction) => void;
  onCancel: () => void;
}

function CiActionButtons({ buttons, busy, cancelBusy, onAction, onCancel }: ButtonsProps) {
  return (
    <div className="filters">
      {CI_BUTTONS.filter((b) => buttons.includes(b.id)).map((b) => (
        <button
          key={b.id}
          type="button"
          className={b.primary ? 'btn btn-primary' : 'btn'}
          disabled={busy !== undefined}
          onClick={() => onAction(b.id)}
        >
          {busy === b.id ? b.busy : b.label}
        </button>
      ))}
      <button type="button" className="btn" disabled={cancelBusy} onClick={onCancel}>
        {cancelBusy ? 'Cancelling…' : 'Cancel'}
      </button>
    </div>
  );
}

async function dispatchCiAction(
  workflowId: string,
  action: CiAction,
  reason: string,
): Promise<void> {
  if (action === 'retrigger_ci') {
    await retriggerCiEscalation(workflowId, reason);
    return;
  }
  if (action === 'send_to_fix') {
    await sendCiToFix(workflowId, reason);
    return;
  }
  await resumeEscalation(workflowId, reason);
}

function useCiActionForm(workflowId: string, onChanged: () => void) {
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState<CiAction | undefined>(undefined);
  const [error, setError] = useState<string | undefined>(undefined);

  async function runAction(action: CiAction) {
    const trimmed = reason.trim();
    if (!trimmed) {
      setError('Please enter a short reason before continuing.');
      return;
    }
    setError(undefined);
    setBusy(action);
    try {
      await dispatchCiAction(workflowId, action, trimmed);
      onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'CI action failed');
    } finally {
      setBusy(undefined);
    }
  }

  return { reason, setReason, busy, error, runAction };
}

export function CiFailureCard({ workflow, onChanged, onCancel, cancelBusy }: Props) {
  const form = useCiActionForm(workflow.id, onChanged);
  const buttons = escalationButtonsFor(workflow.waiting);
  const report = workflow.waiting?.ciReport ?? null;

  return (
    <Card title="CI Failed — operator decision needed">
      {workflow.waiting?.reason ? <p>{workflow.waiting.reason}</p> : null}
      {report ? <CiReportBody report={report} /> : null}
      <label>
        Reason
        <input type="text" value={form.reason} placeholder="Why retrigger, resume, or send to fix?" onChange={(e) => form.setReason(e.target.value)} />
      </label>
      {form.error ? <p className="alert" role="alert">{form.error}</p> : null}
      <CiActionButtons buttons={buttons} busy={form.busy} cancelBusy={cancelBusy} onAction={form.runAction} onCancel={onCancel} />
    </Card>
  );
}

export function CiHistoryPanel({ entries }: { entries?: CiHistoryEntry[] }) {
  if (!entries || entries.length === 0) {
    return null;
  }
  return (
    <Card title="CI Failure History">
      <ul>
        {entries.map((entry, idx) => (
          <li key={`${entry.commitSha}-${idx}`}>
            <strong>{entry.classification}</strong> on{' '}
            <code>{entry.commitSha.slice(0, SHORT_SHA_LEN) || 'unknown'}</code>
            {entry.timestamp ? <> · {entry.timestamp}</> : null}
            {entry.evidence[0] ? <> — {entry.evidence[0]}</> : null}
          </li>
        ))}
      </ul>
    </Card>
  );
}
