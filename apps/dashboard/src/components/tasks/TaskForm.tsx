import { useEffect, useRef, useState, type FormEvent } from 'react';
import { batchInputs, batchLines, slugOf, type BatchDefaults } from '../../lib/batchTasks';
import {
  createBranchLoader,
  isBranchSelectionValid,
  type BranchLoadState,
} from '../../lib/taskBranchSelection';
import {
  DELIVERY_MODE_DIRECT_PUSH,
  DELIVERY_MODE_OPTIONS,
  DELIVERY_MODE_PULL_REQUEST,
  WORKFLOW_PROFILE_FULL,
  WORKFLOW_PROFILE_OPTIONS,
  WORKFLOW_TYPE_DEFAULT_PROFILE,
} from '../../constants/workflow';
import { api } from '../../services/api';
import type { Project } from '../../types/project';
import type {
  DeliveryMode,
  StartRunInput,
  TaskPriority,
  WorkflowProfile,
  WorkflowType,
} from '../../types/task';
import { Card } from '../common/Layout';

const slugify = (value: string): string => slugOf(value);

interface Props {
  projects: Project[];
  /** One entry for a single task, several for a batch. */
  onCreate: (inputs: StartRunInput[]) => Promise<void>;
  onCancel: () => void;
}

/** Batch toggle: one requirement per line instead of a single task. */
function BatchToggle({ on, onToggle }: { on: boolean; onToggle: (on: boolean) => void }) {
  return (
    <label className="check">
      <input type="checkbox" checked={on} onChange={(event) => onToggle(event.target.checked)} />
      Many tasks at once — one requirement per line, registered together
    </label>
  );
}

function BatchField({ text, onChange }: { text: string; onChange: (text: string) => void }) {
  return (
    <label className="field block">
      <span>
        Requirements — one task per line. They register together and start as slots free up.
      </span>
      <textarea
        value={text}
        onChange={(event) => onChange(event.target.value)}
        rows={6}
        placeholder={'Add a login form\nAdd a logout button\nWrite unit tests for auth'}
      />
    </label>
  );
}

function ProjectPicker({
  projects,
  projectId,
  onProject,
}: {
  projects: Project[];
  projectId: string;
  onProject: (value: string) => void;
}) {
  return (
    <label className="field">
      <span>Project</span>
      <select value={projectId} onChange={(e) => onProject(e.target.value)} required>
        {projects.map((p) => (
          <option key={p.id} value={p.id}>
            {p.name} ({p.id})
          </option>
        ))}
      </select>
    </label>
  );
}

function PriorityField({
  priority,
  onPriority,
}: {
  priority: TaskPriority;
  onPriority: (value: TaskPriority) => void;
}) {
  return (
    <label className="field">
      <span>Priority</span>
      <select value={priority} onChange={(e) => onPriority(e.target.value as TaskPriority)}>
        <option value="LOW">Low</option>
        <option value="MEDIUM">Medium</option>
        <option value="HIGH">High</option>
        <option value="CRITICAL">Critical</option>
      </select>
    </label>
  );
}

function WorkflowField({
  workflowType,
  onWorkflow,
}: {
  workflowType: WorkflowType;
  onWorkflow: (value: WorkflowType) => void;
}) {
  return (
    <label className="field">
      <span>Workflow type</span>
      <select value={workflowType} onChange={(e) => onWorkflow(e.target.value as WorkflowType)}>
        <option value="feature-development">Feature development</option>
        <option value="bug-fix">Bug fix</option>
        <option value="refactoring">Refactoring</option>
      </select>
    </label>
  );
}

function WorkflowProfileField({
  profile,
  onProfile,
}: {
  profile: WorkflowProfile;
  onProfile: (value: WorkflowProfile) => void;
}) {
  return (
    <label className="field">
      <span>Workflow profile</span>
      <select value={profile} onChange={(e) => onProfile(e.target.value as WorkflowProfile)}>
        {WORKFLOW_PROFILE_OPTIONS.map((opt) => (
          <option key={opt.value} value={opt.value}>
            {opt.label}
          </option>
        ))}
      </select>
    </label>
  );
}

