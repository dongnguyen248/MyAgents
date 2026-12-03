import { testProgressSummary } from '../../lib/testProgress';
import type { Workflow } from '../../types/workflow';

export function TestProgressBanner({ workflow }: { workflow: Workflow }) {
  if (workflow.status !== 'RUNNING' || !workflow.testProgress) {
    return null;
  }
  const { label, lowBudget } = testProgressSummary(workflow.testProgress);
  return (
    <div className="banner banner-info" data-testid="test-progress-banner">
      <div className="banner-row">
        <strong>{label}</strong>
        {lowBudget && (
          <span className="badge badge-warn" data-testid="test-progress-low-budget">
            &lt;20% remaining
          </span>
        )}
      </div>
      {workflow.testProgress.tail && (
        <pre className="muted small" style={{ marginTop: 6, whiteSpace: 'pre-wrap' }}>
          {workflow.testProgress.tail}
        </pre>
      )}
    </div>
  );
}
