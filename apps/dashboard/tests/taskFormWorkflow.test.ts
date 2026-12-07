import assert from 'node:assert/strict';
import test from 'node:test';
import {
  DELIVERY_MODE_DIRECT_PUSH,
  DELIVERY_MODE_OPTIONS,
  WORKFLOW_PROFILE_FULL,
  WORKFLOW_PROFILE_QUICK,
  WORKFLOW_PROFILE_QUICK_REVIEW,
  WORKFLOW_TYPE_DEFAULT_PROFILE,
} from '../src/constants/workflow';
import { batchInputs } from '../src/lib/batchTasks';

test('maps workflowType to the expected default workflowProfile', () => {
  assert.equal(WORKFLOW_TYPE_DEFAULT_PROFILE['bug-fix'], WORKFLOW_PROFILE_QUICK);
  assert.equal(WORKFLOW_TYPE_DEFAULT_PROFILE.refactoring, WORKFLOW_PROFILE_QUICK_REVIEW);
  assert.equal(WORKFLOW_TYPE_DEFAULT_PROFILE['feature-development'], WORKFLOW_PROFILE_FULL);
});

test('propagates workflowProfile and deliveryMode into batchInputs', () => {
  const items = batchInputs('Fix null check\nTrim whitespace', {
    projectId: 'proj-1',
    priority: 'HIGH',
    workflowType: 'bug-fix',
    workflowProfile: WORKFLOW_PROFILE_QUICK,
    deliveryMode: DELIVERY_MODE_DIRECT_PUSH,
    targetBranch: 'main',
    skipApprovals: [],
  });
  assert.equal(items.length, 2);
  assert.equal(items[0].workflowProfile, WORKFLOW_PROFILE_QUICK);
  assert.equal(items[0].deliveryMode, DELIVERY_MODE_DIRECT_PUSH);
  assert.equal(items[1].targetBranch, 'main');
});

test('exposes distinct canonical delivery modes', () => {
  const values = new Set(DELIVERY_MODE_OPTIONS.map((opt) => opt.value));
  assert.equal(values.size, DELIVERY_MODE_OPTIONS.length);
});
