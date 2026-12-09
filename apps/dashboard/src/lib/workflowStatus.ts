import type { Tone } from '../components/common/Badge.ts';
import type { Workflow, WorkflowStatus } from '../types/workflow.ts';

/** Mirrors utils/format.titleCase so this module stays import-free
 * for the node test runner. */
function titleCase(value: string): string {
  return value
    .toLowerCase()
    .replace(/[_-]/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

export interface StatusBadge {
  tone: Tone;
  icon: string;
  label: string;
}

const LIVE_RUN_STATUSES: ReadonlySet<WorkflowStatus> = new Set([
  'RUNNING',
  'WAITING_RETRY',
  'AI_REVIEWING',
  'ESCALATED',
]);

/** Whether a run status represents a live run that should keep detail pages refreshing. */
export function isLiveRunStatus(status: WorkflowStatus | undefined): boolean {
  return status !== undefined && LIVE_RUN_STATUSES.has(status);
}

const MAP: Record<WorkflowStatus, [Tone, string]> = {
  QUEUED: ['neutral', '⋯'],
  RUNNING: ['info', '◐'],
  AI_REVIEWING: ['info', '◐'],
  WAITING_APPROVAL: ['warn', '◔'],
  WAITING_RETRY: ['warn', '◔'],
  ESCALATED: ['danger', '⚠'],
  PAUSED: ['warn', '❚❚'],
  BLOCKED: ['danger', '⊘'],
  COMPLETED: ['ok', '✓'],
  COMPLETED_WITH_WARNINGS: ['warn', '⚠'],
  FAILED: ['danger', '✕'],
  CANCELLED: ['muted', '⊘'],
  UNKNOWN: ['warn', '?'],
};

/** Badge for any status string; unlisted values never throw. */
export function workflowStatusBadge(status: string): StatusBadge {
  const entry = MAP[status as WorkflowStatus] as [Tone, string] | undefined;
  if (entry === undefined) {
    return { tone: 'muted', icon: '?', label: titleCase(status) };
  }
  return { tone: entry[0], icon: entry[1], label: titleCase(status) };
}

export interface TraceabilityRow {
  label: string;
  value: string;
}

/** Traceability & excluded-file rows for run details / diagnostics. */
export function workflowTraceabilityRows(workflow: Workflow): TraceabilityRow[] {
  const rows: TraceabilityRow[] = [];
  if (workflow.branchName) {
    rows.push({ label: 'Branch', value: workflow.branchName });
  }
  if (workflow.targetBranch) {
    rows.push({ label: 'Target branch', value: workflow.targetBranch });
  }
  if (workflow.ciVerifiedCommitSha) {
    rows.push({ label: 'CI verified commit', value: workflow.ciVerifiedCommitSha });
  }
  if (workflow.lastPushedCommitSha) {
    rows.push({ label: 'Last pushed commit', value: workflow.lastPushedCommitSha });
  }
  if (workflow.teamsReportStatus) {
    rows.push({ label: 'Teams report', value: workflow.teamsReportStatus });
  }
  if (workflow.changeRequestUrl) {
    rows.push({ label: 'Change request', value: workflow.changeRequestUrl });
  }
  if (workflow.excludedFiles && workflow.excludedFiles.length > 0) {
    rows.push({ label: 'Excluded files', value: workflow.excludedFiles.join(', ') });
  }
  return rows;
}
