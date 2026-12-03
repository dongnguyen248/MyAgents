import { useState } from 'react';
import {
  fetchSandboxDiagnostics,
  replaceTestCommands,
  resumeEscalation,
  retestEscalation,
  skipTests,
} from '../../features/workflow-monitoring';
import { escalationReasonError } from '../../lib/approvalSettings';
import { formatTestCommands, parseTestCommands, testCommandError } from '../../lib/testCommands';
import {
  runReplace,
  runRetest,
  runSkip,
  testStopViewModel,
  type TestStopAction,
  type TestStopActParams as ActParams,
  type TestStopFormState as FormState,
  type TestStopGateway,
  type TestStopViewModel,
} from '../../lib/testStopActions';
import type { SandboxDiagnostics, Workflow } from '../../types/workflow';
import { Card } from '../common/Layout';

interface Props {
  workflow: Workflow;
  onChanged: () => void;
  onCancel: () => void;
  cancelBusy: boolean;
}

function useTestStopForm(workflow: Workflow): FormState {
  const initial = formatTestCommands(workflow.waiting?.testCommands);
  const [reason, setReason] = useState('');
  const [commandsText, setCommandsText] = useState(initial);
  const [error, setError] = useState<string | undefined>();
  const [busy, setBusy] = useState<TestStopAction | undefined>();
  return {
    reason,
    commandsText,
    error,
    busy,
    setReason,
    setCommandsText,
    setError,
    setBusy,
  };
}

function TestStopFields({ form, view }: { form: FormState; view: TestStopViewModel }) {
  return (
    <div className="form-grid">
      <label className="field">
        <span>{view.reasonLabel}</span>
        <input
          value={form.reason}
          onChange={(e) => form.setReason(e.target.value)}
          placeholder={view.reasonPlaceholder}
          maxLength={500}
        />
      </label>
      <label className="field">
        <span>Test commands (for Replace)</span>
        <textarea
          value={form.commandsText}
          onChange={(e) => form.setCommandsText(e.target.value)}
          rows={3}
        />
        <small>
          One command per line, space-separated; optional [900s] timeout prefix; no absolute paths or &apos;..&apos;.
        </small>
      </label>
    </div>
  );
}

interface ButtonsProps {
  form: FormState;
  envFailure: boolean;
  cancelBusy: boolean;
  onSkip: (scope: 'item' | 'run') => void;
  onRetest: () => void;
  onReplace: () => void;
  onCancel: () => void;
}

function SkipButtons({
  disabled,
  busy,
  onSkip,
}: {
  disabled: boolean;
  busy: TestStopAction | undefined;
  onSkip: (scope: 'item' | 'run') => void;
}) {
  return (
    <>
      <button
        type="button"
        className="btn btn-primary"
        onClick={() => onSkip('item')}
        disabled={disabled}
      >
        {busy === 'skip-item' ? 'Skipping…' : 'Skip tests for this item'}
      </button>
      <button type="button" className="btn" onClick={() => onSkip('run')} disabled={disabled}>
        {busy === 'skip-run' ? 'Skipping…' : 'Skip tests for the rest of this run'}
      </button>
    </>
  );
}

function EnvRetestButtons({
  disabled,
  busy,
  onRetest,
}: {
  disabled: boolean;
  busy: TestStopAction | undefined;
  onRetest: () => void;
}) {
  return (
    <>
      <button type="button" className="btn btn-primary" onClick={onRetest} disabled={disabled}>
        {busy === 'retest' ? 'Retesting…' : 'Retest'}
      </button>
      <button type="button" className="btn" disabled title="Fix the environment, then use Retest">
        Resume with a fresh budget
      </button>
    </>
  );
}

function TestStopButtons({
  form,
  envFailure,
  cancelBusy,
  onSkip,
  onRetest,
  onReplace,
  onCancel,
}: ButtonsProps) {
  const disabled = form.busy !== undefined || cancelBusy;
  return (
    <div className="filters">
      {envFailure ? (
        <EnvRetestButtons disabled={disabled} busy={form.busy} onRetest={onRetest} />
      ) : (
        <SkipButtons disabled={disabled} busy={form.busy} onSkip={onSkip} />
      )}
      <button type="button" className="btn" onClick={onReplace} disabled={disabled}>
        {form.busy === 'replace' ? 'Replacing…' : 'Replace test command'}
      </button>
      <button type="button" className="btn" onClick={onCancel} disabled={disabled}>
        {cancelBusy ? 'Cancelling…' : 'Cancel run'}
      </button>
    </div>
  );
}

const INSTALL_COMMAND = 'pip install -e ".[dev,api,mariadb]" -c requirements.lock';

const defaultGateway: TestStopGateway = {
  skipTests,
  resumeEscalation,
  retestEscalation,
  replaceTestCommands,
  validateReason: escalationReasonError,
  parseCommands: parseTestCommands,
  validateCommands: testCommandError,
};

