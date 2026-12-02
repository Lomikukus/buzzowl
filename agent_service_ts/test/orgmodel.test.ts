// A workspace's own key must run the workspace's own model — run with `npm test`.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { CLIENT_USER_AGENT, gatewayHeaders, isOpencode, orgModelFor, resolveProviderForOrg } from '../src/config.ts';
import type { OrgLlmOverlay } from '../src/db.ts';

const PLATFORM_MODEL = 'deepseek/deepseek-v4-flash';

const overlay = (over: Partial<OrgLlmOverlay>): OrgLlmOverlay => ({
  plan: 'light', enforce: false, providers: {}, roles: {}, ...over,
});

test('platform provider keeps the requested model', () => {
  assert.equal(orgModelFor(PLATFORM_MODEL, {}), PLATFORM_MODEL);
  assert.equal(orgModelFor(PLATFORM_MODEL, { fromOrg: false, orgDefaultModel: 'x' }), PLATFORM_MODEL);
});

test('own provider replaces a platform model id with the org default', () => {
  const p = { fromOrg: true, orgModels: ['claude-sonnet-x'], orgDefaultModel: 'claude-sonnet-x' };
  assert.equal(orgModelFor(PLATFORM_MODEL, p), 'claude-sonnet-x');
});

test('own provider honours a model the org configured itself', () => {
  const p = { fromOrg: true, orgModels: ['fast', 'strong'], orgDefaultModel: 'fast' };
  assert.equal(orgModelFor('strong', p), 'strong');
});

test('own provider without any configured model keeps the requested one', () => {
  assert.equal(orgModelFor(PLATFORM_MODEL, { fromOrg: true, orgModels: [] }), PLATFORM_MODEL);
});

test('resolveProviderForOrg: the first own provider serves every role and carries its model', async () => {
  const ov = overlay({
    providers: { anthropic: { kind: 'anthropic', base_url: '', api_key: 'sk-test' } },
    roles: { default: { provider: 'anthropic', model: 'claude-sonnet-x' } },
  });
  const p = await resolveProviderForOrg('openrouter', 7, async () => ov);
  assert.equal(p.fromOrg, true);
  assert.equal(p.name, 'anthropic');
  assert.equal(p.kind, 'anthropic');
  assert.equal(p.apiKey, 'sk-test');
  assert.equal(orgModelFor(PLATFORM_MODEL, p), 'claude-sonnet-x');
});

test('resolveProviderForOrg: premium orgs stay on the platform provider and model', async () => {
  const ov = overlay({
    plan: 'premium',
    providers: { anthropic: { kind: 'anthropic', api_key: 'sk-test' } },
    roles: { default: { provider: 'anthropic', model: 'claude-sonnet-x' } },
  });
  const p = await resolveProviderForOrg('openrouter', 7, async () => ov);
  assert.notEqual(p.fromOrg, true);
  assert.equal(orgModelFor(PLATFORM_MODEL, p), PLATFORM_MODEL);
});

// -- OpenCode: chat requests are refused without a session header ------------

test('OpenCode endpoints get a session id and a client name', () => {
  const h = gatewayHeaders('https://opencode.ai/inference/go/openai/v1');
  assert.ok(h);
  assert.match(h['x-opencode-session'], /^ses_[0-9a-f]{32}$/);
  assert.equal(h['User-Agent'], CLIENT_USER_AGENT);
  assert.equal(gatewayHeaders('https://opencode.ai/inference/openai/v1', 'ses_fixed')?.['x-opencode-session'], 'ses_fixed');
});

test('each built model gets its own session id', () => {
  const a = gatewayHeaders('https://opencode.ai/inference/go/openai/v1');
  const b = gatewayHeaders('https://opencode.ai/inference/go/openai/v1');
  assert.notEqual(a?.['x-opencode-session'], b?.['x-opencode-session']);
});

test('other providers get no extra headers', () => {
  assert.equal(gatewayHeaders('https://api.openai.com/v1'), undefined);
  assert.equal(gatewayHeaders('https://opencode.ai.evil.example/v1'), undefined);
  assert.equal(gatewayHeaders(''), undefined);
  assert.equal(isOpencode('not a url'), false);
});

test('a workspace on OpenCode Go resolves to its endpoint and model', async () => {
  const ov = overlay({
    providers: { 'opencode-go': { kind: 'openai-compat', base_url: 'https://opencode.ai/inference/go/openai/v1/', api_key: 'k' } },
    roles: { default: { provider: 'opencode-go', model: 'kimi-k3' } },
  });
  const p = await resolveProviderForOrg('openrouter', 1, async () => ov);
  assert.equal(p.name, 'opencode-go');
  assert.equal(p.baseUrl, 'https://opencode.ai/inference/go/openai/v1');
  assert.equal(orgModelFor(PLATFORM_MODEL, p), 'kimi-k3');
});
