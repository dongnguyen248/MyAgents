import { useState } from 'react';
import { fixStepBadgeLabel } from '../../lib/escalationActions';
import type { FixAttemptEntry, FixProgress, StepState, WorkflowStep } from '../../types/workflow';

const ICON: Record<StepState, [string, string]> = {
  done: ['✓', 'Done'],
  active: ['●', 'In progress'],
  pending: ['○', 'Pending'],
  rejected: ['✕', 'Rejected'],
  failed: ['✕', 'Failed'],
  cancelled: ['⊘', 'Cancelled'],
  skipped: ['»', 'Skipped'],
  escalated: ['⚠', 'Escalated'],
};

interface StepperProps {
  steps: WorkflowStep[];
  compact?: boolean;
  fixProgress?: FixProgress | null;
  fixAttempts?: FixAttemptEntry[];
}

function FixAttemptsList({ attempts }: { attempts: FixAttemptEntry[] }) {
  return (
    <ul className="step-attempts">
      {attempts.map((item) => {
        const counts =
          typeof item.failed_count_before === 'number' &&
          typeof item.failed_count_after === 'number'
            ? ` (${item.failed_count_before} → ${item.failed_count_after})`
            : '';
        return (
          <li key={item.attempt}>
            #{item.attempt} {item.outcome}
            {counts}
            {item.rollback_note ? ` — ${item.rollback_note}` : ''}
          </li>
        );
      })}
    </ul>
  );
}

function WorkflowStepItem({
  step,
  compact,
  fixProgress,
  fixAttempts,
}: {
  step: WorkflowStep;
  compact?: boolean;
  fixProgress?: FixProgress | null;
  fixAttempts?: FixAttemptEntry[];
}) {
  const [expanded, setExpanded] = useState(false);
  const [icon, text] = ICON[step.state];
  const label = step.id === 'fix' ? fixStepBadgeLabel(step.label, fixProgress) : step.label;
  const hasAttempts =
    step.id === 'fix' && !compact && Array.isArray(fixAttempts) && fixAttempts.length > 0;
  return (
    <li className={`step step-${step.state}`}>
      <span className="step-icon" aria-hidden="true">{icon}</span>
      <span className="step-label">{label}</span>
      <span className={compact ? 'sr-only' : 'step-state'}>{text}</span>
      {hasAttempts ? (
        <button type="button" className="btn" onClick={() => setExpanded((prev) => !prev)}>
          {expanded ? 'Hide attempts' : `Attempts (${fixAttempts.length})`}
        </button>
      ) : null}
      {hasAttempts && expanded ? <FixAttemptsList attempts={fixAttempts} /> : null}
    </li>
  );
}

/** Vertical = full timeline (detail pages). Compact = one-line chips (lists). */
export function WorkflowStepper({ steps, compact, fixProgress, fixAttempts }: StepperProps) {
  return (
    <ol className={compact ? 'stepper compact' : 'stepper'} aria-label="Workflow progress">
      {steps.map((s) => (
        <WorkflowStepItem
          key={s.id}
          step={s}
          compact={compact}
          fixProgress={fixProgress}
          fixAttempts={fixAttempts}
        />
      ))}
    </ol>
  );
}
