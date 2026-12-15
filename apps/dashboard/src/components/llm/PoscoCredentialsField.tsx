import type { LlmProfile } from '../../types/llm';
import { keyStatusText } from '../../lib/llmProfileDraft';
import { API_KEY_INPUT_ATTRS, modelTextInputAttrs } from '../settings/modelFormAttrs';
import type { DraftProps } from './ProfileFields';

function splitPoscoKey(apiKey: string): [string, string] {
  const colon = apiKey.indexOf(':');
  return colon >= 0 ? [apiKey.slice(0, colon), apiKey.slice(colon + 1)] : [apiKey, ''];
}

function PoscoUsernameInput({
  value,
  profile,
  onChange,
}: {
  value: string;
  profile: LlmProfile | null;
  onChange: (next: string) => void;
}) {
  return (
    <label className="field">
      <span className="row-between">
        <span>POSCO Username</span>
        <span className="muted small">{keyStatusText(profile ?? undefined)}</span>
      </span>
      <input
        {...modelTextInputAttrs('posco-username')}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={profile?.keyConfigured ? 'Leave blank to keep stored account' : 'dacdong'}
      />
    </label>
  );
}

/** POSCO P-GPT username + password inputs packed into `draft.apiKey` as `user:pass`. */
export function PoscoCredentialsField({
  draft,
  patch,
  profile,
  clearToggle,
}: DraftProps & {
  profile: LlmProfile | null;
  clearToggle: React.ReactNode;
}) {
  const [username, password] = splitPoscoKey(draft.apiKey);
  const updatePair = (u: string, p: string) => patch({ apiKey: u || p ? `${u}:${p}` : '' });
  const passHint = profile?.keyConfigured ? 'Leave blank to keep stored password' : 'Password';

  return (
    <>
      <PoscoUsernameInput value={username} profile={profile} onChange={(u) => updatePair(u, password)} />
      <label className="field">
        <span>POSCO Password</span>
        <input
          {...API_KEY_INPUT_ATTRS}
          type="password"
          value={password}
          onChange={(event) => updatePair(username, event.target.value)}
          placeholder={passHint}
        />
      </label>
      {clearToggle}
    </>
  );
}
