import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  formatDuration,
  groupConsecutiveEvents,
  maskSensitiveData,
  toLogEntry,
  truncateDescription,
} from '../src/features/liveMap/utils/commandLogUtils.ts';
import type { Pulse } from '../src/types/commandLog.ts';

function pulse(partial: Partial<Pulse>): Pulse {
  return {
    spanId: 'span-1',
    type: 'tool',
    station: 'shell',
    agentId: 'agent-1',
    parentId: null,
    stepId: null,
    label: 'Shell command',
    status: 'ok',
    startedAt: '2026-12-03T09:00:00.000Z',
    endedAt: '2026-12-03T09:00:00.050Z',
    durationMs: 50,
    model: null,
    errorCode: null,
    promptTokens: 0,
    completionTokens: 0,
    ...partial,
  };
}

test('groups consecutive same-node events within the threshold', () => {
  const grouped = groupConsecutiveEvents([
    pulse({ spanId: 'one' }),
    pulse({ spanId: 'two', startedAt: '2026-12-03T09:00:00.100Z' }),
  ]);
  assert.equal(grouped.length, 1);
  assert.equal(toLogEntry(grouped[0]).description, 'Shell command +1');
});

test('does not group different nodes or events beyond the threshold', () => {
  const grouped = groupConsecutiveEvents([
    pulse({ spanId: 'one' }),
    pulse({ spanId: 'two', station: 'files', startedAt: '2026-12-03T09:00:00.050Z' }),
    pulse({ spanId: 'three', startedAt: '2026-12-03T09:00:01.000Z' }),
  ]);
  assert.equal(grouped.length, 3);
});

test('formats durations and preserves null', () => {
  assert.equal(formatDuration(600), '600 ms');
  assert.equal(formatDuration(1500), '1.5 s');
  assert.equal(formatDuration(1000), '1.0 s');
  assert.equal(formatDuration(null), null);
});

test('truncates descriptions and masks sensitive values', () => {
  assert.equal(truncateDescription('short'), 'short');
  assert.equal(truncateDescription('a'.repeat(51)).length, 50);
  assert.equal(
    maskSensitiveData('token=abc password=xyz api_key=key'),
    'token=*** password=*** api_key=***',
  );
});
