import { useState } from 'react';
import {
  approveEscalation,
  resumeEscalation,
  rewindEscalation,
} from '../../features/workflow-monitoring';
import { escalationReasonError } from '../../lib/approvalSettings';
import {
  canResumeEscalation,
  clampExtraFixes,
  escalationButtonsFor,
  escalationSummaryFor,
  isCiEscalation,
  isEnvFailureStop,
  isTestStop,
  providerMessageLine,
  type EscalationButtonId,
} from '../../lib/escalationActions';
import type { HandoffReport, Workflow } from '../../types/workflow';
import { Card } from '../common/Layout';
import { CiFailureCard } from './CiFailureCard';
import { TestStopPanel } from './TestStopPanel';

interface Props {
  workflow: Workflow;
  onChanged: () => void;
  onCancel: () => void;
  cancelBusy: boolean;
}

type EscalationAction =
  | 'resume'
  | 'approve'
  | 'recheck_ci'
  | 'rewind_plan'
  | 'rewind_implement';

interface ActParams {
  action: EscalationAction;
  workflowId: string;
  reason: string;
  guidance: string;
  extraFixes: number;
  onChanged: () => void;
  setError: (error: string | undefined) => void;
  setBusy: (busy: EscalationAction | undefined) => void;
}

async function dispatchEscalationAction(params: ActParams): Promise<void> {
  const reason = params.reason.trim();
  if (params.action === 'resume') {
    await resumeEscalation(
      params.workflowId,
      reason,
      params.guidance.trim() || undefined,
      clampExtraFixes(params.extraFixes),
    );
    return;
  }
  if (params.action === 'recheck_ci') {
    await resumeEscalation(params.workflowId, reason);
    return;
  }
  if (params.action === 'rewind_plan' || params.action === 'rewind_implement') {
    const target = params.action === 'rewind_plan' ? 'PLAN' : 'IMPLEMENTING';
    await rewindEscalation(params.workflowId, target, reason);
    return;
  }
  await approveEscalation(params.workflowId, reason);
}

async function runEscalationAction(params: ActParams): Promise<void> {
  const problem = escalationReasonError(params.reason);
  if (problem) {
    params.setError(problem);
    return;
  }
  params.setError(undefined);
  params.setBusy(params.action);
  try {
    await dispatchEscalationAction(params);
    params.onChanged();
  } catch (err) {
    params.setError(err instanceof Error ? err.message : 'The action failed');
  } finally {
    params.setBusy(undefined);
  }
}

function EscalationSummary({ workflow }: { workflow: Workflow }) {
  const providerLine = providerMessageLine(workflow.waiting);
  return (
    <>
      <p>{escalationSummaryFor(workflow)}</p>
      {providerLine ? <p>{providerLine}</p> : null}
    </>
  );
}

function FailingTestList({
  items,
}: {
  items: NonNullable<Workflow['waiting']>['fixDiagnostics'] extends infer D
    ? D extends { testFailures: infer T }
      ? T
      : never
    : never;
}) {
  if (!items.length) {
    return null;
  }
  return (
    <div>
      <strong>Failing test output</strong>
      {items.map((item, idx) => (
        <div key={idx}>
          <p>
            <code>{item.command || '(command)'}</code> — exit code{' '}
            <code>{item.exitCode ?? 'unknown'}</code>
          </p>
          {item.outputTail ? <pre>{item.outputTail}</pre> : null}
        </div>
      ))}
    </div>
  );
}

function CodeDiffList({
  diffs,
}: {
  diffs: NonNullable<NonNullable<Workflow['waiting']>['fixDiagnostics']>['codeDiffs'];
}) {
  if (!diffs.length) {
    return null;
  }
  return (
    <div>
      <strong>CODE fix diffs</strong>
      {diffs.map((entry, idx) => (
        <div key={idx}>
          <p>
            v{entry.fromVersion} → v{entry.toVersion}: {entry.summary}
          </p>
          {entry.diff ? <pre>{entry.diff}</pre> : null}
        </div>
      ))}
    </div>
  );
}

