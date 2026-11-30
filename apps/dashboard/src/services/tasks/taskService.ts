import { pickTaskWorkflow } from '../../lib/currentRun';
import type { QueueSnapshot } from '../../types/queue';
import type { StartRunInput, Task, TaskFilter } from '../../types/task';
import type { Workflow } from '../../types/workflow';
import { api } from '../api';

export const listTasks = (filter?: TaskFilter): Promise<Task[]> => api.listTasks(filter);

/** Create a task by starting its workflow run; resolves to the workflow. */
export const createTask = (input: StartRunInput): Promise<Workflow> => api.startRun(input);

/**
 * Register several tasks at once. The backend starts as many as it can
 * drive and queues the rest, which start as slots free up.
 */
export const startRunsBulk = (
  inputs: StartRunInput[],
): Promise<{ runs: Workflow[]; queue: QueueSnapshot }> => api.startRunsBulk(inputs);

/** The admission queue: driving now, waiting next. */
export const getQueue = (): Promise<QueueSnapshot> => api.getQueue();

export async function getTaskDetail(taskId: string) {
  const [task, events, workflows] = await Promise.all([api.getTask(taskId), api.listActivity({ taskId }), api.listWorkflows()]);
  // Every run of this task, in API order; the page's workflow is the
  // task's current run (named by the backend, with the shared pick
  // as fallback), and the rest form the run history (a task is one
  // row everywhere else, always reflecting its current run). For an
  // auto-split parent task, its parts are separate runs pointing
  // back via parentTaskId — they belong on the parent's page as
  // its parts. The history keeps its newest-first display sort.
  const pool = workflows.filter((w) => w.taskId === taskId || w.parentTaskId === taskId);
  const runs = [...pool].sort((a, b) => b.startedAt.localeCompare(a.startedAt));
  return { task, events, workflow: pickTaskWorkflow(pool, task?.currentRunId), runs };
}
