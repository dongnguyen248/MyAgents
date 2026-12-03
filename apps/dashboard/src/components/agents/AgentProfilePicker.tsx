import { useState } from 'react';
import { Link } from 'react-router-dom';
import { useLlmProfiles } from '../../features/llm-profiles';
import { useAsync } from '../../hooks/useAsync';
import {
  assignedProfileId,
  profileAssignmentError,
  profileSummary,
  sharedSummary,
} from '../../lib/agentLlm';
import { messageOf } from '../../lib/message';
import { api } from '../../services/api';
import type { Agent } from '../../types/agent';
import type { ModelSettings } from '../../types/agentSetup';
import type { LlmProfile } from '../../types/llm';

const NOT_AN_LLM_AGENT = 'This agent does not call an LLM, so it has no model to pick.';
const NO_PROFILES = 'No LLM profiles are configured yet.';

function useAssignment(agent: Agent, current: string) {
  const [value, setValue] = useState(current);
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);
  async function save() {
    setBusy(true);
    setStatus('');
    try {
      await api.assignAgentProfile(agent.id, value || null);
      setStatus(
        `Saved. ${value ? 'The next model call uses this profile.' : 'This agent now inherits the shared settings.'}`,
      );
    } catch (error) {
      setStatus(`Could not save: ${messageOf(error)}`);
    } finally {
      setBusy(false);
    }
  }
  return { value, setValue, status, busy, save };
}

function ProfileField({
  value,
  profiles,
  onChange,
}: {
  value: string;
  profiles: LlmProfile[];
  onChange: (next: string) => void;
}) {
  return (
    <label className="field">
      <span>LLM profile</span>
      <select value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">Inherit the shared settings</option>
        {profiles.map((profile) => (
          <option key={profile.id} value={profile.id}>
            {profile.name}
          </option>
        ))}
      </select>
    </label>
  );
}

function ChosenEndpoint({ profile, settings }: { profile?: LlmProfile; settings?: ModelSettings }) {
  if (profile) {
    return <p className="note">{profileSummary(profile)}</p>;
  }
  return <p className="note">Shared settings: {sharedSummary(settings)}</p>;
}

function SaveRow({ busy, status }: { busy: boolean; status: string }) {
  return (
    <>
      <p className="note">
        Endpoints and keys live on the <Link to="/llm">LLM settings</Link> page.
      </p>
      <button className="btn btn-primary" type="submit" disabled={busy}>
        {busy ? 'Saving…' : 'Save LLM settings'}
      </button>
      {status && (
        <p role="status" className="note">
          {status}
        </p>
      )}
    </>
  );
}

interface AssignmentProps {
  agent: Agent;
  profiles: LlmProfile[];
  current: string;
  settings?: ModelSettings;
}

function AssignmentForm({ agent, profiles, current, settings }: AssignmentProps) {
  const { value, setValue, status, busy, save } = useAssignment(agent, current);
  const chosen = profiles.find((profile) => profile.id === value);
  const guardError = profileAssignmentError(agent.type, chosen);
  const onSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    if (!guardError) {
      void save();
    }
  };
  return (
    <form className="stack-sm" onSubmit={onSubmit}>
      <ProfileField value={value} profiles={profiles} onChange={setValue} />
      <ChosenEndpoint profile={chosen} settings={settings} />
      {guardError && (
        <p className="alert" role="alert">
          {guardError}
        </p>
      )}
      <SaveRow busy={busy || Boolean(guardError)} status={status} />
    </form>
  );
}

function NoProfiles() {
  return (
    <p className="alert" role="alert">
      {NO_PROFILES} Add one on the <Link to="/llm">LLM settings</Link> page, then pick it here.
    </p>
  );
}

function unsupportedReason(agent: Agent): string | null {
  if (agent.type === 'test') {
    return NOT_AN_LLM_AGENT;
  }
  const standard = agent.id === `agent-${agent.type}` && !agent.custom;
  return standard ? null : 'Per-agent LLM settings are not supported for this agent.';
}

function Failure({ error }: { error: Error }) {
  return (
    <p className="alert" role="alert">
      Cannot load LLM profiles: {error.message}
    </p>
  );
}

function LoadedPicker({
  agent,
  profiles,
  assignments,
  settings,
}: {
  agent: Agent;
  profiles: LlmProfile[];
  assignments: Record<string, string>;
  settings?: ModelSettings;
}) {
  const current = assignedProfileId(assignments, agent.type);
  return (
    <AssignmentForm
      key={`${agent.id}:${current}`}
      agent={agent}
      profiles={profiles}
      current={current}
      settings={settings}
    />
  );
}

/** The LLM section of an agent: pick one of the configured profiles. */
export function AgentProfilePicker({ agent }: { agent: Agent }) {
  const profiles = useLlmProfiles();
  const assignments = useAsync(api.llmAssignments);
  const settings = useAsync(api.getModelSettings);
  const reason = unsupportedReason(agent);
  if (reason) {
    return <p className="note">{reason}</p>;
  }
  const failure = profiles.error ?? assignments.error;
  if (failure) {
    return <Failure error={failure} />;
  }
  if (!profiles.data || !assignments.data) {
    return <p className="note">Loading LLM profiles…</p>;
  }
  if (!profiles.data.length) {
    return <NoProfiles />;
  }
  return (
    <LoadedPicker
      agent={agent}
      profiles={profiles.data}
      assignments={assignments.data}
      settings={settings.data}
    />
  );
}