function DeliveryModeField({
  mode,
  onMode,
}: {
  mode: DeliveryMode;
  onMode: (value: DeliveryMode) => void;
}) {
  return (
    <label className="field">
      <span>Delivery mode</span>
      <select value={mode} onChange={(e) => onMode(e.target.value as DeliveryMode)}>
        {DELIVERY_MODE_OPTIONS.map((opt) => (
          <option key={opt.value} value={opt.value}>
            {opt.label}
          </option>
        ))}
      </select>
    </label>
  );
}

function TitleFields({
  title,
  taskId,
  onTitle,
  onTaskId,
}: {
  title: string;
  taskId: string;
  onTitle: (value: string) => void;
  onTaskId: (value: string) => void;
}) {
  return (
    <div className="form-grid">
      <label className="field">
        <span>Title</span>
        <input
          value={title}
          onChange={(e) => onTitle(e.target.value)}
          placeholder="Build a small calculator module"
        />
      </label>
      <label className="field">
        <span>Task ID (slug)</span>
        <input value={taskId} onChange={(e) => onTaskId(e.target.value)} required placeholder="calculator-module" />
      </label>
    </div>
  );
}

const GATES = [
  ['spec', 'Spec'],
  ['plan', 'Plan'],
  ['task', 'Task breakdown'],
] as const;

function SkipApprovals({
  skip,
  onToggle,
}: {
  skip: Record<string, boolean>;
  onToggle: (gate: string, on: boolean) => void;
}) {
  return (
    <div className="field block">
      <span>
        Skip approvals — for simple tasks, run straight through these gates without waiting for
        approval
      </span>
      <div>
        {GATES.map(([gate, label]) => (
          <label className="check" key={gate}>
            <input
              type="checkbox"
              checked={Boolean(skip[gate])}
              onChange={(e) => onToggle(gate, e.target.checked)}
            />
            {label}
          </label>
        ))}
      </div>
    </div>
  );
}

/** One entry for a single task; a whole batch when batch mode is on. */
function plannedInputs(
  batch: boolean,
  text: string,
  defaults: BatchDefaults,
  single: StartRunInput,
): StartRunInput[] {
  if (batch) {
    return batchInputs(text, defaults);
  }
  return [single];
}

function ReadonlyBranchField({ value, title }: { value: string; title?: string }) {
  return (
    <label className="field">
      <span>Target branch</span>
      <input type="text" value={value} disabled title={title} />
    </label>
  );
}

interface BranchFieldProps {
  branchState: BranchLoadState;
  onBranch: (value: string) => void;
}

function BranchSelect({
  branches,
  targetBranch,
  loading,
  required,
  onBranch,
}: {
  branches: string[];
  targetBranch: string;
  loading: boolean;
  required: boolean;
  onBranch: (value: string) => void;
}) {
  return (
    <select
      value={targetBranch}
      onChange={(e) => onBranch(e.target.value)}
      disabled={loading || !branches.length}
      required={required}
    >
      {!targetBranch && <option value="">{loading ? 'Loading branches…' : 'Select branch…'}</option>}
      {branches.map((b) => (
        <option key={b} value={b}>
          {b}
        </option>
      ))}
    </select>
  );
}

function TargetBranchField({ branchState, onBranch }: BranchFieldProps) {
  const { loading, summary, error, targetBranch } = branchState;
  if (error) {
    return <ReadonlyBranchField value="Unavailable" title={error} />;
  }
  if (summary?.isGitRepo === false) {
    return <ReadonlyBranchField value="No Git repository" />;
  }
  const branches = summary?.branches ?? [];
  return (
    <label className="field">
      <span>Target branch</span>
      <BranchSelect
        branches={branches}
        targetBranch={targetBranch}
        loading={loading}
        required={Boolean(summary?.isGitRepo && branches.length)}
        onBranch={onBranch}
      />
    </label>
  );
}

function useProjectBranches(projectId: string) {
  const [branchState, setBranchState] = useState<BranchLoadState>({
    loading: false,
    targetBranch: '',
  });
  const loaderRef = useRef<((id: string) => Promise<void>) | null>(null);
  useEffect(() => {
    if (loaderRef.current == null) {
      loaderRef.current = createBranchLoader((id) => api.listProjectBranches(id), setBranchState);
    }
    void loaderRef.current(projectId);
  }, [projectId]);
  const setTargetBranch = (targetBranch: string) =>
    setBranchState((prev) => ({ ...prev, targetBranch }));
  return { branchState, setTargetBranch };
}

