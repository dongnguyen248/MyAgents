import type { Agent } from '../../types/agent';
import type { MapEvent, MapSnapshot } from '../../types/map';
import type { Project } from '../../types/project';
import type { LlmModelRequest, LlmProfile, LlmProfileInput, LlmTestResult } from '../../types/llm';
import type { QueueSnapshot } from '../../types/queue';
import type { Skill } from '../../types/skill';
import type { ModelSettings } from '../../types/agentSetup';
import type { RuleFile } from '../../types/rule';
import type { StartRunInput } from '../../types/task';
import type { RunDiagnostics, SandboxDiagnostics, Workflow } from '../../types/workflow';
import type { FactoryApi } from './contract';

function ruleFileUrl(id: string): string {
  return `/rules/files/${id.split('/').map(encodeURIComponent).join('/')}`;
}

function skillFileUrl(id: string, path: string): string {
  return `/skills/${encodeURIComponent(id)}/files/${path.split('/').map(encodeURIComponent).join('/')}`;
}

/**
 * REST implementation of FactoryApi. Endpoint paths are a proposal for the future
 * backend contract (see docs/architecture). Enabled by setting VITE_API_BASE_URL.
 */
/** The POST /runs body for one StartRunInput (bulk reuses it per entry). */
function runBody(input: StartRunInput) {
  return {
    taskId: input.taskId,
    projectId: input.projectId,
    inputs: {
      spec: { requirement: input.requirement },
      ...(input.targetBranch ? { implement: { ref: input.targetBranch } } : {}),
    },
    context: {
      ...(input.title ? { title: input.title } : {}),
      ...(input.priority ? { priority: input.priority } : {}),
      ...(input.workflowType ? { workflowType: input.workflowType } : {}),
      ...(input.workflowProfile ? { workflowProfile: input.workflowProfile } : {}),
      ...(input.deliveryMode ? { deliveryMode: input.deliveryMode } : {}),
      ...(input.targetBranch ? { targetBranch: input.targetBranch } : {}),
      ...(input.skipApprovals?.length ? { skipApprovals: input.skipApprovals } : {}),
    },
  };
}

