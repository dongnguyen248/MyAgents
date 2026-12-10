import type { Workflow, WorkflowWaiting } from '../types/workflow';

/**
 * Which decision buttons an escalated run offers, derived purely
 * from the backend's waiting.suggestedActions so the panel can
 * never offer an action the backend would reject (it used to offer
 * a fresh-budget resume and approve-anyway at every escalation,
 * including no-tests stops where both are wrong). Kept free of
 * React imports so the rules are unit-testable (tests/).
 */

export type EscalationButtonId =
  | 'resume'
  | 'approve'
  | 'skip_tests'
  | 'replace_test_commands'
  | 'recheck_ci'
  | 'retrigger_ci'
  | 'send_to_fix'
  | 'rewind_plan'
  | 'rewind_implement'
  | 'cancel';

const KNOWN_BUTTONS: readonly string[] = [
  'resume',
  'approve',
  'skip_tests',
  'replace_test_commands',
  'recheck_ci',
  'retrigger_ci',
  'send_to_fix',
  'rewind_plan',
  'rewind_implement',
  'cancel',
];

const DEFAULT_EXTRA_FIXES = 2;
const MIN_EXTRA_FIXES = 1;
const MAX_EXTRA_FIXES = 20;

export function clampExtraFixes(value: number): number {
  if (!Number.isFinite(value)) {
    return DEFAULT_EXTRA_FIXES;
  }
  return Math.max(MIN_EXTRA_FIXES, Math.min(MAX_EXTRA_FIXES, Math.trunc(value)));
}

export function fixStepBadgeLabel(
  stepLabel: string,
  fixProgress?: { used: number; effectiveMax: number; lastOutcome?: string | null } | null,
): string {
  if (!fixProgress) {
    return stepLabel;
  }
  const outcome = fixProgress.lastOutcome ? ` · ${fixProgress.lastOutcome}` : '';
  return `Fix code · ${fixProgress.used}/${fixProgress.effectiveMax}${outcome}`;
}

const CI_ESCALATION_BUTTONS: readonly string[] = [
  'recheck_ci',
  'retrigger_ci',
  'send_to_fix',
  'cancel',
];

export function escalationButtonsFor(
  waiting: WorkflowWaiting | undefined | null,
): EscalationButtonId[] {
  if (!waiting) {
    return [];
  }
  const allowed = waiting.stage === 'CI_ESCALATED' ? CI_ESCALATION_BUTTONS : KNOWN_BUTTONS;
  return waiting.suggestedActions.filter((action): action is EscalationButtonId =>
    allowed.includes(action),
  );
}

export function isCiEscalation(workflow: Workflow): boolean {
  return workflow.waiting?.stage === 'CI_ESCALATED';
}

export function isTestTimeoutStop(workflow: Workflow): boolean {
  const reason = workflow.waiting?.escalationReason;
  return reason === 'TEST_TIMEOUT' || reason === 'COMMAND_TIMEOUT';
}

export function isEnvFailureStop(workflow: Workflow): boolean {
  const reason = workflow.waiting?.escalationReason;
  return reason === 'ENV_FAILURE' || reason === 'PROVIDER_UNREACHABLE';
}

export function isTestStop(workflow: Workflow): boolean {
  return (
    !isEnvFailureStop(workflow) &&
    !isTestTimeoutStop(workflow) &&
    escalationButtonsFor(workflow.waiting).includes('skip_tests')
  );
}

const TEST_STOP_SUMMARY =
  'The test step ran but collected no tests, so nothing was verified. ' +
  'That is not a code failure and no fix was attempted; the run is ' +
  'waiting for a decision about its test commands.';

const ENV_FAILURE_SUMMARY =
  'The test step failed due to an environment or baseline issue (no code fix was attempted). ' +
  'Fix the environment and retest/resume, or replace the test commands.';

const TEST_TIMEOUT_SUMMARY =
  'A test command exceeded its timeout (TEST_TIMEOUT) and no code fix was attempted. ' +
  'Increase the command timeout with [900s] via Replace test commands, or Retest/Cancel.';

const TIMEOUT_REASON_SUMMARIES: Record<string, string> = {
  WORKFLOW_STEP_TIMEOUT:
    'The overall workflow step deadline (WORKFLOW_STEP_TIMEOUT) was reached before the agent returned.',
  LLM_TIMEOUT:
    'The LLM provider request timed out (LLM_TIMEOUT) before returning a response.',
};

/** The summary for a reviewer failure whose cause the backend
 * carried on the waiting block; null when there is no cause. */
function reviewerFailureSummary(waiting: WorkflowWaiting | null | undefined): string | null {
  if (waiting?.escalationReason !== 'REVIEWER_FAILED' || !waiting.errorCode) {
    return null;
  }
  const detail = waiting.errorMessage ? ` — ${waiting.errorMessage}` : '';
  return `Reviewer failed: ${waiting.errorCode}${detail}`;
}

/** The provider's own words for a reviewer failure, as the panel's
 * second line ("Provider: …"); null when the failure carried none. */
export function providerMessageLine(waiting: WorkflowWaiting | null | undefined): string | null {
  if (!waiting?.providerMessage) {
    return null;
  }
  return `Provider: ${waiting.providerMessage}`;
}

function reviewEscalationSummary(waiting: WorkflowWaiting | null | undefined): string {
  const reason = waiting?.escalationReason ?? null;
  if (!reason) {
    return 'This run escalated and is waiting for a human decision.';
  }
  const gate = waiting?.stage ? ` at the ${displayLabel(waiting.stage)} gate` : '';
  const blockers =
    waiting?.openBlockers != null ? ` with ${waiting.openBlockers} blocker(s) still open.` : '.';
  const label = displayLabel(reason.replace(/_/g, ' '));
  return `The AI review loop escalated this run${gate} (${label})${blockers}`;
}

/** The panel's opening line, worded for the kind of escalation. */
export function escalationSummaryFor(workflow: Workflow): string {
  if (isTestTimeoutStop(workflow)) {
    return TEST_TIMEOUT_SUMMARY;
  }
  if (isEnvFailureStop(workflow)) {
    return ENV_FAILURE_SUMMARY;
  }
  const reason = workflow.waiting?.escalationReason;
  if (reason && reason in TIMEOUT_REASON_SUMMARIES) {
    return TIMEOUT_REASON_SUMMARIES[reason];
  }
  if (isTestStop(workflow)) {
    return TEST_STOP_SUMMARY;
  }
  return reviewerFailureSummary(workflow.waiting) ?? reviewEscalationSummary(workflow.waiting);
}

export function canResumeEscalation(acknowledged: boolean, reason: string): boolean {
  return acknowledged && reason.trim().length > 0;
}

/** Mirrors utils/format.titleCase so this module stays import-free
 * for the node:test runner, which resolves value imports literally. */
function displayLabel(value: string): string {
  return value
    .toLowerCase()
    .replace(/[_-]/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase());
}
