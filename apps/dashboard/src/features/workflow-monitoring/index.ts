import { useAsync } from '../../hooks/useAsync';
import * as svc from '../../services/workflows/workflowService';

export const useWorkflows = () => useAsync(svc.listWorkflows);
export const useWorkflowDetail = (id: string) => useAsync(() => svc.getWorkflowDetail(id), [id]);

export const tickWorkflow = svc.tickWorkflow;
export const retryWorkflow = svc.retryWorkflow;
export const resumeWorkflow = svc.resumeWorkflow;
export const cancelWorkflow = svc.cancelWorkflow;
export const resumeEscalation = svc.resumeEscalation;
export const rewindEscalation = svc.rewindEscalation;
export const retestEscalation = svc.retestEscalation;
export const retriggerCiEscalation = svc.retriggerCiEscalation;
export const sendCiToFix = svc.sendCiToFix;
export const fetchSandboxDiagnostics = svc.fetchSandboxDiagnostics;
export const approveEscalation = svc.approveEscalation;
export const skipTests = svc.skipTests;
export const replaceTestCommands = svc.replaceTestCommands;
export const useRunReviews = (id: string) => useAsync(() => svc.getRunReviews(id), [id]);
export const recoverWorkflow = svc.recoverWorkflow;
export const driveWorkflow = svc.driveWorkflow;
export const prioritizeRun = svc.prioritizeRun;
export const failWorkflow = svc.failWorkflow;
export const pauseWorkflow = svc.pauseWorkflow;
export const continueWorkflow = svc.continueWorkflow;
export { useRunLiveRefetch } from './useRunLiveRefetch';
export { isLiveRunStatus } from '../../lib/workflowStatus';
