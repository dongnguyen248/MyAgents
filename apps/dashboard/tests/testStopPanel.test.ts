import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';
import esbuild from 'esbuild';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { escalationReasonError } from '../src/lib/approvalSettings.ts';
import {
  escalationButtonsFor,
  escalationSummaryFor,
  isEnvFailureStop,
  isTestStop,
} from '../src/lib/escalationActions.ts';
import { formatTestCommands, parseTestCommands, testCommandError } from '../src/lib/testCommands.ts';
import { testProgressSummary } from '../src/lib/testProgress.ts';
import {
  runReplace,
  runRetest,
  runSkip,
  testStopViewModel,
  type TestStopAction,
  type TestStopFormState,
  type TestStopGateway,
} from '../src/lib/testStopActions.ts';
import type { Workflow, WorkflowWaiting } from '../src/types/workflow.ts';

function makeWorkflow(waiting: WorkflowWaiting): Workflow {
  return {
    id: 'run-env-1',
    taskId: 'task-1',
    title: 'Task',
    projectId: 'vhpc',
    type: 'feature',
    status: 'ESCALATED',
    steps: [],
    startedAt: '2026-11-09T00:00:00Z',
    updatedAt: '2026-11-09T00:00:00Z',
    waiting,
  } as Workflow;
}

function makeFormState(initialReason = '', initialCommands = 'pytest -q'): TestStopFormState {
  const state: TestStopFormState = {
    reason: initialReason,
    commandsText: initialCommands,
    error: undefined,
    busy: undefined,
    setReason: (value: string) => {
      state.reason = value;
    },
    setCommandsText: (value: string) => {
      state.commandsText = value;
    },
    setError: (error: string | undefined) => {
      state.error = error;
    },
    setBusy: (busy: TestStopAction | undefined) => {
      state.busy = busy;
    },
  };
  return state;
}

