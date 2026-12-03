import type { TestCommandEntry } from '../types/project';
import type { Workflow } from '../types/workflow';

export type TestStopAction = 'skip-item' | 'skip-run' | 'replace' | 'retest';

export interface TestStopViewModel {
  envFailure: boolean;
  title: string;
  bodyCopy: string;
  reasonLabel: string;
  reasonPlaceholder: string;
}

const ENV_FAILURE_COPY =
  'Tests failed due to an environment or baseline issue, so no code fix was attempted. ' +
  'Fix the environment and retest/resume, or replace the test commands below. ' +
  'Skipping tests is disabled for failed runs.';

const NO_TESTS_COPY =
  'Skipping means the run continues as if the tests had passed; no tests were collected, so ' +
  'nothing was verified by them. Skip for this item decides only the current item — the run ' +
  'stops again if a later item also collects no tests. Skip for the rest of this run records ' +
  'the decision once and applies it to every later item that collects no tests; it never ' +
  'applies to an item whose tests actually run. Every skip and its reason are recorded on the ' +
  'run and stated in the merge request.';

const TEST_TIMEOUT_COPY =
  'A test command timed out (TEST_TIMEOUT) and no code fix was attempted. ' +
  'Partial output is captured in the test report. Increase the timeout prefix ' +
  '(for example [900s] pytest -q) via Replace test commands, or Retest / Cancel.';

export function testStopViewModel(workflow: Workflow): TestStopViewModel {
  const reason = workflow.waiting?.escalationReason;
  const testTimeout = reason === 'TEST_TIMEOUT' || reason === 'COMMAND_TIMEOUT';
  const envFailure = testTimeout || reason === 'ENV_FAILURE' || reason === 'PROVIDER_UNREACHABLE';
  if (testTimeout) {
    return {
      envFailure: true,
      title: 'Test command timed out (TEST_TIMEOUT) — a decision is needed',
      bodyCopy: TEST_TIMEOUT_COPY,
      reasonLabel: 'Reason (required for retest/resume)',
      reasonPlaceholder: 'What changed in the test command or environment?',
    };
  }
  return {
    envFailure,
    title: envFailure
      ? 'Environment / baseline test failure — a decision is needed'
      : 'No tests were collected — a decision is needed',
    bodyCopy: envFailure ? ENV_FAILURE_COPY : NO_TESTS_COPY,
    reasonLabel: envFailure
      ? 'Reason (required for retest/resume)'
      : 'Reason (required for a skip, recorded with the decision)',
    reasonPlaceholder: envFailure
      ? 'What was fixed in the environment?'
      : 'Why are there no tests to run?',
  };
}

export interface TestStopFormState {
  reason: string;
  commandsText: string;
  error?: string;
  busy: TestStopAction | undefined;
  setReason: (value: string) => void;
  setCommandsText: (value: string) => void;
  setError: (error: string | undefined) => void;
  setBusy: (busy: TestStopAction | undefined) => void;
}

export interface TestStopGateway {
  skipTests: (id: string, reason: string, scope: 'item' | 'run') => Promise<unknown>;
  resumeEscalation: (id: string, reason: string) => Promise<unknown>;
  retestEscalation?: (id: string, reason: string) => Promise<unknown>;
  replaceTestCommands: (id: string, commands: TestCommandEntry[], reason?: string) => Promise<unknown>;
  validateReason: (reason: string) => string | undefined;
  parseCommands: (raw: string) => TestCommandEntry[];
  validateCommands: (commands: TestCommandEntry[]) => string | undefined;
}

export interface TestStopActParams {
  form: TestStopFormState;
  workflowId: string;
  onChanged: () => void;
  gateway: TestStopGateway;
}

export async function runSkip(params: TestStopActParams, scope: 'item' | 'run'): Promise<void> {
  const problem = params.gateway.validateReason(params.form.reason);
  if (problem) {
    params.form.setError(problem);
    return;
  }
  params.form.setError(undefined);
  params.form.setBusy(scope === 'run' ? 'skip-run' : 'skip-item');
  try {
    await params.gateway.skipTests(params.workflowId, params.form.reason.trim(), scope);
    params.onChanged();
  } catch (err) {
    params.form.setError(err instanceof Error ? err.message : 'The action failed');
  } finally {
    params.form.setBusy(undefined);
  }
}

export async function runRetest(params: TestStopActParams): Promise<void> {
  const problem = params.gateway.validateReason(params.form.reason);
  if (problem) {
    params.form.setError(problem);
    return;
  }
  params.form.setError(undefined);
  params.form.setBusy('retest');
  try {
    const retest = params.gateway.retestEscalation ?? params.gateway.resumeEscalation;
    await retest(params.workflowId, params.form.reason.trim());
    params.onChanged();
  } catch (err) {
    params.form.setError(err instanceof Error ? err.message : 'The action failed');
  } finally {
    params.form.setBusy(undefined);
  }
}

export async function runReplace(params: TestStopActParams): Promise<void> {
  const commands = params.gateway.parseCommands(params.form.commandsText);
  const problem = params.gateway.validateCommands(commands);
  if (problem) {
    params.form.setError(problem);
    return;
  }
  params.form.setError(undefined);
  params.form.setBusy('replace');
  try {
    await params.gateway.replaceTestCommands(
      params.workflowId,
      commands,
      params.form.reason.trim() || undefined,
    );
    params.onChanged();
  } catch (err) {
    params.form.setError(err instanceof Error ? err.message : 'The action failed');
  } finally {
    params.form.setBusy(undefined);
  }
}
