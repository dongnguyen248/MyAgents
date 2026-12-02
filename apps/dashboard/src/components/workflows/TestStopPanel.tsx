import { useState } from 'react';
import {
  replaceTestCommands,
  resumeEscalation,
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
        <button type="button" className="btn btn-primary" onClick={onRetest} disabled={disabled}>
          {form.busy === 'retest' ? 'Retesting…' : 'Retest / Resume'}
        </button>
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

const defaultGateway: TestStopGateway = {
  skipTests,
  resumeEscalation,
  replaceTestCommands,
  validateReason: escalationReasonError,
  parseCommands: parseTestCommands,
  validateCommands: testCommandError,
};

export function TestStopPanel({ workflow, onChanged, onCancel, cancelBusy }: Props) {
  const form = useTestStopForm(workflow);
  const view = testStopViewModel(workflow);
  const params: ActParams = { form, workflowId: workflow.id, onChanged, gateway: defaultGateway };
  return (
    <Card title={view.title}>
      {workflow.waiting?.reason ? <p>{workflow.waiting.reason}</p> : null}
      <p>{view.bodyCopy}</p>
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