async function loadEscalatedPanel(): Promise<React.ComponentType<Record<string, unknown>>> {
  const here = dirname(fileURLToPath(import.meta.url));
  const outDir = mkdtempSync(join(here, '.tmp-panel-'));
  const outfile = join(outDir, 'panel.mjs');
  try {
    await esbuild.build({
      entryPoints: [new URL('../src/components/workflows/EscalatedPanel.tsx', import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1')],
      bundle: true,
      format: 'esm',
      platform: 'node',
      packages: 'external',
      define: { 'import.meta.env': '{}' },
      outfile,
    });
    const mod = await import(pathToFileURL(outfile).href);
    return mod.EscalatedPanel;
  } finally {
    rmSync(outDir, { recursive: true, force: true });
  }
}

test('EscalatedPanel renders real ENV_FAILURE and NO_TESTS DOM differently', async () => {
  const EscalatedPanel = await loadEscalatedPanel();

  const envRun = makeWorkflow({
    kind: 'ESCALATED',
    stage: 'TEST_ESCALATED',
    since: '2026-11-09T00:00:00Z',
    escalationReason: 'ENV_FAILURE',
    reason: "Environment/baseline test failure in 'pytest -q': No module named 'fastapi'",
    suggestedActions: ['resume', 'replace_test_commands', 'cancel'],
    testCommands: [['pytest', '-q']],
  });
  const envHtml = renderToStaticMarkup(
    React.createElement(EscalatedPanel, {
      workflow: envRun,
      onChanged: () => {},
      onCancel: () => {},
      cancelBusy: false,
    }),
  );
  assert.match(envHtml, /Environment \/ baseline test failure — a decision is needed/);
  assert.match(envHtml, /No module named &#x27;fastapi&#x27;/);
  assert.match(envHtml, /data-testid="env-diagnostics-card"/);
  assert.match(envHtml, /Run diagnostics/);
  assert.match(envHtml, /<details><summary>Raw output<\/summary>/);
  assert.match(envHtml, />Retest</);
  assert.match(envHtml, /disabled="" title="Fix the environment, then use Retest">Resume with a fresh budget</);
  assert.match(envHtml, />Replace test command</);
  assert.match(envHtml, />Cancel run</);
  assert.doesNotMatch(envHtml, /Skip tests for this item/);
  assert.doesNotMatch(envHtml, /Skip tests for the rest of this run/);

  const noTestsRun = makeWorkflow({
    kind: 'ESCALATED',
    stage: 'TEST_ESCALATED',
    since: '2026-11-09T00:00:00Z',
    escalationReason: 'NO_TESTS',
    reason: 'No tests were collected',
    suggestedActions: ['skip_tests', 'replace_test_commands', 'cancel'],
    testCommands: [['pytest', '-q']],
  });
  const noTestsHtml = renderToStaticMarkup(
    React.createElement(EscalatedPanel, {
      workflow: noTestsRun,
      onChanged: () => {},
      onCancel: () => {},
      cancelBusy: false,
    }),
  );
  assert.match(noTestsHtml, /No tests were collected — a decision is needed/);
  assert.match(noTestsHtml, />Skip tests for this item</);
  assert.match(noTestsHtml, />Skip tests for the rest of this run</);
  assert.match(noTestsHtml, />Replace test command</);
  assert.doesNotMatch(noTestsHtml, /Retest \/ Resume/);

  assert.equal(isEnvFailureStop(envRun), true);
  assert.equal(isTestStop(envRun), false);
  assert.deepEqual(escalationButtonsFor(envRun.waiting), [
    'resume',
    'replace_test_commands',
    'cancel',
  ]);
  assert.equal(testStopViewModel(noTestsRun).envFailure, false);
});

test('runRetest, runReplace, and runSkip validate inputs and invoke gateway actions', async () => {
  const calls: Array<{ op: string; id: string; args: unknown }> = [];
  const gateway: TestStopGateway = {
    skipTests: async (id, reason, scope) => {
      calls.push({ op: 'skipTests', id, args: { reason, scope } });
    },
    resumeEscalation: async (id, reason) => {
      calls.push({ op: 'resumeEscalation', id, args: { reason } });
    },
    replaceTestCommands: async (id, commands, reason) => {
      calls.push({ op: 'replaceTestCommands', id, args: { commands, reason } });
    },
    validateReason: escalationReasonError,
    parseCommands: parseTestCommands,
    validateCommands: testCommandError,
  };

  let changed = 0;
  const form = makeFormState('   ', 'pytest -k unit');
  await runRetest({ form, workflowId: 'run-env-1', onChanged: () => (changed += 1), gateway });
  assert.ok(form.error);
  assert.equal(calls.length, 0);

  form.reason = 'Installed fastapi in venv';
  await runRetest({ form, workflowId: 'run-env-1', onChanged: () => (changed += 1), gateway });
  assert.equal(form.error, undefined);
  assert.equal(form.busy, undefined);
  assert.equal(changed, 1);
  assert.deepEqual(calls[0], {
    op: 'resumeEscalation',
    id: 'run-env-1',
    args: { reason: 'Installed fastapi in venv' },
  });

  await runReplace({ form, workflowId: 'run-env-1', onChanged: () => (changed += 1), gateway });
  assert.equal(changed, 2);
  assert.deepEqual(calls[1], {
    op: 'replaceTestCommands',
    id: 'run-env-1',
    args: { commands: [['pytest', '-k', 'unit']], reason: 'Installed fastapi in venv' },
  });

  await runSkip(
    { form, workflowId: 'run-env-1', onChanged: () => (changed += 1), gateway },
    'item',
  );
  assert.equal(changed, 3);
  assert.deepEqual(calls[2], {
    op: 'skipTests',
    id: 'run-env-1',
    args: { reason: 'Installed fastapi in venv', scope: 'item' },
  });
});

test('ActivityFeed caps long messages at 200 chars with a Show more button', async () => {
  const root = join(dirname(fileURLToPath(import.meta.url)), '..');
  const tmp = mkdtempSync(join(root, '.tmp-activity-'));
  try {
    const out = join(tmp, 'ActivityFeed.mjs');
    await esbuild.build({
      entryPoints: [join(root, 'src/components/activity/ActivityFeed.tsx')],
      outfile: out,
      bundle: true,
      format: 'esm',
      platform: 'node',
      external: ['react', 'react-dom', 'react-router-dom'],
    });
    const { ActivityFeed, MAX_ACTIVITY_CHARS } = await import(pathToFileURL(out).href);
    const longMsg = 'A'.repeat(MAX_ACTIVITY_CHARS + 50);
    const html = renderToStaticMarkup(
      React.createElement(ActivityFeed, {
        showTask: false,
        events: [
          {
            id: 'ev-1',
            timestamp: '2026-12-03T00:00:00Z',
            level: 'error',
            sourceLabel: 'Orchestrator',
            message: longMsg,
          },
        ],
      }),
    );
    assert.match(html, /data-testid="activity-toggle"/);
    assert.match(html, /Show more/);
    assert.ok(!html.includes(longMsg));
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
});

test('parseTestCommands and formatTestCommands support [900s] timeout prefix', () => {
  const parsed = parseTestCommands('[900s] pytest -q\nnpm test');
  assert.deepEqual(parsed, [
    { argv: ['pytest', '-q'], timeoutSeconds: 900 },
    ['npm', 'test'],
  ]);
  assert.equal(testCommandError(parsed), undefined);
  assert.equal(formatTestCommands(parsed), '[900s] pytest -q\nnpm test');

  assert.match(testCommandError(parseTestCommands('[3s] pytest -q')) ?? '', /timeoutSeconds/);
  assert.match(testCommandError(parseTestCommands('[4000s] pytest -q')) ?? '', /timeoutSeconds/);
});

test('testProgressSummary formats mm:ss timer and flags <20% remaining', () => {
  const normal = testProgressSummary({
    commandIndex: 1,
    commandTotal: 2,
    elapsedSeconds: 135,
    timeoutSeconds: 600,
  });
  assert.equal(normal.label, 'Running tests · 2:15 / 10:00 · command 1/2');
  assert.equal(normal.lowBudget, false);

  const low = testProgressSummary({
    commandIndex: 2,
    commandTotal: 2,
    elapsedSeconds: 510,
    timeoutSeconds: 600,
  });
  assert.equal(low.lowBudget, true);
});

test('escalationSummaryFor and testStopViewModel distinguish TEST_TIMEOUT, WORKFLOW_STEP_TIMEOUT, and LLM_TIMEOUT', () => {
  const testTimeoutWf = makeWorkflow({
    escalationReason: 'TEST_TIMEOUT',
    suggestedActions: ['resume', 'replace_test_commands', 'cancel'],
  });
  assert.match(escalationSummaryFor(testTimeoutWf), /TEST_TIMEOUT/);
  const vm = testStopViewModel(testTimeoutWf);
  assert.equal(vm.envFailure, true);
  assert.match(vm.title, /TEST_TIMEOUT/);

  const stepTimeoutWf = makeWorkflow({ escalationReason: 'WORKFLOW_STEP_TIMEOUT' });
  assert.match(escalationSummaryFor(stepTimeoutWf), /WORKFLOW_STEP_TIMEOUT/);

  const llmTimeoutWf = makeWorkflow({ escalationReason: 'LLM_TIMEOUT' });
  assert.match(escalationSummaryFor(llmTimeoutWf), /LLM_TIMEOUT/);
});
