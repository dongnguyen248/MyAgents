import type {
  DeliveryMode,
  StartRunInput,
  TaskPriority,
  WorkflowProfile,
  WorkflowType,
} from '../types/task';

/** Everything a batch shares; only the requirement differs per line. */
export interface BatchDefaults {
  projectId: string;
  priority: TaskPriority;
  workflowType: WorkflowType;
  workflowProfile?: WorkflowProfile;
  deliveryMode?: DeliveryMode;
  targetBranch?: string;
  skipApprovals: string[];
}

const SLUG = /[^a-z0-9]+/g;
const MAX_ID = 60;
/** Task titles are capped so a pasted paragraph does not become the title. */
const MAX_TITLE = 120;
const TRIM_TITLE = 117;

/** Task id for one requirement line: lowercase, dashes, no edges. */
export function slugOf(line: string): string {
  return line
    .toLowerCase()
    .trim()
    .replace(SLUG, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, MAX_ID);
}

/** Non-empty requirement lines, trimmed, in the order the operator typed them. */
export function batchLines(text: string): string[] {
  return text
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
}

/**
 * One run input per requirement line, with unique task ids: two lines
 * that slug the same get `-2`, `-3`, … so a batch never fails on a
 * duplicate id. Blank lines are ignored, so pasting a list with gaps
 * registers exactly the tasks the operator can see.
 */
export function batchInputs(text: string, defaults: BatchDefaults): StartRunInput[] {
  const taken = new Set<string>();
  return batchLines(text).map((line, index) => {
    const base = slugOf(line) || `task-${index + 1}`;
    let id = base;
    for (let n = 2; taken.has(id); n += 1) {
      id = `${base}-${n}`;
    }
    taken.add(id);
    return {
      ...defaults,
      skipApprovals: [...defaults.skipApprovals],
      taskId: id,
      title: line.length > MAX_TITLE ? `${line.slice(0, TRIM_TITLE)}…` : line,
      requirement: line,
    };
  });
}
