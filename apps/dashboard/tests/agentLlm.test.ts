import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  assignedProfileId,
  conversationalTimeoutWarning,
  isToolCallingAgent,
  profileAssignmentError,
  profileSummary,
  sharedSummary,
} from '../src/lib/agentLlm.ts';

const profile = { provider: 'custom', model: 'muse-chat', baseUrl: 'http://127.0.0.1:18610/v1' };

test('a profile summary names provider, model and endpoint', () => {
  assert.equal(profileSummary(profile), 'custom · muse-chat · http://127.0.0.1:18610/v1');
});

test('blank parts of a summary are dropped', () => {
  assert.equal(
    profileSummary({ provider: 'openai', model: 'gpt-4o', baseUrl: '' }),
    'openai · gpt-4o',
  );
});

test('the shared summary falls back when no model is chosen', () => {
  assert.equal(sharedSummary({ provider: 'scripted', model: '' }), 'scripted · no model chosen');
  assert.equal(sharedSummary(undefined), '');
});

test('an unassigned agent resolves to the empty profile id', () => {
  assert.equal(assignedProfileId({ spec: 'local-proxy' }, 'spec'), 'local-proxy');
  assert.equal(assignedProfileId({ spec: 'local-proxy' }, 'plan'), '');
});

test('tool-calling agents reject conversational profiles and low timeouts warn', () => {
  assert.equal(isToolCallingAgent('implement'), true);
  assert.equal(isToolCallingAgent('test'), true);
  assert.equal(isToolCallingAgent('fix'), true);
  assert.equal(isToolCallingAgent('spec'), false);

  assert.match(
    profileAssignmentError('implement', { promptStyle: 'conversational' }) ?? '',
    /tool/i,
  );
  assert.equal(profileAssignmentError('spec', { promptStyle: 'conversational' }), undefined);

  assert.match(conversationalTimeoutWarning('conversational', 90) ?? '', /180/);
  assert.equal(conversationalTimeoutWarning('conversational', 180), undefined);
  assert.equal(conversationalTimeoutWarning('standard', 60), undefined);
});
