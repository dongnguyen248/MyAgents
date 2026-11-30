import assert from 'node:assert/strict';
import test from 'node:test';
import { createHttpApi } from '../src/services/api/httpApi.ts';

test('assigning an agent sends its profile id and reads the assignment map', async () => {
  const original = globalThis.fetch;
  const requests: { url: string; method: string; body?: string }[] = [];
  globalThis.fetch = async (url, init) => {
    const method = init?.method ?? 'GET';
    requests.push({ url: String(url), method, body: init?.body as string | undefined });
    const data = String(url).endsWith('/llm/assignments')
      ? { plan: 'local-proxy' }
      : { id: 'agent-plan' };
    return new Response(JSON.stringify(data), { status: 200 });
  };
  try {
    const api = createHttpApi('/api');
    assert.deepEqual(await api.llmAssignments(), { plan: 'local-proxy' });
    await api.assignAgentProfile('agent-plan', 'local-proxy');
    assert.equal(requests[0].url, '/api/llm/assignments');
    assert.equal(requests[1].url, '/api/agents/agent-plan/llm');
    assert.deepEqual(JSON.parse(requests[1].body!), { profileId: 'local-proxy' });
  } finally {
    globalThis.fetch = original;
  }
});

test('an agent can be put back on the shared settings', async () => {
  const original = globalThis.fetch;
  let body: Record<string, unknown> | undefined;
  globalThis.fetch = async (_url, init) => {
    body = init?.body ? JSON.parse(String(init.body)) : undefined;
    return new Response(JSON.stringify({ id: 'agent-plan' }), { status: 200 });
  };
  try {
    await createHttpApi('/api').assignAgentProfile('agent-plan', null);
    assert.deepEqual(body, { profileId: null });
  } finally {
    globalThis.fetch = original;
  }
});

test('agent model and skills surface backend errors', async () => {
  const original = globalThis.fetch;
  globalThis.fetch = async () =>
    new Response(JSON.stringify({ detail: 'Unavailable' }), { status: 404 });
  try {
    const api = createHttpApi('/api');
    await assert.rejects(api.getModelSettings(), /Unavailable/);
    await assert.rejects(api.getAgentSkills('agent-spec'), /Unavailable/);
  } finally {
    globalThis.fetch = original;
  }
});

test('rule API encodes file paths and saves agent assignments', async () => {
  const original = globalThis.fetch;
  const requests: { url: string; method: string; body?: string }[] = [];
  globalThis.fetch = async (url, init) => {
    const method = init?.method ?? 'GET';
    requests.push({ url: String(url), method, body: init?.body as string | undefined });
    const data = String(url).includes('/agents/')
      ? { rules: ['team/my rule.md'] }
      : { content: 'text' };
    return new Response(JSON.stringify(data), { status: 200 });
  };
  try {
    const api = createHttpApi('/api');
    assert.equal(await api.readRuleFile('team/my rule.md'), 'text');
    await api.saveRuleFile('team/my rule.md', 'updated');
    assert.deepEqual(await api.saveAgentRules('agent-spec', ['team/my rule.md']), [
      'team/my rule.md',
    ]);
    assert.equal(requests[0].url, '/api/rules/files/team/my%20rule.md');
    assert.deepEqual(JSON.parse(requests[2].body!), { rules: ['team/my rule.md'] });
  } finally {
    globalThis.fetch = original;
  }
});

test('project rule selections are sent on create and update', async () => {
  const original = globalThis.fetch;
  const bodies: Record<string, any>[] = [];
  globalThis.fetch = async (_url, init) => {
    bodies.push(JSON.parse(String(init?.body)));
    return new Response(JSON.stringify({ id: 'p', enabledRules: bodies.at(-1)?.enabledRules }), {
      status: 200,
    });
  };
  try {
    const api = createHttpApi('/api');
    const input = {
      id: 'p',
      name: 'P',
      repository: { provider: 'gitlab' },
      technology: { backend: [], frontend: [] },
      workflow: 'software-development',
      enabledSkills: [],
      enabledRules: ['team.md'],
      configuration: {},
    };
    await api.createProject(input);
    await api.updateProject('p', { ...input, enabledRules: [] });
    assert.deepEqual(
      bodies.map((body) => body.enabledRules),
      [['team.md'], []],
    );
  } finally {
    globalThis.fetch = original;
  }
});
