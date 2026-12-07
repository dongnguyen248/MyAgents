import type { DeliveryMode, WorkflowProfile, WorkflowType } from '../types/task';

export const WORKFLOW_PROFILE_FULL: WorkflowProfile = 'full';
export const WORKFLOW_PROFILE_QUICK: WorkflowProfile = 'quick';
export const WORKFLOW_PROFILE_QUICK_REVIEW: WorkflowProfile = 'quick-review';

export const DELIVERY_MODE_PULL_REQUEST: DeliveryMode = 'pull-request';
export const DELIVERY_MODE_MERGE_TARGET: DeliveryMode = 'merge-target';
export const DELIVERY_MODE_DIRECT_PUSH: DeliveryMode = 'direct-push';

export const WORKFLOW_TYPE_DEFAULT_PROFILE: Record<WorkflowType, WorkflowProfile> = {
  'bug-fix': WORKFLOW_PROFILE_QUICK,
  refactoring: WORKFLOW_PROFILE_QUICK_REVIEW,
  'feature-development': WORKFLOW_PROFILE_FULL,
};

export const WORKFLOW_PROFILE_OPTIONS: ReadonlyArray<{ value: WorkflowProfile; label: string }> = [
  { value: WORKFLOW_PROFILE_QUICK, label: 'Quick (Implement → Test → Deliver)' },
  { value: WORKFLOW_PROFILE_QUICK_REVIEW, label: 'Quick + Review (Implement → Test → Review)' },
  { value: WORKFLOW_PROFILE_FULL, label: 'Full (Spec → Plan → Task → Implement → Review → Test)' },
];

export const DELIVERY_MODE_OPTIONS: ReadonlyArray<{ value: DeliveryMode; label: string }> = [
  { value: DELIVERY_MODE_PULL_REQUEST, label: 'Pull Request (feature branch + PR/MR)' },
  { value: DELIVERY_MODE_MERGE_TARGET, label: 'Merge Target (feature branch → CI → merge)' },
  { value: DELIVERY_MODE_DIRECT_PUSH, label: 'Direct Push (commit & push on target branch)' },
];
