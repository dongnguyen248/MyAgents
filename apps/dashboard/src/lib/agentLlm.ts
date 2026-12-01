/** One-line descriptions of the endpoints an agent can run on. */

import type { ModelSettings } from '../types/agentSetup';
import type { LlmProfile } from '../types/llm';

/** "custom · muse-chat · http://127.0.0.1:18610/v1", empty parts dropped. */
export function profileSummary(
  profile: Pick<LlmProfile, 'provider' | 'model' | 'baseUrl'>,
): string {
  return [profile.provider, profile.model, profile.baseUrl].filter(Boolean).join(' · ');
}

/** The shared endpoint an agent inherits, e.g. "openai · gpt-4o". */
export function sharedSummary(settings?: Pick<ModelSettings, 'provider' | 'model'>): string {
  if (!settings) {
    return '';
  }
  return `${settings.provider} · ${settings.model || 'no model chosen'}`;
}

/** The profile id one agent is on, or '' when it inherits the shared settings. */
export function assignedProfileId(assignments: Record<string, string>, agentType: string): string {
  return assignments[agentType] ?? '';
}

const TOOL_CALLING_AGENTS = new Set(['implement', 'test', 'fix']);
const MIN_CONVERSATIONAL_TIMEOUT = 120;

export function isToolCallingAgent(agentType: string): boolean {
  const normalized = agentType.trim().toLowerCase().replace(/^agent-/, '');
  return TOOL_CALLING_AGENTS.has(normalized);
}

export function profileAssignmentError(
  agentType: string,
  profile?: Pick<LlmProfile, 'promptStyle'>,
): string | undefined {
  if (profile?.promptStyle === 'conversational' && isToolCallingAgent(agentType)) {
    return `${agentType} requires tool calling and cannot use a conversational profile.`;
  }
  return undefined;
}

export function conversationalTimeoutWarning(
  promptStyle: string | undefined,
  timeoutSeconds: number | null | undefined,
): string | undefined {
  if (
    promptStyle === 'conversational' &&
    typeof timeoutSeconds === 'number' &&
    timeoutSeconds < MIN_CONVERSATIONAL_TIMEOUT
  ) {
    return `Timeout ${timeoutSeconds}s is below 120s for a conversational endpoint; 180–300s is recommended.`;
  }
  return undefined;
}
