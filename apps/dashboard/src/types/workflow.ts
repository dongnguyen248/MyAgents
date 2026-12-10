import type { TestCommandEntry } from './project';
import type { QueueEntry } from './queue';
import type { WorkflowType } from './task';

export type WorkflowStepId =
  | 'requirement' | 'spec' | 'spec_approval' | 'plan' | 'plan_approval' | 'task' | 'task_approval'
  | 'implementation' | 'code_review' | 'testing' | 'fix' | 'ci' | 'merge';

export type StepState = 'done' | 'active' | 'pending' | 'rejected' | 'failed' | 'cancelled' | 'skipped' | 'escalated';

export interface WorkflowStep {
  id: WorkflowStepId;
  label: string;
  state: StepState;
}

export type WorkflowStatus =
  | 'QUEUED'
  | 'RUNNING'
  | 'WAITING_APPROVAL'
  | 'AI_REVIEWING'
  | 'WAITING_RETRY'
  | 'ESCALATED'
  | 'PAUSED'
  | 'BLOCKED'
  | 'COMPLETED'
  | 'COMPLETED_WITH_WARNINGS'
  | 'FAILED'
  | 'CANCELLED'
  | 'UNKNOWN';

/** The failure that ended a FAILED workflow run (absent otherwise). */
export interface WorkflowError {
  code: string;
  message: string;
  category: string;
  at?: string;
  /** Structured specifics, e.g. which paths violated a changeset scope. */
  details?: Record<string, unknown> | null;
  /** The workflow stage the run died in (e.g. CODE_FIX for the fix loop). */
  stage?: string | null;
}

export interface WorkflowArtifact {
  id: string;
  type: string;
  name: string;
  version: string;
  createdBy: string;
  content?: string | null;
}

/** One recent event of a live run's current stage (Now card). */
export interface WorkflowRecentEvent {
  type: string;
  /** Operator-visible text; the backend redacts it before sending. */
  message: string;
  at: string;
}

/** What a live run is doing right now (absent for terminal/waiting runs). */
export interface WorkflowCurrentActivity {
  kind: 'STEP_RUNNING' | 'RETRY_WAIT' | 'APPROVAL' | 'AI_REVIEW' | 'ESCALATED' | 'STALLED' | 'PAUSED';
  stepId?: string | null;
  stepLabel?: string | null;
  stage?: string | null;
  /** When the current step started (or when the run last changed). */
  since: string;
  /** Human reason for waits (approval target, escalation, stall). */
  reason?: string | null;
  /** For RETRY_WAIT: when the next attempt is due. */
  retryAt?: string | null;
  /** Now card: the acting agent's registry id (null for human/CI waits). */
  agentId?: string | null;
  /** Now card: the acting agent's display name. */
  agentName?: string | null;
  /** Now card: the settings-effective model NAME at view time (never a key). */
  model?: string | null;
  /** Now card: the phase, when derivable from persisted state. */
  phase?:
    | 'PRODUCING'
    | 'AI_REVIEWING'
    | 'WAITING_FOR_APPROVAL'
    | 'RETRYING'
    | 'RUNNING_TESTS'
    | 'FIXING'
    | 'WAITING_ON_CI'
    | 'WAITING_FOR_MERGE'
    | 'ESCALATED'
    | 'STALLED'
    | 'PAUSED'
    | null;
  /** Now card: the current attempt where a real budget exists. */
  attempt?: number | null;
  /** Now card: the budget the attempt counts against. */
  attemptMax?: number | null;
  /** Now card: when the run last emitted any event. */
  lastEventAt?: string | null;
  /** Now card: the current stage's recent events, oldest first. */
  recentEvents?: WorkflowRecentEvent[];
}

export type EscalationReason =
  | 'MAX_REVISIONS'
  | 'NO_PROGRESS'
  | 'FIX_NO_PROGRESS'
  | 'ENV_FAILURE'
  | 'PROVIDER_UNREACHABLE'
  | 'NO_TEST_COMMANDS'
  | 'REVIEWER_FAILED'
  | 'BUDGET'
  | 'NO_TESTS';

