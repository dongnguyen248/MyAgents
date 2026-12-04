import { workflowStatusBadge } from '../../lib/workflowStatus';
import type { WorkflowStatus } from '../../types/workflow';
import { Badge } from '../common/Badge';

export function WorkflowStatusBadge({
  status,
  queuePosition,
}: {
  status: WorkflowStatus;
  queuePosition?: number | null;
}) {
  const badge = workflowStatusBadge(status);
  const label = status === 'QUEUED' && queuePosition ? `Queued #${queuePosition}` : badge.label;
  return (
    <Badge tone={badge.tone} icon={badge.icon}>
      {label}
    </Badge>
  );
}
