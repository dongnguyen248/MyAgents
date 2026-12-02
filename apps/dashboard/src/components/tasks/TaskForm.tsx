import { useEffect, useRef, useState, type FormEvent } from 'react';
import { batchInputs, batchLines, slugOf, type BatchDefaults } from '../../lib/batchTasks';
import {
  createBranchLoader,
  isBranchSelectionValid,
  type BranchLoadState,
} from '../../lib/taskBranchSelection';
import { api } from '../../services/api';
import type { Project } from '../../types/project';
import type { StartRunInput, TaskPriority, WorkflowType } from '../../types/task';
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

function TargetBranchField({
  branchState,
  onBranch,
}: {
  branchState: BranchLoadState;
  onBranch: (value: string) => void;
}) {
  const { loading, summary, error, targetBranch } = branchState;
  if (error) {
    return (
      <label className="field">
        <span>Target branch</span>
        <input type="text" value="Unavailable" disabled title={error} />
      </label>
    );
  }
  if (summary && !summary.isGitRepo) {
    return (
      <label className="field">
        <span>Target branch</span>
        <input type="text" value="No Git repository" disabled />
      </label>
    );
  }
  const branches = summary?.branches ?? [];
  const placeholder = loading ? 'Loading branches…' : 'Select branch…';
  return (
    <label className="field">
      <span>Target branch</span>
      <select
        value={targetBranch}
        onChange={(e) => onBranch(e.target.value)}
        disabled={loading || branches.length === 0}
        required={Boolean(summary?.isGitRepo && branches.length > 0)}
      >
        {!targetBranch && <option value="">{placeholder}</option>}
        {branches.map((branch) => (
          <option key={branch} value={branch}>
            {branch}
          </option>
        ))}
      </select>
    </label>
  );
}

function useProjectBranches(projectId: string) {
  const [branchState, setBranchState] = useState<BranchLoadState>({
    loading: false,
    targetBranch: '',
  });
  const loaderRef = useRef<((id: string) => Promise<void>) | null>(null);
  if (!loaderRef.current) {
    loaderRef.current = createBranchLoader((id) => api.listProjectBranches(id), setBranchState);
  }
  useEffect(() => {
    void loaderRef.current?.(projectId);
  }, [projectId]);
  const setTargetBranch = (targetBranch: string) =>
    setBranchState((prev) => ({ ...prev, targetBranch }));
  return { branchState, setTargetBranch };
}

function canSubmit(
  projectId: string,
  batch: boolean,
  text: string,
  single: StartRunInput,
  branchState: BranchLoadState,
): boolean {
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
export function TaskForm({ projects, onCreate, onCancel }: Props) {
  const [projectId, setProjectId] = useState(projects[0]?.id ?? '');
  const [title, setTitle] = useState('');
  const [taskId, setTaskId] = useState('');
  const [idTouched, setIdTouched] = useState(false);
  const [requirement, setRequirement] = useState('');
  const [batch, setBatch] = useState(false);
  const [batchText, setBatchText] = useState('');
  const [priority, setPriority] = useState<TaskPriority>('MEDIUM');
  const [workflowType, setWorkflowType] = useState<WorkflowType>('feature-development');
  const [skip, setSkip] = useState<Record<string, boolean>>({});
  const [error, setError] = useState<string | undefined>();
  const [submitting, setSubmitting] = useState(false);
  const { branchState, setTargetBranch } = useProjectBranches(projectId);

  const changeTitle = (value: string) => {
    setTitle(value);
    if (!idTouched) {
      setTaskId(slugify(value));
    }
  };
  const defaults: BatchDefaults = {
    projectId,
    priority,
    workflowType,
    ...(branchState.targetBranch ? { targetBranch: branchState.targetBranch } : {}),
    skipApprovals: GATES.filter(([gate]) => skip[gate]).map(([gate]) => gate),
  };
  const single: StartRunInput = {
    ...defaults,
    taskId: taskId.trim(),
    title: title.trim() || undefined,
    requirement,
  };
  const planned = plannedInputs(batch, batchText, defaults, single);
  const ready = canSubmit(projectId, batch, batchText, single, branchState);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(undefined);
    setSubmitting(true);
    try {
      await onCreate(planned);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to create task');
      setSubmitting(false);
    }
  };

  return (
    <Card title="New task">
      <form className="form" onSubmit={submit}>
        <div className="form-grid">
          <ProjectPicker projects={projects} projectId={projectId} onProject={setProjectId} />
          <TargetBranchField branchState={branchState} onBranch={setTargetBranch} />
          <PriorityField priority={priority} onPriority={setPriority} />
          <WorkflowField workflowType={workflowType} onWorkflow={setWorkflowType} />
        </div>
        <BatchToggle on={batch} onToggle={setBatch} />
        {batch ? (
          <BatchField text={batchText} onChange={setBatchText} />
        ) : (
          <>
            <TitleFields
              title={title}
              taskId={taskId}
              onTitle={changeTitle}
              onTaskId={(value) => {
                setTaskId(value);
                setIdTouched(true);
              }}
            />
            <SingleRequirement value={requirement} onChange={setRequirement} />
          </>
        )}
        <SkipApprovals skip={skip} onToggle={(gate, on) => setSkip({ ...skip, [gate]: on })} />
        {batch && (
          <p className="note">
            {planned.length} task(s) register together; they start as drive slots free up.
          </p>
        )}
        {error && (
          <p className="alert" role="alert">
            {error}
          </p>
        )}
        <div className="filters">
          <button type="submit" className="btn btn-primary" disabled={submitting || !ready}>
            {submitLabel(submitting, batch, planned.length)}
          </button>
          <button type="button" className="btn" onClick={onCancel} disabled={submitting}>
            Cancel
          </button>
        </div>
      </form>
    </Card>
  );
}
