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