export function createHttpApi(baseUrl: string): FactoryApi {
  const qs = (o: object = {}) => {
    const p = new URLSearchParams();
    Object.entries(o).forEach(([k, v]) => v !== undefined && v !== '' && p.set(k, String(v)));
    const s = p.toString();
    return s ? `?${s}` : '';
  };
  const request = async (path: string, init?: RequestInit): Promise<Response> => {
    const res = await fetch(baseUrl + path, { headers: { 'Content-Type': 'application/json' }, ...init });
    if (!res.ok && res.status !== 404) {throw new Error(`${init?.method ?? 'GET'} ${path} -> ${res.status}`);}
    return res;
  };
  const send = async <T>(path: string, method: string, body?: unknown): Promise<T> => {
    const res = await fetch(baseUrl + path, {
      method,
      headers: { 'Content-Type': 'application/json' },
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    });
    if (!res.ok) {
      const data = (await res.json().catch(() => null)) as { detail?: string } | null;
      throw new Error(data?.detail ?? `${method} ${path} -> ${res.status}`);
    }
    return (res.status === 204 ? undefined : await res.json()) as T;
  };
  const get = async <T>(path: string): Promise<T> => (await request(path)).json() as Promise<T>;
  const getOpt = async <T>(path: string): Promise<T | undefined> => {
    const res = await request(path);
    return res.status === 404 ? undefined : ((await res.json()) as T);
  };

  return {
    listAgents: () => get('/agents'),
    getAgent: (id) => getOpt(`/agents/${id}`),
    getAgentConfig: (id) => getOpt(`/agents/${id}/config`),
    getAgentRuns: (id) => get(`/agents/${id}/runs`),
    createAgent: (input) => send<Agent>('/agents', 'POST', input),
    listSkills: () => send<Skill[]>('/skills', 'GET'),
    listRules: () => send<RuleFile[]>('/rules', 'GET'),
    getAgentRules: async (id) => (await send<{ rules: string[] }>(`/agents/${encodeURIComponent(id)}/rules`, 'GET')).rules,
    saveAgentRules: async (id, rules) => (await send<{ rules: string[] }>(`/agents/${encodeURIComponent(id)}/rules`, 'PUT', { rules })).rules,
    readRuleFile: async (id) => (await send<{ content: string }>(ruleFileUrl(id), 'GET')).content,
    saveRuleFile: async (id, content) => { await send(ruleFileUrl(id), 'PUT', { content }); },
    getAgentSkills: async (id) => (await send<{ skills: string[] }>(`/agents/${encodeURIComponent(id)}/skills`, 'GET')).skills,
    saveAgentSkills: async (id, skills) => (await send<{ skills: string[] }>(`/agents/${encodeURIComponent(id)}/skills`, 'PUT', { skills })).skills,
    getModelSettings: () => send<ModelSettings>('/settings/model', 'GET'),
    readSkillFile: async (id, path) => (await send<{ content: string }>(skillFileUrl(id, path), 'GET')).content,
    saveSkillFile: async (id, path, content) => {
      await send(skillFileUrl(id, path), 'PUT', { content });
    },

    listLlmProfiles: async () => (await getOpt<LlmProfile[]>('/llm/profiles')) ?? [],
    saveLlmProfile: (input: LlmProfileInput) =>
      send<LlmProfile>(`/llm/profiles/${input.id}`, 'PUT', input),
    deleteLlmProfile: (id) => send<void>(`/llm/profiles/${id}`, 'DELETE'),
    loadLlmModels: (request: LlmModelRequest) => send<string[]>('/llm/models', 'POST', request),
    testLlmProfile: (id) => send<LlmTestResult>(`/llm/profiles/${id}/test`, 'POST'),
    assignAgentProfile: (agentId, profileId) =>
      send<Agent>(`/agents/${agentId}/llm`, 'PUT', { profileId }),
    llmAssignments: async () => (await getOpt<Record<string, string>>('/llm/assignments')) ?? {},

    listTasks: (f) => get(`/tasks${qs(f)}`),
    getTask: (id) => getOpt(`/tasks/${id}`),
    startRun: (input) => send<Workflow>('/runs', 'POST', runBody(input)),
    startRunsBulk: (inputs) =>
      send<{ runs: Workflow[]; queue: QueueSnapshot }>('/runs/bulk', 'POST', {
        runs: inputs.map(runBody),
      }),
    listProjectBranches: (projectId) =>
      get(`/projects/${encodeURIComponent(projectId)}/branches`),
    getQueue: () => get<QueueSnapshot>('/queue'),
    prioritizeRun: (runId) =>
      send<QueueSnapshot>(`/runs/${runId}/queue/prioritize`, 'POST', {}),

    listWorkflows: () => get('/workflows'),
    getWorkflow: (id) => getOpt(`/workflows/${id}`),
    getRunDiagnostics: (runId) => getOpt(`/runs/${runId}/diagnostics`),
    getRunReviews: (runId) => getOpt(`/runs/${runId}/reviews`),
    tickRun: (runId) => send<Workflow>(`/runs/${runId}/tick`, 'POST'),
    retryRun: (runId) => send<Workflow>(`/runs/${runId}/retry`, 'POST'),
    resumeRun: (runId) => send<Workflow>(`/runs/${runId}/resume`, 'POST'),
    cancelRun: (runId) => send<Workflow>(`/runs/${runId}/cancel`, 'POST'),
    resumeEscalation: (runId, reason, guidance, extraFixes) =>
      send<Workflow>(`/runs/${runId}/escalation/resume`, 'POST', {
        reason,
        ...(guidance ? { guidance } : {}),
        ...(extraFixes !== undefined ? { extraFixes } : {}),
      }),
    rewindEscalation: (runId, targetStage, reason) =>
      send<Workflow>(`/runs/${runId}/escalation/rewind`, 'POST', {
        targetStage,
        reason,
      }),
    retestEscalation: (runId, reason) =>
      send<Workflow>(`/runs/${runId}/escalation/retest`, 'POST', {
        ...(reason ? { reason } : {}),
      }),
    retriggerCiEscalation: (runId, reason) =>
      send<Workflow>(`/runs/${runId}/escalation/retrigger-ci`, 'POST', { reason }),
    sendCiToFix: (runId, reason) =>
      send<Workflow>(`/runs/${runId}/escalation/send-ci-fix`, 'POST', { reason }),
    fetchSandboxDiagnostics: (projectId) =>
      get<SandboxDiagnostics>(`/projects/${encodeURIComponent(projectId)}/sandbox/diagnostics`),
    approveEscalation: (runId, reason) =>
      send<Workflow>(`/runs/${runId}/escalation/approve`, 'POST', { reason }),
    skipTests: (runId, reason, scope) =>
      send<Workflow>(`/runs/${runId}/escalation/skip-tests`, 'POST', {
        reason,
        ...(scope ? { scope } : {}),
      }),
    replaceTestCommands: (runId, commands, reason) =>
      send<Workflow>(`/runs/${runId}/escalation/test-commands`, 'POST', {
        commands,
        ...(reason ? { reason } : {}),
      }),
    recoverRun: (runId, reason, retryInterrupted) =>
      send<Workflow>(`/runs/${runId}/recover`, 'POST', { reason, retryInterrupted }),
    driveRun: (runId) => send<Workflow>(`/runs/${runId}/drive`, 'POST'),
    failRun: (runId, reason) => send<Workflow>(`/runs/${runId}/fail`, 'POST', { reason }),
    pauseRun: (runId) => send<Workflow>(`/runs/${runId}/pause`, 'POST', {}),
    continueRun: (runId) => send<Workflow>(`/runs/${runId}/continue`, 'POST', {}),

    listProjects: () => get('/projects'),
    createProject: (input) => send<Project>('/projects', 'POST', input),
    updateProject: (id, input) => send<Project>(`/projects/${id}`, 'PUT', input),
    deleteProject: (id) => send<void>(`/projects/${id}`, 'DELETE'),

    listApprovals: () => get('/approvals'),
    decideApproval: async (id, input) =>
      (await request(`/approvals/${id}/decision`, { method: 'POST', body: JSON.stringify(input) })).json(),

    listActivity: (f) => get(`/activity${qs(f)}`),
    subscribeActivity: (onEvent) => {
      // Server-Sent Events from the backend's GET /events stream. Errors are
      // swallowed: EventSource reconnects on its own and a dead stream must
      // never break the dashboard.
      const source = new EventSource(`${baseUrl}/events`);
      source.onmessage = (msg) => {
        try {
          onEvent(JSON.parse(msg.data));
        } catch {
          // Ignore malformed frames rather than tearing down the stream.
        }
      };
      source.onerror = () => undefined;
      return () => source.close();
    },

    getMapSnapshot: (runId) => getOpt<MapSnapshot>(`/map/snapshot${qs({ runId })}`),
    subscribeMapEvents: (runId, onEvent) => {
      // Same pattern as subscribeActivity: EventSource reconnects on its
      // own and a dead stream must never break the dashboard.
      const source = new EventSource(`${baseUrl}/map/events${qs({ runId })}`);
      source.onmessage = (msg) => {
        try {
          onEvent(JSON.parse(msg.data) as MapEvent);
        } catch {
          // Ignore malformed frames rather than tearing down the stream.
        }
      };
      source.onerror = () => undefined;
      return () => source.close();
    },

    getMetricsOverview: () => get('/metrics/overview'),

  };
}