/** What a non-terminal run is waiting for, in operator terms. */
export interface WorkflowWaiting {
  kind:
    | 'QUEUED'
    | 'APPROVAL'
    | 'AI_REVIEW'
    | 'ESCALATED'
    | 'RETRY_WAIT'
    | 'STEP_RUNNING'
    | 'STALLED'
    | 'PAUSED'
    | 'NONE';
  since: string;
  reason?: string | null;
  lastStopReason?: string | null;
  retryAt?: string | null;
  budget?: { used: number; max: number } | null;
  suggestedActions: string[];
  /** For a no-tests stop: the run's baked test commands (redacted argv lists). */
  testCommands?: TestCommandEntry[];
  /** For AI_REVIEW: the gated stage under review (e.g. 'SPEC'). */
  stage?: string;
  /** For AI_REVIEW: the current review round (1-based). */
  round?: number;
  /** For AI_REVIEW: the effective revision cap the loop escalates at. */
  maxRounds?: number;
  /** For ESCALATED: known escalation reason code when available. */
  escalationReason?: EscalationReason | (string & {}) | null;
  /** For ESCALATED: open BLOCKER findings in the latest AI review of the stage. */
  openBlockers?: number;
  /** For ESCALATED with REVIEWER_FAILED: the reviewer error's code. */
  errorCode?: string | null;
  /** For ESCALATED with REVIEWER_FAILED: the reviewer error's redacted, capped message. */
  errorMessage?: string | null;
  /** For ESCALATED with REVIEWER_FAILED: the provider's own message
   * (redacted, capped at 240 chars by the gateway), when it sent one. */
  providerMessage?: string | null;
  /** For ESCALATED in the fix loop: redacted test failures, CODE diffs, and suggested actions. */
  fixDiagnostics?: FixDiagnostics | null;
  /** For ENV_FAILURE: missing Python modules detected in the sandbox interpreter. */
  missingModules?: string[];
  /** For ENV_FAILURE: resolved sandbox Python interpreter path. */
  interpreter?: string | null;
  /** For ENV_FAILURE: where the interpreter came from (sandboxPython, backend, PATH). */
  interpreterSource?: string | null;
  /** For PROVIDER_UNREACHABLE: unreachable model provider host:port. */
  hostPort?: string | null;
  /** For CI_ESCALATED: structured CI failure report with bounded redacted logs. */
  ciReport?: CiReportView | null;
  /** Structured operator handoff report when the fix loop escalates. */
  handoffReport?: HandoffReport | null;
  /** Structured per-attempt fix history. */
  fixAttempts?: FixAttemptEntry[];
  /** Live fix-loop progress metrics. */
  fixProgress?: FixProgress | null;
}

export interface FixAttemptEntry {
  attempt: number;
  timestamp?: string | null;
  model?: string | null;
  outcome: string;
  failed_count_before?: number;
  failed_count_after?: number;
  delta?: number;
  error_signature?: string;
  rollback_note?: string | null;
  analysis_summary?: string | null;
  failed_tests?: string[];
}

export interface HandoffReportTimelineItem {
  attempt: number;
  timestamp?: string | null;
  model?: string | null;
  outcome: string;
  failedBefore: number;
  failedAfter: number;
  delta: number;
  errorSignature: string;
  rollbackNote?: string | null;
  analysisSummary?: string | null;
}

export interface HandoffReport {
  statusSummary: string;
  attemptsTimeline: HandoffReportTimelineItem[];
  rootCauseHypothesis: string;
  confidence: 'high' | 'medium' | 'low' | string;
  topFiles: string[];
  suggestedNextSteps: string[];
  markdown: string;
}

export interface FixProgress {
  used: number;
  baseBudget: number;
  hardCap: number;
  extraBudget: number;
  effectiveMax: number;
  lastOutcome?: string | null;
  stalledCount: number;
  flakyRerunsUsed: number;
  triageClass?: string | null;
}

export interface CiFailedJob {
  id: string;
  name: string;
  stage?: string;
  status?: string;
  url?: string;
  failureReason?: string;
  logTail?: string;
}

export interface CiReportView {
  commitSha: string;
  pipelineUrl: string;
  classification: 'CODE' | 'INFRA' | 'FLAKY' | 'ENV' | 'CONFIG' | 'UNKNOWN' | string;
  classificationReason?: string;
  evidence: string[];
  logsUnavailable?: boolean;
  checks?: { name?: string; status?: string; conclusion?: string }[];
  failedJobs?: CiFailedJob[];
}

export interface CiHistoryEntry extends CiReportView {
  timestamp?: string;
  suggestedActions?: string[];
}

export interface SandboxDiagnostics {
  projectId: string;
  interpreter: string;
  interpreterSource: string;
  pythonVersion: string;
  pathPython: string;
  modules: Record<string, boolean>;
  warnings: string[];
  platform: string;
}

export interface FixTestFailure {
  command: string;
  exitCode: number | null;
  outputTail: string;
}

export interface FixCodeDiff {
  fromVersion: string;
  toVersion: string;
  summary: string;
  diff: string;
}

export interface FixDiagnostics {
  testFailures: FixTestFailure[];
  codeDiffs: FixCodeDiff[];
  suggestedActions: string[];
}

/** One finding of an AI artifact review (GET /runs/{id}/reviews). */
export interface ReviewFinding {
  id: string;
  severity: 'BLOCKER' | 'MAJOR' | 'MINOR' | 'NIT';
  category: string;
  location: string;
  problem: string;
  requiredChange: string;
  status: 'NEW' | 'STILL_OPEN' | 'RESOLVED' | 'WAIVED';
  source: 'ai' | 'mechanical';
  waiverReason?: string | null;
}

/** One AI review round of a gated stage. */
export interface ReviewRound {
  round: number;
  verdict: 'APPROVE' | 'REQUEST_CHANGES';
  reviewArtifactId: string;
  reviewedArtifactId?: string | null;
  reviewedArtifactVersion?: string | null;
  counts: { BLOCKER: number; MAJOR: number; MINOR: number; NIT: number };
  summary?: string | null;
  findings: ReviewFinding[];
}