interface SubmitCheck {
  projectId: string;
  batch: boolean;
  text: string;
  single: StartRunInput;
  branchState: BranchLoadState;
}

function canSubmit({ projectId, batch, text, single, branchState }: SubmitCheck): boolean {
  if (!projectId || branchState.loading) {
    return false;
  }
  if (!isBranchSelectionValid(branchState.summary, branchState.targetBranch)) {
    return false;
  }
  if (batch) {
    return batchLines(text).length > 0;
  }
  return single.taskId.length > 0 && single.requirement.trim().length > 0;
}

function submitLabel(submitting: boolean, batch: boolean, count: number): string {
  if (submitting) {
    return 'Creating…';
  }
  if (batch) {
    return `Register ${count} tasks`;
  }
  return 'Create task';
}

function SingleRequirement({
  value,
  onChange,
}: {
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <label className="field block">
      <span>Requirement — what should the agents build?</span>
      <textarea
        value={value}
        onChange={(e) => onChange(e.target.value)}
        required
        rows={4}
        placeholder="Build a small calculator module with add and subtract, plus unit tests."
      />
    </label>
  );
}

/**
 * Starts a task: creates a workflow run on the chosen project with the
 * given requirement. The run then advances step by step (Workflows page)
 * and pauses for approval on the Approvals page — except at any gate
 * whose approval is skipped below.
 *
 * With "Many tasks at once" ticked every non-empty line becomes its own
 * task: they are registered in one request and the backend's queue starts
 * them as drive slots free up, oldest first.
 */
function useTaskWorkflowState(initialProject: Project | undefined) {
  const [priority, setPriority] = useState<TaskPriority>('MEDIUM');
  const [workflowType, setWorkflowType] = useState<WorkflowType>('feature-development');
  const [workflowProfile, setWorkflowProfile] = useState<WorkflowProfile>(
    initialProject?.defaultWorkflowProfile ?? WORKFLOW_PROFILE_FULL,
  );
  const [deliveryMode, setDeliveryMode] = useState<DeliveryMode>(
    initialProject?.deliveryMode ?? DELIVERY_MODE_PULL_REQUEST,
  );
  const [skip, setSkip] = useState<Record<string, boolean>>({});
  const changeWorkflowType = (nextType: WorkflowType) => {
    setWorkflowType(nextType);
    setWorkflowProfile(WORKFLOW_TYPE_DEFAULT_PROFILE[nextType]);
  };
  return {
    priority,
    setPriority,
    workflowType,
    setWorkflowType: changeWorkflowType,
    workflowProfile,
    setWorkflowProfile,
    deliveryMode,
    setDeliveryMode,
    skip,
    setSkip,
  };
}

function useTaskTextState() {
  const [title, setTitle] = useState('');
  const [taskId, setTaskId] = useState('');
  const [idTouched, setIdTouched] = useState(false);
  const [requirement, setRequirement] = useState('');
  const [batch, setBatch] = useState(false);
  const [batchText, setBatchText] = useState('');
  const changeTitle = (value: string) => {
    setTitle(value);
    if (!idTouched) {
      setTaskId(slugify(value));
    }
  };
  const changeTaskId = (value: string) => {
    setTaskId(value);
    setIdTouched(true);
  };
  return { title, changeTitle, taskId, changeTaskId, requirement, setRequirement, batch, setBatch, batchText, setBatchText };
}

function useTaskFormState(projects: Project[]) {
  const initialProject = projects[0];
  const [projectId, setProjectId] = useState(initialProject?.id ?? '');
  const text = useTaskTextState();
  const wf = useTaskWorkflowState(initialProject);
  const { branchState, setTargetBranch } = useProjectBranches(projectId);
  const changeProject = (nextId: string) => {
    setProjectId(nextId);
    const chosen = projects.find((p) => p.id === nextId);
    if (chosen) {
      wf.setDeliveryMode(chosen.deliveryMode ?? DELIVERY_MODE_PULL_REQUEST);
    }
  };
  return { projectId, setProjectId: changeProject, ...text, ...wf, branchState, setTargetBranch };
}

