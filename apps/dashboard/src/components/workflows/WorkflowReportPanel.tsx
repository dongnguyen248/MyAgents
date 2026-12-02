import { Card } from '../common/Layout';
import type { Workflow } from '../../types/workflow';

const TERMINAL_STATUSES = new Set(['COMPLETED', 'FAILED', 'BLOCKED', 'CANCELLED']);

function ReportWhatWhy({ report }: { report: NonNullable<Workflow['report']> }) {
  const completed =
    report.what.completedWork.length > 0 ? report.what.completedWork.join(', ') : 'None';
  const missing = report.what.missingWork.length > 0 ? report.what.missingWork.join(', ') : 'None';
  return (
    <div>
      <h4>What</h4>
      <p>{report.what.requestedWork}</p>
      <p className="muted small">Status: {report.what.finalStatus}</p>
      <p className="muted small">Completed: {completed}</p>
      <p className="muted small">Missing: {missing}</p>
      <h4>Why</h4>
      <p>{report.why}</p>
    </div>
  );
}

function ReportHowRisk({ report }: { report: NonNullable<Workflow['report']> }) {
  const changed =
    report.how.changedFiles.length > 0 ? report.how.changedFiles.join(', ') : 'None recorded';
  return (
    <div>
      <h4>How</h4>
      <p className="muted small">Steps executed: {report.how.stepsExecuted}</p>
      <p className="muted small">Changed files: {changed}</p>
      {report.how.verification.map((v, i) => (
        <p key={i} className="muted small">
          Verification ({v.check}): {v.outcome}
        </p>
      ))}
      <h4>Risk</h4>
      <p className="muted small">Remaining risks: {report.risk.remainingRisks}</p>
      <p className="muted small">Security: {report.risk.securityImpact}</p>
      <p className="muted small">Blast radius: {report.risk.blastRadius}</p>
      <p className="muted small">Rollback: {report.risk.rollback}</p>
      <p className="muted small">Operator action: {report.risk.requiredOperatorActions}</p>
    </div>
  );
}

export function WorkflowReportPanel({ workflow }: { workflow: Workflow }) {
  if (!TERMINAL_STATUSES.has(workflow.status)) {
    return null;
  }
  const report = workflow.report;
  if (!report) {
    return (
      <Card title="Final report">
        <p className="muted">No report persisted for this legacy run.</p>
      </Card>
    );
  }
  return (
    <Card title={`Final report (v${report.version})`}>
      <div className="grid two-col">
        <ReportWhatWhy report={report} />
        <ReportHowRisk report={report} />
      </div>
    </Card>
  );
}
