import { testProgressSummary } from '../../lib/testProgress';
import type { TestProgress, Workflow } from '../../types/workflow';

function ProgressNotice({ progress }: { progress: TestProgress }) {
  const { label, lowBudget } = testProgressSummary(progress);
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
      {progress.tail && (
        <pre className="muted small" style={{ marginTop: 6, whiteSpace: 'pre-wrap' }}>
          {progress.tail}
        </pre>
      )}
    </div>
  );
}

function TestSelectionNotice({ workflow }: { workflow: Workflow }) {
  const sel = workflow.testSelection;
  if (!sel || sel.mode !== 'scoped') {
    return null;
  }
  return (
    <div className="banner banner-info" data-testid="test-selection-banner" style={{ marginTop: 8 }}>
      <div className="banner-row">
        <strong>Scoped gate tests ({sel.selectedFiles.length} file(s))</strong>
        {sel.scopedWithoutFull && (
          <span className="badge badge-warn" data-testid="scoped-without-full-warning">
            No full stage configured
          </span>
        )}
      </div>
      {sel.warnings && sel.warnings.length > 0 && (
        <p className="muted small" style={{ marginTop: 4 }}>{sel.warnings[0]}</p>
      )}
      {sel.selectedFiles.length > 0 && (
        <p className="muted small" style={{ marginTop: 4 }}>
          {sel.selectedFiles.join(', ')} ({sel.reasons.join(', ')})
        </p>
      )}
    </div>
  );
}

export function TestProgressBanner({ workflow }: { workflow: Workflow }) {
  const progress = workflow.status === 'RUNNING' ? workflow.testProgress : undefined;
  return (
    <>
      {progress && <ProgressNotice progress={progress} />}
      <TestSelectionNotice workflow={workflow} />
    </>
  );
}
