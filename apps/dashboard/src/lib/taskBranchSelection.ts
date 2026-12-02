import type { ProjectBranches } from '../types/project';

export function defaultTargetBranch(summary: ProjectBranches): string {
  if (!summary.isGitRepo || !summary.currentBranch) {
    return '';
  }
  return summary.branches.includes(summary.currentBranch) ? summary.currentBranch : '';
}

export function isBranchSelectionValid(
  summary: ProjectBranches | undefined,
  targetBranch: string,
): boolean {
  if (!summary || !summary.isGitRepo || summary.branches.length === 0) {
    return true;
  }
  return targetBranch.length > 0 && summary.branches.includes(targetBranch);
}

export interface BranchLoadState {
  loading: boolean;
  summary?: ProjectBranches;
  error?: string;
  targetBranch: string;
}

export function createBranchLoader(
  fetchBranches: (projectId: string) => Promise<ProjectBranches>,
  onState: (state: BranchLoadState) => void,
) {
  let latestSeq = 0;
  return async (projectId: string): Promise<void> => {
    const seq = ++latestSeq;
    if (!projectId) {
      onState({ loading: false, targetBranch: '' });
      return;
    }
    onState({ loading: true, targetBranch: '' });
    try {
      const summary = await fetchBranches(projectId);
      if (seq !== latestSeq) {
        return;
      }
      onState({
        loading: false,
        summary,
        targetBranch: defaultTargetBranch(summary),
      });
    } catch (err) {
      if (seq !== latestSeq) {
        return;
      }
      onState({
        loading: false,
        error: err instanceof Error ? err.message : 'Failed to load branches',
        targetBranch: '',
      });
    }
  };
}
