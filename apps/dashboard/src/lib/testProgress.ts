import type { TestProgress } from '../types/workflow';

const SECONDS_PER_MINUTE = 60;
const LOW_BUDGET_RATIO = 0.2;

function formatDuration(seconds: number): string {
  const clamped = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(clamped / SECONDS_PER_MINUTE);
  const secs = clamped % SECONDS_PER_MINUTE;
  return `${mins}:${secs.toString().padStart(2, '0')}`;
}

export function testProgressSummary(progress: TestProgress): {
  label: string;
  lowBudget: boolean;
} {
  const elapsed = formatDuration(progress.elapsedSeconds);
  const total = formatDuration(progress.timeoutSeconds);
  const label = `Running tests · ${elapsed} / ${total} · command ${progress.commandIndex}/${progress.commandTotal}`;
  const lowBudget =
    progress.timeoutSeconds > 0 &&
    (progress.timeoutSeconds - progress.elapsedSeconds) / progress.timeoutSeconds < LOW_BUDGET_RATIO;
  return { label, lowBudget };
}