function HandoffTimeline({ items }: { items: HandoffReport['attemptsTimeline'] }) {
  if (!items.length) {
    return null;
  }
  return (
    <ul>
      {items.map((item) => (
        <li key={item.attempt}>
          #{item.attempt} {item.outcome} ({item.failedBefore} → {item.failedAfter},{' '}
          {item.delta >= 0 ? `+${item.delta}` : item.delta})
          {item.rollbackNote ? ` — ${item.rollbackNote}` : ''}
        </li>
      ))}
    </ul>
  );
}

function HandoffReportSection({ report }: { report: HandoffReport | null | undefined }) {
  if (!report) {
    return null;
  }
  return (
    <div className="stack" data-testid="handoff-report">
      <div>
        <strong>Handoff Report</strong> <span className="pill">{report.confidence} confidence</span>
      </div>
      <p>{report.statusSummary}</p>
      <p><strong>Hypothesis:</strong> {report.rootCauseHypothesis}</p>
      {report.topFiles.length > 0 ? <p><strong>Top files:</strong> {report.topFiles.join(', ')}</p> : null}
      <HandoffTimeline items={report.attemptsTimeline} />
    </div>
  );
}

function EscalationDiagnostics({ workflow }: { workflow: Workflow }) {
  const diag = workflow.waiting?.fixDiagnostics;
  const handoff = workflow.waiting?.handoffReport ?? workflow.handoffReport;
  if (!diag && !handoff) {
    return null;
  }
  return (
    <div className="stack" data-testid="escalation-diagnostics">
      <HandoffReportSection report={handoff} />
      {diag ? (
        <>
          <FailingTestList items={diag.testFailures} />
          <CodeDiffList diffs={diag.codeDiffs} />
          {diag.suggestedActions.length > 0 ? (
            <div>
              <strong>Suggested actions</strong>
              <ul>
                {diag.suggestedActions.map((hint, idx) => (
                  <li key={idx}>{hint}</li>
                ))}
              </ul>
            </div>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

interface FieldsProps {
  reason: string;
  guidance: string;
  extraFixes: number;
  showGuidance: boolean;
  onReason: (value: string) => void;
  onGuidance: (value: string) => void;
  onExtraFixes: (value: number) => void;
}

function ExtraFixesField({ value, onChange }: { value: number; onChange: (v: number) => void }) {
  return (
    <label className="field">
      <span>Grant extra fixes (1–20)</span>
      <input
        type="number"
        min={1}
        max={20}
        value={value}
        onChange={(e) => onChange(clampExtraFixes(Number(e.target.value)))}
      />
    </label>
  );
}

function GuidanceAndBudgetFields({
  guidance,
  extraFixes,
  onGuidance,
  onExtraFixes,
}: {
  guidance: string;
  extraFixes: number;
  onGuidance: (value: string) => void;
  onExtraFixes: (value: number) => void;
}) {
  return (
    <>
      <label className="field">
        <span>Guidance for the producer (optional, resume only)</span>
        <input
          value={guidance}
          onChange={(e) => onGuidance(e.target.value)}
          placeholder="What should the agent do differently?"
          maxLength={4000}
        />
      </label>
      <ExtraFixesField value={extraFixes} onChange={onExtraFixes} />
    </>
  );
}

function EscalationFields(p: FieldsProps) {
  return (
    <div className="form-grid">
      <label className="field">
        <span>Reason (required, recorded with the decision)</span>
        <input
          value={p.reason}
          onChange={(e) => p.onReason(e.target.value)}
          placeholder="Why are you resuming / approving?"
          maxLength={500}
        />
      </label>
      {p.showGuidance ? (
        <GuidanceAndBudgetFields
          guidance={p.guidance}
          extraFixes={p.extraFixes}
          onGuidance={p.onGuidance}
          onExtraFixes={p.onExtraFixes}
        />
      ) : null}
    </div>
  );
}

interface ButtonsProps {
  buttons: EscalationButtonId[];
  busy: EscalationAction | undefined;
  cancelBusy: boolean;
  canResume: boolean;
  onAct: (action: EscalationAction) => void;
  onCancel: () => void;
}

const BUTTON_META: Record<
  EscalationButtonId,
  { primary?: boolean; label: string; busyLabel: string }
> = {
  resume: { primary: true, label: 'Grant extra fixes & resume', busyLabel: 'Resuming…' },
  approve: { label: 'Approve anyway', busyLabel: 'Approving…' },
  recheck_ci: { primary: true, label: 'Re-check CI', busyLabel: 'Re-checking CI…' },
  retrigger_ci: { primary: true, label: 'Retrigger CI', busyLabel: 'Retriggering…' },
  send_to_fix: { label: 'Send to Fix', busyLabel: 'Sending…' },
  rewind_plan: { label: 'Rewind to Write plan', busyLabel: 'Rewinding…' },
  rewind_implement: { label: 'Rewind to Implement', busyLabel: 'Rewinding…' },
  cancel: { label: 'Cancel run', busyLabel: 'Cancelling…' },
  skip_tests: { label: 'Skip tests', busyLabel: 'Skipping…' },
  replace_test_commands: { label: 'Replace test commands', busyLabel: 'Replacing…' },
};

interface ActionButtonProps {
  id: EscalationButtonId;
  busy: EscalationAction | undefined;
  cancelBusy: boolean;
  disabled: boolean;
  canResume: boolean;
  onAct: (action: EscalationAction) => void;
  onCancel: () => void;
}

function requiresConfirm(id: EscalationButtonId): boolean {
  return id === 'cancel' || id === 'rewind_plan' || id === 'rewind_implement';
}

function EscalationActionButton(p: ActionButtonProps) {
  const [confirming, setConfirming] = useState(false);
  const meta = BUTTON_META[p.id];
  const isCancel = p.id === 'cancel';
  const isBusy = isCancel ? p.cancelBusy : p.busy === p.id;
  const handleClick = () => {
    if (requiresConfirm(p.id) && !confirming) {
      setConfirming(true);
      return;
    }
    setConfirming(false);
    if (isCancel) {
      p.onCancel();
    } else {
      p.onAct(p.id as EscalationAction);
    }
  };
  const idleLabel = confirming ? `Confirm ${meta.label}` : meta.label;
  return (
    <button
      type="button"
      className={meta.primary ? 'btn btn-primary' : 'btn'}
      onClick={handleClick}
      onBlur={() => setConfirming(false)}
      disabled={p.disabled || (p.id === 'resume' && !p.canResume)}
    >
      {isBusy ? meta.busyLabel : idleLabel}
    </button>
  );
}

function EscalationButtons({
  buttons,
  busy,
  cancelBusy,
  canResume,
  onAct,
  onCancel,
}: ButtonsProps) {
  const disabled = busy !== undefined || cancelBusy;
  return (
    <div className="filters">
      {buttons.map((id) => (
        <EscalationActionButton
          key={id}
          id={id}
          busy={busy}
          cancelBusy={cancelBusy}
          disabled={disabled}
          canResume={canResume}
          onAct={onAct}
          onCancel={onCancel}
        />
      ))}
    </div>
  );
}

interface EscalationForm {
  reason: string;
  guidance: string;
  extraFixes: number;
  acknowledged: boolean;
  error?: string;
  busy: EscalationAction | undefined;
  setReason: (value: string) => void;
  setGuidance: (value: string) => void;
  setExtraFixes: (value: number) => void;
  setAcknowledged: (value: boolean) => void;
  setError: (error: string | undefined) => void;
  setBusy: (busy: EscalationAction | undefined) => void;
}

function useEscalationForm(): EscalationForm {
  const [reason, setReason] = useState('');
  const [guidance, setGuidance] = useState('');
  const [extraFixes, setExtraFixes] = useState(2);
  const [acknowledged, setAcknowledged] = useState(false);
  const [error, setError] = useState<string | undefined>();
  const [busy, setBusy] = useState<EscalationAction | undefined>();
  return {
    reason,
    guidance,
    extraFixes,
    acknowledged,
    error,
    busy,
    setReason,
    setGuidance,
    setExtraFixes,
    setAcknowledged,
    setError,
    setBusy,
  };
}

interface BodyProps {
  workflow: Workflow;
  form: EscalationForm;
  cancelBusy: boolean;
  onAct: (action: EscalationAction) => void;
  onCancel: () => void;
}

function EscalationAck({
  checked,
  onChange,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
}) {
  return (
    <label className="field">
      <span>
        <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />{' '}
        {'I have read the escalation reason and diagnostics'}
      </span>
    </label>
  );
}

function buildEscalationBodyProps({ workflow, form, cancelBusy, onAct, onCancel }: BodyProps) {
  const buttons = escalationButtonsFor(workflow.waiting);
  const showResumeAck = buttons.includes('resume');
  return {
    showResumeAck,
    fields: {
      reason: form.reason,
      guidance: form.guidance,
      extraFixes: form.extraFixes,
      showGuidance: !isCiEscalation(workflow) && showResumeAck,
      onReason: form.setReason,
      onGuidance: form.setGuidance,
      onExtraFixes: form.setExtraFixes,
    },
    btnProps: {
      buttons,
      busy: form.busy,
      cancelBusy,
      canResume: canResumeEscalation(form.acknowledged, form.reason),
      onAct,
      onCancel,
    },
  };
}

function EscalationBody(props: BodyProps) {
  const { showResumeAck, fields, btnProps } = buildEscalationBodyProps(props);
  return (
    <>
      <EscalationFields {...fields} />
      {showResumeAck && (
        <EscalationAck checked={props.form.acknowledged} onChange={props.form.setAcknowledged} />
      )}
      {props.form.error && (
        <p className="alert" role="alert">
          {props.form.error}
        </p>
      )}
      <EscalationButtons {...btnProps} />
    </>
  );
}

/**
 * The decision panel of an escalated run. The buttons are derived
 * from the backend's waiting.suggestedActions, so the panel only
 * ever offers actions this kind of escalation actually accepts: a
 * fresh-budget resume for fix and review escalations, approve
 * anyway only at approval gates, and — for a no-tests stop — the
 * dedicated test panel instead of this one. Both generic actions
 * need a reason; it lands in the run's audit trail.
 */
export function EscalatedPanel({ workflow, onChanged, onCancel, cancelBusy }: Props) {
  if (workflow.status !== 'ESCALATED') {
    return null;
  }
  const panelProps = { workflow, onChanged, onCancel, cancelBusy };
  if (isCiEscalation(workflow)) {
    return <CiFailureCard {...panelProps} />;
  }
  if (isTestStop(workflow) || isEnvFailureStop(workflow)) {
    return <TestStopPanel {...panelProps} />;
  }
  return <GenericEscalationPanel {...panelProps} />;
}

function GenericEscalationPanel({ workflow, onChanged, onCancel, cancelBusy }: Props) {
  const form = useEscalationForm();
  const act = (action: EscalationAction) =>
    runEscalationAction({
      action,
      workflowId: workflow.id,
      reason: form.reason,
      guidance: form.guidance,
      extraFixes: form.extraFixes,
      onChanged,
      setError: form.setError,
      setBusy: form.setBusy,
    });
  return (
    <Card title="Escalated — a human decision is needed">
      <EscalationSummary workflow={workflow} />
      <EscalationDiagnostics workflow={workflow} />
      <EscalationBody
        workflow={workflow}
        form={form}
        cancelBusy={cancelBusy}
        onAct={act}
        onCancel={onCancel}
      />
    </Card>
  );
}
