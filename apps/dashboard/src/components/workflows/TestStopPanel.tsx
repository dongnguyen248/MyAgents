import { useState } from 'react';
import {
  replaceTestCommands,
  resumeEscalation,
  retestEscalation,
  skipTests,
} from '../../features/workflow-monitoring';
import { escalationReasonError } from '../../lib/approvalSettings';
import { parseTestCommands, testCommandError } from '../../lib/testCommands';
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
import type { Workflow } from '../../types/workflow';
import { Card } from '../common/Layout';

interface Props {
  workflow: Workflow;
  onChanged: () => void;
  onCancel: () => void;
  cancelBusy: boolean;
}

function useTestStopForm(workflow: Workflow): FormState {
  const initial = (workflow.waiting?.testCommands ?? []).map((argv) => argv.join(' ')).join('\n');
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
        <small>One command per line, space-separated; no absolute paths or &apos;..&apos;.</small>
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
      <p>
        Missing modules: <code>{modules.join(', ')}</code>
      </p>
      <button type="button" className="btn" onClick={copyInstall}>
        {copied ? 'Copied install command' : 'Copy install command'}
      </button>
    </div>
  );
}

function EnvDiagnostics({ workflow }: { workflow: Workflow }) {
  const w = workflow.waiting;
  const modules = w?.missingModules ?? [];
  if (!w || (!modules.length && !w.interpreter && !w.hostPort)) {
    return null;
  }
  return (
    <div className="panel-section">
      {w.interpreter ? (
        <p>
          Interpreter: <code>{w.interpreter}</code>
        </p>
      ) : null}
      {w.hostPort ? (
        <p>
          Provider endpoint: <code>{w.hostPort}</code>
        </p>
      ) : null}
      {modules.length > 0 ? <MissingModulesNotice modules={modules} /> : null}
    </div>
  );
}

export function TestStopPanel({ workflow, onChanged, onCancel, cancelBusy }: Props) {
  const form = useTestStopForm(workflow);
  const view = testStopViewModel(workflow);
  const params: ActParams = { form, workflowId: workflow.id, onChanged, gateway: defaultGateway };
  return (
    <Card title={view.title}>
      {workflow.waiting?.reason ? <p>{workflow.waiting.reason}</p> : null}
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
