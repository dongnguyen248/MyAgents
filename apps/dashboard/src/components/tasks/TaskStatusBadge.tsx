import type { TaskStatus } from '../../types/task';
import { titleCase } from '../../utils/format';
import { Badge, type Tone } from '../common/Badge';

const EXACT_BADGES: Partial<Record<TaskStatus, [Tone, string]>> = {
  COMPLETED: ['ok', '✓'],
  FAILED: ['danger', '✕'],
  BLOCKED: ['danger', '⊘'],
  CANCELLED: ['muted', '⊘'],
  READY_TO_MERGE: ['warn', '◔'],
  NEW: ['neutral', '○'],
  QUEUED: ['neutral', '⋯'],
};

function describe(s: TaskStatus): [Tone, string] {
  const exact = EXACT_BADGES[s];
  if (exact) {
    return exact;
  }
  if (s.endsWith('_REJECTED')) {
    return ['danger', '✕'];
  }
  if (s.endsWith('_REVIEW')) {
    return ['warn', '◔'];
  }
  return ['info', '◐'];
}

export function TaskStatusBadge({ status }: { status: TaskStatus }) {
  const [tone, icon] = describe(status);
  return (
    <Badge tone={tone} icon={icon}>
      {titleCase(status)}
    </Badge>
  );
}