/** One gated stage's AI review rounds. */
export interface ReviewStage {
  stage: string;
  stepId: string;
  rounds: ReviewRound[];
}

/** GET /runs/{id}/reviews — the AI review history of a run, per stage. */
export interface RunReviews {
  runId: string;
  stages: ReviewStage[];
}

/** The background drive's own state for a run (kept in backend RAM). */
export interface WorkflowDriver {
  alive: boolean;
  lastTickAt?: string | null;
  lastStopReason?: string | null;
}

/** GET /runs/{id}/diagnostics — the operator's one-shot answer. */
export interface RunDiagnostics {
  runId: string;
  taskId: string;
  projectId: string;
  stage: string;
  stageKind: string;
  status: WorkflowStatus;
  waiting: WorkflowWaiting;
  inFlight?: { token: string; ageSeconds: number } | null;
  retryAt?: string | null;
  fixBudget: { used: number; max: number };
  revisions: Record<string, number>;
  lastEvents: { type: string; message: string; at: string; metadata: Record<string, unknown> }[];
  lastError?: {
    code: string;
    message: string;
    category: string;
    retryable: boolean;
    at: string;
    details?: Record<string, unknown> | null;
  } | null;
  driver: WorkflowDriver;
  suggestedActions: string[];
}

/** Local workspace of a run: how the project's folder was used. */
export interface WorkflowWorkspace {
  /** Effective mode for this run: 'direct' or 'worktree'. */
  mode: string;
  /** Mode configured on the project: 'direct' | 'worktree' | 'auto'. */
  configuredMode: string;
  /** The folder the run worked in (the project folder, or its worktree). */
  folderPath: string;
  /** Repository-relative paths the run wrote (direct mode: the journal's files). */
  filesWritten: string[];
  /** Undo-journal state: active | reverted | kept | conflict; null outside direct mode. */
  journalState: string | null;
  /** Direct-mode files a revert skipped because the user edited them. */
  conflicts?: string[];
  keepChangesOnFailure: boolean;
}

export interface RunReport {
  version: number;
  runId: string;
  taskId: string;
  projectId: string;
  status: WorkflowStatus;
  blockedReason?: string | null;
  generatedAt: string;
  finishedAt?: string | null;
  what: {
    requestedWork: string;
    completedWork: string[];
    missingWork: string[];
    finalStatus: string;
  };
  why: string;
  how: {
    stepsExecuted: number;
    changedFiles: string[];
    reviewResults: { stage?: string; round?: number; verdict?: string }[];
    verification: { check: string; outcome: string }[];
  };
  risk: {
    remainingRisks: string;
    securityImpact: string;
    blastRadius: string;
    rollback: string;
    requiredOperatorActions: string;
  };
}

export interface TestProgress {
  commandIndex: number;
  commandTotal: number;
  elapsedSeconds: number;
  timeoutSeconds: number;
  tail?: string;
}

export interface TestSelectionInfo {
  mode: 'scoped' | 'full' | string;
  reasons: string[];
  selectedFiles: string[];
  scopedWithoutFull?: boolean;
  warnings?: string[];
}

export interface Workflow {
  id: string;
  taskId: string;
  title: string;
  projectId: string;
  type: WorkflowType;
  status: WorkflowStatus;
  blockedReason?: string | null;
  report?: RunReport | null;
  error?: WorkflowError | null;
  /** Split lineage for auto-split tasks: set on each part's run. */
  parentTaskId?: string | null;
  splitIndex?: number | null;
  splitTotal?: number | null;
  /** Set when auto-split was attempted but decomposition failed (run proceeds whole). */
  splitError?: string | null;
  /** "complex" when the run's oversized requirement auto-upgraded every agent to the shared model. */
  modelTier?: string | null;
  /** Approval steps (spec/plan/task) this task asked to skip at creation. */
  skippedApprovals?: string[];
  currentActivity?: WorkflowCurrentActivity | null;
  waiting?: WorkflowWaiting;
  testProgress?: TestProgress;
  testSelection?: TestSelectionInfo;
  ciHistory?: CiHistoryEntry[];
  /** Set only while the run waits for a drive slot (see GET /queue). */
  queue?: QueueEntry | null;
  driver?: WorkflowDriver;
  /** Local workspace block; null when the project has no local folder. */
  workspace?: WorkflowWorkspace | null;
  steps: WorkflowStep[];
  startedAt: string;
  updatedAt: string;
  branchName?: string | null;
  targetBranch?: string | null;
  lastPushedCommitSha?: string | null;
  ciVerifiedCommitSha?: string | null;
  integrationSteps?: Record<string, string>;
  teamsReportStatus?: string | null;
  changeRequestUrl?: string | null;
  excludedFiles?: string[];
  artifacts?: WorkflowArtifact[];
  fixProgress?: FixProgress | null;
  fixAttempts?: FixAttemptEntry[];
  handoffReport?: HandoffReport | null;
}