function MissingModulesNotice({ modules }: { modules: string[] }) {
  const [copied, setCopied] = useState(false);
  const copyInstall = () => {
    void navigator.clipboard?.writeText(INSTALL_COMMAND);
    setCopied(true);
  };
  return (
    <div>
      <p>Missing modules:</p>
      <div className="filters" data-testid="missing-modules-chips">
        {modules.map((mod) => (
          <span key={mod} className="badge badge-warn">
            {mod}
          </span>
        ))}
      </div>
      <p>
        <code>{INSTALL_COMMAND}</code>
      </p>
      <button type="button" className="btn" onClick={copyInstall}>
        {copied ? 'Copied install command' : 'Copy install command'}
      </button>
    </div>
  );
}

function DiagnosticsModuleChips({ modules }: { modules: Record<string, boolean> }) {
  return (
    <div className="filters">
      {Object.entries(modules).map(([mod, ok]) => (
        <span key={mod} className={ok ? 'badge badge-ok' : 'badge badge-warn'}>
          {mod}: {ok ? 'ok' : 'missing'}
        </span>
      ))}
    </div>
  );
}

interface LiveDiagProps {
  diag: SandboxDiagnostics | undefined;
  diagError: string | undefined;
}

function LiveDiagnosticsResult({ diag, diagError }: LiveDiagProps) {
  if (diagError) {
    return (
      <p className="alert" role="alert">
        {diagError}
      </p>
    );
  }
  if (!diag) {
    return null;
  }
  return (
    <div data-testid="sandbox-diagnostics-result">
      <p>
        Live probe: <code>{diag.interpreter}</code> ({diag.interpreterSource}) — Python{' '}
        <code>{diag.pythonVersion || 'unknown'}</code>
      </p>
      <DiagnosticsModuleChips modules={diag.modules} />
      {diag.warnings.map((warn, idx) => (
        <p key={idx} className="alert">
          {warn}
        </p>
      ))}
    </div>
  );
}

function EnvDiagnosticsMeta({ workflow }: { workflow: Workflow }) {
  const w = workflow.waiting;
  const modules = w?.missingModules ?? [];
  return (
    <>
      {w?.interpreter ? (
        <p>
          Interpreter: <code>{w.interpreter}</code>{' '}
          {w.interpreterSource ? <span className="badge">{w.interpreterSource}</span> : null}
        </p>
      ) : null}
      {w?.hostPort ? (
        <p>
          Provider endpoint: <code>{w.hostPort}</code>
        </p>
      ) : null}
      {modules.length > 0 ? <MissingModulesNotice modules={modules} /> : null}
    </>
  );
}

function RawOutputDetails({ reason }: { reason: string | null | undefined }) {
  if (!reason) {
    return null;
  }
  return (
    <details>
      <summary>Raw output</summary>
      <pre style={{ maxHeight: '14rem', overflow: 'auto', fontFamily: 'monospace' }}>{reason}</pre>
    </details>
  );
}

function useSandboxDiagnostics(projectId: string) {
  const [diag, setDiag] = useState<SandboxDiagnostics | undefined>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | undefined>();
  const run = async () => {
    setBusy(true);
    setError(undefined);
    try {
      setDiag(await fetchSandboxDiagnostics(projectId));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Diagnostics failed');
    } finally {
      setBusy(false);
    }
  };
  return { diag, busy, error, run };
}

function EnvDiagnostics({ workflow }: { workflow: Workflow }) {
  const w = workflow.waiting;
  const probe = useSandboxDiagnostics(workflow.projectId);
  if (!w || (!w.missingModules?.length && !w.interpreter && !w.hostPort && !w.reason)) {
    return null;
  }
  return (
    <div className="panel-section" data-testid="env-diagnostics-card">
      <EnvDiagnosticsMeta workflow={workflow} />
      <div>
        <button
          type="button"
          className="btn"
          onClick={() => void probe.run()}
          disabled={probe.busy}
        >
          {probe.busy ? 'Running diagnostics…' : 'Run diagnostics'}
        </button>
      </div>
      <LiveDiagnosticsResult diag={probe.diag} diagError={probe.error} />
      <RawOutputDetails reason={w.reason} />
    </div>
  );
}

export function TestStopPanel({ workflow, onChanged, onCancel, cancelBusy }: Props) {
  const form = useTestStopForm(workflow);
  const view = testStopViewModel(workflow);
  const params: ActParams = { form, workflowId: workflow.id, onChanged, gateway: defaultGateway };
  return (
    <Card title={view.title}>
      <p>{view.bodyCopy}</p>
      <EnvDiagnostics workflow={workflow} />
      <TestStopFields form={form} view={view} />
      {form.error && (
        <p className="alert" role="alert">
          {form.error}
        </p>
      )}
      <TestStopButtons
        form={form}
        envFailure={view.envFailure}
        cancelBusy={cancelBusy}
        onSkip={(scope) => void runSkip(params, scope)}
        onRetest={() => void runRetest(params)}
        onReplace={() => void runReplace(params)}
        onCancel={onCancel}
      />
    </Card>
  );
}