function TaskFormActions({
  submitting,
  ready,
  batch,
  count,
  onCancel,
}: {
  submitting: boolean;
  ready: boolean;
  batch: boolean;
  count: number;
  onCancel: () => void;
}) {
  return (
    <div className="filters">
      <button type="submit" className="btn btn-primary" disabled={submitting || !ready}>
        {submitLabel(submitting, batch, count)}
      </button>
      <button type="button" className="btn" onClick={onCancel} disabled={submitting}>
        Cancel
      </button>
    </div>
  );
}

function DirectPushNotice({ branch }: { branch: string }) {
  return (
    <p className="alert" role="note">
      Direct push enabled: verified changes will be committed and pushed directly to{' '}
      <code>{branch || 'target branch'}</code> after tests pass (no feature branch, no PR).
    </p>
  );
}

function TaskFormBody({
  projects,
  s,
  plannedCount,
  error,
}: {
  projects: Project[];
  s: ReturnType<typeof useTaskFormState>;
  plannedCount: number;
  error?: string;
}) {
  return (
    <>
      <div className="form-grid">
        <ProjectPicker projects={projects} projectId={s.projectId} onProject={s.setProjectId} />
        <TargetBranchField branchState={s.branchState} onBranch={s.setTargetBranch} />
        <PriorityField priority={s.priority} onPriority={s.setPriority} />
        <WorkflowField workflowType={s.workflowType} onWorkflow={s.setWorkflowType} />
        <WorkflowProfileField profile={s.workflowProfile} onProfile={s.setWorkflowProfile} />
        <DeliveryModeField mode={s.deliveryMode} onMode={s.setDeliveryMode} />
      </div>
      {s.deliveryMode === DELIVERY_MODE_DIRECT_PUSH && <DirectPushNotice branch={s.branchState.targetBranch} />}
      <BatchToggle on={s.batch} onToggle={s.setBatch} />
      {s.batch ? <BatchField text={s.batchText} onChange={s.setBatchText} /> : <><TitleFields title={s.title} taskId={s.taskId} onTitle={s.changeTitle} onTaskId={s.changeTaskId} /><SingleRequirement value={s.requirement} onChange={s.setRequirement} /></>}
      {s.workflowProfile === WORKFLOW_PROFILE_FULL && <SkipApprovals skip={s.skip} onToggle={(gate, on) => s.setSkip({ ...s.skip, [gate]: on })} />}
      {s.batch && <p className="note">{plannedCount} task(s) register together; they start as drive slots free up.</p>}
      {error && <p className="alert" role="alert">{error}</p>}
    </>
  );
}

export function TaskForm({ projects, onCreate, onCancel }: Props) {
  const s = useTaskFormState(projects);
  const [error, setError] = useState<string | undefined>();
  const [submitting, setSubmitting] = useState(false);
  const defaults: BatchDefaults = {
    projectId: s.projectId, priority: s.priority, workflowType: s.workflowType,
    workflowProfile: s.workflowProfile, deliveryMode: s.deliveryMode,
    ...(s.branchState.targetBranch ? { targetBranch: s.branchState.targetBranch } : {}),
    skipApprovals: s.workflowProfile === WORKFLOW_PROFILE_FULL ? GATES.filter(([g]) => s.skip[g]).map(([g]) => g) : [],
  };
  const single: StartRunInput = { ...defaults, taskId: s.taskId.trim(), title: s.title.trim() || undefined, requirement: s.requirement };
  const planned = plannedInputs(s.batch, s.batchText, defaults, single);
  const ready = canSubmit({ projectId: s.projectId, batch: s.batch, text: s.batchText, single, branchState: s.branchState });
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(undefined);
    setSubmitting(true);
    try { await onCreate(planned); } catch (err) { setError(err instanceof Error ? err.message : 'Failed to create task'); setSubmitting(false); }
  };
  return (
    <Card title="New task">
      <form className="form" onSubmit={submit}>
        <TaskFormBody projects={projects} s={s} plannedCount={planned.length} error={error} />
        <TaskFormActions submitting={submitting} ready={ready} batch={s.batch} count={planned.length} onCancel={onCancel} />
      </form>
    </Card>
  );
}
